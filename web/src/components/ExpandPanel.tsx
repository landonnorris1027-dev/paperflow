import { useEffect, useRef, useState } from "react";

import { api, toApiError, type ApiError } from "../api/client";
import type { AgentPermissionChoice, AgentRuntimeSummary, ExpansionJobReport, JobView, ProtocolAgent, ProtocolAgentSelection } from "../api/types";
import { ErrorBanner } from "./Feedback";

const button = "rounded-sm border border-line-strong px-3 py-2 text-sm hover:bg-surface disabled:opacity-50";
const states = { queued: "排队中", running: "运行中", succeeded: "已成功", failed: "已失败" };
const validationLabels = { passed: "通过", failed: "未通过", not_run: "未运行" };
const textBlock = "max-h-52 overflow-auto whitespace-pre-wrap break-words rounded-sm border border-line bg-surface p-3 font-mono text-xs";
const agentNames = { codex: "Codex", opencode: "OpenCode", antigravity: "Antigravity" };

function AgentSettings({ disabled, onSaved }: { disabled: boolean; onSaved: () => void }) {
  const [agents, setAgents] = useState<ProtocolAgent[]>([]);
  const [selection, setSelection] = useState<ProtocolAgentSelection>({ agent: "codex", model: null, executable: null });
  const [models, setModels] = useState<string[]>([]);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<ApiError | null>(null);
  useEffect(() => {
    let live = true;
    void api.agentOptions().then((settings) => {
      if (!live) return;
      setAgents(settings.agents);
      if (settings.selection) setSelection(settings.selection);
    }).catch((cause: unknown) => {
      const failure = toApiError(cause);
      if (live && failure.status !== 404) setError(failure);
    });
    return () => { live = false; };
  }, []);

  async function update(save: boolean) {
    setBusy(true); setError(null);
    try {
      if (save) {
        await api.selectAgent(selection);
        onSaved();
      } else {
        const available = await api.probeAgent(selection);
        setModels(available.models);
        setSelection({ ...selection, model: available.models.includes(selection.model ?? "")
          ? selection.model : available.default_model });
      }
    } catch (cause) { setError(toApiError(cause)); }
    finally { setBusy(false); }
  }

  if (!agents.length && !error) return null;
  return (
    <form className="space-y-3" onSubmit={(event) => { event.preventDefault(); void update(true); }}>
      {agents.length ? <fieldset disabled={busy || disabled} className="space-y-2">
        <label className="flex flex-wrap items-center gap-2 text-sm">工作区 Agent
          <select className={button} value={selection.agent} onChange={(event) => {
            setSelection({ agent: event.target.value as ProtocolAgent, model: null, executable: null });
            setModels([]); setError(null);
          }}>
            {agents.map((id) => <option key={id} value={id}>{agentNames[id]}</option>)}
          </select>
        </label>
        <label className="flex flex-wrap items-center gap-2 text-sm">可执行文件
          <input className={button} value={selection.executable ?? ""} placeholder="自动查找" onChange={(event) => {
            setSelection({ ...selection, executable: event.target.value || null }); setModels([]);
          }} />
        </label>
        <label className="flex flex-wrap items-center gap-2 text-sm">模型
          <select className={button} value={selection.model ?? ""} onChange={(event) => {
            setSelection({ ...selection, model: event.target.value || null });
          }}>
            <option value="">Agent 默认模型</option>
            {[...new Set([...models, ...(selection.model ? [selection.model] : [])])]
              .map((model) => <option key={model} value={model}>{model}</option>)}
          </select>
        </label>
        <div className="flex flex-wrap gap-2">
          <button className={button} type="button" onClick={() => void update(false)}>探测 Agent</button>
          <button className={button} type="submit">保存选择</button>
        </div>
      </fieldset> : null}
      <p role="status" className="text-xs text-muted">{busy ? "正在连接本机 Agent…" : ""}</p>
      {error ? <ErrorBanner title="Agent 不可用" code={error.code} message={error.message} hint={error.hint} /> : null}
    </form>
  );
}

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
            {agent.agent ? <div><dt className="inline text-muted">Agent </dt><dd className="inline">{agentNames[agent.agent]} · {agent.model ?? "—"}</dd></div> : null}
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
  const statusRef = useRef<HTMLParagraphElement>(null);
  const answeredRequest = useRef<string | null>(null);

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

  useEffect(() => {
    if (!active) return;
    let current = true;
    void api.latestExpansion(slotId).then(({ job: latest }) => {
      if (current && latest) setJob((known) => known ?? latest);
    }).catch((cause: unknown) => {
      if (current) setLaunchError(toApiError(cause));
    });
    return () => { current = false; };
  }, [active, slotId]);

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
        if (next.permission?.request_id === answeredRequest.current) delete next.permission;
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

  async function act(action: "cancel" | "confirm") {
    if (!job || submitting) return;
    setSubmitting(true); setLaunchError(null);
    try {
      setJob((await api.agentJobAction(job.job_id, action)).job);
      if (action === "confirm") await onPublished(slotId);
    } catch (cause) { setLaunchError(toApiError(cause)); }
    finally { setSubmitting(false); }
  }

  const report = (job?.result ?? job?.error?.details) as ExpansionJobReport | undefined;
  const permission = job?.permission;
  const protocol = permission?.agent ?? runtime?.protocol;

  async function answer(decision: AgentPermissionChoice) {
    if (!jobId || !permission || submitting) return;
    setSubmitting(true); setLaunchError(null);
    try {
      const { job: updated } = await api.answerAgentPermission(jobId, permission.request_id, decision);
      answeredRequest.current = permission.request_id;
      setJob(updated);
      statusRef.current?.focus();
    } catch (cause) { setLaunchError(toApiError(cause)); }
    finally { setSubmitting(false); }
  }

  return (
    <section className="space-y-4 border-t border-line px-6 py-5" aria-label="本机 Agent 扩写">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <h3 className="text-sm font-semibold">本机 Agent 扩写</h3>
        <button type="button" className={button} onClick={() => { setRuntime(null); setRuntimeError(null); setRuntimeRevision(runtimeRevision + 1); }}>重新读取运行配置</button>
      </div>
      {active ? <AgentSettings disabled={pending || submitting} onSaved={() => setRuntimeRevision((v) => v + 1)} /> : null}
      {runtimeError ? <ErrorBanner title="运行配置不可用" code={runtimeError.code} message={runtimeError.message} hint={runtimeError.hint} /> : null}
      {runtime ? <p className="text-xs text-muted">配置 v{runtime.version} · 超时 {runtime.timeout_seconds} 秒 · {runtime.prompt_mode} → {runtime.output_mode} · {runtime.delivery_mode} / {runtime.output_format}</p> : null}
      {protocol ? <p className="text-xs text-muted">当前 Agent 为 {agentNames[protocol]}。作者确认后发布通过校验的候选。</p>
        : runtime ? <p className="text-xs text-muted">试运行生成候选。正式扩写通过校验后会替换当前槽位正文。</p> : null}
      <div className="flex flex-wrap gap-2">
        <button type="button" className={button} disabled={!runtime || pending || submitting} onClick={() => void start(true)}>{protocol ? "生成候选" : "试运行"}</button>
        {runtime && !protocol ? <button type="button" className={button + " text-accent"} disabled={pending || submitting} onClick={() => void start(false)}>正式扩写</button> : null}
        {job?.kind === "protocol_expand" && pending ? <button type="button" className={button} disabled={submitting} onClick={() => void act("cancel")}>取消任务</button> : null}
        {report?.can_confirm && !report.published && job?.status === "succeeded" ? <button type="button" className={button + " text-accent"} disabled={submitting} onClick={() => void act("confirm")}>确认并发布</button> : null}
      </div>
      {permission && (
        <div className="space-y-2 rounded-sm border border-line-strong bg-surface p-3 text-sm">
          <h4 className="font-semibold">{agentNames[permission.agent]} 请求权限</h4>
          <p className="wrap-anywhere">{permission.title}</p>
          {permission.read_paths.length > 0 ? <>
            <p className="text-muted">
              {permission.agent === "codex"
                ? "允许后，Codex 在本轮结束前可以读取隔离目录中的以下文件。"
                : "允许后，Agent 可在本次操作中读取隔离目录中的以下文件。"}
            </p>
            <ul className="list-disc space-y-1 pl-5">
              {permission.read_paths.map((path, index) => (
                <li key={index} className="wrap-anywhere font-mono text-xs">{path}</li>
              ))}
            </ul>
          </> : <p className="text-muted">候选任务只允许对已核对的隔离文件授权读取。</p>}
          <div className="flex flex-wrap gap-2">
            <button type="button" className={button} disabled={submitting} onClick={() => void answer("deny")}>拒绝并停止任务</button>
            {permission.read_paths.length > 0 && (
              <button type="button" className={button} disabled={submitting} onClick={() => void answer("allow_once")}>
                {permission.agent === "codex" ? "允许本轮读取" : "允许读取一次"}
              </button>
            )}
          </div>
        </div>
      )}
      {launchError ? <ErrorBanner title="扩写操作失败" code={launchError.code} message={launchError.message} hint={launchError.hint} /> : null}
      {pollError ? <ErrorBanner title="无法读取作业" code={pollError.code} message={pollError.message} onRetry={() => { setPollError(null); setRetry(retry + 1); }} /> : null}
      <p ref={statusRef} tabIndex={-1} role="status" className="text-sm">
        {permission ? `${agentNames[permission.agent]} 正在等待你应答权限请求。` : job ? "作业" + states[job.status] : ""}
        {!permission && pending && job?.logs.length ? ` · ${job.logs.at(-1)}` : ""}
      </p>
      {job ? <p className="break-all font-mono text-xs text-muted">{job.job_id}</p> : null}
      {job?.error ? <ErrorBanner title="扩写失败" code={job.error.error_code} message={job.error.message} hint={job.error.hint} /> : null}
      {report?.validation ? <Report report={report} /> : null}
    </section>
  );
}
