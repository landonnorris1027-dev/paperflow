import { fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { Editor, Extension } from "@tiptap/core";
import StarterKit from "@tiptap/starter-kit";
import { beforeEach, describe, expect, it, vi } from "vitest";

import App, { type WorkbenchInitialState } from "../App";
import { ApiError, api } from "../api/client";
import type { DiffHunk, EventCursor } from "../api/types";
import { PfSectionAnchor } from "../components/workbench/TiptapDocumentEditor";
import { createEditorDiffsPlugin, editorDiffsKey } from "../lib/editorDiffs";
import { createEditorSelectionPlugin, editorSelectionKey } from "../lib/editorSelection";
import { markdownSelection, updateMarkdown } from "../lib/editorMarkdownSource";
import { markdownToTiptapHtml, tiptapJsonToMarkdown } from "../lib/markdownDoc";
import { WorkspaceSseController, type SseEventMessage } from "../lib/sse";
import { TypographyProvider } from "../lib/typography";

const JARGON_REGEX =
  /\bslot\b|槽位|\bE1\b|\bE2\b|\bmanifest\b|ERR_MANIFEST_CHANGED|\bpf doctor\b|\bsqlite-vec\b|\bFastEmbed\b|\bMCP\b/i;
const EMOJI_REGEX = /[\u{1F300}-\u{1FAFF}\u{2600}-\u{26FF}\u{2700}-\u{27BF}]/u;

const CURSOR: EventCursor = {
  workspace_id: "0123456789abcdef",
  server_epoch: "epoch-uuid-1",
  event_id: 3,
};

it("highlights only the requested occurrence without saving a mark or guessing stale text", () => {
  const markdown = "重复文字\n\n𠮷重复文字";
  const editor = new Editor({
    extensions: [StarterKit, Extension.create({
      name: "testSelection", addProseMirrorPlugins: () => [createEditorSelectionPlugin()],
    })],
    content: markdownToTiptapHtml(markdown), injectCSS: false,
  });
  try {
    const before = editor.getJSON();
    const highlight = (text: string) => editor.view.dispatch(editor.state.tr.setMeta(editorSelectionKey, {
      ...editorSelectionKey.getState(editor.state), markdown, showAnchor: false,
      fallbackRange: { start: 7, end: 11, text },
    }));
    highlight("重复文字");
    const paragraphs = editor.view.dom.querySelectorAll("p");
    expect(paragraphs[0].querySelector(".pf-writing-selection")).toBeNull();
    expect(paragraphs[1].querySelector(".pf-writing-selection")).toHaveTextContent("重复文字");
    expect(editor.getJSON()).toEqual(before);
    expect(editor.getHTML()).not.toContain("pf-writing-selection");
    highlight("其他文字");
    expect(editor.view.dom.querySelector(".pf-writing-selection")).toBeNull();
  } finally {
    editor.destroy();
  }
});

it("maps repeated and formatted selections to their source and preserves untouched Markdown", () => {
  const source = "# Introduction\n\nRepeated wording.\n\n# Method\n\nRepeated wording.   \nA line break.\n\n" +
    "A **formatted** sentence.\n\n5. Fifth\n   - Nested\n6. Sixth\n\n```python\nprint(1)\n```\n\n1. 1\n\n> >\n";
  const editor = new Editor({
    extensions: [StarterKit], content: markdownToTiptapHtml(source),
    parseOptions: { preserveWhitespace: "full" }, injectCSS: false,
  });
  try {
    const doc = editor.state.doc;
    const repeats: number[] = [];
    let formattedStart = 0;
    let formattedEnd = 0;
    let listBody = 0;
    let quoteBody = 0;
    doc.descendants((node, position) => {
      if (node.text?.startsWith("Repeated wording.")) repeats.push(position);
      if (node.text === "A ") formattedStart = position;
      if (node.text === " sentence.") formattedEnd = position + node.text.length;
      if (node.text === "1") listBody = position;
      if (node.text === ">") quoteBody = position;
    });
    const second = markdownSelection(source, doc, repeats[1], repeats[1] + "Repeated wording.".length);
    expect(second?.start).toBe(source.lastIndexOf("Repeated wording."));
    const formatted = markdownSelection(source, doc, formattedStart, formattedEnd);
    expect(formatted).not.toBeNull();
    expect(source.slice(formatted?.start, formatted?.end)).toBe("A **formatted** sentence.");
    const marked = markdownSelection(source, doc, formattedStart + 2, formattedEnd);
    expect(source.slice(marked?.start, marked?.end)).toBe("formatted** sentence.");
    expect(markdownSelection(source, doc, listBody, listBody + 1)?.start).toBe(source.lastIndexOf("1"));
    expect(markdownSelection(source, doc, quoteBody, quoteBody + 1)?.start).toBe(source.lastIndexOf(">"));
    const edited = editor.state.tr.insertText("New ", repeats[1]).doc;
    expect(updateMarkdown(source, doc, edited)).toBe(source.replace("# Method\n\nRepeated", "# Method\n\nNew Repeated"));
  } finally {
    editor.destroy();
  }
});

it("places an insertion and replacement by their source in an unanchored manuscript", () => {
  const markdown = "# Method\n\nFirst paragraph.\n\nSecond paragraph.\n\n# Results\n\nFinal paragraph.\n";
  const editor = new Editor({
    extensions: [StarterKit, PfSectionAnchor, Extension.create({
      name: "testInlineDiffs",
      addProseMirrorPlugins: () => [createEditorDiffsPlugin()],
    })],
    content: markdownToTiptapHtml(markdown),
    injectCSS: false,
  });
  try {
    const widget = document.createElement("div");
    const base: DiffHunk = {
      hunk_id: "insert", file_path: "manuscript/paper.md", section_id: "method", op: "insert",
      before_start_line: 5, before_end_line: 4, after_start_line: 5, after_end_line: 6,
      before_markdown: "", after_markdown: "New paragraph.", unified_patch: "", status: "pending", comments: [],
    };
    editor.view.dispatch(editor.state.tr.setMeta(editorDiffsKey, {
      markdown, sections: [], widgets: [{ taskId: "task", key: "insert", hunk: base, container: widget }],
    }));
    expect(widget.previousElementSibling).toHaveTextContent("First paragraph.");
    expect(widget.nextElementSibling).toHaveTextContent("Second paragraph.");

    const replacement = document.createElement("div");
    editor.view.dispatch(editor.state.tr.setMeta(editorDiffsKey, {
      markdown, sections: [], widgets: [{ taskId: "task", key: "replacement", container: replacement, hunk: {
        ...base, hunk_id: "replacement", op: "replace", before_markdown: "Second paragraph.", before_end_line: 5,
      } }],
    }));
    expect(replacement.previousElementSibling).toHaveTextContent("Second paragraph.");
    expect(replacement.nextElementSibling).toHaveTextContent("Results");

    const shifted = "Author added context.\n\n" + markdown;
    editor.commands.setContent(markdownToTiptapHtml(shifted));
    const context = document.createElement("div");
    editor.view.dispatch(editor.state.tr.setMeta(editorDiffsKey, {
      markdown: shifted,
      sections: [{ section_id: "method", file_path: "manuscript/paper.md", title: "Method",
        level: 1, start_line: 3, end_line: 8 }],
      widgets: [{ taskId: "task", key: "shifted", container: context, hunk: {
        ...base,
        unified_patch: "--- a/manuscript/paper.md\n+++ b/manuscript/paper.md\n@@ -3,3 +3,4 @@\n" +
          " First paragraph.\n \n+New paragraph.\n Second paragraph.",
      } }],
    }));
    expect(context.previousElementSibling).toHaveTextContent("First paragraph.");
    expect(context.nextElementSibling).toHaveTextContent("Second paragraph.");
    expect(editor.view.dom.querySelector('[data-pf-sec="method"]')).toHaveTextContent("Method");

    const repeated = "<!-- pf:sec=a -->\n# A\n\nAuthor changed this.\n\nShared end.\n\nA Tail.\n\n" +
      "<!-- pf:sec=b -->\n# B\n\nCommon intro.\n\nShared end.\n\nB Tail.\n";
    editor.commands.setContent(markdownToTiptapHtml(repeated));
    const repeatedWidget = document.createElement("div");
    editor.view.dispatch(editor.state.tr.setMeta(editorDiffsKey, {
      markdown: repeated, sections: [],
      widgets: [{ taskId: "task", key: "repeated", container: repeatedWidget, hunk: {
        ...base, section_id: "a",
        unified_patch: "--- a/manuscript/paper.md\n+++ b/manuscript/paper.md\n@@ -4,5 +4,6 @@\n" +
          " Common intro.\n \n Shared end.\n+New paragraph.\n \n A Tail.",
      } }],
    }));
    expect(repeatedWidget.previousElementSibling).toHaveTextContent("Shared end.");
    expect(repeatedWidget.nextElementSibling).toHaveTextContent("A Tail.");
  } finally {
    editor.destroy();
  }
});

it("preserves a standalone anchor, quote, and nested list when editing nearby blocks", () => {
  const markdown = "<!-- pf:sec=results -->\n\n> Beginning\n\n# Discussion\n\n- Outer\n  - Child\n- Peer\n";
  const editor = new Editor({ extensions: [StarterKit, PfSectionAnchor],
    content: markdownToTiptapHtml(markdown), injectCSS: false });
  try {
    const doc = editor.state.doc;
    let heading = 0;
    let list = 0;
    doc.descendants((node, position) => {
      if (node.text === "Discussion") heading = position;
      if (node.text === "Outer") list = position;
    });
    expect(updateMarkdown(markdown, doc, editor.state.tr.insertText("New ", heading).doc))
      .toBe(markdown.replace("# Discussion", "# New Discussion"));
    expect(updateMarkdown(markdown, doc, editor.state.tr.insertText("New ", list).doc))
      .toBe(markdown.replace("- Outer", "- New Outer"));
  } finally {
    editor.destroy();
  }
});

it("preserves literal code and maps cross-paragraph formatted selections", () => {
  const markdown = "# Methods\n\nFirst **formatted** paragraph.\n\nChoose `a*b*c` and ``a`b``.\n\n" +
    "Choice `` ` `` applies.\n\n**word**`**` KEEP THIS.\n";
  const editor = new Editor({ extensions: [StarterKit], content: markdownToTiptapHtml(markdown), injectCSS: false });
  try {
    const doc = editor.state.doc;
    let first = 0;
    let second = 0;
    let end = 0;
    let code = 0;
    let bold = 0;
    let loneTick = 0;
    let literalStars = 0;
    doc.descendants((node, position) => {
      if (node.text === "First ") first = position;
      if (node.text === "Choose ") second = position;
      if (node.text === ".") end = position + 1;
      if (node.text === "a`b") code = position;
      if (node.text === "formatted") bold = position;
      if (node.text === "`") loneTick = position;
      if (node.text === "**") literalStars = position;
    });
    expect(editor.view.dom.querySelector("code")).toHaveTextContent("a*b*c");
    const selection = markdownSelection(markdown, doc, first, end);
    expect(markdown.slice(selection?.start, selection?.end)).toBe(markdown.split("\n\n").slice(1, 3).join("\n\n"));
    expect(markdownSelection(markdown, doc, code, end)?.start).toBe(markdown.indexOf("a`b"));
    expect(markdownSelection(markdown, doc, bold + 3, end)?.start).toBe(markdown.indexOf("formatted") + 3);
    expect(markdownSelection(markdown, doc, loneTick, loneTick + 1)?.start).toBe(markdown.indexOf(" ` ") + 1);
    expect(markdownSelection(markdown, doc, first, literalStars + 2)?.end).toBe(markdown.indexOf("`**`") + 3);
    expect(updateMarkdown(markdown, doc, editor.state.tr.insertText("New ", second).doc))
      .toBe(markdown.replace("Choose", "New Choose"));
  } finally {
    editor.destroy();
  }
});

it("maps linewise quotes and keeps text outside longer fenced code blocks", () => {
  const original = "> Quoted first.\n> Quoted second.\n\nNormal paragraph.\n\n" +
    "~~~~md\nalpha\n~~~\nomega\n~~~~\n\nStill a paragraph.\n";
  const editor = new Editor({ extensions: [StarterKit], content: markdownToTiptapHtml(original),
    parseOptions: { preserveWhitespace: "full" }, injectCSS: false });
  try {
    const doc = editor.state.doc;
    const positions = new Map<string, number>();
    doc.descendants((node, pos) => { if (node.isText && node.text) positions.set(node.text, pos); });
    const start = positions.get("Quoted first.")! + 1;
    const normal = positions.get("Normal paragraph.")!;
    expect(markdownSelection(original, doc, start, normal + "Normal paragraph.".length)).toMatchObject({
      start: original.indexOf("Quoted first.") + 1,
      end: original.indexOf("Normal paragraph.") + "Normal paragraph.".length,
    });
    expect(markdownSelection(original, doc, start, positions.get("Quoted second.")! + 6)?.end)
      .toBe(original.indexOf("Quoted second.") + 6);
    expect(editor.view.dom.querySelector("pre code")?.textContent).toBe("alpha\n~~~\nomega");
    expect(editor.view.dom.lastElementChild?.textContent).toBe("Still a paragraph.");
    const change = editor.state.tr.insertText("Updated ", positions.get("Quoted second.")!).doc;
    expect(updateMarkdown(original, doc, change)).toBe(original.replace("> Quoted second.", "> Updated Quoted second."));
  } finally {
    editor.destroy();
  }
});

it("maps selections that start at the preceding block end or stop at the next block start", () => {
  const original = "Before.\n\n## Rewrite this heading.\n\nAfter.\n\n***Bold and italic***\n";
  const editor = new Editor({ extensions: [StarterKit], content: markdownToTiptapHtml(original), injectCSS: false });
  try {
    const doc = editor.state.doc;
    const positions = new Map<string, number>();
    doc.descendants((node, pos) => { if (node.isText && node.text) positions.set(node.text, pos); });
    const beforeEnd = positions.get("Before.")! + "Before.".length;
    const heading = positions.get("Rewrite this heading.")!;
    const after = positions.get("After.")!;
    expect(markdownSelection(original, doc, beforeEnd, heading + "Rewrite this".length)).toMatchObject({
      start: original.indexOf("Rewrite"), end: original.indexOf(" heading."),
    });
    expect(markdownSelection(original, doc, heading + "Rewrite ".length, after)).toMatchObject({
      start: original.indexOf("this heading."), end: original.indexOf("\n\nAfter."),
    });
    const combined = positions.get("Bold and italic")!;
    expect(editor.view.dom.querySelector("strong em")).toHaveTextContent("Bold and italic");
    expect(markdownSelection(original, doc, combined, combined + 4)?.start).toBe(original.indexOf("Bold"));
  } finally {
    editor.destroy();
  }
});

function renderApp(initialOverride?: WorkbenchInitialState) {
  return render(
    <TypographyProvider>
      <App initialOverride={initialOverride} />
    </TypographyProvider>,
  );
}

function installBaseMocks() {
  vi.spyOn(api, "workspace").mockResolvedValue({
    ok: true,
    name: "Neuro-Symbolic Weather Paper",
    path: "D:/tmp/paper",
    initialized: true,
    database: {
      status: "ok",
      exists: true,
      path: ".paperflow/state.sqlite",
      schema_version: "1",
      embedding_model: "BAAI/bge-small-en-v1.5",
      embedding_dim: 384,
      journal_mode: "wal",
      integrity: "ok",
      tables: ["references_meta", "agent_tasks", "worktree_tasks"],
      error: null,
    },
    outline: {
      status: "missing",
      exists: false,
      path: "prewrite/outline.yaml",
      draft_file: "manuscript/paper.md",
      slot_count: 0,
      baseline: {
        status: "missing",
        exists: false,
        path: ".paperflow/outline_baseline.json",
        protected_text_sha256: null,
        approved_protected_text_sha256: null,
        reason: "",
      },
      error: null,
    },
    warnings: [],
  });
  vi.spyOn(api, "slots").mockResolvedValue({
    ok: true,
    outline_status: "missing",
    outline_error: null,
    slots: [],
  });
  vi.spyOn(api, "references").mockResolvedValue({
    references: [
      {
        cite_key: "Hulse2009",
        title: "Coastal Wind Extremes and Station Variance",
        year: 2009,
        page_count: 12,
      },
    ],
  });
  vi.spyOn(api, "assets").mockResolvedValue({
    manifest_path: ".paperflow/results_manifest.json",
    manifest_sha256: "assetsha",
    registered_at: "2026-12-02T10:00:00Z",
    manifest_version: 1,
    assets: [],
  });
  vi.spyOn(api, "wordProposals").mockResolvedValue({ proposals: [] });
  vi.spyOn(api, "doctor").mockResolvedValue({
    passed: true,
    strict: false,
    checks: [{ name: "SQLite", detail: "ok", status: "ok" }],
    tools: [{ name: "Git", detail: "2.56", status: "ok" }],
  });
  vi.spyOn(api, "searchStatus").mockResolvedValue({
    ok: true,
    offline: true,
    model_loaded: false,
    loaded_model: null,
    idle_unload_seconds: 300,
    last_job: null,
    index: {
      state: "empty",
      ready: false,
      model_name: null,
      dimension: null,
      table_dimension: null,
      chunk_target_chars: 800,
      chunk_overlap_chars: 120,
      chunk_config_version: null,
      chunks: 0,
      vectors: 0,
      pages: 0,
      references: 0,
      updated_at: null,
    },
  });
  vi.spyOn(api, "migrationOptions").mockResolvedValue({
    templates: [],
    papilot_source_bound: false,
    force_confirmation: "FORCE",
    last_job: null,
  });
  vi.spyOn(api, "rebuttalOptions").mockResolvedValue({
    migrations: [],
    last_diff_job: null,
    last_refresh_job: null,
  });
  vi.spyOn(api, "rebuttalRounds").mockResolvedValue({ rounds: [] });
}

describe("PaperFlow v2.0 Milestone 2 Workbench", () => {
  beforeEach(() => {
    vi.restoreAllMocks();
    window.localStorage.clear();
    installBaseMocks();
  });

  it("preserves <!-- pf:sec=... --> anchors across Markdown <-> Tiptap conversion", () => {
    const src = [
      "<!-- pf:sec=sec-intro -->",
      "## 1. Introduction",
      "",
      "Weather forecasting remains **challenging** with `@Hulse2009`.",
      "",
      "<!-- pf:sec=sec-method -->",
      "## 2. Method",
      "",
      "We introduce a *physics-informed* backbone.",
    ].join("\n");
    const html = markdownToTiptapHtml(src);
    expect(html).toContain('<h2 data-pf-sec="sec-intro">1. Introduction</h2>');
    expect(html).toContain('<h2 data-pf-sec="sec-method">2. Method</h2>');

    const roundtrip = tiptapJsonToMarkdown({
      type: "doc",
      content: [
        {
          type: "heading",
          attrs: { level: 2, pfSec: "sec-intro" },
          content: [{ type: "text", text: "1. Introduction" }],
        },
        {
          type: "paragraph",
          content: [{ type: "text", text: "Weather forecasting remains challenging." }],
        },
        {
          type: "heading",
          attrs: { level: 2, pfSec: "sec-method" },
          content: [{ type: "text", text: "2. Method" }],
        },
      ],
    });
    expect(roundtrip).toContain("<!-- pf:sec=sec-intro -->\n## 1. Introduction");
    expect(roundtrip).toContain("<!-- pf:sec=sec-method -->\n## 2. Method");
  });

  it("renders v2 Tiptap canvas, multi-file switcher, inline Diff boxes, Composer tasks, and strict CSP/terminology", async () => {
    vi.spyOn(api, "document").mockImplementation(async (filePath?: string | null) => {
      const target = filePath ?? "manuscript/01-intro.md";
      const content =
        target === "manuscript/02-method.md"
          ? "<!-- pf:sec=sec-method -->\n## 2. Method\n\nMethod body."
          : "<!-- pf:sec=sec-intro -->\n## 1. Introduction\n\nInitial intro paragraph.";
      return {
        ok: true,
        source_mode: "v2_manuscript",
        read_only: false,
        migration_available: false,
        file_path: filePath ? target : null,
        files: ["manuscript/01-intro.md", "manuscript/02-method.md"],
        content,
        doc_sha256: "a".repeat(64),
        head_commit: "b".repeat(40),
        pending_diff_count: 1,
        sections: [
          {
            section_id: "sec-intro",
            title: "1. Introduction",
            file_path: "manuscript/01-intro.md",
            level: 2,
            start_line: 1,
            end_line: 4,
          },
          {
            section_id: "sec-method",
            title: "2. Method",
            file_path: "manuscript/02-method.md",
            level: 2,
            start_line: 1,
            end_line: 4,
          },
        ],
        event_cursor: CURSOR,
      };
    });

    vi.spyOn(api, "worktrees").mockResolvedValue({
      ok: true,
      tasks: [
        {
          task_id: "task-11111111",
          branch_name: "pf/wt-task-11111111",
          worktree_path: ".paperflow/worktrees/task-11111111",
          base_commit: "b".repeat(40),
          head_commit: "c".repeat(40),
          status: "diff_ready",
          target_files: ["manuscript/01-intro.md"],
          created_at: "2026-12-03T10:00:00Z",
          cleaned_at: null,
        },
      ],
      pending_counts: { "task-11111111": 1 },
      event_cursor: CURSOR,
    });

    vi.spyOn(api, "worktreeDiff").mockResolvedValue({
      ok: true,
      task_id: "task-11111111",
      base_commit: "b".repeat(40),
      current_head_commit: "b".repeat(40),
      current_doc_sha256: "a".repeat(64),
      has_concurrent_user_edits: false,
      hunks: [
        {
          hunk_id: "hunk-1",
          file_path: "manuscript/01-intro.md",
          section_id: "sec-intro",
          op: "replace",
          before_start_line: 3,
          before_end_line: 3,
          after_start_line: 3,
          after_end_line: 3,
          before_markdown: "Initial intro paragraph.",
          after_markdown: "Improved causal intro paragraph [@Hulse2009].",
          unified_patch: "@@ -3,1 +3,1 @@",
          status: "pending",
          comments: [],
        },
      ],
      event_cursor: CURSOR,
    });

    const acceptSpy = vi.spyOn(api, "acceptWorktree").mockResolvedValue({
      ok: true,
      task_id: "task-11111111",
      merged_commit: "d".repeat(40),
      pre_merge_commit: null,
      applied_hunk_ids: ["hunk-1"],
      remaining_hunk_ids: [],
      preserved_user_edits: false,
      worktree_cleaned: true,
    });

    vi.spyOn(api, "documentHistory").mockResolvedValue({
      ok: true,
      commits: [{ commit_sha: "d".repeat(40), subject: "paperflow: merge", can_undo: true }],
    });

    vi.spyOn(api, "tasks").mockResolvedValue({
      ok: true,
      tasks: [
        {
          task_id: "task-11111111",
          skill: "draft-section",
          instruction: "Expand introduction",
          runner: "codex",
          model: "gpt-5",
          status: "succeeded",
          permission_prompt: null,
          scope: { file_path: "manuscript/01-intro.md", section_id: "sec-intro" },
          ref_keys: ["Hulse2009"],
          metric_table_ids: [],
          worktree_task_id: "task-11111111",
          parent_task_id: null,
          error: null,
          created_at: "2026-12-03T10:00:00Z",
          finished_at: "2026-12-03T10:00:10Z",
        },
      ],
      total: 1,
      event_cursor: CURSOR,
    });

    const previewTaskSpy = vi.spyOn(api, "previewTask").mockResolvedValue({
      preview_sha256: "f".repeat(64),
      runner: "codex",
      receiver: "codex",
      identity: "codex",
      mode: "exec",
      model: "gpt-5",
      target_files: ["manuscript/01-intro.md"],
      target_section: "sec-intro",
      doc_sha256: "a".repeat(64),
      boundary: "cli_input",
      prompt: "Tighten prose",
      selected: { refs: [], tables: [], figures: [] },
      references: [],
      tables: [],
      figures: [],
      automatic: ["section:sec-intro"],
      recommendations: [],
      omitted: [],
      scope: { file_path: "manuscript/01-intro.md", section_id: "sec-intro" },
      policy: { include_context: true, include_reviews: false },
      outline: true,
      selection: null,
      prior_sections: 0,
      tail_limit: 2000,
      terms_limit: 20,
    });

    const createTaskSpy = vi.spyOn(api, "createTask").mockResolvedValue({
      ok: true,
      task: {
        task_id: "task-22222222",
        skill: "custom",
        instruction: "Tighten prose",
        runner: "codex",
        model: "gpt-5",
        status: "queued",
        permission_prompt: null,
        scope: { file_path: "manuscript/01-intro.md", section_id: "sec-intro" },
        ref_keys: [],
        metric_table_ids: [],
        worktree_task_id: null,
        parent_task_id: null,
        error: null,
        created_at: "2026-12-03T10:01:00Z",
        finished_at: null,
      },
    });

    const saveSpy = vi.spyOn(api, "saveDocument").mockResolvedValue({
      ok: true,
      file_path: "manuscript/01-intro.md",
      doc_sha256: "a".repeat(64),
      updated_at: "2026-12-03T10:02:00Z",
      event_cursor: CURSOR,
    });

    const { container } = renderApp({ leftOpen: true, rightMode: "dock", rightTab: "ai" });

    // Tiptap continuous paper renders & inline Diff box appears in place
    await screen.findByText(/Improved causal intro paragraph/);
    await screen.findByText(/待审阅候选修改（1 处）/);
    const inline = container.querySelector('.ProseMirror > .ProseMirror-widget');
    expect(inline).toContainElement(screen.getByRole("button", { name: "采纳" }));
    expect(inline?.previousElementSibling).toHaveTextContent("Initial intro paragraph.");
    expect(saveSpy).not.toHaveBeenCalled();

    // File switcher switches to 02-method.md
    fireEvent.click(screen.getByRole("button", { name: "02-method.md" }));
    await waitFor(() => {
      expect(api.document).toHaveBeenCalledWith("manuscript/02-method.md");
      expect(container.querySelector('[data-hunk-id="hunk-1"]')).toBeNull();
    });

    // Switch back to 01-intro.md and Accept inline hunk
    fireEvent.click(screen.getByRole("button", { name: "01-intro.md" }));
    const acceptBtn = await screen.findByRole("button", { name: "采纳" });
    acceptSpy.mockRejectedValueOnce(new ApiError("ERR_MERGE_CONFLICT", "conflict", "", 409));
    fireEvent.click(acceptBtn);
    expect(screen.getByRole("button", { name: "正在采纳…" })).toBeDisabled();
    fireEvent.click(acceptBtn);
    const conflict = await screen.findByText(/此处正文与候选修改有冲突/);
    expect(conflict.closest("[data-hunk-id]")).toHaveAttribute("data-hunk-id", "hunk-1");
    expect(acceptSpy).toHaveBeenCalledTimes(1);
    fireEvent.click(screen.getByRole("button", { name: "采纳" }));
    await waitFor(() => {
      expect(acceptSpy).toHaveBeenCalledTimes(2);
      expect(conflict).not.toBeInTheDocument();
    });

    // Submit M2 composer /custom task -> opens outbound preview modal, then confirms send
    const composerInput = screen.getByLabelText("AI 写作指令输入框");
    fireEvent.change(composerInput, { target: { value: "/custom Tighten prose" } });
    fireEvent.submit(composerInput.closest("form")!);
    const previewDialog = await screen.findByRole("dialog", { name: "发送前外发资料预览与确认" });
    await waitFor(() => {
      expect(previewTaskSpy).toHaveBeenCalledWith(
        expect.objectContaining({ skill: "custom", instruction: "Tighten prose" }),
      );
    });
    fireEvent.click(within(previewDialog).getByRole("button", { name: "确认发送" }));
    await waitFor(() => {
      expect(createTaskSpy).toHaveBeenCalledWith(
        expect.objectContaining({
          skill: "custom",
          instruction: "Tighten prose",
          preview_sha256: "f".repeat(64),
        }),
      );
    });

    // Strict CSP (zero [style]) and zero forbidden terminology or emoji
    expect(container.querySelectorAll("[style]").length).toBe(0);
    expect(document.body.textContent ?? "").not.toMatch(JARGON_REGEX);
    expect(document.body.textContent ?? "").not.toMatch(EMOJI_REGEX);
  });

  it("shows explicit v1 read-only compatibility banner and migrates only after confirmation", async () => {
    let migrated = false;
    vi.spyOn(api, "document").mockImplementation(async () => ({
      ok: true,
      source_mode: migrated ? "v2_manuscript" : "v1_readonly_compat",
      read_only: !migrated,
      migration_available: !migrated,
      file_path: migrated ? "manuscript/paper.md" : "draft_md/draft.md",
      files: [migrated ? "manuscript/paper.md" : "draft_md/draft.md"],
      content: "<!-- pf:sec=sec-1 -->\n## 1. Old Draft\n\nLegacy text.",
      doc_sha256: "e".repeat(64),
      head_commit: null,
      pending_diff_count: 0,
      sections: [
        {
          section_id: "sec-1",
          title: "1. Old Draft",
          file_path: migrated ? "manuscript/paper.md" : "draft_md/draft.md",
          level: 2,
          start_line: 1,
          end_line: 3,
        },
      ],
      event_cursor: CURSOR,
    }));
    vi.spyOn(api, "worktrees").mockResolvedValue({
      ok: true,
      tasks: [],
      pending_counts: {},
      event_cursor: CURSOR,
    });
    vi.spyOn(api, "tasks").mockResolvedValue({
      ok: true,
      tasks: [],
      total: 0,
      event_cursor: CURSOR,
    });
    vi.spyOn(api, "documentHistory").mockResolvedValue({ ok: true, commits: [] });
    const migrateSpy = vi.spyOn(api, "migrateDocument").mockImplementation(async () => {
      migrated = true;
      return {
        ok: true,
        source_mode: "v2_manuscript",
        files: ["manuscript/paper.md"],
        doc_sha256: "f".repeat(64),
        event_cursor: CURSOR,
      };
    });

    renderApp({ leftOpen: true, rightMode: "collapsed" });
    await screen.findByText(/当前处于旧稿只读兼容模式/);

    fireEvent.click(screen.getByRole("button", { name: "升级为可编辑文稿" }));
    const dialog = await screen.findByRole("dialog", { name: "升级为可编辑文稿" });
    fireEvent.click(within(dialog).getByRole("button", { name: "确认复制并开始编辑" }));

    await waitFor(() => {
      expect(migrateSpy).toHaveBeenCalledWith({
        confirm: "MIGRATE_TO_V2",
        target_layout: "single_file",
      });
    });
    await screen.findByText(/共 1 节/);
  });

  it("handles external version conflict with reload and overwrite recovery", async () => {
    vi.spyOn(api, "document").mockResolvedValue({
      ok: true,
      source_mode: "v2_manuscript",
      read_only: false,
      migration_available: false,
      file_path: "manuscript/paper.md",
      files: ["manuscript/paper.md"],
      content: "<!-- pf:sec=sec-1 -->\n## 1. Intro\n\nBase body.",
      doc_sha256: "1".repeat(64),
      head_commit: null,
      pending_diff_count: 0,
      sections: [
        {
          section_id: "sec-1",
          title: "1. Intro",
          file_path: "manuscript/paper.md",
          level: 2,
          start_line: 1,
          end_line: 3,
        },
      ],
      event_cursor: CURSOR,
    });
    vi.spyOn(api, "worktrees").mockResolvedValue({
      ok: true,
      tasks: [],
      pending_counts: {},
      event_cursor: CURSOR,
    });
    vi.spyOn(api, "tasks").mockResolvedValue({
      ok: true,
      tasks: [],
      total: 0,
      event_cursor: CURSOR,
    });

    const saveSpy = vi
      .spyOn(api, "saveDocument")
      .mockRejectedValueOnce(new ApiError("ERR_DOC_VERSION_CONFLICT", "conflict", "reload", 409))
      .mockResolvedValueOnce({
        ok: true,
        file_path: "manuscript/paper.md",
        doc_sha256: "2".repeat(64),
        updated_at: "2026-12-03T10:05:00Z",
        event_cursor: CURSOR,
      });

    renderApp({ leftOpen: false, rightMode: "collapsed" });
    const saveBtn = await screen.findByRole("button", { name: "保存" });
    fireEvent.click(saveBtn);

    await screen.findByText(/检测到文稿在外部被修改/);
    fireEvent.click(screen.getByRole("button", { name: "用当前编辑覆盖 / 对比版本" }));
    const conflictDialog = await screen.findByRole("dialog", { name: /版本冲突对照/ });
    fireEvent.click(within(conflictDialog).getByRole("button", { name: "用当前编辑覆盖" }));
    expect(saveSpy).toHaveBeenCalledTimes(1);
    fireEvent.click(within(conflictDialog).getByRole("button", { name: "确认覆盖磁盘版本" }));
    await waitFor(() => {
      expect(saveSpy).toHaveBeenCalledTimes(2);
    });
  });

  it("enforces WorkspaceSseController snapshot handoff buffering and epoch/seq filtering", () => {
    const received: SseEventMessage[] = [];
    let syncCalls = 0;
    const controller = new WorkspaceSseController("/api/events", {
      onSyncRequired: async () => {
        syncCalls += 1;
      },
      onEvent: (msg) => {
        received.push(msg);
      },
    });

    // Deliver SSE frames directly through handleBlock to test deterministic handoff
    controller.handleBlock(
      `event: stream.connected\ndata: ${JSON.stringify({
        workspace_id: "0123456789abcdef",
        server_epoch: "epoch-1",
        latest_event_id: 10,
      })}`,
    );

    // Arrive concurrently during REST snapshot fetch (<= 10 and > 10)
    controller.handleBlock(
      `event: task.log\nid: 0123456789abcdef:epoch-1:9\ndata: ${JSON.stringify({
        workspace_id: "0123456789abcdef",
        server_epoch: "epoch-1",
        event_id: 9,
        timestamp: "2026-12-03T10:00:00Z",
        task_id: "t1",
        payload: { task_id: "t1", stream: "stdout", line: "stale <= S", truncated: false },
      })}`,
    );
    controller.handleBlock(
      `event: task.log\nid: 0123456789abcdef:epoch-1:12\ndata: ${JSON.stringify({
        workspace_id: "0123456789abcdef",
        server_epoch: "epoch-1",
        event_id: 12,
        timestamp: "2026-12-03T10:00:01Z",
        task_id: "t1",
        payload: { task_id: "t1", stream: "stdout", line: "fresh > S", truncated: false },
      })}`,
    );
    controller.handleBlock(
      `event: task.log\nid: 0123456789abcdef:epoch-1:11\ndata: ${JSON.stringify({
        workspace_id: "0123456789abcdef",
        server_epoch: "epoch-1",
        event_id: 11,
        timestamp: "2026-12-03T10:00:00Z",
        task_id: "t1",
        payload: { task_id: "t1", stream: "stdout", line: "mid > S", truncated: false },
      })}`,
    );

    // Buffered before handoff finishes
    expect(received.length).toBe(0);

    // A document snapshot cannot cover task logs. Replay those logs in sequence order.
    const ok = controller.completeSnapshotHandoff([
      { workspace_id: "0123456789abcdef", server_epoch: "epoch-1", event_id: 10, resource: "/api/document" },
    ]);
    expect(ok).toBe(true);
    expect(received.map((m) => m.data.event_id)).toEqual([9, 11, 12]);

    // Initial stream.connected triggered sync #1; epoch mismatch triggers sync #2
    const mismatchOk = controller.completeSnapshotHandoff([
      { workspace_id: "0123456789abcdef", server_epoch: "epoch-2", event_id: 1, resource: "/api/document" },
    ]);
    expect(mismatchOk).toBe(false);
    expect(syncCalls).toBe(2);
  });
});
