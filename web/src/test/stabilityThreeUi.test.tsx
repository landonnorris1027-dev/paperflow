import { afterEach, describe, expect, it, vi } from "vitest";
import { act, fireEvent, render, screen, waitFor, within } from "@testing-library/react";

import App from "../App";
import { ApiError, api } from "../api/client";
import type {
  AgentOptionsResponse,
  AgentRunnerKind,
  AgentTask,
  AgentTaskStatus,
  EventCursor,
  TaskDetailResponse,
  TaskListResponse,
  TaskPreview,
} from "../api/types";
import { APPROVED_RUNNERS } from "../lib/agentConfig";
import { TypographyProvider } from "../lib/typography";

const CURSOR: EventCursor = {
  workspace_id: "ws-b3",
  server_epoch: "epoch-b3-1",
  event_id: 1,
};

function makeTask(idx: number, overrides: Partial<AgentTask> = {}): AgentTask {
  const runners: AgentRunnerKind[] = [
    "codex",
    "claude_code",
    "cursor",
    "opencode",
    "antigravity",
    "openai_compat",
  ];
  const statuses: AgentTaskStatus[] = ["succeeded", "failed", "aborted"];
  return {
    task_id: `task-hist-${String(idx).padStart(4, "0")}`,
    skill: "polish",
    instruction:
      idx === 0
        ? "NeedleEarliest001 historical full-text polish"
        : `History task instruction #${idx}`,
    runner: runners[idx % runners.length],
    model: "test-model",
    status: statuses[idx % statuses.length],
    summary: `Summary for task #${idx}`,
    warnings: [],
    permission_prompt: null,
    scope: { file_path: "manuscript/paper.md", section_id: "sec-1" },
    ref_keys: [],
    metric_table_ids: [],
    worktree_task_id: idx % 3 === 0 ? `wt-${idx}` : null,
    parent_task_id: null,
    owner_instance_id: "inst_local",
    recovery_state: "none",
    worktree_status: idx % 3 === 0 ? "diff_ready" : null,
    error: null,
    created_at: `2026-01-${String((idx % 28) + 1).padStart(2, "0")}T12:00:00Z`,
    finished_at: `2026-01-${String((idx % 28) + 1).padStart(2, "0")}T12:01:00Z`,
    ...overrides,
  };
}

function makeAgentOptions(): AgentOptionsResponse {
  return {
    ok: true,
    agents: [...APPROVED_RUNNERS],
    default_runner: "codex",
    default_model: "gpt-5",
    runner_models: { codex: "gpt-5", opencode: "opencode/model-a" },
    selection: { agent: "codex", runner: "codex", model: "gpt-5", executable: "codex" },
    config: { exists: true, revision: "rev-b3", issues: [], hint: "", backup: null },
    runners: APPROVED_RUNNERS.map((runner) => ({
      runner,
      label: runner,
      kind: runner === "openai_compat" ? "api" : "cli",
      discovered: true,
      identity: "verified",
      available: true,
      executable: runner === "openai_compat" ? null : `${runner}.exe`,
      version: "1.0.0",
      source: "path",
      configured_path: null,
      config_source: "workspace",
      mode: runner === "openai_compat" ? "http" : "exec",
      login: "logged_in",
      authorization: "session",
      account_type: null,
      models: [],
      model_status: "empty",
      selected_model: null,
      model_selection: "default",
      capabilities: { text: "confirmed", readonly: "ready", tools: "ready", image: "unsupported" },
      last_call: null,
      login_methods: [],
      login_hint: "",
      detail: "Ready",
      cached: false,
    })),
    openai_compat: {
      base_url: "https://api.example.com/v1",
      api_key: "***",
      model: "gpt-4o-mini",
      timeout_seconds: 120,
    },
  };
}

function setupCommonMocks(docText = "<!-- pf:sec=sec-1 -->\n# 1. Intro\n\nWe test Alpha now.\n") {
  vi.spyOn(api, "workspace").mockResolvedValue({
    ok: true,
    name: "Batch 3 UI Workspace",
    path: "D:/tmp/b3",
    initialized: true,
    document_available: true,
    database: {
      status: "ok",
      exists: true,
      path: ".paperflow/state.sqlite",
      schema_version: "2",
      embedding_model: "bge-small",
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
  vi.spyOn(api, "document").mockResolvedValue({
    ok: true,
    source_mode: "v2_manuscript",
    read_only: false,
    migration_available: false,
    file_path: "manuscript/paper.md",
    files: ["manuscript/paper.md"],
    doc_sha256: "a".repeat(64),
    head_commit: "b".repeat(40),
    pending_diff_count: 0,
    content: docText,
    sections: [
      {
        section_id: "sec-1",
        title: "1. Intro",
        file_path: "manuscript/paper.md",
        level: 1,
        start_line: 1,
        end_line: 4,
      },
    ],
    event_cursor: CURSOR,
  });
  vi.spyOn(api, "documentHistory").mockResolvedValue({ ok: true, commits: [] });
  vi.spyOn(api, "worktrees").mockResolvedValue({
    ok: true,
    tasks: [],
    pending_counts: {},
    event_cursor: CURSOR,
  });
  vi.spyOn(api, "auditAnnotations").mockResolvedValue({
    ok: true,
    annotations: [],
    counts: { verified: 0, warning: 0, mismatch: 0, risk: 0 },
    event_cursor: CURSOR,
  });
  vi.spyOn(api, "annotations").mockResolvedValue({ ok: true, annotations: [], event_cursor: CURSOR });
  vi.spyOn(api, "wordProposals").mockResolvedValue({ proposals: [] });
  vi.spyOn(api, "metricsTables").mockResolvedValue({
    ok: true,
    manifest_sha256: "",
    tables: [],
    event_cursor: CURSOR,
  });
  vi.spyOn(api, "figures").mockResolvedValue({ ok: true, figures: [], event_cursor: CURSOR });
  vi.spyOn(api, "references").mockResolvedValue({ references: [] });
  vi.spyOn(api, "assets").mockResolvedValue({
    assets: [],
    manifest_path: "",
    manifest_sha256: "",
    registered_at: null,
    manifest_version: 0,
  });
  vi.spyOn(api, "agentOptions").mockResolvedValue(makeAgentOptions());
  vi.spyOn(api, "agentConfig").mockResolvedValue({
    exists: true,
    revision: "rev-b3",
    issues: [],
    hint: "",
    backup: null,
  });
  vi.spyOn(api, "rebuttalRounds").mockResolvedValue({ rounds: [] });
  vi.spyOn(api, "health").mockResolvedValue({
    ok: true,
    version: "0.3.2",
    workspace: "D:/tmp/b3",
    uptime_seconds: 1,
    degraded: false,
    warnings: [],
    mode: "workbench",
    capabilities: {},
  });
}

afterEach(() => {
  vi.restoreAllMocks();
});

describe("Batch 3 UI Regressions (12, 13, 14, 25)", () => {
  it("25 & 14: supports 6 runners, status/keyword backend search, race-safe out-of-order discard, keyset pagination, multi-instance badges, and detail hydration", async () => {
    setupCommonMocks();
    const allTasks: AgentTask[] = Array.from({ length: 53 }, (_, i) => {
      const idx = 52 - i;
      if (idx === 52) {
        return makeTask(idx, {
          status: "running",
          runner: "codex",
          owner_instance_id: "inst_remote_desktop",
        });
      }
      if (idx === 51) {
        return makeTask(idx, {
          status: "aborted",
          runner: "antigravity",
          recovery_state: "recovered",
        });
      }
      return makeTask(idx);
    });
    const earliestTask = allTasks[52]; // task-hist-0000 with NeedleEarliest001

    const slowHolder: { resolve: ((val: TaskListResponse) => void) | null } = { resolve: null };
    const tasksSpy = vi.spyOn(api, "tasks").mockImplementation(async (offsetOrOpts?: unknown) => {
      const opts =
        typeof offsetOrOpts === "object" && offsetOrOpts !== null
          ? (offsetOrOpts as {
              limit?: number;
              runner?: AgentRunnerKind | null;
              status?: AgentTaskStatus | null;
              q?: string | null;
              before_task_id?: string | null;
            })
          : {};
      if (opts.q === "slow_first") {
        return new Promise<TaskListResponse>((resolve) => {
          slowHolder.resolve = resolve;
        });
      }
      let filtered = [...allTasks];
      if (opts.runner) filtered = filtered.filter((t) => t.runner === opts.runner);
      if (opts.status) filtered = filtered.filter((t) => t.status === opts.status);
      if (opts.q) {
        const needle = opts.q.toLowerCase();
        filtered = filtered.filter(
          (t) =>
            t.instruction.toLowerCase().includes(needle) ||
            (t.summary ?? "").toLowerCase().includes(needle),
        );
      }
      let startIdx = 0;
      if (opts.before_task_id) {
        const idx = filtered.findIndex((t) => t.task_id === opts.before_task_id);
        startIdx = idx >= 0 ? idx + 1 : 0;
      }
      const limit = opts.limit ?? 50;
      const page = filtered.slice(startIdx, startIdx + limit);
      const hasMore = startIdx + limit < filtered.length;
      const last = page[page.length - 1];
      return {
        ok: true,
        tasks: page,
        total: filtered.length,
        has_more: hasMore,
        next_cursor: hasMore && last ? { before_created_at: last.created_at, before_task_id: last.task_id } : null,
        instance_id: "inst_local",
        active_instances: [
          {
            instance_id: "inst_local",
            pid: 1001,
            mode: "web",
            started_at: "2026-01-01T00:00:00Z",
            heartbeat_at: "2026-01-01T00:00:02Z",
            lease_expires_at: "2026-01-01T00:00:12Z",
            is_current: true,
          },
          {
            instance_id: "inst_remote_desktop",
            pid: 1002,
            mode: "desktop",
            started_at: "2026-01-01T00:00:00Z",
            heartbeat_at: "2026-01-01T00:00:02Z",
            lease_expires_at: "2026-01-01T00:00:12Z",
            is_current: false,
          },
        ],
        event_cursor: CURSOR,
      };
    });

    let releaseDetail!: () => void;
    const delayedDetail = new Promise<void>((resolve) => { releaseDetail = resolve; });
    let detailReads = 0;
    vi.spyOn(api, "task").mockImplementation(async (taskId: string): Promise<TaskDetailResponse> => {
      if (taskId === earliestTask.task_id && ++detailReads === 2) await delayedDetail;
      const found = allTasks.find((t) => t.task_id === taskId) ?? earliestTask;
      return {
        ok: true,
        task: { ...found, worktree_status: "cleaned" },
        logs: [
          {
            stream: "system",
            line: `Persisted redacted log for ${taskId} [redacted]`,
            timestamp: "2026-01-01T12:00:00Z",
          },
        ],
        worktree: null,
        diff_available: false,
        result_preview: `Persisted result preview for ${taskId} ([redacted])`,
        parent_task: null,
        child_tasks: [],
      };
    });

    render(
      <TypographyProvider>
        <App />
      </TypographyProvider>,
    );

    const tasksTab = await screen.findByRole("tab", { name: "任务" });
    fireEvent.click(tasksTab);

    // Multi-instance notice + remote task & recovered badges visible
    expect(await screen.findByText(/另有 1 个应用实例正在访问同一论文工作区/)).toBeInTheDocument();
    expect(screen.getByText("其他实例运行中")).toBeInTheDocument();
    expect(screen.getByText("已安全恢复")).toBeInTheDocument();
    expect(screen.getByText(/共 53 条（当前展示 50 条）/)).toBeInTheDocument();

    // All 6 APPROVED_RUNNERS present in runner dropdown
    const runnerSelect = screen.getByLabelText("按 AI 引擎筛选任务") as HTMLSelectElement;
    const optValues = Array.from(runnerSelect.options).map((o) => o.value);
    for (const r of APPROVED_RUNNERS) {
      expect(optValues).toContain(r);
    }

    // Load more -> fetches page 2 & shows earliest task (53/53)
    const loadMoreBtn = screen.getByRole("button", { name: "加载更多历史任务" });
    fireEvent.click(loadMoreBtn);
    expect(await screen.findByText(/共 53 条（当前展示 53 条）/)).toBeInTheDocument();

    // Rapid search race check: slow first search then fast NeedleEarliest001 search
    const searchInput = screen.getByLabelText("筛选写作任务");
    fireEvent.change(searchInput, { target: { value: "slow_first" } });
    fireEvent.change(searchInput, { target: { value: "NeedleEarliest001" } });

    expect(await screen.findByText(/共 1 条（当前展示 1 条）/)).toBeInTheDocument();

    // Late resolution of earlier slow_first request MUST NOT overwrite NeedleEarliest001 result!
    slowHolder.resolve?.({
      ok: true,
      tasks: [makeTask(99, { instruction: "STALE_SLOW_RESULT" })],
      total: 1,
      has_more: false,
      next_cursor: null,
      event_cursor: CURSOR,
    });
    await new Promise((r) => setTimeout(r, 20));
    expect(screen.queryByText(/STALE_SLOW_RESULT/)).not.toBeInTheDocument();
    expect(screen.getByText(/Summary for task #0/)).toBeInTheDocument();

    // Click earliest task -> RightInspector opens and hydrates persisted result_preview + redacted log + honest cleaned notice
    fireEvent.click(screen.getByText(/Summary for task #0/));
    expect(await screen.findByText(/Persisted result preview for task-hist-0000/)).toBeInTheDocument();
    expect(screen.queryByText(/Persisted redacted log for task-hist-0000/)).not.toBeInTheDocument();
    const logToggle = await screen.findByRole("button", { name: /运行日志/ });
    expect(logToggle).toHaveAttribute("aria-expanded", "false");
    fireEvent.click(logToggle);
    expect(logToggle).toHaveAttribute("aria-expanded", "true");
    expect(await screen.findByText(/Persisted redacted log for task-hist-0000/)).toBeInTheDocument();
    expect(await screen.findByText(/隔离工作区已清理/)).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "进入 Diff 审阅" })).toBeNull();
    expect(screen.queryByRole("button", { name: "查看 Diff" })).toBeNull();
    expect(screen.getByText("候选已清理")).toBeInTheDocument();

    // Filter opencode + clear filters works cleanly
    fireEvent.change(runnerSelect, { target: { value: "opencode" } });
    await waitFor(() => {
      expect(tasksSpy).toHaveBeenCalled();
    });
    const clearBtn = screen.getByRole("button", { name: "清除筛选" });
    fireEvent.click(clearBtn);
    expect(await screen.findByText(/共 53 条/)).toBeInTheDocument();
    expect(detailReads).toBeGreaterThanOrEqual(2);
    await act(async () => { releaseDetail(); });
    expect(screen.getByText(/共 53 条（当前展示 50 条）/)).toBeInTheDocument();
    expect(screen.getByText(/Persisted result preview for task-hist-0000/)).toBeInTheDocument();
  });

  it("12 & 13: shows large-deletion warning on canvas, pauses retry on ambiguous/missing selection with actionable reselect, and shows reanchored preview after save flush", async () => {
    const docText = "<!-- pf:sec=sec-1 -->\n# 1. Intro\n\nWe test Alpha now.\n";
    setupCommonMocks(docText);
    const taskOrig = makeTask(10, {
      task_id: "task-sel-orig",
      runner: "codex",
      status: "succeeded",
      warnings: ["异常大段删除提醒：manuscript/paper.md 删减了约 45% 正文。"],
      scope: {
        file_path: "manuscript/paper.md",
        section_id: "sec-1",
        selection: { start: 38, end: 43, selected_text: "Alpha", doc_sha256: "a".repeat(64) },
      },
      worktree_task_id: "task-sel-orig",
    });

    vi.spyOn(api, "tasks").mockResolvedValue({
      ok: true,
      tasks: [taskOrig],
      total: 1,
      has_more: false,
      next_cursor: null,
      instance_id: "inst_local",
      active_instances: [],
      event_cursor: CURSOR,
    });
    vi.spyOn(api, "worktrees").mockResolvedValue({
      ok: true,
      pending_counts: { "task-sel-orig": 1 },
      tasks: [
        {
          task_id: "task-sel-orig",
          branch_name: "pf/worktree/task-sel-orig",
          worktree_path: ".paperflow/worktrees/task-sel-orig",
          base_commit: "1".repeat(40),
          head_commit: null,
          status: "diff_ready",
          target_files: ["manuscript/paper.md"],
          created_at: "2026-01-01T12:00:00Z",
          cleaned_at: null,
        },
      ],
      event_cursor: CURSOR,
    });
    vi.spyOn(api, "worktreeDiff").mockResolvedValue({
      ok: true,
      task_id: "task-sel-orig",
      base_commit: "1".repeat(40),
      current_head_commit: "1".repeat(40),
      current_doc_sha256: "a".repeat(64),
      has_concurrent_user_edits: false,
      warnings: ["异常大段删除提醒：manuscript/paper.md 删减了约 45% 正文。"],
      hunks: [],
      event_cursor: CURSOR,
    });
    vi.spyOn(api, "task").mockResolvedValue({
      ok: true,
      task: taskOrig,
      logs: [],
      worktree: null,
      diff_available: true,
      result_preview: "Candidate preview",
      parent_task: null,
      child_tasks: [],
    });

    const saveSpy = vi.spyOn(api, "saveDocument").mockResolvedValue({
      ok: true,
      file_path: "manuscript/paper.md",
      doc_sha256: "c".repeat(64),
      updated_at: "2026-01-01T12:05:00Z",
      event_cursor: CURSOR,
    });

    let previewCalls = 0;
    vi.spyOn(api, "previewTask").mockImplementation(async () => {
      previewCalls += 1;
      if (previewCalls === 1 || previewCalls === 3) {
        throw new ApiError(
          "ERR_SELECTION_RELOCATE_REQUIRED",
          "当前文件存在 2 处相同选区，无法自动唯一重定位。",
          "请回到文稿重新划选后再试。",
          409,
        );
      }
      const res: { ok: true } & TaskPreview = {
        ok: true,
        preview_sha256: "f".repeat(64),
        runner: "claude_code",
        receiver: "claude.exe",
        mode: "exec",
        model: null,
        target_files: ["manuscript/paper.md"],
        target_section: "sec-1",
        doc_sha256: "c".repeat(64),
        boundary: "cli_input",
        prompt: "Updated prompt with reanchored Alpha",
        selected: { refs: [], figures: [], tables: [] },
        references: [],
        tables: [],
        figures: [],
        automatic: [],
        recommendations: [],
        omitted: [],
        scope: taskOrig.scope,
        policy: {},
        outline: true,
        selection: [48, 53],
        prior_sections: 0,
        tail_limit: 300,
        terms_limit: 24,
        reanchored: true,
        relocation_status: "reanchored",
      };
      return res;
    });

    const draftId = "11111111-1111-1111-1111-111111111111";
    window.localStorage.setItem(
      `paperflow:draft:v1:${CURSOR.workspace_id}:${draftId}`,
      JSON.stringify({
        draft_id: draftId,
        workspace_id: CURSOR.workspace_id,
        file_path: "manuscript/paper.md",
        base_sha256: "a".repeat(64),
        content: "<!-- pf:sec=sec-1 -->\n# 1. Intro\n\nDirty unsaved edit before retry.\n",
        saved_at: "2026-01-01T12:02:00Z",
      }),
    );

    render(
      <TypographyProvider>
        <App />
      </TypographyProvider>,
    );

    // Large-deletion warning visible on canvas!
    expect(await screen.findByText(/待审阅候选中存在大幅删改/)).toBeInTheDocument();

    // Restore local unsaved draft so editor becomes dirty (isDirtyRef = true)
    fireEvent.click(await screen.findByRole("button", { name: /查看与恢复 \(1\)/ }));
    const recDialog = await screen.findByRole("dialog", { name: "本地未保存草稿恢复" });
    fireEvent.click(within(recDialog).getByRole("button", { name: "恢复此草稿" }));

    // Open tasks tab and select taskOrig -> RightInspector AI tab
    fireEvent.click(await screen.findByRole("tab", { name: "任务" }));
    fireEvent.click(await screen.findByText(/Summary for task #10/));

    // Click Retry -> flushes unsaved draft first (saveSpy called), then 1st preview returns ERR_SELECTION_RELOCATE_REQUIRED
    const retryBtn = await screen.findByRole("button", { name: "换 Agent 重试" });
    fireEvent.click(retryBtn);

    const dialog = await screen.findByRole("dialog");
    expect(await within(dialog).findByText(/无法生成外发预览/)).toBeInTheDocument();
    expect(saveSpy).toHaveBeenCalled();
    expect(within(dialog).getByRole("button", { name: "回到文稿重新选区" })).toBeEnabled();

    // Click "重新预览" -> 2nd call succeeds with reanchored=true banner!
    fireEvent.click(within(dialog).getByRole("button", { name: "重新预览" }));
    expect(
      await within(dialog).findByText(/已根据原文与上下文自动重新定位选区/),
    ).toBeInTheDocument();
    expect(within(dialog).getByText("选区 (字符 48..53)")).toBeInTheDocument();
    fireEvent.click(within(dialog).getByRole("button", { name: "取消" }));
    await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
    fireEvent.click(await screen.findByRole("button", { name: "换 Agent 重试" }));
    const again = await screen.findByRole("dialog");
    fireEvent.click(await within(again).findByRole("button", { name: "回到文稿重新选区" }));
    expect(await screen.findByRole("button", { name: "按当前新选区重试" })).toBeDisabled();
    // A legacy task cannot send its old offsets through the normal preview flow.
    taskOrig.scope.selection = { start: 11, end: 16 };
    fireEvent.click(await screen.findByRole("button", { name: "换 Agent 重试" }));
    expect(await screen.findByText(/旧任务缺少选区原文或文稿版本/)).toBeInTheDocument();
    expect(previewCalls).toBe(3);
    expect(screen.queryByRole("dialog")).toBeNull();
  });
});
