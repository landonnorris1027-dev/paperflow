import { useEffect, useState } from "react";

import { api, toApiError, type ApiError } from "../api/client";
import type { AgentRuntimeSummary, ExpansionJobReport, JobView } from "../api/types";
import { ErrorBanner } from "./Feedback";

const button = "rounded-sm border border-line-strong px-3 py-2 text-sm hover:bg-surface disabled:opacity-50";
const states = { queued: "排队中", running: "运行中", succeeded: "已成功", failed: "已失败" };
const validationLabels = { passed: "通过", failed: "未通过", not_run: "未运行" };
const textBlock = "max-h-52 overflow-auto whitespace-pre-wrap break-words rounded-sm border border-line bg-surface p-3 font-mono text-xs";

function Report({ report }: { report: ExpansionJobReport }) {
  const { validation, agent } = report;
  return (
    <div className="space-y-3">
      <p className="text-sm">校验：{validationLabels[validation.status]} · {report.published ? "已发布槽位正文" : "未发布"}</p>
      {validation.count !== undefined ? (
        <p className="text-xs text-muted">
          正文计数 {validation.count} / {validation.budget} {validation.unit} · 引用 {validation.citations?.join(", ") || "无"}
        </p>
      ) : null}
      {report.candidate_path ? <p className="break-all font-mono text-xs">候选路径 {report.candidate_path}</p> : null}
      {report.candidate_body ? <div><h4 className="mb-1 text-xs text-muted">候选正文</h4><pre className={textBlock}>{report.candidate_body}</pre></div> : null}
      {agent ? (
        <>
          <dl className="space-y-1 text-xs">
            <div><dt className="inline text-muted">运行目录 </dt><dd className="inline break-all font-mono">{agent.run_dir}</dd></div>
            <div><dt className="inline text-muted">退出码 </dt><dd className="inline">{agent.exit_code ?? "无"}{agent.timed_out ? " · 超时" : ""}</dd></div>
            <div><dt className="inline text-muted">执行耗时 </dt><dd className="inline">{agent.duration_seconds ?? "—"} 秒</dd></div>
          </dl>
          <details className="space-y-2">
            <summary className="cursor-pointer text-sm">输出尾部</summary>
            <h4 className="text-xs text-muted">stdout</h4>
            <pre className={textBlock}>{agent.stdout_tail || "（空）"}</pre>
            <h4 className="text-xs text-muted">stderr</h4>
            <pre className={textBlock}>{agent.stderr_tail || "（空）"}</pre>
          </details>
        </>
      ) : null}
    </div>
  );
}

export function ExpandPanel({ slotId, active, onPublished }: {
  slotId: string; active: boolean; onPublished: (slotId: string) => Promise<void>;
}) {
  const [runtime, setRuntime] = useState<AgentRuntimeSummary | null>(null);
  const [runtimeError, setRuntimeError] = useState<ApiError | null>(null);
  const [runtimeRevision, setRuntimeRevision] = useState(0);
  const [job, setJob] = useState<JobView | null>(null);
  const [launchError, setLaunchError] = useState<ApiError | null>(null);
  const [pollError, setPollError] = useState<ApiError | null>(null);
  const [retry, setRetry] = useState(0);
  const [submitting, setSubmitting] = useState(false);

  useEffect(() => {
    if (!active) return;
    let current = true;
    void api.agentRuntime().then((value) => {
      if (current) { setRuntime(value); setRuntimeError(null); }
    }).catch((cause: unknown) => {
      if (current) { setRuntime(null); setRuntimeError(toApiError(cause)); }
    });
    return () => { current = false; };
  }, [active, runtimeRevision]);

  const jobId = job?.job_id;
  const pending = job?.status === "queued" || job?.status === "running";
  useEffect(() => {
    if (!jobId || !pending) return;
    let current = true;
    let timer: number;
    async function poll() {
      try {
        const { job: next } = await api.job(jobId!);
        if (!current) return;
        setJob(next);
        if (next.status === "succeeded" && (next.result as ExpansionJobReport | null)?.published) {
          void onPublished(slotId);
        }
        if (next.status === "queued" || next.status === "running") timer = window.setTimeout(() => void poll(), 750);
      } catch (cause) {
        if (current) setPollError(toApiError(cause));
      }
    }
    void poll();
    return () => { current = false; window.clearTimeout(timer); };
  }, [jobId, pending, retry, onPublished, slotId]);

  async function start(dryRun: boolean) {
    if (submitting || pending) return;
    setSubmitting(true); setLaunchError(null); setPollError(null);
    try { setJob((await api.expandSlot(slotId, dryRun)).job); }
    catch (cause) {
      const failure = toApiError(cause);
      const existingId = failure.details?.job_id;
      if (failure.status === 409 && typeof existingId === "string") {
        try {
          const { job: existing } = await api.job(existingId);
          setJob(existing);
          if (existing.status === "succeeded" && (existing.result as ExpansionJobReport | null)?.published) {
            void onPublished(slotId);
          }
        }
        catch (lookup) { setLaunchError(toApiError(lookup)); }
      } else setLaunchError(failure);
    } finally { setSubmitting(false); }
  }

  const report = (job?.result ?? job?.error?.details) as ExpansionJobReport | undefined;
  return (
    <section className="space-y-4 border-t border-line px-6 py-5" aria-label="本机 Agent 扩写">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <h3 className="text-sm font-semibold">本机 Agent 扩写</h3>
        <button type="button" className={button} onClick={() => { setRuntime(null); setRuntimeError(null); setRuntimeRevision(runtimeRevision + 1); }}>重新读取运行配置</button>
      </div>
      {runtimeError ? <ErrorBanner title="运行配置不可用" code={runtimeError.code} message={runtimeError.message} hint={runtimeError.hint} /> : null}
      {runtime ? <p className="text-xs text-muted">配置 v{runtime.version} · 超时 {runtime.timeout_seconds} 秒 · {runtime.prompt_mode} → {runtime.output_mode} · {runtime.delivery_mode} / {runtime.output_format}</p> : null}
      <p className="text-xs text-muted">试运行生成候选。正式扩写通过校验后会替换当前槽位正文。</p>
      <div className="flex flex-wrap gap-2">
        <button type="button" className={button} disabled={!runtime || pending || submitting} onClick={() => void start(true)}>试运行</button>
        <button type="button" className={button + " text-accent"} disabled={!runtime || pending || submitting} onClick={() => void start(false)}>正式扩写</button>
      </div>
      {launchError ? <ErrorBanner title="无法启动扩写" code={launchError.code} message={launchError.message} hint={launchError.hint} /> : null}
      {pollError ? <ErrorBanner title="无法读取作业" code={pollError.code} message={pollError.message} onRetry={() => { setPollError(null); setRetry(retry + 1); }} /> : null}
      <p role="status" className="text-sm">{job ? "作业" + states[job.status] : ""}</p>
      {job ? <p className="break-all font-mono text-xs text-muted">{job.job_id}</p> : null}
      {job?.error ? <ErrorBanner title="扩写失败" code={job.error.error_code} message={job.error.message} hint={job.error.hint} /> : null}
      {report?.validation ? <Report report={report} /> : null}
    </section>
  );
}
