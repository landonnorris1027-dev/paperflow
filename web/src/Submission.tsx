import { useCallback, useEffect, useRef, useState } from "react";
import type { FormEvent } from "react";

import { api, ApiError } from "./api/client";
import type { JobView, MigrationOptions, MigrationReport, MigrationSummary, PapilotEvidenceItem } from "./api/types";
import { ErrorBanner } from "./components/Feedback";

const panel = "space-y-4 rounded-md border border-line bg-surface p-5";
const input = "w-full rounded-sm border border-line-strong bg-canvas px-3 py-2";
const button = "rounded-sm border border-line-strong px-4 py-2 hover:bg-surface-raised disabled:opacity-50";

const counts = [
  ["formulas", "公式"], ["figures", "图"], ["tables", "表"],
  ["citations", "文献引用"], ["cross_references", "交叉引用"],
] as const;
const status = { queued: "排队中", running: "运行中", succeeded: "已完成", failed: "失败" };
const active = (job: JobView | null) => job?.status === "queued" || job?.status === "running";

declare global {
  interface Window {
    paperflowWorkbench?: {
      openPapilot: (migrationId: string) => Promise<{ main: string; version: string }>;
    };
  }
}

function PapilotHandoff({ migrationId }: { migrationId: string }) {
  const desktop = window.paperflowWorkbench;
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [opened, setOpened] = useState<{ main: string; version: string }>();
  const [items, setItems] = useState<PapilotEvidenceItem[]>([]);
  const [evidenceError, setEvidenceError] = useState("");
  const [copied, setCopied] = useState(false);
  useEffect(() => {
    if (!desktop) return;
    let live = true;
    void api.papilotEvidence().then(({ items: selected }) => { if (live) setItems(selected); })
      .catch((failure: unknown) => { if (live) setEvidenceError(String(failure)); });
    return () => { live = false; };
  }, [desktop]);
  if (!desktop) return null;
  async function open() {
    setBusy(true); setError(""); setOpened(undefined);
    try { setOpened(await desktop!.openPapilot(migrationId)); }
    catch (failure) { setError(failure instanceof Error ? failure.message : String(failure)); }
    finally { setBusy(false); }
  }
  async function remove(cardId: string) {
    try {
      await api.removePapilotEvidence(cardId);
      setItems((selected) => selected.filter((item) => item.card_id !== cardId));
      setCopied(false);
    } catch (failure) { setEvidenceError(String(failure)); }
  }
  const summary = items.map((item) => [
    `[@${item.citation}] · 物理第 ${item.page} 页 · PDF SHA-256 ${item.pdf_sha256}`,
    `槽位 ${item.slot_id} · 核验时正文版本 ${item.content_hash}`,
    `核对摘录：${item.excerpt}`,
    `草稿论断：${item.claim}`,
    `Agent 判断（${item.judgment.supports_claim ? "支持" : "不支持"}）：${item.judgment.reasoning}`,
  ].join("\n")).join("\n\n");
  return (
    <div className="space-y-2">
      <button type="button" className={button} disabled={busy} onClick={() => void open()}>在 Papilot 打开</button>
      <p role="status" className="break-all text-muted">
        {busy ? "正在核对分支和主文件…" : opened ? `Papilot ${opened.version} · ${opened.main}` : ""}
      </p>
      {opened && <p className="text-muted">本次交接未配置 PaperFlow MCP。</p>}
      {error && <ErrorBanner title="无法打开 Papilot" code="ERR_PAPILOT_OPEN" message={error} />}
      {items.length > 0 && <details className="space-y-2 rounded-sm border border-line p-3">
        <summary className="cursor-pointer">作者选定的核验证据 · {items.length} 条</summary>
        <ul className="space-y-2">
          {items.map((item) => <li key={item.card_id} className="flex items-center gap-2">
            <span className="wrap-anywhere">{item.citation} · 第 {item.page} 页</span>
            <button type="button" className={button} onClick={() => void remove(item.card_id)}>移除</button>
          </li>)}
        </ul>
        <label className="block space-y-1">可粘贴到 Papilot 的摘要
          <textarea className={input + " min-h-32"} readOnly value={summary} />
        </label>
        <button type="button" className={button} onClick={() => void navigator.clipboard.writeText(summary)
          .then(() => setCopied(true), () => setEvidenceError("请选中上方摘要并复制。"))}>复制摘要</button>
        <span role="status" className="ms-2 text-muted">{copied ? "已复制" : ""}</span>
      </details>}
      {evidenceError && <p role="alert" className="text-error">{evidenceError}</p>}
    </div>
  );
}

function Report({ report }: { report: MigrationReport }) {
  const compile = report.compile;
  const issues = [...compile.undefined_references, ...compile.undefined_citations, ...compile.errors];
  const fields = [
    ["真源", report.markdown_source_of_truth ? "Markdown" : "LaTeX"],
    ["草稿", report.draft_file],
    ["候选目录", report.submission_dir],
    ["Pandoc", report.pandoc_version],
    ["模板", report.template_path],
    ["模板 SHA-256", report.template_sha256],
    ["文档类", [report.document_class, report.class_version].filter(Boolean).join(" · ")],
    ["文档类 SHA-256", report.class_sha256],
    ["编译", `${compile.ok ? "通过" : "失败"} · 退出码 ${compile.exit_code}`],
    ["TeX 日志", compile.log_path],
    ["PDF", compile.pdf_path ?? "未生成"],
    ["交接提交", report.handoff_commit ?? "无"],
    ["Papilot 加载", `${report.papilot.ok ? "通过" : report.papilot.method} · ${report.papilot.detail}`],
    ["Papilot 项目 ID", report.papilot.project_id ?? "无"],
  ];
  return (
    <section className={panel} aria-labelledby="migration-report">
      <h2 id="migration-report" className="text-lg font-semibold">迁徙报告 · {report.branch}</h2>
      <dl className="grid gap-3 sm:grid-cols-[max-content_1fr]">
        {fields.map(([label, value]) => (
          <div className="contents" key={label}>
            <dt className="text-muted">{label}</dt>
            <dd className="min-w-0 break-all font-mono">{value}</dd>
          </div>
        ))}
      </dl>
      {report.handoff_commit && !report.markdown_source_of_truth && compile.ok && report.papilot.ok
        && <PapilotHandoff key={report.migration_id} migrationId={report.migration_id} />}
      <table className="w-full text-left">
        <caption className="py-2 text-left font-semibold">对象计数</caption>
        <thead><tr><th scope="col">类型</th><th scope="col">Markdown</th><th scope="col">LaTeX</th></tr></thead>
        <tbody>
          {counts.map(([key, label]) => (
            <tr className="border-t border-line" key={key}>
              <th scope="row" className="py-1 font-normal">{label}</th>
              <td>{report.source[key]}</td><td>{report.latex[key]}</td>
            </tr>
          ))}
        </tbody>
      </table>
      {(report.failure_reasons.length > 0 || compile.warnings.length > 0) && (
        <ul className="list-disc space-y-1 break-words pl-5">
          {[...report.failure_reasons, ...compile.warnings].map((reason, index) => <li key={index}>{reason}</li>)}
        </ul>
      )}
      {(report.differences.length > 0 || issues.length > 0) && (
        <ul aria-label="差异与编译问题" className="list-disc space-y-1 break-words pl-5 text-error">
          {report.differences.map((diff, index) => (
            <li key={`diff-${index}`}>
              {diff.message}
              {diff.source_lines.map((line) => ` · ${report.draft_file}:${line}`)}
              {diff.latex_lines.map((line) => ` · main.tex:${line}`)}
            </li>
          ))}
          {issues.map((issue, index) => (
            <li key={`issue-${index}`}>
              {issue.file}{issue.line === null ? "" : `:${issue.line}`} {issue.message}
            </li>
          ))}
        </ul>
      )}
    </section>
  );
}

export default function Submission() {
  const [options, setOptions] = useState<MigrationOptions | null>(null);
  const [history, setHistory] = useState<MigrationSummary[]>([]);
  const [unreadable, setUnreadable] = useState<string[]>([]);
  const [job, setJob] = useState<JobView | null>(null);
  const [report, setReport] = useState<MigrationReport | null>(null);
  const [error, setError] = useState<ApiError | null>(null);
  const [branch, setBranch] = useState("");
  const [template, setTemplate] = useState("");
  const [force, setForce] = useState(false);
  const [confirm, setConfirm] = useState("");
  const [submitting, setSubmitting] = useState(false);
  const dialog = useRef<HTMLDialogElement>(null);
  const detailRequest = useRef(0);

  const showError = useCallback((cause: unknown) => {
    setError(cause instanceof ApiError ? cause : new ApiError("ERR_INTERNAL", String(cause), "", 0));
  }, []);
  const refreshHistory = useCallback(async () => {
    const data = await api.migrations();
    setHistory(data.migrations);
    setUnreadable(data.unreadable);
  }, []);
  const openReport = useCallback(async (id: string) => {
    const request = ++detailRequest.current;
    setReport(null);
    try {
      const data = await api.migration(id);
      if (request === detailRequest.current) setReport(data.report);
    } catch (cause) {
      if (request === detailRequest.current) showError(cause);
    }
  }, [showError]);
  const refresh = useCallback(async () => {
    setError(null);
    try {
      const data = await api.migrationOptions();
      setOptions(data);
      setTemplate((current) => data.templates.includes(current) ? current : data.templates[0] ?? "");
      setJob(data.last_job);
      await refreshHistory();
    } catch (cause) {
      showError(cause);
    }
  }, [refreshHistory, showError]);

  useEffect(() => { void refresh(); }, [refresh]);
  useEffect(() => {
    if (!job) return;
    if (!active(job)) {
      const payload = job.status === "failed" ? job.error?.details : job.result;
      const record = payload?.report;
      if (record && typeof record === "object" && "migration_id" in record &&
          typeof record.migration_id === "string") {
        void openReport(record.migration_id);
      }
      void refreshHistory().catch(showError);
      return;
    }
    let stopped = false;
    const timer = window.setTimeout(async () => {
      try {
        const data = await api.job(job.job_id);
        if (!stopped) setJob(data.job);
      } catch (cause) {
        if (!stopped) showError(cause);
      }
    }, 750);
    return () => {
      stopped = true;
      window.clearTimeout(timer);
    };
  }, [job, openReport, refreshHistory, showError]);

  async function start(word?: string) {
    setSubmitting(true);
    setError(null);
    detailRequest.current += 1;
    setReport(null);
    try {
      const data = await api.startMigration({ branch: branch.trim(), template, force, confirm: word });
      setJob(data.job);
      setConfirm("");
    } catch (cause) {
      showError(cause);
    } finally {
      setSubmitting(false);
    }
  }

  function onSubmit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (force) {
      setConfirm("");
      dialog.current?.showModal();
    } else {
      void start();
    }
  }

  return (
    <main className="mx-auto max-w-5xl space-y-6 px-6 py-8 text-sm">
      <a href="/" className="text-accent hover:underline">返回工作区</a>
      <h1 className="text-2xl font-semibold">期刊迁徙与 Papilot 交接</h1>
      {error && (
        <ErrorBanner title="请求失败" code={error.code} message={error.message} hint={error.hint}
          onRetry={() => void refresh()} />
      )}
      <form className={panel} onSubmit={onSubmit}>
        <fieldset className="space-y-4" disabled={!options || submitting || active(job)}>
          <legend className="mb-3 font-semibold">迁徙选项</legend>
          <label className="block space-y-1">
            <span>候选 Git 分支</span>
            <input className={input} required placeholder="submission/journal" value={branch}
              onChange={(event) => setBranch(event.target.value)} />
          </label>
          <label className="block space-y-1">
            <span>Pandoc 模板</span>
            <select className={input} required value={template}
              onChange={(event) => setTemplate(event.target.value)}>
              {!options?.templates.length && <option value="">无可用模板</option>}
              {options?.templates.map((name) => <option key={name}>{name}</option>)}
            </select>
          </label>
          {options && options.templates.length === 0 && (
            <p className="text-muted">将期刊模板放入工作区的 templates 目录，再重新读取。</p>
          )}
          {options && !options.papilot_source_bound && (
            <p className="text-muted">启动服务时加上 --papilot-source 才能完成 Papilot 交接。</p>
          )}
          <label className="flex items-center gap-2">
            <input type="checkbox" checked={force} onChange={(event) => setForce(event.target.checked)} />
            强制迁徙（允许复用已有候选分支）
          </label>
          <button className={button} disabled={!template || !branch.trim()}>启动迁徙</button>
        </fieldset>
        <button type="button" className={button} onClick={() => void refresh()} disabled={submitting}>
          重新读取
        </button>
      </form>
      <dialog ref={dialog} aria-labelledby="force-title"
        className="m-auto w-[min(28rem,90vw)] space-y-4 rounded-md border border-line bg-surface p-5 text-fg
          overscroll-contain backdrop:overflow-hidden backdrop:overscroll-contain backdrop:bg-black/60"
        onClose={(event) => {
          const result = event.currentTarget.returnValue;
          event.currentTarget.returnValue = "";
          if (result === "force" && options && confirm === options.force_confirmation) void start(confirm);
        }}>
        <h1 id="force-title" className="text-lg font-semibold">确认强制迁徙</h1>
        <p>目标分支为 <code className="break-all">{branch}</code>。已有输出目录会保留。</p>
        <form method="dialog" className="space-y-3">
          <label className="block space-y-1">
            <span>输入 {options?.force_confirmation} 确认</span>
            <input className={input} value={confirm} onChange={(event) => setConfirm(event.target.value)} />
          </label>
          <div className="flex gap-2">
            <button className={button} autoFocus value="cancel">取消</button>
            <button className={button} value="force" disabled={confirm !== options?.force_confirmation}>
              确认并启动
            </button>
          </div>
        </form>
      </dialog>
      {job && (
        <section className={panel} aria-labelledby="migration-job">
          <h2 id="migration-job" className="font-semibold">最近作业</h2>
          <p role="status">{status[job.status]} · <code>{job.job_id}</code></p>
          <ol className="list-decimal space-y-1 break-words pl-5" aria-label="阶段日志">
            {job.logs.map((line, index) => <li key={index}>{line}</li>)}
          </ol>
          {job.error && (
            <ErrorBanner title="迁徙失败" code={job.error.error_code} message={job.error.message}
              hint={job.error.hint} />
          )}
        </section>
      )}
      {report && <Report report={report} />}
      <section className={panel} aria-labelledby="migration-history">
        <h2 id="migration-history" className="font-semibold">迁徙历史</h2>
        {unreadable.length > 0 && <p className="break-all text-error">无法读取报告 {unreadable.join(", ")}</p>}
        {history.length === 0 && <p className="text-muted">暂无迁徙报告。</p>}
        <ul className="space-y-2">
          {history.map((item) => (
            <li key={item.migration_id}>
              <button className={`${button} w-full break-all text-left`} onClick={() => void openReport(item.migration_id)}>
                {item.branch} · {new Date(item.created_at).toLocaleString()} · {item.markdown_source_of_truth ? "Markdown 真源" : "LaTeX 真源"}
              </button>
            </li>
          ))}
        </ul>
      </section>
    </main>
  );
}
