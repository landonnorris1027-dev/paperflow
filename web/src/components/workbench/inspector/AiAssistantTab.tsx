import { useEffect, useState } from "react";
import {
  AlertTriangle,
  ChevronDown,
  ChevronRight,
  FileText,
  OctagonX,
  RotateCcw,
  Sparkles,
} from "lucide-react";

import { api, toApiError, type ApiError } from "../../../api/client";
import type {
  AgentOptionsResponse,
  AgentPermissionChoice,
  AgentRunnerKind,
  AgentRunnerOption,
  AgentSkill,
  AgentTask,
  DocumentSection,
  RebuttalItem,
  RebuttalRound,
  SlotRow,
  TaskDetailResponse,
  TaskRetryRequest,
} from "../../../api/types";
import { isRunnerAvailable, runnerAvailabilityTag } from "../../../lib/agentConfig";
import {
  formatAuditErrorMessage,
  formatTaskInstruction,
  formatTaskResultPreview,
  formatTaskSummary,
  sanitizeWriterMessage,
  sectionTitle,
  skillLabel,
  taskStatusLabel,
} from "../../../lib/uiText";
import { Badge } from "../../Badge";
import { ExpandPanel } from "../../ExpandPanel";
import { ErrorBanner } from "../../Feedback";
import { Button } from "../../ui/button";
import { Select } from "../../ui/select";
import { StatusDot } from "../../ui/status-dot";
import type { EditorSelectionInfo } from "../TiptapDocumentEditor";
import { RUNNER_DISPLAY_LABELS } from "./types";

export function AiAssistantTab({
  legacySection,
  selectedIndex,
  isV2Doc,
  activeAgentTask,
  taskDetail = null,
  currentInstanceId = null,
  editorSelection = null,
  activeFilePath = null,
  taskLogs,
  taskTokens,
  taskSseConnected,
  runnerOptions,
  agentOptions,
  submitError,
  selectedSection,
  docSections = [],
  onPublished,
  onOpenSettings,
  onAbortTask,
  onRetryTask,
  onOpenDiffForTask,
  onSelectTaskById,
  onJumpToManuscript,
  onReplyPermission,
  onQuickStartPrompt,
  onRebuttalAssigned,
}: {
  legacySection: SlotRow | null;
  selectedIndex: number;
  isV2Doc: boolean;
  activeAgentTask: AgentTask | null;
  taskDetail?: TaskDetailResponse | null;
  currentInstanceId?: string | null;
  editorSelection?: EditorSelectionInfo | null;
  activeFilePath?: string | null;
  taskLogs: Record<string, string[]>;
  taskTokens: Record<string, string>;
  taskSseConnected: boolean;
  runnerOptions: AgentRunnerOption[];
  agentOptions: AgentOptionsResponse | null;
  submitError: ApiError | null;
  selectedSection: SlotRow | null;
  docSections?: Pick<DocumentSection, "section_id" | "title">[];
  onPublished: (sectionId: string) => Promise<void>;
  onOpenSettings: () => void;
  onAbortTask: (taskId: string) => Promise<void>;
  onRetryTask?: (taskId: string, body: TaskRetryRequest) => Promise<void>;
  onOpenDiffForTask: (taskId: string) => void;
  onSelectTaskById?: (taskId: string) => void;
  onJumpToManuscript?: (filePath?: string | null) => void;
  onReplyPermission?: (
    taskId: string,
    requestId: string,
    decision: AgentPermissionChoice,
  ) => Promise<void>;
  onQuickStartPrompt: (skill: AgentSkill, text: string) => void;
  onRebuttalAssigned?: () => void;
}) {
  const [retryRunner, setRetryRunner] = useState<AgentRunnerKind>("claude_code");
  const [retryModel, setRetryModel] = useState<string>("");
  const [retrying, setRetrying] = useState(false);
  const [retryError, setRetryError] = useState<ApiError | null>(null);
  const [aborting, setAborting] = useState(false);
  const [permBusy, setPermBusy] = useState(false);
  const [assignRounds, setAssignRounds] = useState<RebuttalRound[]>([]);
  const [assignItems, setAssignItems] = useState<RebuttalItem[]>([]);
  const [assignRoundId, setAssignRoundId] = useState("");
  const [assignItemId, setAssignItemId] = useState("");
  const [assignMode, setAssignMode] = useState<"replace" | "append">("replace");
  const [assigning, setAssigning] = useState(false);
  const [assignNotice, setAssignNotice] = useState<string | null>(null);
  const [assignError, setAssignError] = useState<ApiError | null>(null);
  const [logsExpanded, setLogsExpanded] = useState(false);
  const [techExpanded, setTechExpanded] = useState(false);

  useEffect(() => {
    setLogsExpanded(false);
    setTechExpanded(false);
  }, [activeAgentTask?.task_id]);

  useEffect(() => {
    if (!activeAgentTask) return;
    const alt =
      runnerOptions.find((opt) => opt.runner !== activeAgentTask.runner && opt.available)?.runner ??
      runnerOptions.find((opt) => opt.runner !== activeAgentTask.runner)?.runner ??
      activeAgentTask.runner;
    setRetryRunner(alt);
    setRetryModel(agentOptions?.runner_models?.[alt] ?? "");
    setRetryError(null);
    setAssignNotice(null);
    setAssignError(null);
  }, [activeAgentTask?.task_id]);

  const activeDraft = taskDetail?.rebuttal_draft ?? null;
  const canAssignDraft =
    Boolean(activeDraft && (activeDraft.status === "unlinked" || activeDraft.status === "conflict_preserved"));

  useEffect(() => {
    if (!canAssignDraft) return;
    let cancelled = false;
    void api
      .rebuttalRounds()
      .then((res) => {
        if (cancelled) return;
        setAssignRounds(res.rounds);
        const preferred =
          activeDraft?.round_id && res.rounds.some((r) => r.round_id === activeDraft.round_id)
            ? activeDraft.round_id
            : res.rounds[0]?.round_id ?? "";
        setAssignRoundId(preferred);
      })
      .catch(() => {
        if (!cancelled) setAssignRounds([]);
      });
    return () => {
      cancelled = true;
    };
  }, [canAssignDraft, activeDraft?.round_id, activeDraft?.draft_id]);

  useEffect(() => {
    if (!canAssignDraft || !assignRoundId) {
      setAssignItems([]);
      setAssignItemId("");
      return;
    }
    let cancelled = false;
    void api
      .rebuttalItems(assignRoundId)
      .then((res) => {
        if (cancelled) return;
        setAssignItems(res.items);
        const preferred =
          activeDraft?.item_id && res.items.some((it) => it.item_id === activeDraft.item_id)
            ? activeDraft.item_id
            : res.items[0]?.item_id ?? "";
        setAssignItemId(preferred);
      })
      .catch(() => {
        if (!cancelled) {
          setAssignItems([]);
          setAssignItemId("");
        }
      });
    return () => {
      cancelled = true;
    };
  }, [canAssignDraft, assignRoundId, activeDraft?.item_id]);

  const activeLogs = activeAgentTask ? taskLogs[activeAgentTask.task_id] ?? [] : [];
  const activeStreamText = activeAgentTask ? taskTokens[activeAgentTask.task_id] ?? "" : "";
  const activeTaskRunning =
    activeAgentTask?.status === "queued" ||
    activeAgentTask?.status === "running" ||
    activeAgentTask?.status === "waiting_permission";

  const activeScopeSectionTitle = (() => {
    if (!activeAgentTask) return "";
    if (activeAgentTask.scope.selection) return "选区";
    if (!activeAgentTask.scope.section_id) return "全文";
    const mapped = docSections.find(
      (section) => section.section_id === activeAgentTask.scope.section_id,
    );
    return mapped?.title?.trim() || "指定章节";
  })();

  const activeTaskSummary = activeAgentTask
    ? formatTaskSummary(activeAgentTask.summary ?? "")
    : "";
  const activeTaskSummaryCleaned = Boolean(
    activeAgentTask?.summary && activeTaskSummary !== activeAgentTask.summary,
  );
  const activeTaskResultPreview = taskDetail?.result_preview
    ? formatTaskResultPreview(taskDetail.result_preview)
    : "";
  const activeTaskResultPreviewCleaned = Boolean(
    taskDetail?.result_preview && activeTaskResultPreview !== taskDetail.result_preview,
  );
  const activeTaskError = activeAgentTask?.error ?? null;
  const activeTaskErrorUsesAuditCopy = Boolean(
    activeTaskError &&
      (/^ERR_(?:DOC|AUDIT)_/.test(activeTaskError.error_code) ||
        /\bsec[_-][A-Za-z0-9_-]+\b|\bsection_id\b/i.test(
          `${activeTaskError.message} ${activeTaskError.hint}`,
        )),
  );
  const activeTaskErrorMessage = activeTaskError
    ? activeTaskErrorUsesAuditCopy
      ? formatAuditErrorMessage({
          code: activeTaskError.error_code,
          message: activeTaskError.message,
          hint: activeTaskError.hint,
        })
      : sanitizeWriterMessage(activeTaskError.message)
    : "";
  const activeTaskErrorHint =
    activeTaskError && !activeTaskErrorUsesAuditCopy
      ? sanitizeWriterMessage(activeTaskError.hint)
      : "";

  const activeScopeTechnical = (() => {
    if (!activeAgentTask) return "";
    const parts: string[] = [];
    if (activeAgentTask.scope.selection) {
      parts.push(
        `选区 (字符 ${activeAgentTask.scope.selection.start}..${activeAgentTask.scope.selection.end})`,
      );
      if (activeAgentTask.scope.section_id) {
        parts.push(`章节 ${activeAgentTask.scope.section_id}`);
      }
    } else if (activeAgentTask.scope.section_id) {
      parts.push(`章节 ${activeAgentTask.scope.section_id}`);
    } else {
      parts.push("全文");
    }
    if (activeAgentTask.scope.file_path) {
      parts.push(activeAgentTask.scope.file_path);
    }
    return parts.join(" · ");
  })();

  const recoveryStateTechnical =
    activeAgentTask?.recovery_state === "recovered"
      ? "已由服务原子恢复 (recovered)"
      : activeAgentTask?.recovery_state === "recovering"
        ? "正在恢复 (recovering)"
        : activeAgentTask?.recovery_state && activeAgentTask.recovery_state !== "none"
          ? activeAgentTask.recovery_state
          : "无 (none)";

  const crossInstanceRunning = Boolean(
    activeTaskRunning &&
      activeAgentTask?.owner_instance_id &&
      currentInstanceId &&
      activeAgentTask.owner_instance_id !== currentInstanceId,
  );

  const retryRunnerOpt = runnerOptions.find((opt) => opt.runner === retryRunner) ?? null;
  const retryRunnerUnavailable = Boolean(retryRunnerOpt && !isRunnerAvailable(retryRunnerOpt));

  return (
    <div className="space-y-4">
      {legacySection ? (
        <>
          <p className="text-xs leading-5 text-muted">
            旧稿兼容操作。生成候选后，请核对内容再决定是否写回旧稿。
          </p>
          <ExpandPanel
            key={legacySection.slot_id}
            slotId={legacySection.slot_id}
            sectionTitleText={sectionTitle(legacySection, selectedIndex)}
            active
            onPublished={onPublished}
            onOpenSettings={onOpenSettings}
          />
        </>
      ) : isV2Doc ? (
        activeAgentTask ? (
          <div className="space-y-3">
            <div className="rounded-lg border border-line bg-sidebar p-3">
              <div className="flex items-center justify-between gap-2">
                <span className="text-xs font-semibold text-fg">
                  {skillLabel(activeAgentTask.skill)} · {activeScopeSectionTitle}
                </span>
                <span className="inline-flex shrink-0 items-center gap-1.5 rounded-full border border-line bg-surface px-2 py-0.5 text-[11px] text-muted">
                  <StatusDot
                    kind={
                      activeAgentTask.status === "succeeded"
                        ? "verified"
                        : activeAgentTask.status === "failed"
                          ? "mismatch"
                          : activeAgentTask.status === "aborted"
                            ? "risk"
                            : "metric"
                    }
                  />
                  {taskStatusLabel(activeAgentTask.status)}
                </span>
              </div>
              {activeAgentTask.instruction ? (
                <p className="mt-1.5 text-xs text-fg-soft">
                  {formatTaskInstruction(activeAgentTask.instruction)}
                </p>
              ) : null}
              {activeTaskSummary ? (
                <p className="mt-1.5 rounded bg-surface px-2 py-1 text-[11px] text-fg-soft">
                  {activeTaskSummary}
                </p>
              ) : null}
              {activeAgentTask.image_provenance &&
              activeAgentTask.image_provenance.selected_figures.length > 0 ? (
                <div
                  role="region"
                  aria-label="附图输入依据"
                  className="mt-2 space-y-1 rounded-md border border-line bg-surface-raised p-2 text-[11px] text-fg-soft"
                >
                  <div className="flex flex-wrap items-center justify-between gap-1 font-medium text-fg">
                    <span>
                      附图输入模式：
                      {activeAgentTask.image_provenance.image_input_mode === "multimodal_image"
                        ? "直传原图"
                        : activeAgentTask.image_provenance.image_input_mode === "readonly_tool"
                          ? "受控只读读图工具"
                          : activeAgentTask.image_provenance.image_input_mode === "mixed"
                            ? "混合（部分原图 / 部分仅文字）"
                            : "仅图题文字（未读取原图）"}
                    </span>
                    <span className="text-[10.5px] text-muted">
                      已选 {activeAgentTask.image_provenance.selected_figures.length} 张 · 直传{" "}
                      {activeAgentTask.image_provenance.transmitted_figures.length} · 实际工具读取{" "}
                      {activeAgentTask.image_provenance.tool_read_figures.length}
                    </span>
                  </div>
                  <div className="flex flex-wrap gap-1">
                    {activeAgentTask.image_provenance.selected_figures.map((fig) => {
                      const actuallyTransmitted =
                        activeAgentTask.image_provenance?.transmitted_figures.includes(
                          fig.fig_key,
                        ) ?? false;
                      const actuallyToolRead =
                        activeAgentTask.image_provenance?.tool_read_figures.includes(
                          fig.fig_key,
                        ) ?? false;
                      const label = actuallyTransmitted
                        ? "已直传原图"
                        : actuallyToolRead
                          ? "工具已读取"
                          : fig.delivery === "readonly_tool"
                            ? "已授权工具（未触发读取）"
                            : "仅传文字图题";
                      return (
                        <span
                          key={fig.fig_key}
                          className="rounded border border-line bg-surface px-1.5 py-0.5 font-mono text-[10px]"
                        >
                          Fig.{fig.fig_number} ({fig.fig_key}) · {label}
                        </span>
                      );
                    })}
                  </div>
                </div>
              ) : null}
              {activeAgentTask.warnings && activeAgentTask.warnings.length > 0 ? (
                <div
                  role="alert"
                  className="mt-2 space-y-1 rounded-md border border-warn/40 bg-warn-soft p-2 text-[11px] text-fg"
                >
                  <div className="flex items-center gap-1 font-semibold text-warn">
                    <AlertTriangle className="h-3.5 w-3.5 shrink-0" />
                    <span>候选内容删改提醒</span>
                  </div>
                  {activeAgentTask.warnings.map((w, idx) => (
                    <p key={idx} className="leading-relaxed text-fg-soft">
                      {w}
                    </p>
                  ))}
                </div>
              ) : null}
              {activeAgentTask.error ? (
                <div className="mt-2 space-y-1.5">
                  <ErrorBanner
                    title="任务未完成"
                    code={activeAgentTask.error.error_code}
                    message={activeTaskErrorMessage}
                    hint={activeTaskErrorHint}
                  />
                  {activeAgentTask.error.error_code === "ERR_SELECTION_RELOCATE_REQUIRED" &&
                  onJumpToManuscript ? (
                    <div className="flex flex-wrap items-center gap-1.5">
                      <Button
                        type="button"
                        variant="outline"
                        size="xs"
                        onClick={() => onJumpToManuscript(activeAgentTask.scope.file_path)}
                      >
                        回到文稿重新选区
                      </Button>
                    </div>
                  ) : null}
                </div>
              ) : null}
              {activeAgentTask.status === "waiting_permission" &&
              activeAgentTask.permission_prompt &&
              onReplyPermission ? (
                <div className="mt-2.5 space-y-2 rounded-md border border-accent-border bg-accent-soft p-2.5 text-xs">
                  <div className="font-semibold text-fg">
                    权限确认：{activeAgentTask.permission_prompt.title}
                  </div>
                  {activeAgentTask.permission_prompt.read_paths.length > 0 ? (
                    <ul className="space-y-0.5 font-mono text-[11px] text-fg-soft">
                      {activeAgentTask.permission_prompt.read_paths.map((p) => (
                        <li key={p} className="truncate">
                          {p}
                        </li>
                      ))}
                    </ul>
                  ) : null}
                  <div className="flex items-center gap-2">
                    <Button
                      type="button"
                      variant="primary"
                      size="xs"
                      disabled={permBusy}
                      onClick={() => {
                        const reqId = activeAgentTask.permission_prompt?.request_id;
                        if (!reqId) return;
                        setPermBusy(true);
                        void onReplyPermission(
                          activeAgentTask.task_id,
                          reqId,
                          "allow_once",
                        ).finally(() => setPermBusy(false));
                      }}
                    >
                      允许本次读取
                    </Button>
                    <Button
                      type="button"
                      variant="outline"
                      size="xs"
                      disabled={permBusy}
                      onClick={() => {
                        const reqId = activeAgentTask.permission_prompt?.request_id;
                        if (!reqId) return;
                        setPermBusy(true);
                        void onReplyPermission(
                          activeAgentTask.task_id,
                          reqId,
                          "deny",
                        ).finally(() => setPermBusy(false));
                      }}
                    >
                      拒绝
                    </Button>
                  </div>
                </div>
              ) : null}
              <div className="mt-2.5 flex flex-wrap items-center gap-2">
                {activeTaskRunning ? (
                  <Button
                    type="button"
                    variant="outline"
                    size="xs"
                    disabled={aborting}
                    className="border-error/30 text-error hover:bg-error-soft"
                    onClick={() => {
                      setAborting(true);
                      void onAbortTask(activeAgentTask.task_id).finally(() =>
                        setAborting(false),
                      );
                    }}
                  >
                    <OctagonX className="h-3.5 w-3.5" />
                    <span>{aborting ? "正在中止…" : "中止任务"}</span>
                  </Button>
                ) : null}
                {activeAgentTask.status === "succeeded" &&
                activeAgentTask.worktree_task_id &&
                (activeAgentTask.worktree_status === "diff_ready" ||
                  activeAgentTask.worktree_status === "partial" ||
                  (!activeAgentTask.worktree_status && taskDetail?.diff_available === true)) ? (
                  <Button
                    type="button"
                    variant="primary"
                    size="xs"
                    onClick={() => onOpenDiffForTask(activeAgentTask.task_id)}
                  >
                    进入 Diff 审阅
                  </Button>
                ) : activeAgentTask.status === "succeeded" && activeAgentTask.worktree_task_id &&
                  (taskDetail?.diff_available === false ||
                    ["merged", "rejected", "cleaned"].includes(activeAgentTask.worktree_status ?? "")) ? (
                  <span className="text-[11px] text-muted">
                    {activeAgentTask.worktree_status === "merged"
                      ? "候选已采纳合并（工作区已清理，下方保留结果回看）"
                      : activeAgentTask.worktree_status === "rejected"
                        ? "候选已拒绝（工作区已清理）"
                        : "该任务隔离工作区已清理，以下保留持久化的摘要与结果回看"}
                  </span>
                ) : null}
              </div>

              {!activeTaskRunning && onRetryTask ? (
                <div className="mt-2.5 space-y-1.5 border-t border-line pt-2.5">
                  <div className="flex flex-wrap items-center gap-1.5">
                    <Select
                      aria-label="重试使用的 AI 引擎"
                      value={retryRunner}
                      disabled={retrying}
                      onChange={(event) => {
                        const nextRunner = event.target.value as AgentRunnerKind;
                        setRetryRunner(nextRunner);
                        setRetryModel(agentOptions?.runner_models?.[nextRunner] ?? "");
                      }}
                      className="h-7 flex-1 text-[11px]"
                    >
                      {runnerOptions.map((opt) => (
                        <option key={opt.runner} value={opt.runner}>
                          {opt.label || RUNNER_DISPLAY_LABELS[opt.runner] || opt.runner}
                          {runnerAvailabilityTag(opt)}
                        </option>
                      ))}
                    </Select>
                    <Button
                      type="button"
                      variant="outline"
                      size="xs"
                      disabled={retrying || retryRunnerUnavailable}
                      onClick={() => {
                        if (retryRunnerUnavailable) return;
                        setRetrying(true);
                        setRetryError(null);
                        void onRetryTask(activeAgentTask.task_id, {
                          runner: retryRunner,
                          model: retryModel.trim() || null,
                        })
                          .catch((cause) => setRetryError(toApiError(cause)))
                          .finally(() => setRetrying(false));
                      }}
                    >
                      <RotateCcw className="h-3 w-3" />
                      <span>{retrying ? "重试中…" : "换 Agent 重试"}</span>
                    </Button>
                  </div>
                  {retryRunnerUnavailable ? (
                    <p className="whitespace-pre-wrap break-all rounded border border-warn/30 bg-warn-soft px-2 py-1 text-[10.5px] leading-4 text-fg-soft">
                      所选重试引擎不可用：{retryRunnerOpt?.detail || "请先在设置中检查或切换其他可用引擎。"}
                    </p>
                  ) : null}
                  {retryError ? (
                    <div className="space-y-2">
                      <ErrorBanner
                        title="任务重试失败"
                        code={retryError.code}
                        message={sanitizeWriterMessage(retryError.message)}
                        hint={sanitizeWriterMessage(retryError.hint)}
                      />
                      {retryError.code === "ERR_SELECTION_RELOCATE_REQUIRED" ? (
                        <div className="flex flex-wrap items-center gap-1.5 rounded-md border border-warn/40 bg-warn-soft p-2 text-[11px]">
                          <span className="w-full text-fg-soft">
                            原选区位置变化或存在多处相似内容，系统已暂停并保留历史记录，未静默更改其他段落。
                          </span>
                          {onJumpToManuscript ? (
                            <Button
                              type="button"
                              variant="outline"
                              size="xs"
                              onClick={() => onJumpToManuscript(activeAgentTask.scope.file_path)}
                            >
                              回到文稿重新选区
                            </Button>
                          ) : null}
                          <Button
                              type="button"
                              variant="primary"
                              size="xs"
                              disabled={retrying || retryRunnerUnavailable || !editorSelection?.text.trim()}
                              onClick={() => {
                                if (!editorSelection?.text.trim()) return;
                                setRetrying(true);
                                setRetryError(null);
                                void onRetryTask(activeAgentTask.task_id, {
                                  runner: retryRunner,
                                  model: retryModel.trim() || null,
                                  file_path: activeFilePath ?? activeAgentTask.scope.file_path,
                                  selection: {
                                    start: editorSelection.start,
                                    end: editorSelection.end,
                                    selected_text: editorSelection.text,
                                  },
                                })
                                  .catch((cause) => setRetryError(toApiError(cause)))
                                  .finally(() => setRetrying(false));
                              }}
                            >
                              按当前新选区重试
                          </Button>
                        </div>
                      ) : null}
                    </div>
                  ) : null}
                </div>
              ) : null}
            </div>

            {taskDetail?.full_reply || taskDetail?.rebuttal_draft ? (
              <div className="space-y-2 rounded-md border border-line bg-surface p-2.5">
                <div className="flex flex-wrap items-center justify-between gap-1.5 text-[11px]">
                  <div className="flex items-center gap-1.5 font-semibold text-fg">
                    <FileText className="h-3.5 w-3.5 text-accent" />
                    <span>持久化完整审稿回复</span>
                  </div>
                  {activeDraft ? (
                    <Badge
                      tone={
                        activeDraft.status === "linked"
                          ? "ok"
                          : activeDraft.status === "conflict_preserved"
                            ? "warn"
                            : "muted"
                      }
                    >
                      {activeDraft.status === "linked"
                        ? "已写回审稿条目"
                        : activeDraft.status === "conflict_preserved"
                          ? "版本冲突已另存"
                          : "独立草稿（未写回）"}
                    </Badge>
                  ) : null}
                </div>
                <pre className="max-h-60 overflow-y-auto whitespace-pre-wrap break-words font-paper text-xs leading-relaxed text-fg-body">
                  {taskDetail.full_reply || activeDraft?.content}
                </pre>

                {canAssignDraft && activeDraft ? (
                  <div className="space-y-2 border-t border-line pt-2 text-[11px]">
                    <div className="font-medium text-fg">将此草稿关联并写回审稿条目</div>
                    <div className="grid gap-1.5">
                      <select
                        aria-label="选择写回审稿轮次"
                        value={assignRoundId}
                        disabled={assigning}
                        onChange={(event) => setAssignRoundId(event.target.value)}
                        className="h-7 rounded border border-line bg-surface px-2 text-[11px]"
                      >
                        <option value="">选择审稿轮次</option>
                        {assignRounds.map((rnd) => (
                          <option key={rnd.round_id} value={rnd.round_id}>
                            {rnd.display_name}
                          </option>
                        ))}
                      </select>
                      <select
                        aria-label="选择写回审稿条目"
                        value={assignItemId}
                        disabled={assigning || !assignRoundId}
                        onChange={(event) => setAssignItemId(event.target.value)}
                        className="h-7 rounded border border-line bg-surface px-2 text-[11px]"
                      >
                        <option value="">选择审稿条目</option>
                        {assignItems.map((it) => (
                          <option key={it.item_id} value={it.item_id}>
                            {it.reviewer} #{it.order} (v{it.version})
                          </option>
                        ))}
                      </select>
                      <div className="flex flex-wrap items-center gap-2">
                        <select
                          aria-label="选择写回方式"
                          value={assignMode}
                          disabled={assigning}
                          onChange={(event) =>
                            setAssignMode(event.target.value as "replace" | "append")
                          }
                          className="h-7 rounded border border-line bg-surface px-2 text-[11px]"
                        >
                          <option value="replace">替换原回复</option>
                          <option value="append">追加到原回复末尾</option>
                        </select>
                        <Button
                          type="button"
                          variant="soft"
                          size="xs"
                          disabled={assigning || !assignItemId}
                          onClick={() => {
                            const targetItem = assignItems.find((it) => it.item_id === assignItemId);
                            if (!targetItem) return;
                            setAssigning(true);
                            setAssignError(null);
                            setAssignNotice(null);
                            void api
                              .assignRebuttalDraft(activeDraft.draft_id, {
                                item_id: targetItem.item_id,
                                expected_version: targetItem.version,
                                mode: assignMode,
                              })
                              .then((res) => {
                                setAssignNotice(
                                  `已将完整草稿写回 ${res.item.reviewer} #${res.item.order} (v${res.item.version})。`,
                                );
                                onRebuttalAssigned?.();
                              })
                              .catch((cause) => setAssignError(toApiError(cause)))
                              .finally(() => setAssigning(false));
                          }}
                        >
                          {assigning ? "写回中…" : "写回所选条目"}
                        </Button>
                      </div>
                    </div>
                    {assignNotice ? (
                      <p role="status" className="text-[11px] font-medium text-ok">
                        {assignNotice}
                      </p>
                    ) : null}
                    {assignError ? (
                      <p role="alert" className="text-[11px] text-error">
                        {sanitizeWriterMessage(assignError.message)}
                      </p>
                    ) : null}
                  </div>
                ) : null}
              </div>
            ) : taskDetail?.result_preview ? (
              <div className="rounded-md border border-line bg-surface p-2.5">
                <div className="mb-1 flex items-center gap-1.5 text-[11px] font-semibold text-muted">
                  <FileText className="h-3.5 w-3.5 text-accent" />
                  <span>持久化结果回看</span>
                </div>
                <pre className="max-h-48 overflow-y-auto whitespace-pre-wrap break-words font-paper text-xs leading-relaxed text-fg-body">
                  {activeTaskResultPreview}
                </pre>
              </div>
            ) : null}

            {taskDetail?.child_tasks && taskDetail.child_tasks.length > 0 && onSelectTaskById ? (
              <div className="rounded-md border border-line bg-surface p-2.5 text-[11px]">
                <div className="mb-1.5 font-semibold text-muted">关联重试记录</div>
                <div className="flex flex-wrap gap-1.5">
                  {taskDetail.child_tasks.map((child, index) => {
                    const retryLabel = index === 0 ? "最近重试" : "较早重试";
                    return (
                      <button
                        key={child.task_id}
                        type="button"
                        title={[
                          `${retryLabel}：${child.task_id}`,
                          `状态：${child.status}`,
                          child.created_at ? `记录时间：${child.created_at}` : "",
                        ]
                          .filter(Boolean)
                          .join(" · ")}
                        onClick={() => onSelectTaskById(child.task_id)}
                        className="cursor-pointer rounded border border-line bg-surface-subtle px-2 py-0.5 text-[10.5px] font-medium text-accent hover:border-accent hover:bg-accent-soft"
                      >
                        {retryLabel} · {taskStatusLabel(child.status)}
                      </button>
                    );
                  })}
                </div>
              </div>
            ) : null}

            {activeStreamText ? (
              <div className="rounded-md border border-line bg-surface p-2.5">
                <div className="mb-1 text-[11px] font-semibold text-muted">
                  流式生成预览
                </div>
                <pre className="max-h-40 overflow-y-auto whitespace-pre-wrap break-words font-paper text-xs leading-relaxed text-fg-body">
                  {activeStreamText}
                </pre>
              </div>
            ) : null}

            {activeLogs.length > 0 || taskSseConnected ? (
              <div className="rounded-md border border-line bg-surface-subtle">
                <button
                  type="button"
                  aria-expanded={logsExpanded}
                  onClick={() => setLogsExpanded((prev) => !prev)}
                  className="flex w-full cursor-pointer items-center justify-between gap-2 p-2.5 text-left text-[11px] font-semibold text-muted"
                >
                  <span className="inline-flex items-center gap-1.5">
                    {logsExpanded ? (
                      <ChevronDown className="h-3.5 w-3.5 shrink-0" />
                    ) : (
                      <ChevronRight className="h-3.5 w-3.5 shrink-0" />
                    )}
                    <span>运行日志</span>
                  </span>
                  <span className="inline-flex items-center gap-1.5 text-[10.5px] font-normal">
                    {taskSseConnected ? (
                      <span className="inline-flex items-center gap-1 text-ok">
                        <StatusDot kind="verified" />
                        <span>实时已连接</span>
                      </span>
                    ) : null}
                    {activeLogs.length > 0 ? (
                      <span>· {activeLogs.length} 行</span>
                    ) : (
                      <span>等待输出</span>
                    )}
                  </span>
                </button>
                {logsExpanded ? (
                  <div className="border-t border-line p-2.5 pt-2">
                    {activeLogs.length > 0 ? (
                      <pre className="max-h-52 overflow-y-auto whitespace-pre-wrap break-words font-mono text-[11px] leading-relaxed text-fg-soft">
                        {activeLogs.join("\n")}
                      </pre>
                    ) : (
                      <p className="text-[11px] text-muted">已连接事件流，等待输出…</p>
                    )}
                  </div>
                ) : null}
              </div>
            ) : null}

            <div className="rounded-md border border-line bg-surface-subtle p-2.5">
              <button
                type="button"
                aria-expanded={techExpanded}
                onClick={() => setTechExpanded((prev) => !prev)}
                className="flex w-full cursor-pointer items-center justify-between gap-2 text-left text-[11px] font-semibold text-muted"
              >
                <span className="inline-flex items-center gap-1.5">
                  {techExpanded ? (
                    <ChevronDown className="h-3.5 w-3.5 shrink-0" />
                  ) : (
                    <ChevronRight className="h-3.5 w-3.5 shrink-0" />
                  )}
                  <span>技术详情（排障用）</span>
                </span>
                <span className="text-[10.5px] font-normal">
                  {techExpanded ? "收起" : "展开"}
                </span>
              </button>
              {techExpanded ? (
                <dl className="mt-2 grid grid-cols-[auto_minmax(0,1fr)] gap-x-3 gap-y-1 border-t border-line pt-2 text-[10.5px] leading-4 text-fg-soft">
                  <dt className="text-muted">任务 ID</dt>
                  <dd className="break-all font-mono">{activeAgentTask.task_id}</dd>
                  {activeTaskSummaryCleaned && activeAgentTask.summary ? (
                    <>
                      <dt className="text-muted">原始摘要</dt>
                      <dd className="break-all font-mono">{activeAgentTask.summary}</dd>
                    </>
                  ) : null}
                  {activeTaskResultPreviewCleaned && taskDetail?.result_preview ? (
                    <>
                      <dt className="text-muted">原始结果预览</dt>
                      <dd className="break-all font-mono">{taskDetail.result_preview}</dd>
                    </>
                  ) : null}
                  <dt className="text-muted">原始指令</dt>
                  <dd className="break-all font-mono">
                    {activeAgentTask.instruction || "（无）"}
                  </dd>
                  {activeDraft?.draft_path ? (
                    <>
                      <dt className="text-muted">草稿文件</dt>
                      <dd className="break-all font-mono">{activeDraft.draft_path}</dd>
                    </>
                  ) : null}
                  <dt className="text-muted">技能枚举</dt>
                  <dd className="font-mono">/{activeAgentTask.skill}</dd>
                  <dt className="text-muted">作用范围</dt>
                  <dd className="break-all font-mono">{activeScopeTechnical}</dd>
                  <dt className="text-muted">执行引擎</dt>
                  <dd className="font-mono">{activeAgentTask.runner}</dd>
                  <dt className="text-muted">模型</dt>
                  <dd className="break-all font-mono">{activeAgentTask.model || "未记录"}</dd>
                  <dt className="text-muted">请求强度</dt>
                  <dd className="font-mono">{activeAgentTask.scope.effort ?? "默认"}</dd>
                  <dt className="text-muted">确认型号</dt>
                  <dd className="break-all font-mono">
                    {activeAgentTask.confirmed_model || "未确认"}
                  </dd>
                  <dt className="text-muted">状态枚举</dt>
                  <dd className="font-mono">{activeAgentTask.status}</dd>
                  <dt className="text-muted">恢复状态</dt>
                  <dd className="font-mono">{recoveryStateTechnical}</dd>
                  {crossInstanceRunning ? (
                    <>
                      <dt className="text-muted">跨实例提示</dt>
                      <dd>由其他活跃实例运行中（实例 {activeAgentTask.owner_instance_id}）</dd>
                    </>
                  ) : null}
                  {activeAgentTask.parent_task_id ? (
                    <>
                      <dt className="text-muted">重试来源</dt>
                      <dd>
                        {onSelectTaskById ? (
                          <button
                            type="button"
                            onClick={() => onSelectTaskById(activeAgentTask.parent_task_id!)}
                            className="cursor-pointer font-mono text-accent hover:underline"
                          >
                            重试自 {activeAgentTask.parent_task_id.slice(0, 8)}
                          </button>
                        ) : (
                          <span className="font-mono">
                            重试自 {activeAgentTask.parent_task_id.slice(0, 8)}
                          </span>
                        )}
                      </dd>
                    </>
                  ) : null}
                </dl>
              ) : null}
            </div>
          </div>
        ) : (
          <div className="flex flex-col items-center justify-center rounded-md border border-dashed border-line bg-sidebar px-4 py-8 text-center">
            <div className="mb-3 flex h-9 w-9 items-center justify-center rounded-[10px] bg-accent-soft text-accent">
              <Sparkles className="h-4 w-4" />
            </div>
            <div className="text-sm font-semibold text-fg">接下来要起草或修改什么？</div>
            <p className="mt-1.5 text-xs leading-5 text-muted">
              选择作用范围（章节 / 选区 / 全文），附加参考资料后发起整章或自定义写作任务。候选将在独立沙箱生成并进入原位 Diff 审阅。
            </p>
            <div className="mt-3 flex flex-wrap justify-center gap-1.5">
              <Button
                type="button"
                variant="outline"
                size="xs"
                onClick={() =>
                  onQuickStartPrompt(
                    "draft-section",
                    "/draft-section 结合关联文献与前文语境连贯起草本节",
                  )
                }
              >
                起草当前章节
              </Button>
              <Button
                type="button"
                variant="outline"
                size="xs"
                onClick={() =>
                  onQuickStartPrompt(
                    "custom",
                    "/custom 精炼语言表达并强化方法论证逻辑",
                  )
                }
              >
                润色并强化论证
              </Button>
            </div>
          </div>
        )
      ) : (
        <div className="space-y-3 rounded-md border border-line bg-surface p-3.5">
          <div className="flex items-center gap-2 font-semibold text-fg">
            <Sparkles className="h-4 w-4 text-accent" />
            整章起草与改写
          </div>
          <p className="text-xs leading-5 text-muted">
            当前工作区处于旧稿只读兼容模式。请先在画布顶部点击「升级为可编辑文稿」，即可启用整章起草与内联 Diff。
          </p>
          {selectedSection ? (
            <a
              className="inline-block text-xs font-medium text-accent hover:underline"
              href={"/slots/" + encodeURIComponent(selectedSection.slot_id)}
            >
              打开旧稿章节兼容操作
            </a>
          ) : null}
        </div>
      )}

      {submitError ? (
        <ErrorBanner
          title="无法发起任务"
          code={submitError.code}
          message={sanitizeWriterMessage(submitError.message)}
          hint={sanitizeWriterMessage(submitError.hint)}
        />
      ) : null}

      {!isV2Doc ? (
        <Button variant="outline" size="xs" onClick={onOpenSettings}>
          AI 引擎设置
        </Button>
      ) : null}
    </div>
  );
}
