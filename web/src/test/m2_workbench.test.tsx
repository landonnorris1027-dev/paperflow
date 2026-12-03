import { fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";

import App, { type WorkbenchInitialState } from "../App";
import { ApiError, api } from "../api/client";
import type { EventCursor } from "../api/types";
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
    expect(saveSpy).not.toHaveBeenCalled();

    // File switcher switches to 02-method.md
    fireEvent.click(screen.getByRole("button", { name: "02-method.md" }));
    await waitFor(() => {
      expect(api.document).toHaveBeenCalledWith("manuscript/02-method.md");
    });

    // Switch back to 01-intro.md and Accept inline hunk
    fireEvent.click(screen.getByRole("button", { name: "01-intro.md" }));
    const acceptBtn = await screen.findByRole("button", { name: "采纳" });
    fireEvent.click(acceptBtn);
    await waitFor(() => {
      expect(acceptSpy).toHaveBeenCalledTimes(1);
    });

    // Submit M2 composer /custom task
    const composerInput = screen.getByLabelText("AI 写作指令输入框");
    fireEvent.change(composerInput, { target: { value: "/custom Tighten prose" } });
    fireEvent.submit(composerInput.closest("form")!);
    await waitFor(() => {
      expect(createTaskSpy).toHaveBeenCalledWith(
        expect.objectContaining({ skill: "custom", instruction: "Tighten prose" }),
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
    fireEvent.click(screen.getByRole("button", { name: "用当前编辑覆盖" }));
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

    // Snapshot watermark is 10 -> drops seq 9, replays seq 11 then 12 in ascending order
    const ok = controller.completeSnapshotHandoff([
      { workspace_id: "0123456789abcdef", server_epoch: "epoch-1", event_id: 10 },
    ]);
    expect(ok).toBe(true);
    expect(received.map((m) => m.data.event_id)).toEqual([11, 12]);

    // Initial stream.connected triggered sync #1; epoch mismatch triggers sync #2
    const mismatchOk = controller.completeSnapshotHandoff([
      { workspace_id: "0123456789abcdef", server_epoch: "epoch-2", event_id: 1 },
    ]);
    expect(mismatchOk).toBe(false);
    expect(syncCalls).toBe(2);
  });
});
