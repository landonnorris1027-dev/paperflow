import { useCallback, useEffect, useState } from "react";
import type { FormEvent } from "react";

import { api, toApiError, type ApiError } from "../../api/client";
import type { JobView, MigrationOptions, MigrationReport, MigrationSummary } from "../../api/types";
import { sanitizeWriterMessage } from "../../lib/uiText";
import { ErrorBanner } from "../Feedback";
import { Button } from "../ui/button";
import { ModalDialog } from "../ui/dialog";
import { Input } from "../ui/input";
import { Select } from "../ui/select";
import {
  ExportConflictRecoveryBar,
  type ExportDocumentGuardProps,
} from "./ExportGuardPanel";
import { PapilotEvidence } from "./PapilotEvidence";

const comparisonRows = [
  ["formulas", "公式"], ["figures", "图"], ["tables", "表"],
  ["citations", "文献引用"], ["cross_references", "交叉引用"],
] as const;

export function LatexExportModal({
  open,
  onClose,
  docSha256,
  saveError,
  conflictDocSha256,
  onPrepareExport,
  onForceOverwriteSave,
  onUseDiskVersion,
  onRefreshDocument,
}: {
  open: boolean;
  onClose: () => void;
} & ExportDocumentGuardProps) {
  const [options, setOptions] = useState<MigrationOptions | null>(null);
  const [history, setHistory] = useState<MigrationSummary[]>([]);
  const [job, setJob] = useState<JobView | null>(null);
  const [report, setReport] = useState<MigrationReport | null>(null);
  const [branch, setBranch] = useState("submission/journal");
  const [template, setTemplate] = useState("");
  const [busy, setBusy] = useState(false);
  const [stageText, setStageText] = useState("");
  const [exportedSourceSha, setExportedSourceSha] = useState<string | null>(null);
  const [guardMessage, setGuardMessage] = useState<string | null>(null);
  const [guardConflictSha, setGuardConflictSha] = useState<string | null>(null);
  const [error, setError] = useState<ApiError | null>(null);
  const [papilotNotice, setPapilotNotice] = useState("");
  const [papilotUrl, setPapilotUrl] = useState<string | null>(null);
  const [papilotBusy, setPapilotBusy] = useState(false);
  const [force, setForce] = useState(false);
  const [confirmation, setConfirmation] = useState("");
  const forceConfirmed = !force || Boolean(options?.force_confirmation && confirmation === options.force_confirmation);

  async function viewReport(id: string) {
    setError(null);
    setReport(null);
    try {
      setReport((await api.migration(id)).report);
    } catch (cause) {
      setError(toApiError(cause));
    }
  }

  const load = useCallback(async () => {
    setError(null);
    try {
      const [opt, list] = await Promise.all([api.migrationOptions(), api.migrations()]);
      setOptions(opt);
      setTemplate((cur) => (opt.templates.includes(cur) ? cur : opt.templates[0] ?? ""));
      setJob(opt.last_job);
      setHistory(list.migrations);
    } catch (cause) {
      setError(toApiError(cause));
    }
  }, []);

  useEffect(() => {
    if (open) void load();
  }, [open, load]);

  const activeJob = job?.status === "queued" || job?.status === "running";

  useEffect(() => {
    if (!open || !job || !activeJob) return;
    let stopped = false;
    const timer = window.setTimeout(async () => {
      try {
        const res = await api.job(job.job_id);
        if (stopped) return;
        if (res.job.status === "succeeded" || res.job.status === "failed") {
          const payload = res.job.status === "failed" ? res.job.error?.details : res.job.result;
          const record = payload?.report as { migration_id?: string } | undefined;
          let fetchedReport: MigrationReport | null = null;
          if (record?.migration_id) {
            const detail = await api.migration(record.migration_id);
            fetchedReport = detail.report;
          }
          if (stopped) return;
          if (fetchedReport) setReport(fetchedReport);
          setJob(res.job);
          void load();
        } else {
          setJob(res.job);
        }
      } catch (cause) {
        if (!stopped) setError(toApiError(cause));
      }
    }, 750);
    return () => {
      stopped = true;
      window.clearTimeout(timer);
    };
  }, [open, job, activeJob, load]);

  async function triggerMigration(options?: {
    skipPrepare?: boolean;
    expectedDocSha256Override?: string | null;
  }) {
    if (busy || activeJob || !branch.trim() || !template || !forceConfirmed) return;
    setBusy(true);
    setError(null);
    setGuardMessage(null);
    setGuardConflictSha(null);
    setReport(null);
    try {
      let lockedSha: string | null = options?.expectedDocSha256Override ?? docSha256 ?? null;
      if (onPrepareExport && !options?.skipPrepare) {
        setStageText("正在保存未落盘改动并锁定文稿版本…");
        const prep = await onPrepareExport();
        if (!prep.ready) {
          setGuardMessage(prep.reason ?? "保存未完成，已阻止生成旧版 LaTeX。");
          setGuardConflictSha(prep.conflictDiskSha256 ?? conflictDocSha256 ?? null);
          return;
        }
        lockedSha = prep.docSha256;
      }
      if (onPrepareExport && !lockedSha) {
        setGuardMessage("未能确认文稿版本，请重新加载文稿后再导出。");
        return;
      }

      setStageText("正在冻结待迁徙主稿并提交期刊模板编译任务…");
      const res = await api.startMigration({
        branch: branch.trim(),
        template,
        force,
        ...(force ? { confirm: confirmation } : {}),
        ...(lockedSha ? { expected_doc_sha256: lockedSha } : {}),
      });
      setExportedSourceSha(res.source_doc_sha256 ?? lockedSha);
      setJob(res.job);
      setConfirmation("");
    } catch (cause) {
      const apiErr = toApiError(cause);
      setError(apiErr);
      if (apiErr.code === "ERR_DOC_VERSION_CONFLICT") {
        setGuardMessage(apiErr.message);
      }
    } finally {
      setStageText("");
      setBusy(false);
    }
  }

  async function handleStart(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    await triggerMigration();
  }

  async function openInPapilot(migrationId: string) {
    setPapilotNotice("");
    setPapilotUrl(null);
    setPapilotBusy(true);
    setError(null);
    const desktop = window.paperflowWorkbench;
    const tab = desktop ? null : window.open("about:blank", "_blank");
    if (tab) tab.opener = null;
    try {
      if (desktop) {
        const res = await desktop.openPapilot(migrationId);
        setPapilotNotice(`已在 Papilot 打开：${res.main} (${res.version})`);
      } else {
        const res = await api.openPapilot(migrationId);
        setPapilotUrl(res.url);
        if (tab && !tab.closed) tab.location.replace(res.url);
        setPapilotNotice(`Papilot 已就绪：${res.main_file} (${res.version})`);
      }
    } catch (cause) {
      tab?.close();
      setError(toApiError(cause));
    } finally {
      setPapilotBusy(false);
    }
  }

  return (
    <ModalDialog
      open={open}
      onClose={onClose}
      title="导出 LaTeX / 在 Papilot 中打开"
      description="将当前论文按目标期刊模板生成 LaTeX 分支，完成后可直接在 Papilot 中精修排版。"
      maxWidthClass="max-w-2xl"
    >
      <div className="space-y-4">
        <form onSubmit={(event) => void handleStart(event)} className="space-y-3 rounded-md border border-line bg-surface-subtle p-4">
          <div className="grid gap-3 sm:grid-cols-2">
            <label className="space-y-1 text-xs">
              <span className="font-medium text-muted">目标投稿分支</span>
              <Input
                value={branch}
                onChange={(event) => setBranch(event.target.value)}
                required
                disabled={busy || activeJob}
              />
            </label>
            <label className="space-y-1 text-xs">
              <span className="font-medium text-muted">期刊 LaTeX 模板</span>
              <Select
                value={template}
                onChange={(event) => setTemplate(event.target.value)}
                disabled={busy || activeJob}
              >
                {!options?.templates.length ? <option value="">未检测到模板</option> : null}
                {options?.templates.map((item) => (
                  <option key={item} value={item}>
                    {item}
                  </option>
                ))}
              </Select>
            </label>
          </div>
          <label className="flex items-center gap-2 text-xs">
            <input type="checkbox" checked={force} disabled={busy || activeJob} onChange={(event) => {
              setForce(event.target.checked);
              setConfirmation("");
            }} />
            复用已有候选分支
          </label>
          {force && options?.force_confirmation ? (
            <label className="block space-y-1 text-xs">
              <span>已有输出目录将保留。输入 {options.force_confirmation} 确认复用。</span>
              <Input value={confirmation} disabled={busy || activeJob} onChange={(event) => setConfirmation(event.target.value)} />
            </label>
          ) : null}
          <div className="flex items-center justify-between gap-2">
            <Button type="submit" variant="primary" size="sm" disabled={busy || activeJob || !template || !branch.trim() || !forceConfirmed}>
              {busy ? (stageText || "正在校验版本…") : activeJob ? "正在生成 LaTeX…" : "生成期刊 LaTeX 分支"}
            </Button>
            {(exportedSourceSha || docSha256) ? (
              <span className="font-mono text-[10.5px] text-muted">
                源稿版本 {(exportedSourceSha ?? docSha256 ?? "").slice(0, 12)}
              </span>
            ) : null}
          </div>
        </form>

        <ExportConflictRecoveryBar
          guardMessage={guardMessage ?? (saveError ? saveError.message : null)}
          conflictDocSha256={guardConflictSha ?? conflictDocSha256 ?? null}
          error={error}
          busy={busy || activeJob}
          onRetry={() => void triggerMigration()}
          onForceOverwriteSave={onForceOverwriteSave}
          onUseDiskVersion={onUseDiskVersion}
          onRefreshAndRetry={
            onRefreshDocument
              ? async () => {
                  const refreshedSha = await onRefreshDocument();
                  if (!refreshedSha) {
                    setGuardMessage("刷新失败，请重新加载文稿后再导出。");
                    return;
                  }
                  await triggerMigration({
                    skipPrepare: true,
                    ...(typeof refreshedSha === "string"
                      ? { expectedDocSha256Override: refreshedSha }
                      : {}),
                  });
                }
              : undefined
          }
        />

        {error && error.code !== "ERR_DOC_VERSION_CONFLICT" ? (
          <ErrorBanner
            title="LaTeX 导出失败"
            code={error.code}
            message={sanitizeWriterMessage(error.message)}
            hint={sanitizeWriterMessage(error.hint)}
          />
        ) : null}

        {job?.status === "failed" && job.error ? (
          <ErrorBanner title="LaTeX 生成任务失败" code={job.error.error_code} message={job.error.message} hint={job.error.hint} />
        ) : null}

        {report ? (
          <div className="space-y-2 rounded-md border border-line bg-surface p-3.5 text-xs">
            <p className="font-semibold text-fg">
              导出结果：{report.branch} · 编译{report.compile.ok ? "通过" : "未通过"}
            </p>
            <p className="text-muted">输出目录：{report.submission_dir}</p>
            {report.source_doc_sha256 ? (
              <p className="text-muted">
                锁定源稿版本：<code className="font-mono">{report.source_doc_sha256.slice(0, 12)}</code>
              </p>
            ) : null}
            <p className="text-muted">交接提交：{report.handoff_commit ?? "尚未生成"} · 真源：{report.markdown_source_of_truth ? "Markdown" : "LaTeX"}</p>
            <p className="break-all text-muted">编译日志：{report.compile.log_path}</p>
            <details className="space-y-2">
              <summary className="cursor-pointer font-medium">迁徙校验详情</summary>
              <dl className="space-y-1 break-words text-muted">
                <div><dt className="inline">Pandoc 版本 </dt><dd className="inline">{report.pandoc_version}</dd></div>
                <div><dt className="inline">模板 SHA-256 </dt><dd className="inline font-mono">{report.template_sha256}</dd></div>
                <div><dt className="inline">文档类 </dt><dd className="inline">{report.document_class} {report.class_version} · {report.class_sha256}</dd></div>
                <div><dt className="inline">Papilot 验证 </dt><dd className="inline">{report.papilot.ok ? "通过" : "未通过"} · {sanitizeWriterMessage(report.papilot.detail)}</dd></div>
              </dl>
              <table className="w-full text-left">
                <caption className="py-1 text-left">迁徙前后对象计数</caption>
                <thead><tr><th scope="col">对象</th><th scope="col">Markdown</th><th scope="col">LaTeX</th></tr></thead>
                <tbody>
                  {comparisonRows.map(([key, label]) => (
                    <tr className="border-t border-line" key={key}>
                      <th scope="row" className="font-normal">{label}</th>
                      <td>{report.source[key]}</td><td>{report.latex[key]}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
              {report.differences.length ? (
                <ul aria-label="迁徙差异位置" className="space-y-1 text-warn">
                  {report.differences.map((difference, index) => (
                    <li key={index} className="break-words">
                      {sanitizeWriterMessage(difference.message)}
                      {(difference.source_locations?.length ? difference.source_locations :
                        difference.source_lines.map((line) => (report.source_files?.length ?? 0) > 1
                          ? `合并稿第 ${line} 行` : `${report.draft_file}:${line}`))
                        .map((location) => ` · ${location}`)}
                      {difference.latex_lines.map((line) => ` · main.tex:${line}`)}
                    </li>
                  ))}
                </ul>
              ) : null}
            </details>
            {[
              ...report.failure_reasons, ...report.compile.warnings,
              ...[...report.compile.undefined_references, ...report.compile.undefined_citations, ...report.compile.errors]
                .map((issue) => `${issue.file}${issue.line === null ? "" : `:${issue.line}`} · ${issue.message}`),
            ].map((item, index) => <p key={index} className="break-words text-warn">{sanitizeWriterMessage(item)}</p>)}
            {report.handoff_commit && report.compile.ok && report.papilot.ok && !report.markdown_source_of_truth ? (
              <Button variant="soft" size="sm" disabled={papilotBusy} onClick={() => void openInPapilot(report.migration_id)}>
                {papilotBusy ? "正在启动 Papilot…" : "在 Papilot 中打开"}
              </Button>
            ) : null}
            {papilotNotice ? <p className="text-fg-soft">{papilotNotice}</p> : null}
            {papilotUrl ? (
              <a href={papilotUrl} target="_blank" rel="noopener noreferrer" className="text-accent underline">
                打开 Papilot 窗口
              </a>
            ) : null}
          </div>
        ) : null}

        {history.length > 0 ? (
          <div className="space-y-2 border-t border-line pt-3">
            <h3 className="text-xs font-semibold text-muted">导出分支历史</h3>
            <ul className="space-y-1.5 text-xs">
              {history.map((item) => (
                <li key={item.migration_id} className="flex items-center justify-between gap-2 rounded border border-line px-3 py-2">
                  <span className="truncate font-mono text-fg">{item.branch}</span>
                  <div className="flex shrink-0 items-center gap-2">
                    <span className="text-muted">{new Date(item.created_at).toLocaleDateString()}</span>
                    <Button
                      variant="ghost"
                      size="xs"
                      onClick={() => void viewReport(item.migration_id)}
                    >
                      查看
                    </Button>
                  </div>
                </li>
              ))}
            </ul>
          </div>
        ) : null}
        {window.paperflowWorkbench ? <PapilotEvidence /> : null}
      </div>
    </ModalDialog>
  );
}
