import type { ComponentProps } from "react";
import { act, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";

import App from "../App";
import { ApiError, api } from "../api/client";
import type {
  AgentOptionsResponse,
  AgentTask,
  AuditAnnotation,
  DocumentSection,
  DocumentSnapshot,
  EventCursor,
  RebuttalDraftRecord,
  TaskDetailResponse,
  WorkspaceSnapshot,
} from "../api/types";
import { DocumentCanvas } from "../components/workbench/DocumentCanvas";
import { RightInspector } from "../components/workbench/RightInspector";
import { AiAssistantTab } from "../components/workbench/inspector/AiAssistantTab";
import { APPROVED_RUNNERS } from "../lib/agentConfig";
import { TypographyProvider } from "../lib/typography";
import {
  formatAuditErrorMessage,
  formatTaskInstruction,
  formatTaskResultPreview,
  formatTaskSummary,
  skillLabel,
  taskStatusLabel,
} from "../lib/uiText";

const CURSOR: EventCursor = {
  workspace_id: "0123456789abcdef",
  server_epoch: "epoch-p1-2",
  event_id: 4,
};

const EMOJI_REGEX = /[\u{1F300}-\u{1FAFF}\u{2600}-\u{26FF}\u{2700}-\u{27BF}]/u;

afterEach(() => {
  vi.restoreAllMocks();
  window.localStorage.clear();
});

function makeRunnerOption(runner: "codex" | "claude_code") {
  return {
    runner,
    label: runner === "codex" ? "Codex CLI" : "Claude Code CLI",
    kind: "cli" as const,
    discovered: true,
    identity: "verified",
    available: true,
    executable: `${runner}.exe`,
    version: "1.0.0",
    source: "path",
    configured_path: null,
    config_source: "workspace" as const,
    mode: "exec" as const,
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
  };
}

function makeAgentOptions(): AgentOptionsResponse {
  return {
    ok: true,
    agents: [...APPROVED_RUNNERS],
    default_runner: "codex",
    default_model: "gpt-5",
    runner_models: { codex: "gpt-5", claude_code: "claude-sonnet-4" },
    selection: { agent: "codex", runner: "codex", model: "gpt-5", executable: "codex" },
    config: { exists: true, revision: "rev-p1-2", issues: [], hint: "", backup: null },
    runners: APPROVED_RUNNERS.map((runner) => ({
      ...makeRunnerOption(runner === "claude_code" ? "claude_code" : "codex"),
      runner,
      label: runner,
      kind: runner === "openai_compat" ? "api" : "cli",
      executable: runner === "openai_compat" ? null : `${runner}.exe`,
      mode: runner === "openai_compat" ? "http" : "exec",
    })),
    openai_compat: {
      base_url: "https://api.example.com/v1",
      api_key: "***",
      model: "gpt-4o-mini",
      timeout_seconds: 120,
    },
  };
}

function makeWorkspace(): WorkspaceSnapshot {
  return {
    ok: true,
    name: "P1 核验测试工作区",
    path: "D:/p1-2-workspace",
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
        status: "match",
        exists: true,
        path: ".paperflow/outline_baseline.json",
        protected_text_sha256: "abc",
        approved_protected_text_sha256: "abc",
        reason: "",
      },
      error: null,
    },
    warnings: [],
  };
}

function makeDocState(overrides: Partial<DocumentSnapshot> = {}): DocumentSnapshot {
  return {
    ok: true,
    source_mode: "v2_manuscript",
    read_only: false,
    migration_available: false,
    file_path: "manuscript/paper.md",
    files: ["manuscript/paper.md"],
    content: "<!-- pf:sec=sec-intro -->\n## 1. Intro\n\n正文段落用于核验。\n",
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
    ...overrides,
  };
}

function makeCanvasProps(
  overrides: Partial<ComponentProps<typeof DocumentCanvas>> = {},
): ComponentProps<typeof DocumentCanvas> {
  return {
    workspace: makeWorkspace(),
    docState: makeDocState(),
    activeFilePath: "manuscript/paper.md",
    editorMarkdown: "## 1. Intro\n\n正文段落用于核验。\n",
    editorDocKey: "p1-2-doc-1",
    saveStatus: "saved",
    saveError: null,
    conflictDocSha256: null,
    pendingDiffs: [],
    diffBusy: false,
    historyCommits: [],
    onSelectFile: vi.fn(),
    onChangeMarkdown: vi.fn(),
    onSaveNow: vi.fn(),
    onReloadLatest: vi.fn(),
    onForceOverwrite: vi.fn(),
    onMigrateV1ToV2: vi.fn().mockResolvedValue(undefined),
    onSelectionChange: vi.fn(),
    onAcceptHunk: vi.fn().mockResolvedValue(undefined),
    onRejectHunk: vi.fn().mockResolvedValue(undefined),
    onCommentHunk: vi.fn().mockResolvedValue(undefined),
    onUndoCommit: vi.fn().mockResolvedValue(undefined),
    onLoadHistory: vi.fn().mockResolvedValue(undefined),
    sections: [],
    verifiedSections: null,
    selectedSectionId: "sec-intro",
    loading: false,
    loadError: null,
    onSelectSection: vi.fn(),
    onInspectSection: vi.fn(),
    onClickCitation: vi.fn(),
    onRefresh: vi.fn(),
    onOpenSettings: vi.fn(),
    ...overrides,
  };
}

function makeTask(overrides: Partial<AgentTask> = {}): AgentTask {
  return {
    task_id: "task-p12-active-001",
    skill: "draft-section",
    instruction: "帮我把方法章节写得更严谨",
    runner: "claude_code",
    model: "claude-sonnet-4",
    status: "succeeded",
    summary: "已生成候选修改（2 处）。",
    confirmed_model: "claude-sonnet-4-20250514",
    recovery_state: "recovered",
    owner_instance_id: "inst-other",
    scope: {
      file_path: "manuscript/paper.md",
      section_id: "sec-methods",
      effort: "high",
    },
    ref_keys: [],
    metric_table_ids: [],
    worktree_task_id: "wt-1",
    worktree_status: "diff_ready",
    parent_task_id: "task-p12-parent-9988",
    permission_prompt: null,
    error: null,
    created_at: "2026-12-20T09:00:00Z",
    finished_at: "2026-12-20T09:01:00Z",
    ...overrides,
  };
}

function makeAuditTask(overrides: Partial<AgentTask> = {}): AgentTask {
  return makeTask({
    task_id: "task-audit-p12",
    skill: "fact-check",
    instruction: "Run async fact_check verification",
    runner: "codex",
    model: null,
    status: "queued",
    scope: { file_path: "manuscript/paper.md", section_id: "sec-intro" },
    parent_task_id: null,
    worktree_task_id: null,
    worktree_status: null,
    ...overrides,
  });
}

function makeAiAssistantTabProps(
  overrides: Partial<ComponentProps<typeof AiAssistantTab>> = {},
): ComponentProps<typeof AiAssistantTab> {
  return {
    legacySection: null,
    selectedIndex: 0,
    isV2Doc: true,
    activeAgentTask: null,
    taskDetail: null,
    currentInstanceId: "inst-current",
    editorSelection: null,
    activeFilePath: "manuscript/paper.md",
    taskLogs: {},
    taskTokens: {},
    taskSseConnected: false,
    runnerOptions: [makeRunnerOption("codex"), makeRunnerOption("claude_code")],
    agentOptions: null,
    submitError: null,
    selectedSection: null,
    onPublished: vi.fn().mockResolvedValue(undefined),
    onOpenSettings: vi.fn(),
    onAbortTask: vi.fn().mockResolvedValue(undefined),
    onRetryTask: vi.fn().mockResolvedValue(undefined),
    onOpenDiffForTask: vi.fn(),
    onJumpToManuscript: vi.fn(),
    onQuickStartPrompt: vi.fn(),
    ...overrides,
  };
}

function deferred<T>() {
  let resolve!: (value: T) => void;
  let reject!: (reason?: unknown) => void;
  const promise = new Promise<T>((res, rej) => {
    resolve = res;
    reject = rej;
  });
  return { promise, resolve, reject };
}

function mockBaseAppApis(
  docText: string,
  auditItems: AuditAnnotation[] = [],
  docFactory?: (filePath?: string | null) => DocumentSnapshot,
  workspaceFactory?: () => WorkspaceSnapshot,
) {
  vi.spyOn(api, "workspace").mockImplementation(async () =>
    workspaceFactory ? workspaceFactory() : makeWorkspace(),
  );
  vi.spyOn(api, "slots").mockResolvedValue({
    ok: true,
    outline_status: "ok",
    outline_error: null,
    slots: [],
  });
  vi.spyOn(api, "document").mockImplementation(async (filePath?: string | null) =>
    docFactory
      ? docFactory(filePath)
      : makeDocState({
          content: docText,
          sections: [
            {
              section_id: "sec-intro",
              title: "1. Intro",
              file_path: "manuscript/paper.md",
              level: 1,
              start_line: 1,
              end_line: 4,
            },
          ],
        }),
  );
  vi.spyOn(api, "documentHistory").mockResolvedValue({ ok: true, commits: [] });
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
  const counts = { verified: 0, warning: 0, mismatch: 0, risk: 0 };
  for (const item of auditItems) counts[item.status] += 1;
  vi.spyOn(api, "auditAnnotations").mockResolvedValue({
    ok: true,
    annotations: auditItems,
    counts,
    event_cursor: CURSOR,
  });
  vi.spyOn(api, "annotations").mockResolvedValue({
    ok: true,
    annotations: [],
    event_cursor: CURSOR,
  });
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
    revision: "rev-p1-2",
    issues: [],
    hint: "",
    backup: null,
  });
  vi.spyOn(api, "rebuttalRounds").mockResolvedValue({ rounds: [] });
  vi.spyOn(api, "health").mockResolvedValue({
    ok: true,
    version: "0.3.3",
    workspace: "D:/p1-2-workspace",
    uptime_seconds: 1,
    degraded: false,
    warnings: [],
    mode: "workbench",
    capabilities: {},
  });
}

describe("P1.2 AI inspector denoising", () => {
  it("maps agent skills and task statuses to writer-facing Chinese labels", () => {
    expect(skillLabel("draft-section")).toBe("起草章节");
    expect(skillLabel("polish")).toBe("学术润色");
    expect(skillLabel("fact-check")).toBe("核验引用");
    expect(skillLabel("reviewer-attack")).toBe("审稿风险分析");
    expect(skillLabel("sync-metrics")).toBe("同步实验表");
    expect(skillLabel("rebuttal-draft")).toBe("起草审稿回复");
    expect(skillLabel("custom")).toBe("自定义写作");
    expect(skillLabel("unknown-skill")).toBe("写作任务");

    expect(taskStatusLabel("succeeded")).toBe("已完成");
    expect(taskStatusLabel("failed")).toBe("未完成");
    expect(taskStatusLabel("aborted")).toBe("已中止");
    expect(taskStatusLabel("queued")).toBe("排队中");
    expect(taskStatusLabel("running")).toBe("运行中");
    expect(taskStatusLabel("waiting_permission")).toBe("等待权限确认");
    expect(taskStatusLabel("unknown-status")).toBe("状态未知");
  });

  it("collapses logs by default, hides raw enums in the main view, and moves troubleshooting data into a folded disclosure", () => {
    const childSucceeded = makeTask({
      task_id: "task-p12-child-a",
      status: "succeeded",
      parent_task_id: "task-p12-active-001",
    });
    const childRunning = makeTask({
      task_id: "task-p12-child-b",
      status: "running",
      parent_task_id: "task-p12-active-001",
    });
    const activeTask = makeTask();
    const taskDetail: TaskDetailResponse = {
      ok: true,
      task: activeTask,
      logs: [],
      worktree: null,
      diff_available: true,
      child_tasks: [childSucceeded, childRunning],
    };
    const logs = ["step one started", "step two finished"];
    const onSelectTaskById = vi.fn();
    const onOpenDiffForTask = vi.fn();
    const onQuickStartPrompt = vi.fn();
    const docSections: DocumentSection[] = [
      {
        section_id: "sec-methods",
        title: "方法与实验设计",
        file_path: "manuscript/paper.md",
        level: 2,
        start_line: 1,
        end_line: 5,
      },
    ];
    const baseProps = {
      legacySection: null,
      selectedIndex: 0,
      isV2Doc: true,
      activeAgentTask: activeTask,
      taskDetail,
      currentInstanceId: "inst-current",
      editorSelection: null,
      activeFilePath: "manuscript/paper.md",
      taskLogs: { [activeTask.task_id]: logs },
      taskTokens: {},
      taskSseConnected: true,
      runnerOptions: [makeRunnerOption("codex"), makeRunnerOption("claude_code")],
      agentOptions: null,
      submitError: null,
      selectedSection: null,
      docSections,
      onPublished: vi.fn().mockResolvedValue(undefined),
      onOpenSettings: vi.fn(),
      onAbortTask: vi.fn().mockResolvedValue(undefined),
      onRetryTask: vi.fn().mockResolvedValue(undefined),
      onOpenDiffForTask,
      onSelectTaskById,
      onJumpToManuscript: vi.fn(),
      onQuickStartPrompt,
    };

    const { container, rerender } = render(<AiAssistantTab {...baseProps} />);

    // Main card uses writer-facing skill, scope, status, and child retry labels.
    expect(screen.getByText("起草章节 · 方法与实验设计")).toBeInTheDocument();
    expect(screen.getByText("已完成")).toBeInTheDocument();
    expect(screen.getByText("已生成候选修改（2 处）。")).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "进入 Diff 审阅" })).toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: "进入 Diff 审阅" }));
    expect(onOpenDiffForTask).toHaveBeenCalledWith(activeTask.task_id);

    expect(screen.getByRole("button", { name: "最近重试 · 已完成" })).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: /第 \d+ 次重试/ })).not.toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: "较早重试 · 运行中" }));
    expect(onSelectTaskById).toHaveBeenCalledWith(childRunning.task_id);

    // Raw technical identifiers, enums, and confirmation metadata are absent from the main view.
    expect(screen.queryByText(/\/draft-section/)).not.toBeInTheDocument();
    expect(screen.queryByText(/succeeded/)).not.toBeInTheDocument();
    expect(screen.queryByText(/claude_code/)).not.toBeInTheDocument();
    expect(screen.queryByText("确认型号")).not.toBeInTheDocument();
    expect(screen.queryByText(/请求强度/)).not.toBeInTheDocument();
    expect(screen.queryByText(/task-p12-active/)).not.toBeInTheDocument();
    expect(screen.queryByText(/sec-methods/)).not.toBeInTheDocument();
    expect(screen.queryByText(/已由服务原子恢复/)).not.toBeInTheDocument();
    expect(screen.queryByText(/由其他活跃实例运行中/)).not.toBeInTheDocument();
    expect(screen.queryByText(/重试自 task-p12/)).not.toBeInTheDocument();

    // Run logs are folded by default while keeping connection state and line count visible.
    const logToggle = screen.getByRole("button", { name: /运行日志/ });
    expect(logToggle).toHaveAttribute("aria-expanded", "false");
    expect(within(logToggle).getByText("实时已连接")).toBeInTheDocument();
    expect(within(logToggle).getByText("· 2 行")).toBeInTheDocument();
    expect(screen.queryByText(/step one started/)).not.toBeInTheDocument();
    fireEvent.click(logToggle);
    expect(logToggle).toHaveAttribute("aria-expanded", "true");
    expect(screen.getByText(/step one started/)).toBeInTheDocument();
    fireEvent.click(logToggle);
    expect(logToggle).toHaveAttribute("aria-expanded", "false");
    expect(screen.queryByText(/step one started/)).not.toBeInTheDocument();

    // Technical details stay folded until explicitly requested.
    const techToggle = screen.getByRole("button", { name: /技术详情（排障用）/ });
    expect(techToggle).toHaveAttribute("aria-expanded", "false");
    expect(screen.queryByText("任务 ID")).not.toBeInTheDocument();
    fireEvent.click(techToggle);
    expect(techToggle).toHaveAttribute("aria-expanded", "true");
    expect(screen.getByText("task-p12-active-001")).toBeInTheDocument();
    expect(screen.getByText("/draft-section")).toBeInTheDocument();
    expect(screen.getByText("sec-methods", { exact: false })).toBeInTheDocument();
    expect(screen.getByText("claude_code")).toBeInTheDocument();
    expect(screen.getByText("claude-sonnet-4")).toBeInTheDocument();
    expect(screen.getByText("high")).toBeInTheDocument();
    expect(screen.getByText("claude-sonnet-4-20250514")).toBeInTheDocument();
    expect(screen.getByText("succeeded")).toBeInTheDocument();
    expect(screen.getByText(/已由服务原子恢复/)).toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: /重试自 task-p12/ }));
    expect(onSelectTaskById).toHaveBeenCalledWith("task-p12-parent-9988");
    fireEvent.click(techToggle);
    expect(techToggle).toHaveAttribute("aria-expanded", "false");

    // Switching tasks resets both disclosures to folded and shows honest waiting state without raw IDs.
    fireEvent.click(logToggle);
    fireEvent.click(techToggle);
    const nextTask = makeTask({
      task_id: "task-p12-next-002",
      status: "running",
      scope: { file_path: "manuscript/paper.md", section_id: "sec-fallback-xyz" },
      parent_task_id: null,
      recovery_state: "none",
    });
    rerender(
      <AiAssistantTab
        {...baseProps}
        activeAgentTask={nextTask}
        taskDetail={{ ok: true, task: nextTask, logs: [], child_tasks: [] }}
        taskLogs={{}}
        taskSseConnected={true}
        docSections={[]}
      />,
    );
    expect(screen.getByText("起草章节 · 指定章节")).toBeInTheDocument();
    expect(screen.getByText("运行中")).toBeInTheDocument();
    expect(screen.queryByText(/sec-fallback-xyz/)).not.toBeInTheDocument();
    const resetLogToggle = screen.getByRole("button", { name: /运行日志/ });
    const resetTechToggle = screen.getByRole("button", { name: /技术详情（排障用）/ });
    expect(resetLogToggle).toHaveAttribute("aria-expanded", "false");
    expect(resetTechToggle).toHaveAttribute("aria-expanded", "false");
    expect(within(resetLogToggle).getByText("等待输出")).toBeInTheDocument();
    fireEvent.click(resetLogToggle);
    expect(screen.getByText("已连接事件流，等待输出…")).toBeInTheDocument();
    fireEvent.click(resetTechToggle);
    expect(resetTechToggle).toHaveAttribute("aria-expanded", "true");
    expect(screen.getByText(/由其他活跃实例运行中/)).toBeInTheDocument();
    expect(screen.getByText("inst-other", { exact: false })).toBeInTheDocument();
    expect(screen.getByText("running", { exact: false })).toBeInTheDocument();

    expect(container.querySelectorAll("[style]")).toHaveLength(0);
    expect(container.textContent ?? "").not.toMatch(EMOJI_REGEX);
  });

  it("uses writer-facing quick start labels while preserving the prefilled prompts", () => {
    const onQuickStartPrompt = vi.fn();
    render(
      <AiAssistantTab
        legacySection={null}
        selectedIndex={0}
        isV2Doc={true}
        activeAgentTask={null}
        taskLogs={{}}
        taskTokens={{}}
        taskSseConnected={false}
        runnerOptions={[makeRunnerOption("codex")]}
        agentOptions={null}
        submitError={null}
        selectedSection={null}
        onPublished={vi.fn().mockResolvedValue(undefined)}
        onOpenSettings={vi.fn()}
        onAbortTask={vi.fn().mockResolvedValue(undefined)}
        onOpenDiffForTask={vi.fn()}
        onQuickStartPrompt={onQuickStartPrompt}
      />,
    );

    expect(screen.queryByRole("button", { name: "/draft-section" })).not.toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "/custom" })).not.toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: "起草当前章节" }));
    expect(onQuickStartPrompt).toHaveBeenCalledWith(
      "draft-section",
      "/draft-section 结合关联文献与前文语境连贯起草本节",
    );
    fireEvent.click(screen.getByRole("button", { name: "润色并强化论证" }));
    expect(onQuickStartPrompt).toHaveBeenCalledWith(
      "custom",
      "/custom 精炼语言表达并强化方法论证逻辑",
    );
  });
});

describe("P1.2 non-blocking audit flow", () => {
  it("surfaces a rejected header audit on the canvas with retry, evidence jump, and dismiss actions", async () => {
    const onRunAudit = vi
      .fn()
      .mockRejectedValueOnce(
        new ApiError("ERR_AUDIT_UNAVAILABLE", "后台核验服务暂时不可达", "请稍后重试", 503),
      )
      .mockRejectedValueOnce(
        new ApiError("ERR_AUDIT_UNAVAILABLE", "后台核验服务暂时不可达", "请稍后重试", 503),
      )
      .mockResolvedValueOnce(undefined);
    const onOpenAuditEvidence = vi.fn();

    const { container } = render(
      <TypographyProvider>
        <DocumentCanvas
          {...makeCanvasProps({
            onRunAudit,
            onOpenAuditEvidence,
          })}
        />
      </TypographyProvider>,
    );

    const article = screen.getByRole("article", { name: "论文正文画布" });
    fireEvent.click(within(article).getByRole("button", { name: "核验引用" }));

    const alert = await screen.findByRole("alert", { name: "核验未能启动" });
    expect(alert).toHaveTextContent("核验未能启动，正文编辑与保存不受影响");
    expect(alert).toHaveTextContent("后台核验服务暂时不可达");
    expect(alert).toHaveTextContent("请稍后重试");
    expect(alert).not.toHaveTextContent("ERR_AUDIT_UNAVAILABLE");
    const auditTechToggle = within(alert).getByRole("button", { name: "技术详情" });
    expect(auditTechToggle).toHaveAttribute("aria-expanded", "false");
    fireEvent.click(auditTechToggle);
    expect(auditTechToggle).toHaveAttribute("aria-expanded", "true");
    expect(alert).toHaveTextContent("ERR_AUDIT_UNAVAILABLE");
    expect(within(alert).getByRole("button", { name: "重试核验" })).toBeInTheDocument();
    expect(within(alert).getByRole("button", { name: "打开证据溯源" })).toBeInTheDocument();
    expect(within(alert).getByRole("button", { name: "关闭" })).toBeInTheDocument();
    expect(onRunAudit).toHaveBeenCalledWith("fact_check", "sec-intro");

    // Editing and saving remain available while the non-blocking audit notice is shown.
    expect(within(article).getByLabelText("论文连续正文编辑器")).toBeInTheDocument();

    fireEvent.click(within(alert).getByRole("button", { name: "打开证据溯源" }));
    expect(onOpenAuditEvidence).toHaveBeenCalledTimes(1);
    expect(screen.getByRole("alert", { name: "核验未能启动" })).toBeInTheDocument();

    fireEvent.click(within(alert).getByRole("button", { name: "关闭" }));
    expect(screen.queryByRole("alert", { name: "核验未能启动" })).not.toBeInTheDocument();

    // A rejected audit can be retried without losing the original target.
    fireEvent.click(within(article).getByRole("button", { name: "核验引用" }));
    const retryAlert = await screen.findByRole("alert", { name: "核验未能启动" });
    fireEvent.click(within(retryAlert).getByRole("button", { name: "重试核验" }));
    await waitFor(() => {
      expect(onRunAudit).toHaveBeenCalledTimes(3);
    });
    expect(onRunAudit).toHaveBeenLastCalledWith("fact_check", "sec-intro");
    expect(screen.queryByRole("alert", { name: "核验未能启动" })).not.toBeInTheDocument();
    const successNotice = screen.getByRole("status", { name: "核验已启动" });
    expect(successNotice).toHaveTextContent("后台核验已启动（非阻塞）");
    expect(container.querySelectorAll("[style]")).toHaveLength(0);
  });

  it("surfaces a rejected selection audit from the floating toolbar without an unhandled rejection", async () => {
    const onRunAudit = vi
      .fn()
      .mockRejectedValue(
        new ApiError("ERR_AUDIT_UNAVAILABLE", "后台核验服务暂时不可达", "请稍后重试", 503),
      );

    render(
      <TypographyProvider>
        <DocumentCanvas
          {...makeCanvasProps({
            onRunAudit,
            onOpenAuditEvidence: vi.fn(),
            editorSelection: {
              text: "正文段落",
              sectionId: "sec-intro",
              start: 0,
              end: 4,
            },
          })}
        />
      </TypographyProvider>,
    );

    const toolbar = await screen.findByRole("toolbar", { name: "划词快捷操作" });
    fireEvent.click(within(toolbar).getByText("核验引用"));
    const alert = await screen.findByRole("alert", { name: "核验未能启动" });
    expect(alert).toHaveTextContent("正文编辑与保存不受影响");
    expect(onRunAudit).toHaveBeenCalledWith("fact_check", "sec-intro");
  });

  it("shows a non-blocking audit alert after a repair retry opens evidence and resets whole-document scope", async () => {
    const docText = "<!-- pf:sec=sec-intro -->\n## 1. Intro\n\n正文段落用于核验。\n";
    const auditItem: AuditAnnotation = {
      annotation_id: "aud-p12-1",
      file_path: "manuscript/paper.md",
      section_id: "sec-intro",
      block_id: "manuscript/paper.md:sec-intro:b0",
      doc_sha256: "a".repeat(64),
      evidence_version_key: "b".repeat(64),
      claim_key: "sent_0:claim_0",
      target_text: "正文段落用于核验。",
      context_before: "",
      context_after: "",
      char_start: 0,
      char_end: 8,
      fact_fingerprint: "c".repeat(64),
      recheck_recommended: false,
      kind: "citation",
      status: "verified",
      summary: "核验通过",
      cite_key: null,
      physical_page: null,
      pdf_sha256: null,
      matched_pdf_excerpt: null,
      match_score: null,
      page_image_url: null,
      page_image_cached: false,
      highlight_boxes: [],
      metric_ref: null,
      risk_detail: null,
      created_at: "2026-12-20T09:00:00Z",
      updated_at: "2026-12-20T09:00:00Z",
    };
    mockBaseAppApis(docText, [auditItem]);
    const auditTask = makeTask({
      task_id: "task-audit-p12-1",
      skill: "fact-check",
      instruction: "",
      runner: "codex",
      model: null,
      status: "queued",
      scope: { file_path: "manuscript/paper.md", section_id: "sec-intro" },
      parent_task_id: null,
    });
    const runAuditSpy = vi
      .spyOn(api, "runAudit")
      .mockRejectedValueOnce(
        new ApiError("ERR_AUDIT_UNAVAILABLE", "后台核验服务暂时不可达", "请稍后重试", 503),
      )
      .mockResolvedValue({ ok: true, task: auditTask });

    render(
      <TypographyProvider>
        <App initialOverride={{ rightMode: "collapsed", leftOpen: false }} />
      </TypographyProvider>,
    );

    const article = await screen.findByRole("article", { name: "论文正文画布" });
    await waitFor(() => {
      expect(within(article).getByLabelText("论文连续正文编辑器")).toBeInTheDocument();
    });

    fireEvent.click(within(article).getByRole("button", { name: "核验引用" }));
    const alert = await screen.findByRole("alert", { name: "核验未能启动" });
    expect(alert).toHaveTextContent("核验未能启动，正文编辑与保存不受影响");
    expect(alert).toHaveTextContent("后台核验服务暂时不可达");
    expect(screen.queryByRole("complementary", { name: "证据溯源与 AI 助手" })).not.toBeInTheDocument();

    fireEvent.click(within(alert).getByRole("button", { name: "重试核验" }));
    await waitFor(() => {
      expect(runAuditSpy).toHaveBeenCalledTimes(2);
    });
    expect(runAuditSpy).toHaveBeenLastCalledWith({
      file_path: "manuscript/paper.md",
      section_id: "sec-intro",
      mode: "fact_check",
    });
    const inspector = await screen.findByRole("complementary", { name: "证据溯源与 AI 助手" });
    expect(within(inspector).getByRole("tab", { name: "证据溯源" })).toHaveAttribute(
      "aria-selected",
      "true",
    );
    await waitFor(() => {
      expect(screen.queryByRole("alert", { name: "核验未能启动" })).not.toBeInTheDocument();
      expect(screen.getByText(/非阻塞事实核验 · 1\. Intro/)).toBeInTheDocument();
    });
    expect(screen.getByRole("button", { name: "查看全篇" })).toBeInTheDocument();

    // Enter whole-document scope, then trigger the canvas audit again: it must return to the current section.
    fireEvent.click(screen.getByRole("button", { name: "查看全篇" }));
    expect(screen.getByText(/非阻塞事实核验 · 全文/)).toBeInTheDocument();
    fireEvent.click(within(article).getByRole("button", { name: "核验引用" }));
    await waitFor(() => {
      expect(runAuditSpy).toHaveBeenCalledTimes(3);
    });
    await waitFor(() => {
      expect(screen.getByText(/非阻塞事实核验 · 1\. Intro/)).toBeInTheDocument();
      expect(screen.getByRole("button", { name: "查看全篇" })).toBeInTheDocument();
    });
  });

  it("does not silently return when a dirty document cannot be saved before audit", async () => {
    const docText = "<!-- pf:sec=sec-intro -->\n## 1. Intro\n\n正文段落用于核验。\n";
    mockBaseAppApis(docText);
    const saveSpy = vi
      .spyOn(api, "saveDocument")
      .mockRejectedValue(new ApiError("ERR_SAVE", "无法写入文稿", "请稍后重试保存", 500));
    const runAuditSpy = vi.spyOn(api, "runAudit").mockResolvedValue({
      ok: true,
      task: makeTask({
        task_id: "task-audit-p12-2",
        skill: "fact-check",
        instruction: "",
        runner: "codex",
        model: null,
        status: "queued",
        scope: { file_path: "manuscript/paper.md", section_id: "sec-intro" },
        parent_task_id: null,
      }),
    });
    const draftId = "11111111-1111-4111-8111-111111111111";
    window.localStorage.setItem(
      `paperflow:draft:v1:${CURSOR.workspace_id}:${draftId}`,
      JSON.stringify({
        draft_id: draftId,
        workspace_id: CURSOR.workspace_id,
        file_path: "manuscript/paper.md",
        base_sha256: "a".repeat(64),
        content: "<!-- pf:sec=sec-intro -->\n## 1. Intro\n\n未保存的草稿内容。\n",
        saved_at: "2026-12-20T09:02:00Z",
      }),
    );

    render(
      <TypographyProvider>
        <App initialOverride={{ rightMode: "collapsed", leftOpen: false }} />
      </TypographyProvider>,
    );

    const article = await screen.findByRole("article", { name: "论文正文画布" });
    fireEvent.click(await screen.findByRole("button", { name: /查看与恢复 \(1\)/ }));
    const recDialog = await screen.findByRole("dialog", { name: "本地未保存草稿恢复" });
    fireEvent.click(within(recDialog).getByRole("button", { name: "恢复此草稿" }));

    fireEvent.click(within(article).getByRole("button", { name: "核验引用" }));
    const alert = await screen.findByRole("alert", { name: "核验未能启动" });
    expect(alert).toHaveTextContent("核验未能启动：当前正文尚未保存成功。");
    expect(alert).toHaveTextContent("正文编辑与保存不受影响");
    expect(saveSpy).toHaveBeenCalled();
    expect(runAuditSpy).not.toHaveBeenCalled();
    expect(screen.getByText("文稿保存未完成")).toBeInTheDocument();

    fireEvent.click(within(alert).getByRole("button", { name: "关闭" }));
    expect(screen.queryByRole("alert", { name: "核验未能启动" })).not.toBeInTheDocument();
  });
});

describe("P1.2 round 2 audit retry, race, and identifier regressions", () => {
  it("retries a failed reviewer_attack audit from the right inspector with the exact mode, file, and section", async () => {
    const docText = "<!-- pf:sec=sec-intro -->\n## 1. Intro\n\n正文段落用于核验。\n";
    mockBaseAppApis(docText);
    const runAuditSpy = vi
      .spyOn(api, "runAudit")
      .mockRejectedValueOnce(
        new ApiError("ERR_AUDIT_UNAVAILABLE", "后台核验服务暂时不可达", "请稍后重试", 503),
      )
      .mockResolvedValueOnce({
        ok: true,
        task: makeAuditTask({
          task_id: "task-reviewer-retry",
          skill: "reviewer-attack",
          instruction: "Run async reviewer_attack verification",
        }),
      });

    render(
      <TypographyProvider>
        <App
          initialOverride={{
            leftOpen: false,
            rightMode: "dock",
            rightTab: "evidence",
            selectedSectionId: "sec-intro",
          }}
        />
      </TypographyProvider>,
    );

    const article = await screen.findByRole("article", { name: "论文正文画布" });
    await waitFor(() => {
      expect(within(article).getByLabelText("论文连续正文编辑器")).toBeInTheDocument();
    });
    const inspector = await screen.findByRole("complementary", { name: "证据溯源与 AI 助手" });
    fireEvent.click(within(inspector).getByRole("button", { name: "审稿风险" }));

    const alert = await screen.findByRole("alert", { name: "核验未能启动" });
    expect(runAuditSpy).toHaveBeenCalledTimes(1);
    expect(runAuditSpy).toHaveBeenLastCalledWith({
      file_path: "manuscript/paper.md",
      section_id: "sec-intro",
      mode: "reviewer_attack",
    });

    fireEvent.click(within(alert).getByRole("button", { name: "重试核验" }));
    await waitFor(() => {
      expect(runAuditSpy).toHaveBeenCalledTimes(2);
    });
    expect(runAuditSpy).toHaveBeenLastCalledWith({
      file_path: "manuscript/paper.md",
      section_id: "sec-intro",
      mode: "reviewer_attack",
    });
    await waitFor(() => {
      expect(screen.queryByRole("alert", { name: "核验未能启动" })).not.toBeInTheDocument();
      expect(screen.getByRole("status", { name: "核验已启动" })).toBeInTheDocument();
    });
  });

  it("refuses to submit a mismatched (new file, old section) retry after switching chapter files", async () => {
    const fileA = "manuscript/part-a.md";
    const fileB = "manuscript/part-b.md";
    const contentA = "<!-- pf:sec=sec-a -->\n## Part A\n\nBody A.\n";
    const contentB = "<!-- pf:sec=sec-b -->\n## Part B\n\nBody B.\n";
    const sectionA: DocumentSection = {
      section_id: "sec-a",
      title: "Part A",
      file_path: fileA,
      level: 2,
      start_line: 1,
      end_line: 4,
    };
    const sectionB: DocumentSection = {
      section_id: "sec-b",
      title: "Part B",
      file_path: fileB,
      level: 2,
      start_line: 1,
      end_line: 4,
    };
    mockBaseAppApis("", [], (filePath) => {
      const selected = filePath === fileB ? fileB : fileA;
      return makeDocState({
        file_path: selected,
        files: [fileA, fileB],
        content: selected === fileA ? contentA : contentB,
        sections: [sectionA, sectionB],
        doc_sha256: selected === fileA ? "a".repeat(64) : "b".repeat(64),
      });
    });
    const runAuditSpy = vi
      .spyOn(api, "runAudit")
      .mockRejectedValue(
        new ApiError("ERR_AUDIT_UNAVAILABLE", "后台核验服务暂时不可达", "请稍后重试", 503),
      );

    render(
      <TypographyProvider>
        <App
          initialOverride={{
            leftOpen: false,
            rightMode: "dock",
            rightTab: "evidence",
            selectedSectionId: "sec-a",
          }}
        />
      </TypographyProvider>,
    );

    const article = await screen.findByRole("article", { name: "论文正文画布" });
    await waitFor(() => {
      expect(within(article).getByLabelText("论文连续正文编辑器")).toBeInTheDocument();
    });
    const inspector = await screen.findByRole("complementary", { name: "证据溯源与 AI 助手" });
    fireEvent.click(within(inspector).getByRole("button", { name: "审稿风险" }));
    await screen.findByRole("alert", { name: "核验未能启动" });
    expect(runAuditSpy).toHaveBeenCalledTimes(1);
    expect(runAuditSpy).toHaveBeenLastCalledWith({
      file_path: fileA,
      section_id: "sec-a",
      mode: "reviewer_attack",
    });

    fireEvent.click(within(article).getByRole("button", { name: "part-b.md" }));
    await waitFor(() => {
      expect(within(article).getByRole("button", { name: "part-b.md" })).toHaveAttribute(
        "aria-pressed",
        "true",
      );
    });

    fireEvent.click(within(screen.getByRole("alert", { name: "核验未能启动" })).getByRole("button", {
      name: "重试核验",
    }));
    await waitFor(() => {
      expect(screen.getByRole("alert", { name: "核验未能启动" })).toHaveTextContent(
        "核验目标文稿已切换，未使用旧核验记录重试",
      );
    });
    const changedAlert = screen.getByRole("alert", { name: "核验未能启动" });
    expect(changedAlert).toHaveTextContent("当前文稿重新发起核验");
    expect(within(changedAlert).getByRole("button", { name: "切回原文件" })).toBeInTheDocument();
    expect(within(changedAlert).getByRole("button", { name: "在当前文稿核验" })).toBeInTheDocument();
    expect(runAuditSpy).toHaveBeenCalledTimes(1);
    expect(runAuditSpy).not.toHaveBeenCalledWith(
      expect.objectContaining({ file_path: fileB, section_id: "sec-a" }),
    );
  });

  it("ignores a stale successful audit response without losing its background task registration", async () => {
    const content =
      "<!-- pf:sec=sec-a -->\n## Part A\n\nBody A.\n\n<!-- pf:sec=sec-b -->\n## Part B\n\nBody B.\n";
    const sectionA: DocumentSection = {
      section_id: "sec-a",
      title: "Part A",
      file_path: "manuscript/paper.md",
      level: 2,
      start_line: 1,
      end_line: 4,
    };
    const sectionB: DocumentSection = {
      section_id: "sec-b",
      title: "Part B",
      file_path: "manuscript/paper.md",
      level: 2,
      start_line: 5,
      end_line: 8,
    };
    mockBaseAppApis(content, [], () =>
      makeDocState({
        content,
        files: ["manuscript/paper.md"],
        sections: [sectionA, sectionB],
      }),
    );
    const taskA = makeAuditTask({
      task_id: "taskAAA-race-0001",
      scope: { file_path: "manuscript/paper.md", section_id: "sec-a" },
    });
    const taskB = makeAuditTask({
      task_id: "taskBBB-race-0002",
      scope: { file_path: "manuscript/paper.md", section_id: "sec-b" },
    });
    const pendingA = deferred<{ ok: true; task: AgentTask }>();
    const runAuditSpy = vi.spyOn(api, "runAudit").mockImplementation((body) => {
      if (body.section_id === "sec-a") return pendingA.promise;
      return Promise.resolve({ ok: true, task: taskB });
    });

    render(
      <TypographyProvider>
        <App
          initialOverride={{
            leftOpen: true,
            leftTab: "outline",
            rightMode: "dock",
            rightTab: "evidence",
            selectedSectionId: "sec-a",
          }}
        />
      </TypographyProvider>,
    );

    const article = await screen.findByRole("article", { name: "论文正文画布" });
    await waitFor(() => {
      expect(within(article).getByLabelText("论文连续正文编辑器")).toBeInTheDocument();
    });
    const sidebar = await screen.findByRole("complementary", { name: "大纲与资料侧边栏" });
    const inspector = await screen.findByRole("complementary", { name: "证据溯源与 AI 助手" });
    await waitFor(() => {
      expect(within(inspector).getByText(/非阻塞事实核验 · Part A/)).toBeInTheDocument();
    });
    const partBButton = await within(sidebar).findByRole("button", { name: "2. Part B" });

    fireEvent.click(within(inspector).getByRole("button", { name: "核验引用" }));
    await waitFor(() => expect(runAuditSpy).toHaveBeenCalledTimes(1));
    expect(runAuditSpy).toHaveBeenNthCalledWith(1, {
      file_path: "manuscript/paper.md",
      section_id: "sec-a",
      mode: "fact_check",
    });

    fireEvent.click(partBButton);
    await waitFor(() => {
      expect(within(inspector).getByText(/非阻塞事实核验 · Part B/)).toBeInTheDocument();
    });
    fireEvent.click(within(inspector).getByRole("button", { name: "核验引用" }));
    await waitFor(() => expect(runAuditSpy).toHaveBeenCalledTimes(2));
    await waitFor(() => {
      expect(screen.getByRole("status", { name: "核验已启动" })).toBeInTheDocument();
    });

    await act(async () => {
      pendingA.resolve({ ok: true, task: taskA });
      await pendingA.promise;
    });

    await waitFor(() => {
      expect(within(inspector).getByText(/非阻塞事实核验 · Part B/)).toBeInTheDocument();
      expect(within(inspector).queryByText(/非阻塞事实核验 · Part A/)).not.toBeInTheDocument();
      expect(screen.getByRole("status", { name: "核验已启动" })).toBeInTheDocument();
    });

    fireEvent.click(within(sidebar).getByRole("tab", { name: "任务" }));
    await waitFor(() => {
      expect(within(sidebar).getByText(/\/fact-check · sec-a/)).toBeInTheDocument();
      expect(within(sidebar).getByText(/\/fact-check · sec-b/)).toBeInTheDocument();
    });
    expect(sidebar.textContent).toContain(taskA.task_id.slice(0, 8));
    expect(sidebar.textContent).toContain(taskB.task_id.slice(0, 8));
  });

  it("ignores a stale failed audit response and keeps the newer success notice", async () => {
    const content =
      "<!-- pf:sec=sec-a -->\n## Part A\n\nBody A.\n\n<!-- pf:sec=sec-b -->\n## Part B\n\nBody B.\n";
    const sectionA: DocumentSection = {
      section_id: "sec-a",
      title: "Part A",
      file_path: "manuscript/paper.md",
      level: 2,
      start_line: 1,
      end_line: 4,
    };
    const sectionB: DocumentSection = {
      section_id: "sec-b",
      title: "Part B",
      file_path: "manuscript/paper.md",
      level: 2,
      start_line: 5,
      end_line: 8,
    };
    mockBaseAppApis(content, [], () =>
      makeDocState({
        content,
        files: ["manuscript/paper.md"],
        sections: [sectionA, sectionB],
      }),
    );
    const taskB = makeAuditTask({
      task_id: "taskBBB-race-fail-0002",
      scope: { file_path: "manuscript/paper.md", section_id: "sec-b" },
    });
    const pendingA = deferred<{ ok: true; task: AgentTask }>();
    const runAuditSpy = vi.spyOn(api, "runAudit").mockImplementation((body) => {
      if (body.section_id === "sec-a") return pendingA.promise;
      return Promise.resolve({ ok: true, task: taskB });
    });

    render(
      <TypographyProvider>
        <App
          initialOverride={{
            leftOpen: true,
            leftTab: "outline",
            rightMode: "dock",
            rightTab: "evidence",
            selectedSectionId: "sec-a",
          }}
        />
      </TypographyProvider>,
    );

    const article = await screen.findByRole("article", { name: "论文正文画布" });
    await waitFor(() => {
      expect(within(article).getByLabelText("论文连续正文编辑器")).toBeInTheDocument();
    });
    const sidebar = await screen.findByRole("complementary", { name: "大纲与资料侧边栏" });
    const inspector = await screen.findByRole("complementary", { name: "证据溯源与 AI 助手" });
    await waitFor(() => {
      expect(within(inspector).getByText(/非阻塞事实核验 · Part A/)).toBeInTheDocument();
    });
    const partBButton = await within(sidebar).findByRole("button", { name: "2. Part B" });

    fireEvent.click(within(inspector).getByRole("button", { name: "核验引用" }));
    await waitFor(() => expect(runAuditSpy).toHaveBeenCalledTimes(1));
    fireEvent.click(partBButton);
    await waitFor(() => {
      expect(within(inspector).getByText(/非阻塞事实核验 · Part B/)).toBeInTheDocument();
    });
    fireEvent.click(within(inspector).getByRole("button", { name: "核验引用" }));
    await waitFor(() => expect(runAuditSpy).toHaveBeenCalledTimes(2));
    await waitFor(() => {
      expect(screen.getByRole("status", { name: "核验已启动" })).toBeInTheDocument();
    });

    pendingA.reject(
      new ApiError("ERR_AUDIT_UNAVAILABLE", "后台核验服务暂时不可达", "请稍后重试", 503),
    );
    await act(async () => {
      await new Promise((resolve) => setTimeout(resolve, 0));
    });

    expect(screen.queryByRole("alert", { name: "核验未能启动" })).not.toBeInTheDocument();
    expect(screen.getByRole("status", { name: "核验已启动" })).toBeInTheDocument();
    expect(within(inspector).getByText(/非阻塞事实核验 · Part B/)).toBeInTheDocument();
  });

  it("refuses to retry an old workspace audit after the workspace changes", async () => {
    const docText = "<!-- pf:sec=sec-intro -->\n## 1. Intro\n\n正文段落用于核验。\n";
    let workspacePath = "D:/p1-2-workspace";
    mockBaseAppApis(docText, [], undefined, () => ({
      ...makeWorkspace(),
      path: workspacePath,
      name: workspacePath === "D:/p1-2-workspace" ? "P1 核验测试工作区" : "切换后的工作区",
    }));
    const runAuditSpy = vi
      .spyOn(api, "runAudit")
      .mockRejectedValue(
        new ApiError("ERR_AUDIT_UNAVAILABLE", "后台核验服务暂时不可达", "请稍后重试", 503),
      );

    render(
      <TypographyProvider>
        <App
          initialOverride={{
            leftOpen: false,
            rightMode: "collapsed",
            selectedSectionId: "sec-intro",
          }}
        />
      </TypographyProvider>,
    );

    const article = await screen.findByRole("article", { name: "论文正文画布" });
    await waitFor(() => {
      expect(within(article).getByLabelText("论文连续正文编辑器")).toBeInTheDocument();
    });
    fireEvent.click(within(article).getByRole("button", { name: "核验引用" }));
    await screen.findByRole("alert", { name: "核验未能启动" });
    expect(runAuditSpy).toHaveBeenCalledTimes(1);

    workspacePath = "D:/p1-2-workspace-2";
    fireEvent.click(screen.getByRole("button", { name: "重新读取" }));
    await screen.findByRole("heading", { level: 2, name: "切换后的工作区" });

    fireEvent.click(
      within(screen.getByRole("alert", { name: "核验未能启动" })).getByRole("button", {
        name: "重试核验",
      }),
    );
    await waitFor(() => {
      expect(screen.getByRole("alert", { name: "核验未能启动" })).toHaveTextContent(
        "工作区已切换，请在当前文稿重新发起核验",
      );
    });
    expect(runAuditSpy).toHaveBeenCalledTimes(1);
    expect(
      within(screen.getByRole("alert", { name: "核验未能启动" })).queryByRole("button", {
        name: "重试核验",
      }),
    ).not.toBeInTheDocument();
  });

  it("labels reverse-chronological child retries correctly and keeps troubleshooting metadata in title", () => {
    const activeTask = makeTask({
      task_id: "task-child-parent-001",
      parent_task_id: null,
    });
    const newestChild = makeTask({
      task_id: "task-child-newest-1234",
      status: "succeeded",
      parent_task_id: activeTask.task_id,
      created_at: "2026-12-20T10:05:00Z",
    });
    const olderChild = makeTask({
      task_id: "task-child-older-5678",
      status: "failed",
      parent_task_id: activeTask.task_id,
      created_at: "2026-12-20T09:05:00Z",
    });
    const taskDetail: TaskDetailResponse = {
      ok: true,
      task: activeTask,
      logs: [],
      worktree: null,
      diff_available: false,
      // Backend returns ORDER BY created_at DESC, task_id DESC LIMIT 20 (newest first).
      child_tasks: [newestChild, olderChild],
    };
    const onSelectTaskById = vi.fn();
    render(
      <AiAssistantTab
        {...makeAiAssistantTabProps({
          activeAgentTask: activeTask,
          taskDetail,
          onSelectTaskById,
        })}
      />,
    );

    const newestButton = screen.getByRole("button", { name: "最近重试 · 已完成" });
    const olderButton = screen.getByRole("button", { name: "较早重试 · 未完成" });
    expect(newestButton.getAttribute("title")).toContain(newestChild.task_id);
    expect(newestButton.getAttribute("title")).toContain("succeeded");
    expect(olderButton.getAttribute("title")).toContain(olderChild.created_at);
    expect(screen.queryByRole("button", { name: /第 \d+ 次重试/ })).not.toBeInTheDocument();

    fireEvent.click(olderButton);
    expect(onSelectTaskById).toHaveBeenCalledWith(olderChild.task_id);
    fireEvent.click(newestButton);
    expect(onSelectTaskById).toHaveBeenCalledWith(newestChild.task_id);
  });

  it("uses the neutral 指定章节 fallback in production wiring and hides system identifiers behind technical details", async () => {
    vi.spyOn(api, "rebuttalRounds").mockResolvedValue({ rounds: [] });
    vi.spyOn(api, "rebuttalItems").mockResolvedValue({ items: [] });
    const activeTask = makeTask({
      task_id: "task-hidden-1",
      skill: "rebuttal-draft",
      instruction: "Run async fact_check verification",
      status: "succeeded",
      scope: {
        file_path: "manuscript/paper.md",
        section_id: "sec-history-777",
      },
      parent_task_id: null,
      worktree_task_id: null,
      worktree_status: null,
      summary: "已生成独立审稿回复草稿",
    });
    const draft: RebuttalDraftRecord = {
      draft_id: "draft-hidden-1",
      task_id: activeTask.task_id,
      round_id: null,
      item_id: null,
      mode: "standalone",
      status: "unlinked",
      draft_path: "rebuttal/drafts/task-hidden-1.md",
      content: "独立回复草稿正文，未写回任何审稿条目。",
      content_sha256: "f".repeat(64),
      created_at: "2026-12-20T09:00:00Z",
      updated_at: "2026-12-20T09:00:00Z",
    };
    const taskDetail: TaskDetailResponse = {
      ok: true,
      task: activeTask,
      logs: [],
      worktree: null,
      diff_available: false,
      full_reply: draft.content,
      rebuttal_draft: draft,
    };

    render(
      <RightInspector
        mode="dock"
        onChangeMode={() => {}}
        tab="ai"
        onChangeTab={() => {}}
        evidenceTarget={{ kind: "section" }}
        onChangeEvidenceTarget={() => {}}
        docState={makeDocState({
          content: "<!-- pf:sec=sec-history-777 -->\n## History\n\nBody.\n",
          sections: [
            {
              section_id: "sec-history-777",
              title: "History",
              file_path: "manuscript/paper.md",
              level: 2,
              start_line: 1,
              end_line: 4,
            },
          ],
        })}
        activeFilePath="manuscript/paper.md"
        selectedDocSection={makeDocState().sections[0] ?? null}
        editorSelection={null}
        activeAgentTask={activeTask}
        taskDetail={taskDetail}
        taskLogs={{}}
        onCreateTask={vi.fn().mockResolvedValue(true)}
        onAbortTask={vi.fn().mockResolvedValue(undefined)}
        onNewChatTask={vi.fn()}
        onOpenDiffForTask={vi.fn()}
        selectedSection={null}
        selectedIndex={-1}
        legacySectionId={null}
        references={[]}
        assets={[]}
        prefillPrompt=""
        onUsePrompt={vi.fn()}
        onPublished={vi.fn().mockResolvedValue(undefined)}
        onOpenSettings={vi.fn()}
        onOpenLibrarySettings={vi.fn()}
      />,
    );

    expect(screen.getByText("起草审稿回复 · 指定章节")).toBeInTheDocument();
    expect(screen.queryByText("起草审稿回复 · 当前章节")).not.toBeInTheDocument();
    expect(screen.getByText("后台引用与数值核验")).toBeInTheDocument();
    expect(screen.queryByText("Run async fact_check verification")).not.toBeInTheDocument();
    expect(screen.getByText("持久化完整审稿回复")).toBeInTheDocument();
    expect(screen.getByText("独立草稿（未写回）")).toBeInTheDocument();
    expect(screen.queryByText("rebuttal/drafts/task-hidden-1.md")).not.toBeInTheDocument();
    expect(screen.queryByText(/sec-history-777/)).not.toBeInTheDocument();

    fireEvent.click(screen.getByRole("button", { name: /技术详情（排障用）/ }));
    expect(screen.getByText("Run async fact_check verification")).toBeInTheDocument();
    expect(screen.getByText("rebuttal/drafts/task-hidden-1.md")).toBeInTheDocument();
    expect(screen.getByText(/sec-history-777/)).toBeInTheDocument();
  });

  it("maps known system instructions and sanitizes internal identifiers in audit error copy", () => {
    expect(formatTaskInstruction("Run async fact_check verification")).toBe("后台引用与数值核验");
    expect(formatTaskInstruction("Run async reviewer_attack verification")).toBe(
      "后台审稿风险扫描",
    );
    expect(formatTaskInstruction("作者自己的修改指令")).toBe("作者自己的修改指令");
    const sanitized = formatAuditErrorMessage({
      code: "ERR_OTHER",
      message: "未找到章节 sec_secret_9 与 section_id=sec_other_2",
      hint: "请检查 section_id",
    });
    expect(sanitized).not.toMatch(/sec_secret_9|sec_other_2|section_id/);
  });

  it("does not expose raw section identifiers in canvas audit notices or assistant task errors", async () => {
    const onRunAudit = vi
      .fn()
      .mockRejectedValue(
        new ApiError(
          "ERR_DOC_SECTION_NOT_FOUND",
          "未找到核验目标章节：sec-secret-999",
          "请检查 section_id",
          404,
        ),
      );
    const { unmount } = render(
      <TypographyProvider>
        <DocumentCanvas {...makeCanvasProps({ onRunAudit })} />
      </TypographyProvider>,
    );
    const article = screen.getByRole("article", { name: "论文正文画布" });
    fireEvent.click(within(article).getByRole("button", { name: "核验引用" }));
    const alert = await screen.findByRole("alert", { name: "核验未能启动" });
    expect(alert).toHaveTextContent("未找到要核验的章节");
    expect(alert).not.toHaveTextContent("ERR_DOC_SECTION_NOT_FOUND");
    expect(alert.textContent ?? "").not.toContain("sec-secret-999");
    expect(alert.textContent ?? "").not.toContain("section_id");
    const auditTechToggle = within(alert).getByRole("button", { name: "技术详情" });
    expect(auditTechToggle).toHaveAttribute("aria-expanded", "false");
    fireEvent.click(auditTechToggle);
    expect(auditTechToggle).toHaveAttribute("aria-expanded", "true");
    expect(alert).toHaveTextContent("ERR_DOC_SECTION_NOT_FOUND");
    expect(alert.textContent ?? "").not.toContain("sec-secret-999");
    expect(alert.textContent ?? "").not.toContain("section_id");
    unmount();

    const failedTask = makeAuditTask({
      task_id: "task-error-hidden-1",
      status: "failed",
      scope: { file_path: "manuscript/paper.md", section_id: "sec-task-secret-888" },
      error: {
        error_code: "ERR_DOC_SECTION_NOT_FOUND",
        message: "未找到核验目标章节：sec-task-secret-888",
        hint: "请重新选择章节 section_id=sec-task-secret-888",
      },
    });
    render(
      <AiAssistantTab
        {...makeAiAssistantTabProps({
          activeAgentTask: failedTask,
          taskDetail: { ok: true, task: failedTask, logs: [] },
        })}
      />,
    );
    expect(screen.getByText(/未找到要核验的章节/)).toBeInTheDocument();
    expect(screen.queryByText(/sec-task-secret-888/)).not.toBeInTheDocument();
  });

  it("renders audit failure and success notices outside the overflow-y-auto paper scroll container", async () => {
    const onRunAudit = vi
      .fn()
      .mockRejectedValueOnce(
        new ApiError("ERR_AUDIT_UNAVAILABLE", "后台核验服务暂时不可达", "请稍后重试", 503),
      )
      .mockResolvedValueOnce(undefined);
    const { container } = render(
      <TypographyProvider>
        <DocumentCanvas {...makeCanvasProps({ onRunAudit })} />
      </TypographyProvider>,
    );
    const assertOutsideScrollContainer = (node: HTMLElement) => {
      const scrollContainer = container.querySelector("div.min-h-0.flex-1.overflow-y-auto");
      expect(scrollContainer).not.toBeNull();
      expect(scrollContainer!.contains(node)).toBe(false);
      let ancestor: HTMLElement | null = node.parentElement;
      while (ancestor) {
        expect(ancestor.classList.contains("overflow-y-auto")).toBe(false);
        ancestor = ancestor.parentElement;
      }
      expect(
        node.compareDocumentPosition(scrollContainer!) & Node.DOCUMENT_POSITION_FOLLOWING,
      ).toBeTruthy();
    };
    const article = screen.getByRole("article", { name: "论文正文画布" });
    fireEvent.click(within(article).getByRole("button", { name: "核验引用" }));
    const alert = await screen.findByRole("alert", { name: "核验未能启动" });
    assertOutsideScrollContainer(alert);

    fireEvent.click(within(alert).getByRole("button", { name: "重试核验" }));
    const successNotice = await screen.findByRole("status", { name: "核验已启动" });
    assertOutsideScrollContainer(successNotice);
  });
});

describe("P1.2 round 3 residual regressions", () => {
  it("keeps a late same-workspace file audit out of the new file UI while registering its task", async () => {
    const fileA = "manuscript/part-a.md";
    const fileB = "manuscript/part-b.md";
    const contentA = "<!-- pf:sec=sec-a -->\n## Part A\n\nBody A.\n";
    const contentB = "<!-- pf:sec=sec-b -->\n## Part B\n\nBody B.\n";
    const sectionA: DocumentSection = {
      section_id: "sec-a",
      title: "Part A",
      file_path: fileA,
      level: 2,
      start_line: 1,
      end_line: 4,
    };
    const sectionB: DocumentSection = {
      section_id: "sec-b",
      title: "Part B",
      file_path: fileB,
      level: 2,
      start_line: 1,
      end_line: 4,
    };
    mockBaseAppApis("", [], (filePath) => {
      const selected = filePath === fileB ? fileB : fileA;
      return makeDocState({
        file_path: selected,
        files: [fileA, fileB],
        content: selected === fileA ? contentA : contentB,
        sections: selected === fileA ? [sectionA] : [sectionB],
        doc_sha256: selected === fileA ? "a".repeat(64) : "b".repeat(64),
      });
    });
    const taskA = makeAuditTask({
      task_id: "taskFILE-race-0001",
      scope: { file_path: fileA, section_id: "sec-a" },
    });
    const pendingA = deferred<{ ok: true; task: AgentTask }>();
    const runAuditSpy = vi.spyOn(api, "runAudit").mockReturnValue(pendingA.promise);

    render(
      <TypographyProvider>
        <App
          initialOverride={{
            leftOpen: true,
            leftTab: "outline",
            rightMode: "collapsed",
          }}
        />
      </TypographyProvider>,
    );

    const article = await screen.findByRole("article", { name: "论文正文画布" });
    await waitFor(() => {
      expect(within(article).getByLabelText("论文连续正文编辑器")).toBeInTheDocument();
    });
    const sidebar = await screen.findByRole("complementary", { name: "大纲与资料侧边栏" });

    fireEvent.click(within(article).getByRole("button", { name: "核验引用" }));
    await waitFor(() => expect(runAuditSpy).toHaveBeenCalledTimes(1));
    expect(runAuditSpy).toHaveBeenCalledWith({
      file_path: fileA,
      section_id: "sec-a",
      mode: "fact_check",
    });

    fireEvent.click(within(article).getByRole("button", { name: "part-b.md" }));
    await waitFor(() => {
      expect(within(article).getByRole("button", { name: "part-b.md" })).toHaveAttribute(
        "aria-pressed",
        "true",
      );
    });
    const partBOutline = await within(sidebar).findByRole("button", { name: "1. Part B" });
    expect(partBOutline.closest("div")).toHaveClass("bg-accent-soft");
    expect(runAuditSpy).toHaveBeenCalledTimes(1);

    await act(async () => {
      pendingA.resolve({ ok: true, task: taskA });
      await pendingA.promise;
    });

    // The selected section stays on file B instead of jumping back to file A's section.
    expect(partBOutline.closest("div")).toHaveClass("bg-accent-soft");
    expect(within(article).getByRole("button", { name: "part-b.md" })).toHaveAttribute(
      "aria-pressed",
      "true",
    );
    expect(
      screen.queryByRole("complementary", { name: "证据溯源与 AI 助手" }),
    ).not.toBeInTheDocument();
    expect(screen.queryByRole("status", { name: "核验已启动" })).not.toBeInTheDocument();
    expect(screen.queryByRole("alert", { name: "核验未能启动" })).not.toBeInTheDocument();

    fireEvent.click(within(sidebar).getByRole("tab", { name: "任务" }));
    await waitFor(() => {
      expect(sidebar.textContent).toContain(taskA.task_id.slice(0, 8));
    });
  });

  it("ignores a late failed audit response after switching chapter files", async () => {
    const fileA = "manuscript/part-a.md";
    const fileB = "manuscript/part-b.md";
    const contentA = "<!-- pf:sec=sec-a -->\n## Part A\n\nBody A.\n";
    const contentB = "<!-- pf:sec=sec-b -->\n## Part B\n\nBody B.\n";
    const sectionA: DocumentSection = {
      section_id: "sec-a",
      title: "Part A",
      file_path: fileA,
      level: 2,
      start_line: 1,
      end_line: 4,
    };
    const sectionB: DocumentSection = {
      section_id: "sec-b",
      title: "Part B",
      file_path: fileB,
      level: 2,
      start_line: 1,
      end_line: 4,
    };
    mockBaseAppApis("", [], (filePath) => {
      const selected = filePath === fileB ? fileB : fileA;
      return makeDocState({
        file_path: selected,
        files: [fileA, fileB],
        content: selected === fileA ? contentA : contentB,
        sections: selected === fileA ? [sectionA] : [sectionB],
        doc_sha256: selected === fileA ? "a".repeat(64) : "b".repeat(64),
      });
    });
    const pendingA = deferred<{ ok: true; task: AgentTask }>();
    const runAuditSpy = vi.spyOn(api, "runAudit").mockReturnValue(pendingA.promise);

    render(
      <TypographyProvider>
        <App
          initialOverride={{
            leftOpen: false,
            rightMode: "collapsed",
          }}
        />
      </TypographyProvider>,
    );

    const article = await screen.findByRole("article", { name: "论文正文画布" });
    await waitFor(() => {
      expect(within(article).getByLabelText("论文连续正文编辑器")).toBeInTheDocument();
    });
    fireEvent.click(within(article).getByRole("button", { name: "核验引用" }));
    await waitFor(() => expect(runAuditSpy).toHaveBeenCalledTimes(1));

    fireEvent.click(within(article).getByRole("button", { name: "part-b.md" }));
    await waitFor(() => {
      expect(within(article).getByRole("button", { name: "part-b.md" })).toHaveAttribute(
        "aria-pressed",
        "true",
      );
    });

    pendingA.reject(
      new ApiError("ERR_AUDIT_UNAVAILABLE", "后台核验服务暂时不可达", "请稍后重试", 503),
    );
    await act(async () => {
      await new Promise((resolve) => setTimeout(resolve, 0));
    });

    expect(runAuditSpy).toHaveBeenCalledTimes(1);
    expect(screen.queryByRole("alert", { name: "核验未能启动" })).not.toBeInTheDocument();
    expect(screen.queryByRole("status", { name: "核验已启动" })).not.toBeInTheDocument();
    expect(
      screen.queryByRole("complementary", { name: "证据溯源与 AI 助手" }),
    ).not.toBeInTheDocument();
    expect(within(article).getByRole("button", { name: "part-b.md" })).toHaveAttribute(
      "aria-pressed",
      "true",
    );
  });

  it("does not register a late workspace-A audit task in the switched workspace-B task list", async () => {
    const docText = "<!-- pf:sec=sec-intro -->\n## 1. Intro\n\n正文段落用于核验。\n";
    let workspacePath = "D:/p1-2-workspace";
    mockBaseAppApis(docText, [], undefined, () => ({
      ...makeWorkspace(),
      path: workspacePath,
      name: workspacePath === "D:/p1-2-workspace" ? "P1 核验测试工作区" : "切换后的工作区",
    }));
    const taskB = makeAuditTask({
      task_id: "taskWSB-stable-0002",
      scope: { file_path: "manuscript/paper.md", section_id: "sec-intro" },
    });
    vi.mocked(api.tasks).mockImplementation(async () =>
      workspacePath === "D:/p1-2-workspace"
        ? { ok: true, tasks: [], total: 0, event_cursor: CURSOR }
        : { ok: true, tasks: [taskB], total: 1, event_cursor: CURSOR },
    );
    const taskA = makeAuditTask({
      task_id: "taskWSA-race-0001",
      scope: { file_path: "manuscript/paper.md", section_id: "sec-intro" },
    });
    const pendingA = deferred<{ ok: true; task: AgentTask }>();
    const runAuditSpy = vi.spyOn(api, "runAudit").mockReturnValue(pendingA.promise);

    render(
      <TypographyProvider>
        <App
          initialOverride={{
            leftOpen: true,
            leftTab: "tasks",
            rightMode: "collapsed",
            selectedSectionId: "sec-intro",
          }}
        />
      </TypographyProvider>,
    );

    const article = await screen.findByRole("article", { name: "论文正文画布" });
    await waitFor(() => {
      expect(within(article).getByLabelText("论文连续正文编辑器")).toBeInTheDocument();
    });
    const sidebar = await screen.findByRole("complementary", { name: "大纲与资料侧边栏" });
    fireEvent.click(within(article).getByRole("button", { name: "核验引用" }));
    await waitFor(() => expect(runAuditSpy).toHaveBeenCalledTimes(1));

    workspacePath = "D:/p1-2-workspace-2";
    fireEvent.click(screen.getByRole("button", { name: "重新读取" }));
    await screen.findByRole("heading", { level: 2, name: "切换后的工作区" });
    await waitFor(() => {
      expect(sidebar.textContent).toContain(taskB.task_id.slice(0, 8));
    });

    await act(async () => {
      pendingA.resolve({ ok: true, task: taskA });
      await pendingA.promise;
    });
    await act(async () => {
      await new Promise((resolve) => setTimeout(resolve, 0));
    });

    expect(sidebar.textContent).toContain(taskB.task_id.slice(0, 8));
    expect(sidebar.textContent).not.toContain(taskA.task_id.slice(0, 8));
    expect(
      screen.queryByRole("complementary", { name: "证据溯源与 AI 助手" }),
    ).not.toBeInTheDocument();
    expect(screen.queryByRole("status", { name: "核验已启动" })).not.toBeInTheDocument();
    expect(screen.queryByRole("alert", { name: "核验未能启动" })).not.toBeInTheDocument();
  });

  it("keeps whole-document scope after whole-document audit success and retry", async () => {
    const docText = "<!-- pf:sec=sec-intro -->\n## 1. Intro\n\n正文段落用于核验。\n";
    mockBaseAppApis(docText);
    const wholeTask = makeAuditTask({
      task_id: "task-audit-whole-doc-001",
      scope: { file_path: "manuscript/paper.md", section_id: null },
    });
    const runAuditSpy = vi
      .spyOn(api, "runAudit")
      .mockRejectedValueOnce(
        new ApiError("ERR_AUDIT_UNAVAILABLE", "后台核验服务暂时不可达", "请稍后重试", 503),
      )
      .mockResolvedValue({ ok: true, task: wholeTask });

    render(
      <TypographyProvider>
        <App
          initialOverride={{
            leftOpen: false,
            rightMode: "dock",
            rightTab: "evidence",
            selectedSectionId: "sec-intro",
          }}
        />
      </TypographyProvider>,
    );

    const article = await screen.findByRole("article", { name: "论文正文画布" });
    await waitFor(() => {
      expect(within(article).getByLabelText("论文连续正文编辑器")).toBeInTheDocument();
    });
    const inspector = await screen.findByRole("complementary", { name: "证据溯源与 AI 助手" });
    await waitFor(() => {
      expect(within(inspector).getByText(/非阻塞事实核验 · 1\. Intro/)).toBeInTheDocument();
    });
    fireEvent.click(within(inspector).getByRole("button", { name: "查看全篇" }));
    await waitFor(() => {
      expect(within(inspector).getByText(/非阻塞事实核验 · 全文/)).toBeInTheDocument();
    });

    fireEvent.click(within(inspector).getByRole("button", { name: "核验引用" }));
    await waitFor(() => expect(runAuditSpy).toHaveBeenCalledTimes(1));
    expect(runAuditSpy).toHaveBeenNthCalledWith(1, {
      file_path: "manuscript/paper.md",
      section_id: null,
      mode: "fact_check",
    });

    const alert = await screen.findByRole("alert", { name: "核验未能启动" });
    fireEvent.click(within(alert).getByRole("button", { name: "重试核验" }));
    await waitFor(() => expect(runAuditSpy).toHaveBeenCalledTimes(2));
    expect(runAuditSpy).toHaveBeenNthCalledWith(2, {
      file_path: "manuscript/paper.md",
      section_id: null,
      mode: "fact_check",
    });
    await waitFor(() => {
      expect(screen.queryByRole("alert", { name: "核验未能启动" })).not.toBeInTheDocument();
      expect(screen.getByRole("status", { name: "核验已启动" })).toBeInTheDocument();
      expect(within(inspector).getByText(/非阻塞事实核验 · 全文/)).toBeInTheDocument();
    });
    expect(within(inspector).queryByText(/非阻塞事实核验 · 1\. Intro/)).not.toBeInTheDocument();

    fireEvent.click(within(inspector).getByRole("button", { name: "核验引用" }));
    await waitFor(() => expect(runAuditSpy).toHaveBeenCalledTimes(3));
    expect(runAuditSpy).toHaveBeenNthCalledWith(3, {
      file_path: "manuscript/paper.md",
      section_id: null,
      mode: "fact_check",
    });
    await waitFor(() => {
      expect(within(inspector).getByText(/非阻塞事实核验 · 全文/)).toBeInTheDocument();
    });
  });

  it("hides real backend draft paths in task summary and keeps the raw text in technical details", () => {
    const cases = [
      {
        taskId: "task-summary-standalone-1",
        summary:
          "已生成独立审稿回复草稿（未写回审稿条目），保存位置：rebuttal/drafts/task-summary-standalone-1.md",
        expected: "已生成独立审稿回复草稿（未写回审稿条目）",
        path: "rebuttal/drafts/task-summary-standalone-1.md",
      },
      {
        taskId: "task-summary-linked-2",
        summary:
          "已写回目标审稿条目，完整草稿已保存至：rebuttal/drafts/task-summary-linked-2.md",
        expected: "已写回目标审稿条目，完整草稿已保存",
        path: "rebuttal/drafts/task-summary-linked-2.md",
      },
    ];

    expect(formatTaskSummary(cases[0].summary)).toBe(cases[0].expected);
    expect(formatTaskSummary(cases[1].summary)).toBe(cases[1].expected);
    expect(formatTaskSummary("已生成草稿，保存位置：rebuttal/drafts/generic-id.md")).toBe(
      "已生成草稿",
    );
    expect(
      formatTaskSummary(
        "已生成独立审稿回复草稿（未写回审稿条目），保存位置：rebuttal\\drafts\\task-summary-standalone-win.md",
      ),
    ).toBe("已生成独立审稿回复草稿（未写回审稿条目）");
    expect(
      formatTaskSummary(
        "已写回目标审稿条目，完整草稿已保存至：rebuttal\\drafts\\task-summary-linked-win.md",
      ),
    ).toBe("已写回目标审稿条目，完整草稿已保存");
    expect(formatTaskSummary("已生成草稿，保存位置：rebuttal\\drafts\\generic-win.md")).toBe(
      "已生成草稿",
    );

    for (const item of cases) {
      const task = makeTask({
        task_id: item.taskId,
        skill: "rebuttal-draft",
        status: "succeeded",
        summary: item.summary,
        scope: { file_path: "manuscript/paper.md" },
        worktree_task_id: null,
        worktree_status: null,
        parent_task_id: null,
      });
      const { unmount } = render(
        <AiAssistantTab
          {...makeAiAssistantTabProps({
            activeAgentTask: task,
            taskDetail: null,
          })}
        />,
      );
      expect(screen.getByText(item.expected)).toBeInTheDocument();
      expect(screen.queryByText(item.path)).not.toBeInTheDocument();
      expect(screen.queryByText(item.summary)).not.toBeInTheDocument();

      fireEvent.click(screen.getByRole("button", { name: /技术详情（排障用）/ }));
      expect(screen.getByText("原始摘要")).toBeInTheDocument();
      expect(screen.getByText(item.summary)).toBeInTheDocument();
      expect(screen.getByText(item.summary).textContent).toContain(item.path);
      unmount();
    }
  });
});

describe("P1.2 round 4 residual regressions", () => {
  it("maps system audit summaries and result previews to writer-facing labels", () => {
    expect(formatTaskSummary("已完成非阻塞核验（fact-check）")).toBe(
      "已完成非阻塞核验（核验引用）",
    );
    expect(
      formatTaskSummary(
        "已完成非阻塞核验（reviewer-attack），未确认只读能力，已跳过外部补充分析",
      ),
    ).toBe("已完成非阻塞核验（审稿风险分析），未确认只读能力，已跳过外部补充分析");
    expect(formatTaskSummary("模型回复提到 fact-check 与 reviewer-attack 的原话")).toBe(
      "模型回复提到 fact-check 与 reviewer-attack 的原话",
    );

    expect(formatTaskResultPreview("已完成非阻塞核验（fact-check）")).toBe(
      "已完成非阻塞核验（核验引用）",
    );
    expect(
      formatTaskResultPreview(
        "已完成非阻塞核验（reviewer-attack），未确认只读能力，已跳过外部补充分析",
      ),
    ).toBe("已完成非阻塞核验（审稿风险分析），未确认只读能力，已跳过外部补充分析");
    expect(formatTaskResultPreview("这是一段普通模型回复预览，提到 fact-check 也不改写。")).toBe(
      "这是一段普通模型回复预览，提到 fact-check 也不改写。",
    );
  });

  it("keeps ordinary model replies that resemble audit summaries verbatim", () => {
    const firstReply = "已完成非阻塞核验（double-blind），两名评审意见一致。";
    const secondReply = "已完成非阻塞核验（fact-check），并建议补充对照组实验。";
    for (const reply of [firstReply, secondReply]) {
      expect(formatTaskSummary(reply)).toBe(reply);
      expect(formatTaskResultPreview(reply)).toBe(reply);
    }

    const task = makeAuditTask({
      task_id: "task-lookalike-summary-001",
      skill: "fact-check",
      status: "succeeded",
      summary: firstReply,
    });
    render(
      <AiAssistantTab
        {...makeAiAssistantTabProps({
          activeAgentTask: task,
          taskDetail: {
            ok: true,
            task,
            logs: [],
            worktree: null,
            diff_available: false,
            result_preview: secondReply,
          },
        })}
      />,
    );
    expect(screen.getByText(firstReply)).toBeInTheDocument();
    expect(screen.getByText(secondReply)).toBeInTheDocument();
  });

  it("preserves ordinary model summaries that mention 保存位置 or 已保存至", () => {
    const firstReply = "已完成非阻塞核验（fact-check），保存位置：未说明。";
    const secondReply = "模型补充说明，保存位置：附录 B，已保存至：实验日志表。";
    expect(formatTaskSummary(firstReply)).toBe(firstReply);
    expect(formatTaskSummary(secondReply)).toBe(secondReply);
  });

  it("hides audit enums from the main assistant view while keeping raw result previews in technical details", () => {
    const auditTask = makeAuditTask({
      task_id: "task-audit-preview-001",
      skill: "reviewer-attack",
      instruction: "Run async reviewer_attack verification",
      status: "succeeded",
      summary:
        "已完成非阻塞核验（reviewer-attack），未确认只读能力，已跳过外部补充分析",
      scope: { file_path: "manuscript/paper.md", section_id: "sec-intro" },
    });
    const taskDetail: TaskDetailResponse = {
      ok: true,
      task: auditTask,
      logs: [],
      worktree: null,
      diff_available: false,
      result_preview: "已完成非阻塞核验（fact-check）",
    };

    const { unmount } = render(
      <AiAssistantTab
        {...makeAiAssistantTabProps({
          activeAgentTask: auditTask,
          taskDetail,
        })}
      />,
    );

    expect(
      screen.getByText("已完成非阻塞核验（审稿风险分析），未确认只读能力，已跳过外部补充分析"),
    ).toBeInTheDocument();
    expect(screen.getByText("已完成非阻塞核验（核验引用）")).toBeInTheDocument();
    expect(screen.queryByText(/reviewer-attack/)).not.toBeInTheDocument();
    expect(screen.queryByText(/fact-check/)).not.toBeInTheDocument();

    fireEvent.click(screen.getByRole("button", { name: /技术详情（排障用）/ }));
    expect(screen.getByText("原始结果预览")).toBeInTheDocument();
    expect(screen.getByText("已完成非阻塞核验（fact-check）")).toBeInTheDocument();
    expect(
      screen.getByText(
        "已完成非阻塞核验（reviewer-attack），未确认只读能力，已跳过外部补充分析",
      ),
    ).toBeInTheDocument();
    unmount();

    const chatTask = makeTask({
      task_id: "task-chat-preview-001",
      status: "succeeded",
      summary: "已生成候选修改（2 处）。",
      scope: { file_path: "manuscript/paper.md", section_id: "sec-intro" },
      parent_task_id: null,
      worktree_task_id: null,
      worktree_status: null,
    });
    render(
      <AiAssistantTab
        {...makeAiAssistantTabProps({
          activeAgentTask: chatTask,
          taskDetail: {
            ok: true,
            task: chatTask,
            logs: [],
            result_preview: "普通模型回复预览：保留 fact-check 原话。",
          },
        })}
      />,
    );
    expect(screen.getByText("普通模型回复预览：保留 fact-check 原话。")).toBeInTheDocument();
    expect(screen.queryByText("原始结果预览")).not.toBeInTheDocument();
  });

  it("never resolves prototype keys in writer-facing lookup maps", () => {
    expect(formatTaskInstruction("__proto__")).toBe("__proto__");
    expect(formatTaskInstruction("constructor")).toBe("constructor");
    expect(formatTaskInstruction("toString")).toBe("toString");
    expect(skillLabel("__proto__")).toBe("写作任务");
    expect(skillLabel("constructor")).toBe("写作任务");
    expect(taskStatusLabel("constructor")).toBe("状态未知");
    expect(taskStatusLabel("toString")).toBe("状态未知");

    const protoErrorMessage = formatAuditErrorMessage({
      code: "__proto__",
      message: "失败原因",
    });
    expect(typeof protoErrorMessage).toBe("string");
    expect(protoErrorMessage).toBe("失败原因");
    const constructorErrorMessage = formatAuditErrorMessage({
      code: "constructor",
      message: "另一失败原因",
    });
    expect(typeof constructorErrorMessage).toBe("string");
    expect(constructorErrorMessage).toBe("另一失败原因");
  });

  it("renders a __proto__ custom instruction verbatim without crashing", () => {
    const protoTask = makeTask({
      task_id: "task-proto-instruction-001",
      skill: "custom",
      instruction: "__proto__",
      status: "succeeded",
      summary: "已生成候选修改（1 处）。",
      scope: { file_path: "manuscript/paper.md", section_id: "sec-intro" },
      parent_task_id: null,
      worktree_task_id: null,
      worktree_status: null,
    });
    render(
      <AiAssistantTab
        {...makeAiAssistantTabProps({ activeAgentTask: protoTask })}
      />,
    );
    expect(screen.getByText("__proto__")).toBeInTheDocument();
  });
});
