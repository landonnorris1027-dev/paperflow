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

export function LatexExportModal({
  open,
  onClose,
}: {
  open: boolean;
  onClose: () => void;
}) {
  const [options, setOptions] = useState<MigrationOptions | null>(null);
  const [history, setHistory] = useState<MigrationSummary[]>([]);
  const [job, setJob] = useState<JobView | null>(null);
  const [report, setReport] = useState<MigrationReport | null>(null);
  const [branch, setBranch] = useState("submission/journal");
  const [template, setTemplate] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<ApiError | null>(null);
  const [papilotNotice, setPapilotNotice] = useState("");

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
        setJob(res.job);
        if (res.job.status === "succeeded" || res.job.status === "failed") {
          const payload = res.job.status === "failed" ? res.job.error?.details : res.job.result;
          const record = payload?.report as { migration_id?: string } | undefined;
          if (record?.migration_id) {
            const detail = await api.migration(record.migration_id);
            if (!stopped) setReport(detail.report);
          }
          await load();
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

  async function handleStart(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (busy || activeJob || !branch.trim() || !template) return;
    setBusy(true);
    setError(null);
    setReport(null);
    try {
      const res = await api.startMigration({
        branch: branch.trim(),
        template,
        force: false,
      });
      setJob(res.job);
    } catch (cause) {
      setError(toApiError(cause));
    } finally {
      setBusy(false);
    }
  }

  async function openInPapilot(migrationId: string) {
    const desktop = window.paperflowWorkbench;
    if (!desktop) {
      setPapilotNotice("请在 PaperFlow 桌面端中使用「在 Papilot 中打开」。");
      return;
    }
    setPapilotNotice("");
    try {
      const res = await desktop.openPapilot(migrationId);
      setPapilotNotice(`已在 Papilot 打开：${res.main} (${res.version})`);
    } catch (cause) {
      setError(toApiError(cause));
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
          <Button type="submit" variant="primary" size="sm" disabled={busy || activeJob || !template || !branch.trim()}>
            {activeJob ? "正在生成 LaTeX…" : "生成期刊 LaTeX 分支"}
          </Button>
        </form>

        {error ? (
          <ErrorBanner
            title="LaTeX 导出失败"
            code={error.code}
            message={sanitizeWriterMessage(error.message)}
            hint={sanitizeWriterMessage(error.hint)}
          />
        ) : null}

        {report ? (
          <div className="space-y-2 rounded-md border border-line bg-surface p-3.5 text-xs">
            <p className="font-semibold text-fg">
              导出结果：{report.branch} · 编译{report.compile.ok ? "通过" : "未通过"}
            </p>
            <p className="text-muted">输出目录：{report.submission_dir}</p>
            {report.compile.ok && report.papilot.ok && !report.markdown_source_of_truth ? (
              <Button variant="soft" size="sm" onClick={() => void openInPapilot(report.migration_id)}>
                在 Papilot 中打开
              </Button>
            ) : null}
            {papilotNotice ? <p className="text-fg-soft">{papilotNotice}</p> : null}
          </div>
        ) : null}

        {history.length > 0 ? (
          <div className="space-y-2 border-t border-line pt-3">
            <h3 className="text-xs font-semibold text-muted">近期导出分支</h3>
            <ul className="space-y-1.5 text-xs">
              {history.slice(0, 5).map((item) => (
                <li key={item.migration_id} className="flex items-center justify-between gap-2 rounded border border-line px-3 py-2">
                  <span className="truncate font-mono text-fg">{item.branch}</span>
                  <div className="flex shrink-0 items-center gap-2">
                    <span className="text-muted">{new Date(item.created_at).toLocaleDateString()}</span>
                    <Button
                      variant="ghost"
                      size="xs"
                      onClick={() => void api.migration(item.migration_id).then((d) => setReport(d.report))}
                    >
                      查看
                    </Button>
                  </div>
                </li>
              ))}
            </ul>
          </div>
        ) : null}
      </div>
    </ModalDialog>
  );
}
