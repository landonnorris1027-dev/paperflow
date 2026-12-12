import { useEffect, useState } from "react";
import { OctagonX, RotateCcw, Sparkles } from "lucide-react";

import { toApiError, type ApiError } from "../../../api/client";
import type {
  AgentOptionsResponse,
  AgentPermissionChoice,
  AgentRunnerKind,
  AgentRunnerOption,
  AgentSkill,
  AgentTask,
  SlotRow,
  TaskRetryRequest,
} from "../../../api/types";
import { isRunnerAvailable, runnerAvailabilityTag } from "../../../lib/agentConfig";
import { sanitizeWriterMessage, sectionTitle } from "../../../lib/uiText";
import { ExpandPanel } from "../../ExpandPanel";
import { ErrorBanner } from "../../Feedback";
import { Button } from "../../ui/button";
import { Select } from "../../ui/select";
import { StatusDot } from "../../ui/status-dot";
import { RUNNER_DISPLAY_LABELS } from "./types";

export function AiAssistantTab({
  legacySection,
  selectedIndex,
  isV2Doc,
  activeAgentTask,
  taskLogs,
  taskTokens,
  taskSseConnected,
  runnerOptions,
  agentOptions,
  submitError,
  selectedSection,
  onPublished,
  onOpenSettings,
  onAbortTask,
  onRetryTask,
  onOpenDiffForTask,
  onReplyPermission,
  onQuickStartPrompt,
}: {
  legacySection: SlotRow | null;
  selectedIndex: number;
  isV2Doc: boolean;
  activeAgentTask: AgentTask | null;
  taskLogs: Record<string, string[]>;
  taskTokens: Record<string, string>;
  taskSseConnected: boolean;
  runnerOptions: AgentRunnerOption[];
  agentOptions: AgentOptionsResponse | null;
  submitError: ApiError | null;
  selectedSection: SlotRow | null;
  onPublished: (sectionId: string) => Promise<void>;
  onOpenSettings: () => void;
  onAbortTask: (taskId: string) => Promise<void>;
  onRetryTask?: (taskId: string, body: TaskRetryRequest) => Promise<void>;
  onOpenDiffForTask: (taskId: string) => void;
  onReplyPermission?: (
    taskId: string,
    requestId: string,
    decision: AgentPermissionChoice,
  ) => Promise<void>;
  onQuickStartPrompt: (skill: AgentSkill, text: string) => void;
}) {
  const [retryRunner, setRetryRunner] = useState<AgentRunnerKind>("claude_code");
  const [retryModel, setRetryModel] = useState<string>("");
  const [retrying, setRetrying] = useState(false);
  const [retryError, setRetryError] = useState<ApiError | null>(null);
  const [aborting, setAborting] = useState(false);
  const [permBusy, setPermBusy] = useState(false);

  useEffect(() => {
    if (!activeAgentTask) return;
    const alt =
      runnerOptions.find((opt) => opt.runner !== activeAgentTask.runner && opt.available)?.runner ??
      runnerOptions.find((opt) => opt.runner !== activeAgentTask.runner)?.runner ??
      activeAgentTask.runner;
    setRetryRunner(alt);
    setRetryModel(agentOptions?.runner_models?.[alt] ?? "");
    setRetryError(null);
  }, [activeAgentTask?.task_id]);

  const activeLogs = activeAgentTask ? taskLogs[activeAgentTask.task_id] ?? [] : [];
  const activeStreamText = activeAgentTask ? taskTokens[activeAgentTask.task_id] ?? "" : "";
  const activeTaskRunning =
    activeAgentTask?.status === "queued" ||
    activeAgentTask?.status === "running" ||
    activeAgentTask?.status === "waiting_permission";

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
                  /{activeAgentTask.skill}{" "}
                  {activeAgentTask.scope.section_id
                    ? `· ${activeAgentTask.scope.section_id}`
                    : "· 全文"}
                </span>
                <span className="inline-flex items-center gap-1.5 text-[11px] text-muted">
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
                  {activeAgentTask.status}
                </span>
              </div>
              {activeAgentTask.instruction ? (
                <p className="mt-1.5 text-xs text-fg-soft">
                  {activeAgentTask.instruction}
                </p>
              ) : null}
              <div className="mt-1 flex flex-wrap items-center gap-1.5 font-mono text-[10.5px] text-muted">
                <span>
                  {activeAgentTask.runner}
                  {activeAgentTask.model ? ` / ${activeAgentTask.model}` : ""} ·{" "}
                  {activeAgentTask.task_id.slice(0, 8)}
                </span>
                {activeAgentTask.parent_task_id ? (
                  <span className="rounded bg-surface px-1.5 py-0 text-[10px] text-accent">
                    重试自 {activeAgentTask.parent_task_id.slice(0, 8)}
                  </span>
                ) : null}
              </div>
              {activeAgentTask.error ? (
                <div className="mt-2">
                  <ErrorBanner
                    title="任务未完成"
                    code={activeAgentTask.error.error_code}
                    message={sanitizeWriterMessage(activeAgentTask.error.message)}
                    hint={sanitizeWriterMessage(activeAgentTask.error.hint)}
                  />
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
                activeAgentTask.worktree_task_id ? (
                  <Button
                    type="button"
                    variant="primary"
                    size="xs"
                    onClick={() => onOpenDiffForTask(activeAgentTask.task_id)}
                  >
                    进入 Diff 审阅
                  </Button>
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
                    <ErrorBanner
                      title="任务重试失败"
                      code={retryError.code}
                      message={sanitizeWriterMessage(retryError.message)}
                      hint={sanitizeWriterMessage(retryError.hint)}
                    />
                  ) : null}
                </div>
              ) : null}
            </div>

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
              <div className="rounded-md border border-line bg-surface-subtle p-2.5">
                <div className="mb-1.5 flex items-center justify-between text-[11px] font-semibold text-muted">
                  <span>执行日志（单任务流）</span>
                  {taskSseConnected ? (
                    <span className="inline-flex items-center gap-1 text-[10.5px] font-normal text-ok">
                      <StatusDot kind="verified" />
                      <span>实时流</span>
                    </span>
                  ) : null}
                </div>
                {activeLogs.length > 0 ? (
                  <pre className="max-h-52 overflow-y-auto whitespace-pre-wrap break-words font-mono text-[11px] leading-relaxed text-fg-soft">
                    {activeLogs.join("\n")}
                  </pre>
                ) : (
                  <p className="text-[11px] text-muted">已连接单任务事件流，等待输出…</p>
                )}
              </div>
            ) : null}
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
                /draft-section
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
                /custom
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
