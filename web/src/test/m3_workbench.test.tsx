import { fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";

import App from "../App";
import { api } from "../api/client";
import type {
  AgentTask,
  AuditAnnotation,
  BlockDiffDocument,
  DocumentSection,
  EventCursor,
  ReviewAnnotation,
} from "../api/types";
import { DocumentCanvas } from "../components/workbench/DocumentCanvas";
import { WorkspaceSseController, type SseEventMessage } from "../lib/sse";
import { TypographyProvider } from "../lib/typography";

const JARGON_REGEX =
  /\bslot\b|槽位|\bE1\b|\bE2\b|\bmanifest\b|ERR_MANIFEST_CHANGED|\bpf doctor\b|\bsqlite-vec\b|\bFastEmbed\b|\bMCP\b/i;
const EMOJI_REGEX = /[\u{1F300}-\u{1FAFF}\u{2600}-\u{26FF}\u{2700}-\u{27BF}]/u;

const CURSOR: EventCursor = {
  workspace_id: "0123456789abcdef",
  server_epoch: "epoch-m3-1",
  event_id: 5,
};

it("replays only annotation resources newer than their own snapshot cursor", () => {
  const received: SseEventMessage[] = [];
  const controller = new WorkspaceSseController("/api/events", {
    onSyncRequired: async () => {},
    onEvent: (event) => received.push(event),
  });
  controller.handleBlock(
    "event: stream.connected\ndata: " + JSON.stringify({ ...CURSOR, latest_event_id: 5 }),
  );
  function send(event: string, eventId: number, payload: object) {
    controller.handleBlock("event: " + event + "\ndata: " + JSON.stringify({
      ...CURSOR, event_id: eventId, task_id: null, payload,
    }));
  }
  send("audit.updated", 7, {});
  send("resource.invalidated", 8, {
    paths: ["/api/audit/annotations", "/api/annotations"],
  });
  controller.completeSnapshotHandoff([
    { ...CURSOR, resource: "/api/document" },
    { ...CURSOR, event_id: 8, resource: "/api/audit/annotations" },
    { ...CURSOR, event_id: 6, resource: "/api/annotations" },
  ]);
  expect(received.map(event => [event.event, event.data.payload])).toEqual([
    ["resource.invalidated", { paths: ["/api/annotations"] }],
  ]);
});

function makeAuditItem(overrides: Partial<AuditAnnotation> = {}): AuditAnnotation {
  return {
    annotation_id: "aud-1",
    file_path: "manuscript/paper.md",
    section_id: "sec-intro",
    block_id: "manuscript/paper.md:sec-intro:b0",
    doc_sha256: "a".repeat(64),
    evidence_version_key: "b".repeat(64),
    claim_key: "sent_0:claim_0",
    target_text: "Multi-scale encoders achieve 94.2% detection accuracy [@Hulse2009].",
    context_before: "",
    context_after: "",
    char_start: 0,
    char_end: 65,
    fact_fingerprint: "c".repeat(64),
    recheck_recommended: false,
    kind: "citation",
    status: "verified",
    summary: "@Hulse2009 第 2 页命中原文支持（匹配度 95%）。",
    cite_key: "Hulse2009",
    physical_page: 2,
    pdf_sha256: "b".repeat(64),
    matched_pdf_excerpt: "Multi-scale encoders achieve 94.2% detection accuracy.",
    match_score: 95.0,
    page_image_url: "/api/refs/Hulse2009/pages/2/image",
    page_image_cached: false,
    highlight_boxes: [{ page: 2, x0: 0.1, y0: 0.2, x1: 0.8, y1: 0.28 }],
    metric_ref: null,
    risk_detail: null,
    created_at: "2026-12-04T09:00:00Z",
    updated_at: "2026-12-04T09:00:00Z",
    ...overrides,
  };
}

function mockBaseWorkspaceApis(docContent: string, sections?: DocumentSection[]) {
  vi.spyOn(api, "workspace").mockResolvedValue({
    ok: true,
    name: "Coastal Study",
    path: "/tmp/ws",
    initialized: true,
    database: {
      status: "ok",
      exists: true,
      path: ".paperflow/state.sqlite",
      schema_version: "1",
      embedding_model: "e5",
      embedding_dim: 384,
      journal_mode: "wal",
      integrity: "ok",
      tables: [],
      error: null,
    },
    outline: {
      status: "ok",
      exists: true,
      path: "manuscript/paper.md",
      draft_file: null,
      slot_count: 0,
      baseline: {
        status: "missing",
        exists: false,
        path: "",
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
    outline_status: "ok",
    outline_error: null,
    slots: [],
  });
  vi.spyOn(api, "references").mockResolvedValue({
    references: [
      {
        cite_key: "Hulse2009",
        title: "Coastal Wind Study",
        year: 2009,
        page_count: 5,
      },
    ],
  });
  vi.spyOn(api, "assets").mockResolvedValue({
    manifest_path: "artifacts/results_manifest.json",
    manifest_sha256: "d".repeat(64),
    registered_at: null,
    manifest_version: 1,
    assets: [],
  });
  vi.spyOn(api, "wordProposals").mockResolvedValue({ proposals: [] });
  vi.spyOn(api, "doctor").mockResolvedValue({
    passed: true,
    strict: false,
    checks: [],
    tools: [],
  });
  vi.spyOn(api, "searchStatus").mockResolvedValue({
    ok: true,
    offline: false,
    model_loaded: false,
    loaded_model: null,
    idle_unload_seconds: 60,
    index: {
      state: "empty",
      ready: false,
      model_name: null,
      dimension: null,
      table_dimension: null,
      chunk_target_chars: null,
      chunk_overlap_chars: null,
      chunk_config_version: null,
      chunks: 0,
      vectors: 0,
      pages: 0,
      references: 1,
      updated_at: null,
    },
    last_job: null,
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
  vi.spyOn(api, "document").mockResolvedValue({
    ok: true,
    source_mode: "v2_manuscript",
    read_only: false,
    migration_available: false,
    file_path: "manuscript/paper.md",
    files: ["manuscript/paper.md"],
    content: docContent,
    doc_sha256: "a".repeat(64),
    head_commit: "1".repeat(40),
    pending_diff_count: 0,
    sections: sections ?? [
      {
        section_id: "sec-intro",
        title: "1. Intro",
        file_path: "manuscript/paper.md",
        level: 2,
        start_line: 1,
        end_line: 3,
      },
    ],
    event_cursor: CURSOR,
  });
}

describe("PaperFlow v2.0 Milestone 3 Workbench", () => {
  beforeEach(() => {
    vi.restoreAllMocks();
    window.localStorage.clear();
  });

  it("anchors floating selection popover inside ProseMirror without sticky/header push-down and forwards actions", () => {
    const onOpenAnnotationComposer = vi.fn();
    const onSelectionPolish = vi.fn();
    const onRunAudit = vi.fn().mockResolvedValue(undefined);

    const existingAnn: ReviewAnnotation = {
      annotation_id: "ann-1",
      file_path: "manuscript/paper.md",
      doc_sha256: "a".repeat(64),
      color: "blue",
      selected_text: "rough phrase",
      context_before: "",
      context_after: "",
      char_start: 40,
      char_end: 52,
      comment: "Tighten phrasing",
      status: "open",
      linked_task_id: null,
      created_at: "2026-12-04T09:00:00Z",
      updated_at: "2026-12-04T09:00:00Z",
    };

    const md = "<!-- pf:sec=sec-intro -->\n## 1. Intro\n\nA rough phrase here.\n";

    const { container, rerender } = render(
      <TypographyProvider>
        <DocumentCanvas
          workspace={{
            ok: true,
            name: "Coastal Study",
            path: "/tmp/ws",
            initialized: true,
            database: {
              status: "ok",
              exists: true,
              path: ".paperflow/state.sqlite",
              schema_version: "1",
              embedding_model: "e5",
              embedding_dim: 384,
              journal_mode: "wal",
              integrity: "ok",
              tables: [],
              error: null,
            },
            outline: {
              status: "ok",
              exists: true,
              path: "manuscript/paper.md",
              draft_file: null,
              slot_count: 0,
              baseline: {
                status: "missing",
                exists: false,
                path: "",
                protected_text_sha256: null,
                approved_protected_text_sha256: null,
                reason: "",
              },
              error: null,
            },
            warnings: [],
          }}
          docState={{
            ok: true,
            source_mode: "v2_manuscript",
            read_only: false,
            migration_available: false,
            file_path: "manuscript/paper.md",
            files: ["manuscript/paper.md"],
            content: md,
            doc_sha256: "a".repeat(64),
            head_commit: "1".repeat(40),
            pending_diff_count: 0,
            sections: [
              {
                section_id: "sec-intro",
                title: "1. Intro",
                file_path: "manuscript/paper.md",
                level: 2,
                start_line: 1,
                end_line: 4,
              },
            ],
            event_cursor: CURSOR,
          }}
          activeFilePath="manuscript/paper.md"
          editorMarkdown={md}
          editorDocKey="m3-doc-1"
          saveStatus="saved"
          saveError={null}
          conflictDocSha256={null}
          pendingDiffs={[]}
          diffBusy={false}
          historyCommits={[]}
          onSelectFile={vi.fn()}
          onChangeMarkdown={vi.fn()}
          onSaveNow={vi.fn()}
          onReloadLatest={vi.fn()}
          onForceOverwrite={vi.fn()}
          onMigrateV1ToV2={vi.fn().mockResolvedValue(undefined)}
          onSelectionChange={vi.fn()}
          editorSelection={{
            text: "rough phrase",
            sectionId: "sec-intro",
            start: 40,
            end: 52,
          }}
          auditAnnotations={[makeAuditItem()]}
          auditCounts={{ verified: 1, warning: 0, mismatch: 0, risk: 0 }}
          reviewAnnotations={[existingAnn]}
          onOpenAnnotationComposer={onOpenAnnotationComposer}
          onSelectionPolish={onSelectionPolish}
          onRunAudit={onRunAudit}
          onAcceptHunk={vi.fn().mockResolvedValue(undefined)}
          onRejectHunk={vi.fn().mockResolvedValue(undefined)}
          onCommentHunk={vi.fn().mockResolvedValue(undefined)}
          onUndoCommit={vi.fn().mockResolvedValue(undefined)}
          onLoadHistory={vi.fn().mockResolvedValue(undefined)}
          sections={[]}
          verifiedSections={null}
          selectedSectionId="sec-intro"
          loading={false}
          loadError={null}
          onSelectSection={vi.fn()}
          onInspectSection={vi.fn()}
          onClickCitation={vi.fn()}
          onRefresh={vi.fn()}
          onOpenSettings={vi.fn()}
        />
      </TypographyProvider>,
    );

    // No sticky placeholder before <article> and no annotation tag stack inside <header>
    expect(container.querySelector(".sticky")).toBeNull();
    const article = screen.getByRole("article", { name: "论文正文画布" });
    const header = within(article).getByRole("banner");
    expect(within(header).queryByText("划词批注：")).not.toBeInTheDocument();

    // Floating toolbar is anchored via ProseMirror Decoration.widget inside .ProseMirror
    const toolbar = screen.getByRole("toolbar", { name: "划词快捷操作" });
    expect(toolbar.closest(".pf-sel-anchor")).not.toBeNull();
    expect(toolbar.closest(".ProseMirror")).not.toBeNull();

    // Inline annotation highlight mark rendered inside editor
    const mark = container.querySelector('[data-pf-ann-id="ann-1"]');
    expect(mark).not.toBeNull();
    expect(mark?.className).toContain("pf-ann-blue");

    // Clicking toolbar buttons dispatches actions without pushing document
    fireEvent.click(within(toolbar).getByText("批注修改"));
    expect(onOpenAnnotationComposer).toHaveBeenCalledWith({
      text: "rough phrase",
      sectionId: "sec-intro",
      start: 40,
      end: 52,
    });

    // Selecting a new span re-opens the floating bar; trigger polish
    rerender(
      <TypographyProvider>
        <DocumentCanvas
          workspace={{
            ok: true,
            name: "Coastal Study",
            path: "/tmp/ws",
            initialized: true,
            database: {
              status: "ok",
              exists: true,
              path: ".paperflow/state.sqlite",
              schema_version: "1",
              embedding_model: "e5",
              embedding_dim: 384,
              journal_mode: "wal",
              integrity: "ok",
              tables: [],
              error: null,
            },
            outline: {
              status: "ok",
              exists: true,
              path: "manuscript/paper.md",
              draft_file: null,
              slot_count: 0,
              baseline: {
                status: "missing",
                exists: false,
                path: "",
                protected_text_sha256: null,
                approved_protected_text_sha256: null,
                reason: "",
              },
              error: null,
            },
            warnings: [],
          }}
          docState={{
            ok: true,
            source_mode: "v2_manuscript",
            read_only: false,
            migration_available: false,
            file_path: "manuscript/paper.md",
            files: ["manuscript/paper.md"],
            content: md,
            doc_sha256: "a".repeat(64),
            head_commit: "1".repeat(40),
            pending_diff_count: 0,
            sections: [
              {
                section_id: "sec-intro",
                title: "1. Intro",
                file_path: "manuscript/paper.md",
                level: 2,
                start_line: 1,
                end_line: 4,
              },
            ],
            event_cursor: CURSOR,
          }}
          activeFilePath="manuscript/paper.md"
          editorMarkdown={md}
          editorDocKey="m3-doc-1"
          saveStatus="saved"
          saveError={null}
          conflictDocSha256={null}
          pendingDiffs={[]}
          diffBusy={false}
          historyCommits={[]}
          onSelectFile={vi.fn()}
          onChangeMarkdown={vi.fn()}
          onSaveNow={vi.fn()}
          onReloadLatest={vi.fn()}
          onForceOverwrite={vi.fn()}
          onMigrateV1ToV2={vi.fn().mockResolvedValue(undefined)}
          onSelectionChange={vi.fn()}
          editorSelection={{
            text: "here",
            sectionId: "sec-intro",
            start: 54,
            end: 58,
          }}
          auditAnnotations={[makeAuditItem()]}
          auditCounts={{ verified: 1, warning: 0, mismatch: 0, risk: 0 }}
          reviewAnnotations={[existingAnn]}
          onOpenAnnotationComposer={onOpenAnnotationComposer}
          onSelectionPolish={onSelectionPolish}
          onRunAudit={onRunAudit}
          onAcceptHunk={vi.fn().mockResolvedValue(undefined)}
          onRejectHunk={vi.fn().mockResolvedValue(undefined)}
          onCommentHunk={vi.fn().mockResolvedValue(undefined)}
          onUndoCommit={vi.fn().mockResolvedValue(undefined)}
          onLoadHistory={vi.fn().mockResolvedValue(undefined)}
          sections={[]}
          verifiedSections={null}
          selectedSectionId="sec-intro"
          loading={false}
          loadError={null}
          onSelectSection={vi.fn()}
          onInspectSection={vi.fn()}
          onClickCitation={vi.fn()}
          onRefresh={vi.fn()}
          onOpenSettings={vi.fn()}
        />
      </TypographyProvider>,
    );
    fireEvent.click(within(screen.getByRole("toolbar", { name: "划词快捷操作" })).getByText("学术润色"));
    expect(onSelectionPolish).toHaveBeenCalled();

    expect(container.querySelectorAll("[style]")).toHaveLength(0);
    expect(container.textContent ?? "").not.toMatch(JARGON_REGEX);
    expect(container.textContent ?? "").not.toMatch(EMOJI_REGEX);
  });

  it("supports Option A end-to-end: right sidebar 批注 tab, auto-open on 批注修改, color-group dispatch, AI tracking, and Diff review", async () => {
    const md = "<!-- pf:sec=sec-intro -->\n## 1. Intro\n\nA rough phrase here for revision.\n";
    mockBaseWorkspaceApis(md);

    const initialAnn: ReviewAnnotation = {
      annotation_id: "ann-blue-1",
      file_path: "manuscript/paper.md",
      doc_sha256: "a".repeat(64),
      color: "blue",
      selected_text: "rough phrase",
      context_before: "A ",
      context_after: " here for revision.",
      char_start: md.indexOf("rough phrase"),
      char_end: md.indexOf("rough phrase") + "rough phrase".length,
      comment: "Tighten phrasing across intro",
      status: "open",
      linked_task_id: null,
      created_at: "2026-12-04T09:00:00Z",
      updated_at: "2026-12-04T09:00:00Z",
    };
    const createdAnn: ReviewAnnotation = {
      ...initialAnn,
      annotation_id: "ann-green-2",
      color: "green",
      comment: "Clarify variable units",
    };

    const dispatchedTask: AgentTask = {
      task_id: "task-ann-1",
      skill: "custom",
      instruction: "Apply blue group annotations",
      runner: "codex",
      model: null,
      status: "succeeded",
      permission_prompt: null,
      scope: { file_path: "manuscript/paper.md", section_id: "sec-intro" },
      ref_keys: [],
      metric_table_ids: [],
      worktree_task_id: "task-ann-1",
      parent_task_id: null,
      error: null,
      created_at: "2026-12-04T09:05:00Z",
      finished_at: "2026-12-04T09:05:05Z",
    };

    const diffDoc: BlockDiffDocument = {
      ok: true,
      task_id: "task-ann-1",
      base_commit: "1".repeat(40),
      current_head_commit: "1".repeat(40),
      current_doc_sha256: "a".repeat(64),
      has_concurrent_user_edits: false,
      hunks: [
        {
          hunk_id: "h1",
          file_path: "manuscript/paper.md",
          section_id: "sec-intro",
          op: "replace",
          before_start_line: 3,
          before_end_line: 3,
          after_start_line: 3,
          after_end_line: 3,
          before_markdown: "A rough phrase here for revision.",
          after_markdown: "A concise phrase here for revision.",
          unified_patch: "@@ -3,1 +3,1 @@\n-A rough phrase here for revision.\n+A concise phrase here for revision.",
          status: "pending",
          comments: [],
        },
      ],
      event_cursor: CURSOR,
    };

    let currentAnnotations = [initialAnn];
    let currentWorktrees: Array<{
      task_id: string;
      branch_name: string;
      worktree_path: string;
      base_commit: string;
      head_commit: string | null;
      status: "diff_ready";
      target_files: string[];
      created_at: string;
      cleaned_at: string | null;
    }> = [];
    let currentPendingCounts: Record<string, number> = {};

    vi.spyOn(api, "worktrees").mockImplementation(async () => ({
      ok: true,
      tasks: currentWorktrees,
      pending_counts: currentPendingCounts,
      event_cursor: CURSOR,
    }));
    vi.spyOn(api, "worktreeDiff").mockResolvedValue(diffDoc);
    vi.spyOn(api, "tasks").mockResolvedValue({
      ok: true,
      tasks: [],
      total: 0,
      event_cursor: CURSOR,
    });
    vi.spyOn(api, "auditAnnotations").mockResolvedValue({
      ok: true,
      annotations: [],
      counts: { verified: 0, warning: 0, mismatch: 0, risk: 0 },
      event_cursor: CURSOR,
    });
    vi.spyOn(api, "annotations").mockImplementation(async () => ({
      ok: true,
      annotations: currentAnnotations,
      event_cursor: CURSOR,
    }));
    const createSpy = vi.spyOn(api, "createAnnotation").mockImplementation(async () => {
      currentAnnotations = [...currentAnnotations, createdAnn];
      return { ok: true, annotation: createdAnn };
    });
    const dispatchSpy = vi.spyOn(api, "dispatchAnnotations").mockImplementation(async () => {
      currentAnnotations = currentAnnotations.map((a) =>
        a.color === "blue" ? { ...a, status: "bundled", linked_task_id: "task-ann-1" } : a,
      );
      currentPendingCounts = { "task-ann-1": 1 };
      currentWorktrees = [
        {
          task_id: "task-ann-1",
          branch_name: "pf/wt/task-ann-1",
          worktree_path: ".paperflow/worktrees/task-ann-1",
          base_commit: "1".repeat(40),
          head_commit: "2".repeat(40),
          status: "diff_ready",
          target_files: ["manuscript/paper.md"],
          created_at: "2026-12-04T09:05:00Z",
          cleaned_at: null,
        },
      ];
      return { ok: true, task: dispatchedTask };
    });

    const { container } = render(
      <TypographyProvider>
        <App initialOverride={{ rightMode: "collapsed", leftOpen: true }} />
      </TypographyProvider>,
    );

    // Wait for editor to mount with document content
    const editorEl = await screen.findByLabelText("论文连续正文编辑器");
    await waitFor(() => {
      expect(editorEl.textContent).toContain("A rough phrase here for revision.");
    });

    // Right sidebar starts collapsed; Left sidebar retains 大纲 | 资料 | 任务
    expect(screen.queryByRole("complementary", { name: "证据溯源与 AI 助手" })).not.toBeInTheDocument();
    const leftTabs = screen.getByRole("tablist", { name: "左栏视图切换" });
    expect(within(leftTabs).getByRole("tab", { name: "大纲" })).toBeInTheDocument();
    expect(within(leftTabs).getByRole("tab", { name: "资料" })).toBeInTheDocument();
    expect(within(leftTabs).getByRole("tab", { name: "任务" })).toBeInTheDocument();

    // Open right sidebar via Ctrl+J and verify 3 tabs: AI 助手 | 批注 (1) | 证据溯源
    fireEvent.keyDown(window, { key: "j", ctrlKey: true });
    const inspector = await screen.findByRole("complementary", { name: "证据溯源与 AI 助手" });
    const rightTabs = within(inspector).getByRole("tablist", { name: "右栏功能切换" });
    expect(within(rightTabs).getByRole("tab", { name: "AI 助手" })).toBeInTheDocument();
    expect(within(rightTabs).getByRole("tab", { name: /^批注/ })).toHaveTextContent("批注1");
    expect(within(rightTabs).getByRole("tab", { name: "证据溯源" })).toBeInTheDocument();

    // Switch to 批注 tab and verify five-color grouping explanation + dispatch buttons + annotation card focus
    fireEvent.click(within(rightTabs).getByRole("tab", { name: /^批注/ }));
    expect(screen.getByText(/仅作自由联动修改分组标签/)).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "派发全部待处理 (1)" })).toBeInTheDocument();
    expect(screen.getByRole("button", { name: /派发蓝色组 \(1\)/ })).toBeInTheDocument();

    // Clicking an annotation card highlights the matching snippet inside editor
    fireEvent.click(screen.getByText("Tighten phrasing across intro"));
    expect(container.querySelector('[data-pf-ann-id="ann-blue-1"]')?.className).toContain(
      "pf-ann-focused",
    );

    // Simulate selection in ProseMirror or close inspector and use floating 批注修改 button
    fireEvent.click(within(inspector).getByRole("button", { name: "关闭右栏" }));
    expect(screen.queryByRole("complementary", { name: "证据溯源与 AI 助手" })).not.toBeInTheDocument();

    // Trigger selection inside Tiptap DOM via mouse/selection or direct ProseMirror selection:
    // Find text node inside editor and set window selection? Instead check ProseMirror view via selectionchange/focus:
    // Actually clicking the annotation highlight opens Option A 批注 tab automatically!
    const highlightSpan = container.querySelector('[data-pf-ann-id="ann-blue-1"]');
    expect(highlightSpan).not.toBeNull();
    fireEvent.click(highlightSpan!);
    const reopenedInspector = await screen.findByRole("complementary", {
      name: "证据溯源与 AI 助手",
    });
    expect(
      within(reopenedInspector).getByRole("tab", { name: /^批注/ }),
    ).toHaveAttribute("aria-selected", "true");

    // Dispatch blue color group -> calls dispatchAnnotations, tracks in AI tab, enters Diff 审阅 on completion
    const outbound = vi.spyOn(api, "previewDispatch").mockResolvedValue({
      preview_sha256: "f".repeat(64), runner: "codex", receiver: "controlled-cli",
      mode: "exec", model: null, target_files: ["manuscript/paper.md"], doc_sha256: "d".repeat(64),
      boundary: "cli_input", prompt: "controlled prompt", selected: { refs: [], tables: [], figures: [] },
      references: [], tables: [], figures: [], automatic: [], recommendations: [], omitted: [],
      scope: {}, policy: {}, outline: false, selection: null, prior_sections: 0, tail_limit: 0, terms_limit: 0,
    });
    fireEvent.click(within(reopenedInspector).getByRole("button", { name: /派发蓝色组/ }));
    const confirm = await screen.findByRole("button", { name: "确认发送" });
    await waitFor(() => expect(confirm).toBeEnabled());
    expect(outbound).toHaveBeenCalled();
    expect(dispatchSpy).not.toHaveBeenCalled();
    fireEvent.click(confirm);
    await waitFor(() => {
      expect(dispatchSpy).toHaveBeenCalledWith({ ...{ color: "blue" }, runner: undefined, model: undefined, materials: expect.objectContaining({ include_context: true }), preview_sha256: "f".repeat(64) });
    });
    await waitFor(() => {
      expect(screen.getByText(/A concise phrase here for revision/)).toBeInTheDocument();
    });

    // CreateSpy remains wired for new annotations (verified directly in DocumentCanvas/RightInspector)
    expect(createSpy).not.toHaveBeenCalled();
    expect(container.querySelectorAll("[style]")).toHaveLength(0);
    expect(container.textContent ?? "").not.toMatch(JARGON_REGEX);
    expect(container.textContent ?? "").not.toMatch(EMOJI_REGEX);
  });

  it("opens RightInspector 批注 tab with draft card on 批注修改 click, saves color annotation, and tracks dispatch to Diff", async () => {
    const md = "<!-- pf:sec=sec-intro -->\n## 1. Intro\n\nA rough phrase here for revision.\n";
    mockBaseWorkspaceApis(md);

    const createdAnn: ReviewAnnotation = {
      annotation_id: "ann-green-new",
      file_path: "manuscript/paper.md",
      doc_sha256: "a".repeat(64),
      color: "green",
      selected_text: "rough phrase",
      context_before: "A ",
      context_after: " here for revision.",
      char_start: md.indexOf("rough phrase"),
      char_end: md.indexOf("rough phrase") + "rough phrase".length,
      comment: "Clarify variable units",
      status: "open",
      linked_task_id: null,
      created_at: "2026-12-04T09:00:00Z",
      updated_at: "2026-12-04T09:00:00Z",
    };

    const runningTask: AgentTask = {
      task_id: "task-green-1",
      skill: "custom",
      instruction: "Apply green group annotations",
      runner: "codex",
      model: null,
      status: "running",
      permission_prompt: null,
      scope: { file_path: "manuscript/paper.md", section_id: "sec-intro" },
      ref_keys: [],
      metric_table_ids: [],
      worktree_task_id: "task-green-1",
      parent_task_id: null,
      error: null,
      created_at: "2026-12-04T09:05:00Z",
      finished_at: null,
    };

    let currentAnnotations: ReviewAnnotation[] = [];
    let currentTasks: AgentTask[] = [];
    vi.spyOn(api, "worktrees").mockResolvedValue({
      ok: true,
      tasks: [],
      pending_counts: {},
      event_cursor: CURSOR,
    });
    vi.spyOn(api, "tasks").mockImplementation(async () => ({
      ok: true,
      tasks: currentTasks,
      total: currentTasks.length,
      event_cursor: CURSOR,
    }));
    vi.spyOn(api, "auditAnnotations").mockResolvedValue({
      ok: true,
      annotations: [],
      counts: { verified: 0, warning: 0, mismatch: 0, risk: 0 },
      event_cursor: CURSOR,
    });
    vi.spyOn(api, "annotations").mockImplementation(async () => ({
      ok: true,
      annotations: currentAnnotations,
      event_cursor: CURSOR,
    }));
    const createSpy = vi.spyOn(api, "createAnnotation").mockImplementation(async () => {
      currentAnnotations = [createdAnn];
      return { ok: true, annotation: createdAnn };
    });
    const dispatchSpy = vi.spyOn(api, "dispatchAnnotations").mockImplementation(async () => {
      currentAnnotations = [{ ...createdAnn, status: "bundled", linked_task_id: "task-green-1" }];
      currentTasks = [runningTask];
      return { ok: true, task: runningTask };
    });

    const { container } = render(
      <TypographyProvider>
        <App initialOverride={{ rightMode: "collapsed", leftOpen: true }} />
      </TypographyProvider>,
    );

    const editorEl = await screen.findByLabelText("论文连续正文编辑器");
    await waitFor(() => {
      expect(editorEl.textContent).toContain("A rough phrase here for revision.");
    });

    // Programmatically select "rough phrase" inside the focused ProseMirror paragraph
    editorEl.focus();
    const para = editorEl.querySelector("p");
    expect(para?.firstChild).not.toBeNull();
    const textNode = para!.firstChild!;
    const idx = (textNode.textContent ?? "").indexOf("rough phrase");
    const range = document.createRange();
    range.setStart(textNode, idx);
    range.setEnd(textNode, idx + "rough phrase".length);
    const domSel = window.getSelection();
    domSel?.removeAllRanges();
    domSel?.addRange(range);
    document.dispatchEvent(new Event("selectionchange"));
    fireEvent.mouseUp(editorEl);

    const toolbar = await screen.findByRole("toolbar", { name: "划词快捷操作" });
    expect(toolbar.closest(".pf-sel-anchor")).not.toBeNull();

    // Click 批注修改 -> auto-opens collapsed RightInspector to 批注 tab with draft card
    fireEvent.click(within(toolbar).getByText("批注修改"));
    const inspector = await screen.findByRole("complementary", { name: "证据溯源与 AI 助手" });
    expect(within(inspector).getByRole("tab", { name: /^批注/ })).toHaveAttribute(
      "aria-selected",
      "true",
    );
    expect(within(inspector).getByText("新建批注 · 选一个分组色")).toBeInTheDocument();

    fireEvent.click(within(inspector).getByRole("button", { name: "颜色 绿" }));
    fireEvent.change(within(inspector).getByLabelText("批注修改指令"), {
      target: { value: "Clarify variable units" },
    });
    fireEvent.click(within(inspector).getByRole("button", { name: "保存批注" }));

    await waitFor(() => {
      expect(createSpy).toHaveBeenCalledWith({
        file_path: "manuscript/paper.md",
        doc_sha256: "a".repeat(64),
        color: "green",
        char_start: md.indexOf("rough phrase"),
        char_end: md.indexOf("rough phrase") + "rough phrase".length,
        comment: "Clarify variable units",
      });
    });

    await waitFor(() => {
      expect(within(inspector).getByRole("tab", { name: /^批注/ })).toHaveTextContent("批注1");
    });

    // Dispatch all open annotations -> switches to AI 助手 tab to track running task
    const outbound = vi.spyOn(api, "previewDispatch").mockResolvedValue({
      preview_sha256: "f".repeat(64), runner: "codex", receiver: "controlled-cli",
      mode: "exec", model: null, target_files: ["manuscript/paper.md"], doc_sha256: "d".repeat(64),
      boundary: "cli_input", prompt: "controlled prompt", selected: { refs: [], tables: [], figures: [] },
      references: [], tables: [], figures: [], automatic: [], recommendations: [], omitted: [],
      scope: {}, policy: {}, outline: false, selection: null, prior_sections: 0, tail_limit: 0, terms_limit: 0,
    });
    fireEvent.click(within(inspector).getByRole("button", { name: "派发全部待处理 (1)" }));
    const confirm = await screen.findByRole("button", { name: "确认发送" });
    await waitFor(() => expect(confirm).toBeEnabled());
    expect(outbound).toHaveBeenCalled();
    expect(dispatchSpy).not.toHaveBeenCalled();
    fireEvent.click(confirm);
    await waitFor(() => {
      expect(dispatchSpy).toHaveBeenCalledWith({ ...{ annotation_ids: ["ann-green-new"] }, runner: undefined, model: undefined, materials: expect.objectContaining({ include_context: true }), preview_sha256: "f".repeat(64) });
    });
    await waitFor(() => {
      expect(within(inspector).getByRole("tab", { name: "AI 助手" })).toHaveAttribute(
        "aria-selected",
        "true",
      );
      expect(within(inspector).getByText("Apply green group annotations")).toBeInTheDocument();
    });

    expect(container.querySelectorAll("[style]")).toHaveLength(0);
    expect(container.textContent ?? "").not.toMatch(JARGON_REGEX);
    expect(container.textContent ?? "").not.toMatch(EMOJI_REGEX);
  });

  it("handles cold-cache 150 DPI PDF auto-render with SVG highlight boxes, risk prompt, and task permission reply", async () => {
    const waitingTask: AgentTask = {
      task_id: "task-perm-1",
      skill: "custom",
      instruction: "Check citation context",
      runner: "codex",
      model: null,
      status: "waiting_permission",
      permission_prompt: {
        request_id: "11111111-1111-4111-8111-111111111111",
        title: "Read external PDF note",
        read_paths: ["refs/pdfs/Hulse2009.pdf"],
        expires_at: "2099-01-01T00:00:00Z",
      },
      scope: { file_path: "manuscript/paper.md", section_id: "sec-intro" },
      ref_keys: [],
      metric_table_ids: [],
      worktree_task_id: "task-perm-1",
      parent_task_id: null,
      error: null,
      created_at: "2026-12-04T09:00:00Z",
      finished_at: null,
    };

    const auditCitation = makeAuditItem();
    const auditRisk = makeAuditItem({
      annotation_id: "aud-risk-1",
      kind: "synthesis_risk",
      status: "risk",
      summary: "论断措辞偏绝对，审稿人可能质疑适用边界。",
      cite_key: null,
      physical_page: null,
      pdf_sha256: null,
      matched_pdf_excerpt: null,
      match_score: null,
      page_image_url: null,
      highlight_boxes: [],
      risk_detail: {
        risk_type: "omitted_limitation",
        reviewer_question: "Does this hold outside coastal basins?",
        suggested_fix: "Add regional applicability scope.",
        one_click_prompt: "补充适用范围限定条件",
      },
    });

    mockBaseWorkspaceApis(
      "<!-- pf:sec=sec-intro -->\n## 1. Intro\n\nMulti-scale encoders achieve 94.2% detection accuracy [@Hulse2009].\n",
    );
    vi.spyOn(api, "worktrees").mockResolvedValue({
      ok: true,
      tasks: [],
      pending_counts: {},
      event_cursor: CURSOR,
    });
    vi.spyOn(api, "tasks").mockResolvedValue({
      ok: true,
      tasks: [waitingTask],
      total: 1,
      event_cursor: CURSOR,
    });
    vi.spyOn(api, "auditAnnotations").mockResolvedValue({
      ok: true,
      annotations: [auditCitation, auditRisk],
      counts: { verified: 1, warning: 0, mismatch: 0, risk: 1 },
      event_cursor: CURSOR,
    });
    vi.spyOn(api, "annotations").mockResolvedValue({
      ok: true,
      annotations: [],
      event_cursor: CURSOR,
    });
    vi.spyOn(api, "referencePage").mockResolvedValue({
      cite_key: "Hulse2009",
      page_num: 2,
      pdf_sha256: "b".repeat(64),
      raw_text: "Multi-scale encoders achieve 94.2% detection accuracy.",
      normalized_text: "Multi-scale encoders achieve 94.2% detection accuracy.",
      total_pages: 5,
      image_cached: false,
    });
    const renderSpy = vi.spyOn(api, "renderPage").mockResolvedValue({ ok: true });
    const permSpy = vi.spyOn(api, "replyTaskPermission").mockResolvedValue({
      ok: true,
      task: { ...waitingTask, status: "running", permission_prompt: null },
    });

    const { container } = render(
      <TypographyProvider>
        <App initialOverride={{ rightMode: "dock", rightTab: "evidence" }} />
      </TypographyProvider>,
    );

    await waitFor(() => {
      expect(screen.getByText("@Hulse2009 第 2 页命中原文支持（匹配度 95%）。")).toBeInTheDocument();
    });

    fireEvent.click(screen.getByRole("button", { name: "查看第 2 页原图与摘录" }));
    await waitFor(() => {
      expect(renderSpy).toHaveBeenCalledWith("Hulse2009", 2);
      expect(screen.getByLabelText("PDF 原文高亮区域")).toBeInTheDocument();
    });

    fireEvent.click(screen.getByRole("button", { name: "章节核验" }));
    fireEvent.click(screen.getByRole("button", { name: "一键转为修改指令" }));
    await waitFor(() => {
      expect(screen.getByLabelText("AI 写作指令输入框")).toHaveValue("/custom 补充适用范围限定条件");
    });

    fireEvent.click(screen.getByRole("button", { name: "允许本次读取" }));
    await waitFor(() => {
      expect(permSpy).toHaveBeenCalledWith("task-perm-1", {
        request_id: "11111111-1111-4111-8111-111111111111",
        decision: "allow_once",
      });
    });

    expect(container.querySelectorAll("[style]")).toHaveLength(0);
    expect(container.textContent ?? "").not.toMatch(JARGON_REGEX);
    expect(container.textContent ?? "").not.toMatch(EMOJI_REGEX);
  });

  it("flips floating selection popover near edges and handles polish/verify actions plus outside/escape dismissal", async () => {
    const md = "<!-- pf:sec=sec-intro -->\n## 1. Intro\n\nA rough phrase here for revision.\n";
    mockBaseWorkspaceApis(md);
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
    vi.spyOn(api, "auditAnnotations").mockResolvedValue({
      ok: true,
      annotations: [],
      counts: { verified: 0, warning: 0, mismatch: 0, risk: 0 },
      event_cursor: CURSOR,
    });
    vi.spyOn(api, "annotations").mockResolvedValue({
      ok: true,
      annotations: [],
      event_cursor: CURSOR,
    });
    const auditRunSpy = vi.spyOn(api, "runAudit").mockResolvedValue({
      ok: true,
      task: {
        task_id: "task-audit-1",
        skill: "fact-check",
        instruction: "",
        runner: "codex",
        model: null,
        status: "queued",
        permission_prompt: null,
        scope: { file_path: "manuscript/paper.md", section_id: "sec-intro" },
        ref_keys: [],
        metric_table_ids: [],
        worktree_task_id: null,
        parent_task_id: null,
        error: null,
        created_at: "2026-12-04T09:05:00Z",
        finished_at: null,
      },
    });

    const rectSpy = vi
      .spyOn(HTMLElement.prototype, "getBoundingClientRect")
      .mockImplementation(function (this: HTMLElement) {
        if (this.classList.contains("pf-sel-anchor")) {
          return {
            left: window.innerWidth - 40,
            right: window.innerWidth - 40,
            top: window.innerHeight - 60,
            bottom: window.innerHeight - 44,
            width: 0,
            height: 0,
            x: window.innerWidth - 40,
            y: window.innerHeight - 60,
            toJSON: () => ({}),
          } as DOMRect;
        }
        if (this.classList.contains("pf-sel-popover")) {
          return {
            left: 0,
            right: 240,
            top: 0,
            bottom: 36,
            width: 240,
            height: 36,
            x: 0,
            y: 0,
            toJSON: () => ({}),
          } as DOMRect;
        }
        return {
          left: 0,
          right: 0,
          top: 0,
          bottom: 0,
          width: 0,
          height: 0,
          x: 0,
          y: 0,
          toJSON: () => ({}),
        } as DOMRect;
      });

    try {
      const { container } = render(
        <TypographyProvider>
          <App initialOverride={{ rightMode: "collapsed", leftOpen: false }} />
        </TypographyProvider>,
      );

      const editorEl = await screen.findByLabelText("论文连续正文编辑器");
      await waitFor(() => {
        expect(editorEl.textContent).toContain("A rough phrase here for revision.");
      });

      const selectPhrase = (phrase = "rough phrase") => {
        editorEl.focus();
        const para = editorEl.querySelector("p");
        const walker = document.createTreeWalker(para!, NodeFilter.SHOW_TEXT);
        let textNode = walker.nextNode()!;
        while (textNode && !textNode.textContent?.includes(phrase)) textNode = walker.nextNode()!;
        const idx = (textNode.textContent ?? "").indexOf(phrase);
        const range = document.createRange();
        range.setStart(textNode, idx);
        range.setEnd(textNode, idx + phrase.length);
        const domSel = window.getSelection();
        domSel?.removeAllRanges();
        domSel?.addRange(range);
        document.dispatchEvent(new Event("selectionchange"));
        fireEvent.mouseUp(editorEl);
      };

      selectPhrase("rough phrase");
      const toolbar = await screen.findByRole("toolbar", { name: "划词快捷操作" });
      await waitFor(() => {
        expect(toolbar.className).toContain("pf-sel-popover-flip-x");
        expect(toolbar.className).toContain("pf-sel-popover-flip-y");
      });

      // Clicking 学术润色 opens AI 助手 and prefills prompt; re-selecting works even after clearing
      fireEvent.click(within(toolbar).getByText("学术润色"));
      const inspector = await screen.findByRole("complementary", { name: "证据溯源与 AI 助手" });
      expect(within(inspector).getByRole("tab", { name: "AI 助手" })).toHaveAttribute(
        "aria-selected",
        "true",
      );
      const chatBox = within(inspector).getByLabelText("AI 写作指令输入框");
      expect(chatBox).toHaveValue("/custom 学术润色此句并保持专业术语准确：rough phrase");
      chatBox.focus();
      const target = () => editorEl.querySelector(".pf-writing-selection");
      expect(target()).toHaveTextContent("rough phrase");
      const scope = within(inspector).getByRole("button", { name: "修改范围：选区 · 12 字" });
      expect(scope).toHaveTextContent("选区 · 12 字");
      fireEvent.click(scope);
      fireEvent.click(within(inspector).getByRole("button", { name: "全文" }));
      expect(target()).toBeNull();
      fireEvent.click(within(inspector).getByRole("button", { name: "修改范围：全文" }));
      fireEvent.click(within(inspector).getByRole("button", { name: "选区 · 12 字" }));
      expect(target()).toHaveTextContent("rough phrase");

      // Clear composer and select another phrase -> triggers 核验引用
      fireEvent.change(chatBox, { target: { value: "" } });
      selectPhrase("here for revision");
      const toolbar2 = await screen.findByRole("toolbar", { name: "划词快捷操作" });
      expect(target()).toHaveTextContent("here for revision");
      fireEvent.click(within(toolbar2).getByText("核验引用"));
      await waitFor(() => {
        expect(auditRunSpy).toHaveBeenCalledWith({
          file_path: "manuscript/paper.md",
          section_id: "sec-intro",
          mode: "fact_check",
        });
      });
      expect(within(inspector).getByRole("tab", { name: "证据溯源" })).toHaveAttribute(
        "aria-selected",
        "true",
      );

      // Re-open toolbar on original phrase and verify Escape dismisses it
      selectPhrase("rough phrase");
      await screen.findByRole("toolbar", { name: "划词快捷操作" });
      fireEvent.keyDown(document, { key: "Escape" });
      await waitFor(() => {
        expect(screen.queryByRole("toolbar", { name: "划词快捷操作" })).not.toBeInTheDocument();
      });

      // Mouse drag suppresses popover while button is held, and mouseup re-opens even on same selection
      const origElementFromPoint = document.elementFromPoint;
      const origGetClientRects = Range.prototype.getClientRects;
      const origGetBoundingClientRect = Range.prototype.getBoundingClientRect;
      document.elementFromPoint = () => null;
      Range.prototype.getClientRects = () =>
        ({ length: 0, item: () => null, [Symbol.iterator]: function* () {} }) as unknown as DOMRectList;
      Range.prototype.getBoundingClientRect = () =>
        ({ left: 0, right: 0, top: 0, bottom: 0, width: 0, height: 0, x: 0, y: 0, toJSON: () => ({}) }) as DOMRect;
      try {
        fireEvent.mouseDown(editorEl, { button: 0 });
        editorEl.focus();
        const para = editorEl.querySelector("p");
        const textNode = para!.querySelector(".pf-writing-selection")?.firstChild ?? para!.firstChild!;
        const idx = (textNode.textContent ?? "").indexOf("rough phrase");
        const dragRange = document.createRange();
        dragRange.setStart(textNode, idx);
        dragRange.setEnd(textNode, idx + "rough phrase".length);
        const domSel = window.getSelection();
        domSel?.removeAllRanges();
        domSel?.addRange(dragRange);
        document.dispatchEvent(new Event("selectionchange"));
        expect(screen.queryByRole("toolbar", { name: "划词快捷操作" })).not.toBeInTheDocument();
        fireEvent.mouseUp(editorEl);
        await screen.findByRole("toolbar", { name: "划词快捷操作" });
      } finally {
        document.elementFromPoint = origElementFromPoint;
        Range.prototype.getClientRects = origGetClientRects;
        Range.prototype.getBoundingClientRect = origGetBoundingClientRect;
      }

      expect(container.querySelectorAll("[style]")).toHaveLength(0);
      expect(container.textContent ?? "").not.toMatch(JARGON_REGEX);
      expect(container.textContent ?? "").not.toMatch(EMOJI_REGEX);
    } finally {
      rectSpy.mockRestore();
    }
  });

  it("resets color filter on new annotation creation and scrolls on repeated clicks of the same focused card", async () => {
    const md = "<!-- pf:sec=sec-intro -->\n## 1. Intro\n\nA rough phrase here for revision.\n";
    mockBaseWorkspaceApis(md);

    const blueAnn: ReviewAnnotation = {
      annotation_id: "ann-blue-init",
      file_path: "manuscript/paper.md",
      doc_sha256: "a".repeat(64),
      color: "blue",
      selected_text: "rough phrase",
      context_before: "A ",
      context_after: " here for revision.",
      char_start: md.indexOf("rough phrase"),
      char_end: md.indexOf("rough phrase") + "rough phrase".length,
      comment: "Blue comment",
      status: "open",
      linked_task_id: null,
      created_at: "2026-12-04T09:00:00Z",
      updated_at: "2026-12-04T09:00:00Z",
    };
    const greenAnn: ReviewAnnotation = {
      ...blueAnn,
      annotation_id: "ann-green-created",
      color: "green",
      selected_text: "revision",
      char_start: md.indexOf("revision"),
      char_end: md.indexOf("revision") + "revision".length,
      comment: "Green comment",
    };

    let currentAnnotations = [blueAnn];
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
    vi.spyOn(api, "auditAnnotations").mockResolvedValue({
      ok: true,
      annotations: [],
      counts: { verified: 0, warning: 0, mismatch: 0, risk: 0 },
      event_cursor: CURSOR,
    });
    vi.spyOn(api, "annotations").mockImplementation(async () => ({
      ok: true,
      annotations: currentAnnotations,
      event_cursor: CURSOR,
    }));
    vi.spyOn(api, "createAnnotation").mockImplementation(async () => {
      currentAnnotations = [...currentAnnotations, greenAnn];
      return { ok: true, annotation: greenAnn };
    });

    const scrollSpy = vi.fn();
    const originalScrollIntoView = Element.prototype.scrollIntoView;
    Element.prototype.scrollIntoView = scrollSpy;

    try {
      const { container } = render(
        <TypographyProvider>
          <App initialOverride={{ rightMode: "dock", rightTab: "annotations", leftOpen: false }} />
        </TypographyProvider>,
      );

      const editorEl = await screen.findByLabelText("论文连续正文编辑器");
      await waitFor(() => {
        expect(screen.getByText("Blue comment")).toBeInTheDocument();
      });

      // Filter by blue first
      fireEvent.click(screen.getByRole("button", { name: "筛选 蓝色批注" }));

      // Select "revision" (after existing inline annotation span) and create a green annotation
      editorEl.focus();
      const para = editorEl.querySelector("p");
      const textNode = para!.lastChild!;
      const idx = (textNode.textContent ?? "").indexOf("revision");
      const range = document.createRange();
      range.setStart(textNode, idx);
      range.setEnd(textNode, idx + "revision".length);
      const domSel = window.getSelection();
      domSel?.removeAllRanges();
      domSel?.addRange(range);
      document.dispatchEvent(new Event("selectionchange"));
      fireEvent.mouseUp(editorEl);

      const toolbar = await screen.findByRole("toolbar", { name: "划词快捷操作" });
      fireEvent.click(within(toolbar).getByText("批注修改"));

      const inspector = await screen.findByRole("complementary", { name: "证据溯源与 AI 助手" });
      fireEvent.click(within(inspector).getByRole("button", { name: "颜色 绿" }));
      fireEvent.change(within(inspector).getByLabelText("批注修改指令"), {
        target: { value: "Green comment" },
      });
      fireEvent.click(within(inspector).getByRole("button", { name: "保存批注" }));

      // Filter resets automatically so the newly created green card is immediately visible
      await waitFor(() => {
        expect(screen.getByText("Green comment")).toBeInTheDocument();
        expect(container.querySelector('[data-pf-ann-id="ann-green-created"]')).not.toBeNull();
      });
      await waitFor(() => {
        expect(scrollSpy).toHaveBeenCalled();
      });

      // Clicking the already-focused card again still triggers scrollIntoView
      scrollSpy.mockClear();
      fireEvent.click(screen.getByText("Green comment"));
      fireEvent.click(screen.getByText("Green comment"));
      expect(scrollSpy).toHaveBeenCalledTimes(2);

      expect(container.querySelectorAll("[style]")).toHaveLength(0);
    } finally {
      Element.prototype.scrollIntoView = originalScrollIntoView;
    }
  });

  it("opens the Evidence tab from the status bar audit capsule with document-wide conflicts across chapters", async () => {
    const md =
      "<!-- pf:sec=sec-intro -->\n## 1. Intro\n\nA rough phrase here.\n\n<!-- pf:sec=sec-methods -->\n## 2. Methods\n\nMethods body.\n";
    mockBaseWorkspaceApis(md, [
      {
        section_id: "sec-intro",
        title: "1. Intro",
        file_path: "manuscript/paper.md",
        level: 2,
        start_line: 1,
        end_line: 3,
      },
      {
        section_id: "sec-methods",
        title: "2. Methods",
        file_path: "manuscript/paper.md",
        level: 2,
        start_line: 5,
        end_line: 7,
      },
    ]);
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
    vi.spyOn(api, "auditAnnotations").mockResolvedValue({
      ok: true,
      annotations: [
        makeAuditItem({
          annotation_id: "aud-intro-verified",
          section_id: "sec-intro",
          status: "verified",
          summary: "引言引用核验一致。",
          target_text: "A rough phrase here.",
        }),
        makeAuditItem({
          annotation_id: "aud-methods-mismatch",
          section_id: "sec-methods",
          block_id: "manuscript/paper.md:sec-methods:b0",
          status: "mismatch",
          summary: "方法节数值与实验表记录不一致。",
          target_text: "Methods body.",
        }),
      ],
      counts: { verified: 1, warning: 0, mismatch: 1, risk: 0 },
      event_cursor: CURSOR,
    });
    vi.spyOn(api, "annotations").mockResolvedValue({
      ok: true,
      annotations: [],
      event_cursor: CURSOR,
    });

    render(
      <TypographyProvider>
        <App
          initialOverride={{
            rightMode: "collapsed",
            leftOpen: true,
            selectedSectionId: "sec-intro",
          }}
        />
      </TypographyProvider>,
    );
    await screen.findByLabelText("论文连续正文编辑器");

    const capsule = await screen.findByRole("button", {
      name: "打开证据溯源：通过 1，冲突 1",
    });
    expect(capsule.getAttribute("title")).toContain("冲突 1");
    expect(capsule.textContent).toContain("1");
    fireEvent.click(capsule);

    const inspector = await screen.findByRole("complementary", {
      name: "证据溯源与 AI 助手",
    });
    expect(within(inspector).getByRole("tab", { name: "证据溯源" })).toHaveAttribute(
      "aria-selected",
      "true",
    );
    expect(await within(inspector).findByText(/非阻塞事实核验/)).toHaveTextContent(
      "非阻塞事实核验 · 全文",
    );
    expect(within(inspector).getByText("方法节数值与实验表记录不一致。")).toBeInTheDocument();

    // Manually switching back to the current section hides the other chapter's conflict...
    fireEvent.click(within(inspector).getByRole("button", { name: "仅看本节" }));
    expect(
      within(inspector).queryByText("方法节数值与实验表记录不一致。"),
    ).not.toBeInTheDocument();
    expect(within(inspector).getByText("引言引用核验一致。")).toBeInTheDocument();

    // ...but clicking the capsule again bumps scopeSeq and restores the document-wide view.
    fireEvent.click(
      screen.getByRole("button", { name: "打开证据溯源：通过 1，冲突 1" }),
    );
    expect(await within(inspector).findByText("方法节数值与实验表记录不一致。")).toBeInTheDocument();
    expect(within(inspector).getByText(/非阻塞事实核验/)).toHaveTextContent(
      "非阻塞事实核验 · 全文",
    );

    // Clicking the normal section-evidence entry clears the document-wide capsule scope.
    fireEvent.click(within(inspector).getByRole("button", { name: "章节核验" }));
    await waitFor(() => {
      expect(
        within(inspector).queryByText("方法节数值与实验表记录不一致。"),
      ).not.toBeInTheDocument();
    });
    expect(within(inspector).getByText("引言引用核验一致。")).toBeInTheDocument();
    expect(within(inspector).getByText(/非阻塞事实核验/)).toHaveTextContent(
      "非阻塞事实核验 · 1. Intro",
    );
  });
});
