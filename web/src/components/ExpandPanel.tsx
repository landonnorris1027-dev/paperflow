import { useEffect, useRef, useState } from "react";
import { Settings2, Sparkles } from "lucide-react";

import { api, toApiError, type ApiError } from "../api/client";
import type {
  AgentPermissionChoice,
  AgentRuntimeSummary,
  ExpansionJobReport,
  JobView,
  ProtocolAgent,
} from "../api/types";
import { sectionUnitLabel } from "../lib/uiText";
import { displayReceiver } from "../lib/sendConfirmation";
import { ErrorBanner } from "./Feedback";
import { ModalDialog } from "./ui/dialog";
import { Button } from "./ui/button";

const states: Record<JobView["status"], string> = {
  queued: "排队中",
  running: "生成中",
  succeeded: "已完成",
  failed: "未完成",
};
const validationLabels = { passed: "通过", failed: "需调整", not_run: "未检查" };
const agentNames: Record<ProtocolAgent, string> = {
  codex: "Codex",
  opencode: "OpenCode",
  antigravity: "antigravity-cli",
};
const textBlock =
  "max-h-52 overflow-auto whitespace-pre-wrap break-words rounded-md border border-line bg-surface-subtle p-3 font-paper text-sm leading-relaxed text-fg";

function Report({ report }: { report: ExpansionJobReport }) {
  const { validation, agent } = report;
  return (
    <div className="space-y-2.5 rounded-md border border-line bg-surface p-3">
      <p className="text-xs font-medium text-fg">
        内容检查：{validationLabels[validation.status]} · {report.published ? "已写入正文" : "待确认候选"}
      </p>
      {validation.count !== undefined ? (
        <p className="text-xs text-muted">
          字数统计 {validation.count} / {validation.budget} {sectionUnitLabel(validation.unit ?? null)}
          {validation.citations?.length ? ` · 引用 ${validation.citations.join(", ")}` : ""}
        </p>
      ) : null}
      {report.candidate_body ? (
        <div>
          <h4 className="mb-1 text-[11px] font-medium text-muted">生成候选内容</h4>
          <pre className={textBlock}>{report.candidate_body}</pre>
        </div>
      ) : null}
      {agent ? (
        <details className="border-t border-line pt-2 text-xs">
          <summary className="cursor-pointer text-muted hover:text-fg">查看运行日志</summary>
          <dl className="mt-2 space-y-1 text-[11px] text-muted">
            {agent.agent ? <div>引擎：{agentNames[agent.agent]} · {agent.model ?? "默认"}</div> : null}
            <div>耗时：{agent.duration_seconds ?? "—"} 秒</div>
          </dl>
          <pre className="mt-2 max-h-36 overflow-auto whitespace-pre-wrap break-words rounded-md border border-line bg-surface-subtle p-2 font-mono text-[11px]">
            {agent.stdout_tail || agent.stderr_tail || "（无输出）"}
          </pre>
        </details>
      ) : null}
    </div>
  );
}

export function ExpandPanel({
  slotId,
  sectionTitleText,
  active,
  onPublished,
  onOpenSettings,
}: {
  slotId: string;
  sectionTitleText?: string;
  active: boolean;
  onPublished: (sectionId: string) => Promise<void>;
  onOpenSettings?: () => void;
}) {
  const [runtime, setRuntime] = useState<AgentRuntimeSummary | null>(null);
  const [runtimeMissing, setRuntimeMissing] = useState(false);
  const [job, setJob] = useState<JobView | null>(null);
  const [launchError, setLaunchError] = useState<ApiError | null>(null);
  const [pollError, setPollError] = useState<ApiError | null>(null);
  const [retry, setRetry] = useState(0);
  const [submitting, setSubmitting] = useState(false);
  const statusRef = useRef<HTMLParagraphElement>(null);
  const answeredRequest = useRef<string | null>(null);

  useEffect(() => {
    if (!active) return;
    let current = true;
    void api
      .agentRuntime()
      .then((value) => {
        if (current) {
          setRuntime(value);
          setRuntimeMissing(false);
        }
      })
      .catch(() => {
        if (current) {
          setRuntime(null);
          setRuntimeMissing(true);
        }
      });
    return () => {
      current = false;
    };
  }, [active]);

  useEffect(() => {
    if (!active) return;
    let current = true;
    void api
      .latestExpansion(slotId)
      .then(({ job: latest }) => {
        if (current && latest) setJob((known) => known ?? latest);
      })
      .catch((cause: unknown) => {
        if (current) setLaunchError(toApiError(cause));
      });
    return () => {
      current = false;
    };
  }, [active, slotId]);

  const jobId = job?.job_id;
  const pending = job?.status === "queued" || job?.status === "running";

  useEffect(() => {
    if (!jobId || !pending) return;
    let current = true;
    let timer = 0;
    async function poll() {
      try {
        const { job: next } = await api.job(jobId!);
        if (!current) return;
        if (next.permission?.request_id === answeredRequest.current) delete next.permission;
        setJob(next);
        if (next.status === "succeeded" && (next.result as ExpansionJobReport | null)?.published) {
          void onPublished(slotId);
        }
        if (next.status === "queued" || next.status === "running") {
          timer = window.setTimeout(() => void poll(), 750);
        }
      } catch (cause) {
        if (current) setPollError(toApiError(cause));
      }
    }
    void poll();
    return () => {
      current = false;
      window.clearTimeout(timer);
    };
  }, [jobId, pending, retry, onPublished, slotId]);

  const [preview, setPreview] = useState<Awaited<ReturnType<typeof api.previewExpansion>> | null>(null);
  const confirmation = (
    <ModalDialog open={!!preview} onClose={() => setPreview(null)} title="旧稿发送前确认">
      {preview && <div className="space-y-3 text-xs">
        <p className="break-all">实际接收方 {displayReceiver(preview.runner, preview.receiver)} · {preview.model || "默认模型"}</p>
        <p>{preview.dry_run ? "仅生成候选" : "通过校验后写回旧稿"}。
          {preview.boundary === "cli_input" ? "以下为本机程序输入。程序可能按授权继续读取资料。" : "以下为发送到兼容接口的文本。"}
        </p>
        <details><summary>查看完整外发文本</summary><pre className={textBlock}>{preview.prompt}</pre></details>
        <Button disabled={submitting} onClick={() => void start(preview.dry_run, preview.preview_sha256)}>确认发送</Button>
      </div>}
    </ModalDialog>
  );

  async function start(dryRun: boolean, digest?: string) {
    if (submitting || pending) return;
    setSubmitting(true);
    setLaunchError(null);
    setPollError(null);
    try {
      if (!digest) {
        setPreview(await api.previewExpansion(slotId, dryRun));
        return;
      }
      setPreview(null);
      setJob((await api.expandSlot(slotId, dryRun, digest)).job);
    } catch (cause) {
      const failure = toApiError(cause);
      if (failure.code === "ERR_TASK_PREVIEW_CHANGED") {
        setLaunchError(failure);
        try {
          setPreview(await api.previewExpansion(slotId, dryRun));
        } catch (refreshError) {
          setLaunchError(toApiError(refreshError));
        }
        return;
      }
      const existingId = failure.details?.job_id;
      if (failure.status === 409 && typeof existingId === "string") {
        try {
          const { job: existing } = await api.job(existingId);
          setJob(existing);
          if (existing.status === "succeeded" && (existing.result as ExpansionJobReport | null)?.published) {
            void onPublished(slotId);
          }
        } catch (lookup) {
          setLaunchError(toApiError(lookup));
        }
      } else {
        setLaunchError(failure);
      }
    } finally {
      setSubmitting(false);
    }
  }

  async function act(action: "cancel" | "confirm") {
    if (!job || submitting) return;
    setSubmitting(true);
    setLaunchError(null);
    try {
      setJob((await api.agentJobAction(job.job_id, action)).job);
      if (action === "confirm") await onPublished(slotId);
    } catch (cause) {
      setLaunchError(toApiError(cause));
    } finally {
      setSubmitting(false);
    }
  }

  const report = (job?.result ?? job?.error?.details) as ExpansionJobReport | undefined;
  const permission = job?.permission;
  const protocol = permission?.agent ?? runtime?.protocol;

  async function answer(decision: AgentPermissionChoice) {
    if (!jobId || !permission || submitting) return;
    setSubmitting(true);
    setLaunchError(null);
    try {
      const { job: updated } = await api.answerAgentPermission(jobId, permission.request_id, decision);
      answeredRequest.current = permission.request_id;
      setJob(updated);
      statusRef.current?.focus();
    } catch (cause) {
      setLaunchError(toApiError(cause));
    } finally {
      setSubmitting(false);
    }
  }

  // Idle prototype-aligned empty/ready view when there is no active job or explicit launch error
  if (!job && !launchError && !pollError) {
    return (
      <section className="flex min-h-[22rem] flex-col items-center justify-center px-3 py-6 text-center" aria-label="AI 起草与改写">
        <div className="mb-3 flex h-9 w-9 items-center justify-center rounded-[10px] bg-accent-soft text-accent">
          <Sparkles className="h-4 w-4" />
        </div>
        <h3 className="text-[15px] font-semibold text-fg">接下来要起草或修改什么？</h3>
        <p className="mt-1.5 mb-4 max-w-[260px] text-xs leading-[1.6] text-muted">
          使用已配置的本机引擎为「{sectionTitleText ?? "本节"}」生成候选。
        </p>
        {confirmation}
        <div className="mt-4 flex flex-wrap items-center justify-center gap-2">
          {runtime ? (
            <Button
              variant="primary"
              size="xs"
              disabled={pending || submitting}
              onClick={() => void start(true)}
            >
              AI 生成本节候选
            </Button>
          ) : runtimeMissing && onOpenSettings ? (
            <button
              type="button"
              onClick={onOpenSettings}
              className="inline-flex cursor-pointer items-center gap-1 text-[11.5px] text-muted hover:text-accent"
            >
              <Settings2 className="h-3.5 w-3.5" />
              <span>工作区尚未配置本地引擎，点击去设置</span>
            </button>
          ) : null}
        </div>
      </section>
    );
  }

  return (
    <section className="space-y-3" aria-label="AI 起草与改写">
      {confirmation}
      <div className="rounded-lg border border-line bg-sidebar p-3">
        <div className="flex items-center justify-between gap-2 text-[11px] text-muted">
          <span>当前任务 · {protocol ? agentNames[protocol] : "本地模板"}</span>
          {onOpenSettings ? (
            <button
              type="button"
              onClick={onOpenSettings}
              className="inline-flex cursor-pointer items-center gap-1 hover:text-fg"
            >
              <Settings2 className="h-3 w-3" />
              <span>引擎设置</span>
            </button>
          ) : null}
        </div>
        <div className="mt-1 truncate text-[13px] font-semibold text-fg">
          {sectionTitleText ?? "章节起草任务"}
        </div>
      </div>

      <div className="flex flex-wrap gap-2">
        <Button
          variant="primary"
          size="xs"
          disabled={!runtime || pending || submitting}
          onClick={() => void start(true)}
        >
          {pending ? "正在起草…" : "AI 生成候选"}
        </Button>
        {runtime && !protocol ? (
          <Button
            variant="outline"
            size="xs"
            disabled={pending || submitting}
            onClick={() => void start(false)}
          >
            直接起草并应用
          </Button>
        ) : null}
        {job?.kind === "protocol_expand" && pending ? (
          <Button
            variant="reject"
            size="xs"
            disabled={submitting}
            onClick={() => void act("cancel")}
          >
            中止
          </Button>
        ) : null}
        {report?.can_confirm && !report.published && job?.status === "succeeded" ? (
          <Button
            variant="accept"
            size="xs"
            disabled={submitting}
            onClick={() => void act("confirm")}
          >
            采纳并写入正文
          </Button>
        ) : null}
      </div>

      {permission ? (
        <div className="space-y-2 rounded-md border border-line-strong bg-surface p-3 text-xs">
          <h4 className="font-semibold text-fg">{agentNames[permission.agent]} 请求文件读取确认</h4>
          <p className="wrap-anywhere text-fg-soft">{permission.title}</p>
          {permission.read_paths.length > 0 ? (
            <ul className="list-disc space-y-1 pl-4 font-mono text-[11px] text-muted">
              {permission.read_paths.map((path, index) => (
                <li key={index} className="wrap-anywhere">{path}</li>
              ))}
            </ul>
          ) : null}
          <div className="flex flex-wrap gap-2 pt-1">
            <Button variant="reject" size="xs" disabled={submitting} onClick={() => void answer("deny")}>
              拒绝
            </Button>
            {permission.read_paths.length > 0 ? (
              <Button variant="primary" size="xs" disabled={submitting} onClick={() => void answer("allow_once")}>
                允许读取
              </Button>
            ) : null}
          </div>
        </div>
      ) : null}

      {launchError ? (
        <ErrorBanner title="无法发起 AI 起草" code={launchError.code} message={launchError.message} hint={launchError.hint} />
      ) : null}
      {pollError ? (
        <ErrorBanner
          title="任务状态读取失败"
          code={pollError.code}
          message={pollError.message}
          onRetry={() => {
            setPollError(null);
            setRetry((r) => r + 1);
          }}
        />
      ) : null}

      <p ref={statusRef} tabIndex={-1} role="status" className="text-xs text-muted">
        {permission
          ? `${agentNames[permission.agent]} 等待确认读取权限…`
          : job
            ? `任务状态：${states[job.status]}`
            : ""}
        {!permission && pending && job?.logs.length ? ` · ${job.logs.at(-1)}` : ""}
      </p>

      {job?.error ? (
        <ErrorBanner title="AI 起草失败" code={job.error.error_code} message={job.error.message} hint={job.error.hint} />
      ) : null}
      {report?.validation ? <Report report={report} /> : null}
    </section>
  );
}
