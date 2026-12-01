import { useState } from "react";
import type { FormEvent } from "react";

import { api, ApiError, toApiError } from "../api/client";
import type {
  JobView,
  RebuttalDiffReport,
  RebuttalExportBlocker,
  RebuttalItem,
  RebuttalLetterExportRecord,
  RebuttalLetterMode,
  RebuttalLocationStatus,
  RebuttalLocationView,
  RebuttalMigrationOption,
  RebuttalVersionPreview,
} from "../api/types";
import { Badge, shortHash, type Tone } from "./Badge";
import { ErrorBanner } from "./Feedback";

const panel = "min-w-0 space-y-4 rounded-md border border-line bg-surface p-5";
const field = "w-full min-w-0 rounded-sm border border-line-strong bg-canvas px-3 py-2 text-sm text-fg";
const button =
  "rounded-sm border border-line-strong bg-surface px-3 py-2 text-sm font-medium text-fg hover:bg-surface-raised disabled:cursor-not-allowed disabled:opacity-50";

const JOB_LABEL: Record<JobView["status"], string> = {
  queued: "排队中",
  running: "运行中",
  succeeded: "已完成",
  failed: "失败",
};

const LOC_TONE: Record<RebuttalLocationStatus, Tone> = {
  verified_line: "ok",
  page_only: "warn",
  ambiguous: "orange",
  unresolved: "error",
};

const LOC_LABEL: Record<RebuttalLocationStatus, string> = {
  verified_line: "页码与行号已核实",
  page_only: "仅页码",
  ambiguous: "多解待选",
  unresolved: "未解决",
};

const ARTIFACT_LABELS: Array<[string, string]> = [
  ["revised_pdf", "返修清稿 revised.pdf"],
  ["original_pdf", "原投稿 original.pdf"],
  ["changes_pdf", "对比稿 changes.pdf"],
  ["changes_tex", "对比源码 changes.tex"],
  ["revised_synctex", "SyncTeX"],
  ["revised_recorder", "输入记录 revised.fls"],
];

function formatPdfCoord(loc: RebuttalLocationView["location"]): string {
  if (loc.pdf_page_start === null) return "未定位";
  const pagePart =
    loc.pdf_page_end !== null && loc.pdf_page_end !== loc.pdf_page_start
      ? `第 ${loc.pdf_page_start}–${loc.pdf_page_end} 页`
      : `第 ${loc.pdf_page_start} 页`;
  if (loc.printed_line_start === null) return `${pagePart}（无印刷行号）`;
  const linePart =
    loc.printed_line_end !== null && loc.printed_line_end !== loc.printed_line_start
      ? `第 ${loc.printed_line_start}–${loc.printed_line_end} 行`
      : `第 ${loc.printed_line_start} 行`;
  return `${pagePart}，${linePart}`;
}

function formatTexCoord(loc: RebuttalLocationView["location"]): string {
  if (loc.tex_line_start === null) return loc.tex_path;
  if (loc.tex_line_end !== null && loc.tex_line_end !== loc.tex_line_start) {
    return `${loc.tex_path}:${loc.tex_line_start}-${loc.tex_line_end}`;
  }
  return `${loc.tex_path}:${loc.tex_line_start}`;
}

export function DiffBuildPanel({
  roundId,
  migrations,
  runs,
  selectedRunId,
  onSelectRun,
  diffJob,
  onStartDiff,
  disabled,
}: {
  roundId: string;
  migrations: RebuttalMigrationOption[];
  runs: RebuttalDiffReport[];
  selectedRunId: string;
  onSelectRun: (runId: string) => void;
  diffJob: JobView | null;
  onStartDiff: (body: { migration_id: string; base_ref: string; revised_ref: string }) => Promise<void>;
  disabled: boolean;
}) {
  const [migrationId, setMigrationId] = useState(migrations[0]?.migration_id ?? "");
  const [baseRef, setBaseRef] = useState("HEAD~1");
  const [revisedRef, setRevisedRef] = useState("HEAD");
  const [logContent, setLogContent] = useState<{ path: string; content: string } | null>(null);
  const [logError, setLogError] = useState<ApiError | null>(null);
  const [loadingLog, setLoadingLog] = useState(false);
  const [versions, setVersions] = useState<RebuttalVersionPreview | null>(null);
  const [previewBusy, setPreviewBusy] = useState(false);
  const [previewError, setPreviewError] = useState<ApiError | null>(null);

  const effectiveMigrationId = migrationId || migrations[0]?.migration_id || "";
  const selectedRun = runs.find((run) => run.run_id === selectedRunId) ?? null;
  const jobActive = diffJob?.status === "queued" || diffJob?.status === "running";

  async function handleSubmit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (!effectiveMigrationId.trim() || !baseRef.trim() || !revisedRef.trim()) return;
    setLogContent(null);
    setLogError(null);
    const selected = {
      migration_id: effectiveMigrationId.trim(),
      base_ref: baseRef.trim(),
      revised_ref: revisedRef.trim(),
    };
    if (window.paperflowWorkbench && !versions) {
      setPreviewBusy(true); setPreviewError(null);
      try { setVersions((await api.previewRebuttalVersions(selected)).versions); }
      catch (cause) { setPreviewError(toApiError(cause)); }
      finally { setPreviewBusy(false); }
      return;
    }
    await onStartDiff(versions ? {
      migration_id: versions.migration_id, base_ref: versions.base_commit,
      revised_ref: versions.revised_commit,
    } : selected);
  }

  async function openLog(runId: string, path: string) {
    setLoadingLog(true);
    setLogError(null);
    try {
      const data = await api.rebuttalRunLog(runId, path);
      setLogContent({ path: data.path, content: data.content });
    } catch (cause) {
      setLogError(toApiError(cause));
    } finally {
      setLoadingLog(false);
    }
  }

  const logCandidates = selectedRun
    ? Array.from(
        new Set([
          ...Object.values(selectedRun.compiles).map((c) => c.log_path),
          ...selectedRun.commands
            .filter((cmd) => cmd.exit_code !== 0)
            .map((cmd) => cmd.stderr_path),
        ]),
      )
    : [];

  return (
    <section aria-labelledby="diff-build-heading" className={panel}>
      <div className="flex flex-wrap items-center justify-between gap-2">
        <div>
          <h2 id="diff-build-heading" className="text-base font-semibold text-fg">
            双版本构建与对比产物
          </h2>
          <p className="text-xs text-muted">
            指定 F1/W9 迁徙与原稿／返修 Git 提交，在独立快照中编译并生成 SyncTeX 与对比 PDF。
          </p>
        </div>
        <Badge tone="muted">批次 {roundId.slice(0, 8)}</Badge>
      </div>

      <form onSubmit={(event) => void handleSubmit(event)} className="grid gap-3 md:grid-cols-4">
        <label className="block space-y-1 md:col-span-2">
          <span className="text-xs font-medium text-muted">F1/W9 迁徙报告</span>
          {migrations.length > 0 ? (
            <select
              aria-label="F1/W9 迁徙报告"
              className={`${field} font-mono text-xs`}
              value={effectiveMigrationId}
              onChange={(event) => { setMigrationId(event.target.value); setVersions(null); }}
              disabled={disabled || jobActive || previewBusy}
            >
              {migrations.map((m) => (
                <option key={m.migration_id} value={m.migration_id}>
                  {m.branch} · {m.submission_dir} · {m.migration_id.slice(0, 8)}
                </option>
              ))}
            </select>
          ) : (
            <input
              aria-label="迁徙 UUID"
              className={`${field} font-mono text-xs`}
              placeholder="输入成功的 migration_id"
              value={migrationId}
              onChange={(event) => { setMigrationId(event.target.value); setVersions(null); }}
              disabled={disabled || jobActive || previewBusy}
            />
          )}
        </label>
        <label className="block space-y-1">
          <span className="text-xs font-medium text-muted">原投稿 Ref / SHA</span>
          <input
            aria-label="原投稿 Ref"
            className={`${field} font-mono text-xs`}
            value={baseRef}
            onChange={(event) => { setBaseRef(event.target.value); setVersions(null); }}
            required
            disabled={disabled || jobActive || previewBusy}
          />
        </label>
        <label className="block space-y-1">
          <span className="text-xs font-medium text-muted">返修版 Ref / SHA</span>
          <input
            aria-label="返修版 Ref"
            className={`${field} font-mono text-xs`}
            value={revisedRef}
            onChange={(event) => { setRevisedRef(event.target.value); setVersions(null); }}
            required
            disabled={disabled || jobActive || previewBusy}
          />
        </label>
        {versions && <div className="space-y-1 wrap-anywhere text-sm md:col-span-4">
          <p><code>{versions.base_commit}</code> → <code>{versions.revised_commit}</code></p>
          <p>分支 {versions.branch} · 主文件 {versions.main_file}</p>
          {versions.dirty_paths.length > 0 && <div className="text-warn">
            <p>以下未提交改动将排除在构建之外。</p>
            <ul className="list-disc ps-5">{versions.dirty_paths.map((entry) => <li key={entry}>{entry}</li>)}</ul>
          </div>}
        </div>}
        {previewError && <div className="md:col-span-4"><ErrorBanner title="无法核对提交"
          code={previewError.code} message={previewError.message} hint={previewError.hint} /></div>}
        <div className="flex flex-wrap items-center gap-2 md:col-span-4">
          <button
            type="submit"
            className="primary-action"
            disabled={disabled || jobActive || previewBusy || !effectiveMigrationId.trim()}
          >
            {jobActive ? "构建中…" : previewBusy ? "核对提交中…" : window.paperflowWorkbench
              ? (versions ? "确认提交并构建" : "核对 A → B") : "启动双版本构建"}
          </button>
          {diffJob?.status === "failed" ? (
            <button
              type="submit"
              className={button}
              disabled={disabled || jobActive || previewBusy || !effectiveMigrationId.trim()}
            >
              重试构建
            </button>
          ) : null}
        </div>
      </form>

      {diffJob ? (
        <div className="rounded-sm border border-line bg-inspector p-3 text-xs">
          <div className="flex flex-wrap items-center gap-2">
            <span className="font-semibold">当前进程构建作业</span>
            <Badge
              tone={
                diffJob.status === "succeeded"
                  ? "ok"
                  : diffJob.status === "failed"
                    ? "error"
                    : "accent"
              }
            >
              {JOB_LABEL[diffJob.status]}
            </Badge>
            <code className="break-all text-muted">{diffJob.job_id}</code>
          </div>
          {diffJob.logs.length > 0 ? (
            <ol className="mt-2 list-decimal space-y-0.5 pl-4 text-muted">
              {diffJob.logs.map((line, index) => (
                <li key={index} className="wrap-anywhere">
                  {line}
                </li>
              ))}
            </ol>
          ) : null}
          {diffJob.error ? (
            <ErrorBanner
              title="构建作业失败"
              code={diffJob.error.error_code}
              message={diffJob.error.message}
              hint={diffJob.error.hint}
            />
          ) : null}
        </div>
      ) : null}

      <div className="space-y-3 border-t border-line pt-4">
        <div className="flex flex-wrap items-center justify-between gap-2">
          <label className="flex min-w-0 flex-1 flex-wrap items-center gap-2 text-xs">
            <span className="font-semibold text-fg">已落盘构建版本</span>
            <select
              aria-label="选择构建运行"
              className="min-w-0 flex-1 rounded-sm border border-line-strong bg-canvas px-3 py-1.5 font-mono text-xs text-fg"
              value={selectedRunId}
              onChange={(event) => {
                setLogContent(null);
                onSelectRun(event.target.value);
              }}
            >
              {runs.length === 0 ? <option value="">暂无构建记录</option> : null}
              {runs.map((run) => (
                <option key={run.run_id} value={run.run_id}>
                  [{run.status}] {run.base_ref} → {run.revised_ref} · {run.run_id.slice(0, 8)} (
                  {new Date(run.started_at).toLocaleString()})
                </option>
              ))}
            </select>
          </label>
        </div>

        {selectedRun ? (
          <div className="space-y-3 rounded-sm border border-line bg-inspector p-4 text-xs">
            <div className="flex flex-wrap items-center gap-2">
              <Badge tone={selectedRun.status === "succeeded" ? "ok" : "error"}>
                {selectedRun.status === "succeeded" ? "构建成功" : "构建失败"}
              </Badge>
              <span className="font-mono text-muted wrap-anywhere">run_id: {selectedRun.run_id}</span>
            </div>
            <dl className="grid gap-2 sm:grid-cols-2">
              <div>
                <dt className="text-muted">原投稿提交</dt>
                <dd className="font-mono break-all text-fg">
                  {selectedRun.base_commit ?? selectedRun.base_ref}
                </dd>
              </div>
              <div>
                <dt className="text-muted">返修提交</dt>
                <dd className="font-mono break-all text-fg">
                  {selectedRun.revised_commit ?? selectedRun.revised_ref}
                </dd>
              </div>
              {selectedRun.artifacts.revised_pdf ? (
                <div className="sm:col-span-2">
                  <dt className="text-muted">返修清稿 PDF SHA-256</dt>
                  <dd className="font-mono break-all text-fg">
                    {selectedRun.artifacts.revised_pdf.sha256}
                  </dd>
                </div>
              ) : null}
            </dl>

            {selectedRun.warnings.length > 0 ? (
              <ul className="list-disc space-y-0.5 pl-4 text-warn">
                {selectedRun.warnings.map((warning, index) => (
                  <li key={index}>{warning}</li>
                ))}
              </ul>
            ) : null}

            {selectedRun.failure ? (
              <div className="rounded-sm border border-error/40 bg-error/10 p-3 text-fg">
                <p className="font-semibold text-error">
                  失败阶段 `{selectedRun.failure.stage}` · {selectedRun.failure.code}
                </p>
                <p className="mt-1 wrap-anywhere">{selectedRun.failure.message}</p>
              </div>
            ) : null}

            {selectedRun.status === "succeeded" ? (
              <div className="flex flex-wrap gap-2">
                {ARTIFACT_LABELS.filter(([key]) => key in selectedRun.artifacts).map(
                  ([key, label]) => (
                    <a
                      key={key}
                      href={api.rebuttalArtifactUrl(selectedRun.run_id, key)}
                      download
                      className="rounded-sm border border-accent/40 bg-surface px-2.5 py-1.5 text-xs font-medium text-accent hover:bg-accent/10"
                    >
                      下载 {label}
                    </a>
                  ),
                )}
              </div>
            ) : null}

            {logCandidates.length > 0 ? (
              <div className="flex flex-wrap items-center gap-2 pt-1">
                <span className="text-muted">构建日志：</span>
                {logCandidates.map((path) => (
                  <button
                    key={path}
                    type="button"
                    disabled={loadingLog}
                    onClick={() => void openLog(selectedRun.run_id, path)}
                    className="rounded-sm border border-line-strong bg-surface px-2 py-1 font-mono text-[11px] text-fg hover:bg-surface-raised"
                  >
                    {path}
                  </button>
                ))}
              </div>
            ) : null}

            {logError ? (
              <ErrorBanner
                title="无法读取构建日志"
                code={logError.code}
                message={logError.message}
                hint={logError.hint}
              />
            ) : null}

            {logContent ? (
              <div className="space-y-1">
                <p className="font-mono text-[11px] text-muted">{logContent.path}</p>
                <pre className="max-h-60 overflow-auto rounded-sm border border-line bg-surface p-3 font-mono text-[11px] leading-5 whitespace-pre-wrap wrap-anywhere">
                  {logContent.content}
                </pre>
              </div>
            ) : null}
          </div>
        ) : null}
      </div>
    </section>
  );
}

function ManualConfirmForm({
  roundId,
  runId,
  view,
  onConfirmed,
}: {
  roundId: string;
  runId: string;
  view: RebuttalLocationView;
  onConfirmed: () => Promise<void>;
}) {
  const loc = view.location;
  const [open, setOpen] = useState(false);
  const [candidateIdx, setCandidateIdx] = useState<string>(
    loc.selected_candidate_index ? String(loc.selected_candidate_index) : "",
  );
  const [acceptPageOnly, setAcceptPageOnly] = useState(loc.status === "page_only");
  const [pageStart, setPageStart] = useState(loc.pdf_page_start ? String(loc.pdf_page_start) : "");
  const [pageEnd, setPageEnd] = useState(loc.pdf_page_end ? String(loc.pdf_page_end) : "");
  const [lineStart, setLineStart] = useState(
    loc.printed_line_start ? String(loc.printed_line_start) : "",
  );
  const [lineEnd, setLineEnd] = useState(loc.printed_line_end ? String(loc.printed_line_end) : "");
  const [texLineStart, setTexLineStart] = useState(
    loc.tex_line_start ? String(loc.tex_line_start) : "",
  );
  const [texLineEnd, setTexLineEnd] = useState(loc.tex_line_end ? String(loc.tex_line_end) : "");
  const [note, setNote] = useState(loc.manual_note ?? "");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<ApiError | null>(null);

  function pickCandidate(index: number) {
    const cand = loc.candidates.find((c) => c.candidate_index === index);
    setCandidateIdx(String(index));
    if (cand) {
      setTexLineStart(String(cand.tex_line_start));
      setTexLineEnd(String(cand.tex_line_end));
      setPageStart(cand.pdf_page_start ? String(cand.pdf_page_start) : "");
      setPageEnd(cand.pdf_page_end ? String(cand.pdf_page_end) : "");
      setLineStart(cand.printed_line_start ? String(cand.printed_line_start) : "");
      setLineEnd(cand.printed_line_end ? String(cand.printed_line_end) : "");
      setAcceptPageOnly(!cand.has_printed_lines);
    }
  }

  async function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    setBusy(true);
    setError(null);
    try {
      const parseOpt = (val: string): number | null => {
        const trimmed = val.trim();
        if (!trimmed) return null;
        const parsed = Number.parseInt(trimmed, 10);
        return Number.isNaN(parsed) ? null : parsed;
      };
      await api.confirmRebuttalLocation(roundId, {
        run_id: runId,
        anchor_id: loc.anchor_id,
        candidate_index: parseOpt(candidateIdx),
        accept_page_only: acceptPageOnly,
        tex_line_start: parseOpt(texLineStart),
        tex_line_end: parseOpt(texLineEnd),
        pdf_page_start: parseOpt(pageStart),
        pdf_page_end: parseOpt(pageEnd),
        printed_line_start: acceptPageOnly ? null : parseOpt(lineStart),
        printed_line_end: acceptPageOnly ? null : parseOpt(lineEnd),
        note: note.trim(),
      });
      setOpen(false);
      await onConfirmed();
    } catch (cause) {
      setError(toApiError(cause));
    } finally {
      setBusy(false);
    }
  }

  return (
    <div className="mt-2 border-t border-line pt-2">
      <button
        type="button"
        onClick={() => setOpen((current) => !current)}
        className="text-xs font-semibold text-accent hover:underline"
      >
        {open ? "收起人工复核" : "人工复核 / 确认定位"}
      </button>

      {open ? (
        <form onSubmit={(event) => void submit(event)} className="mt-3 space-y-3 text-xs">
          {loc.candidates.length > 0 ? (
            <div className="space-y-1.5">
              <p className="font-semibold text-muted">选择候选位置</p>
              <div className="grid gap-2">
                {loc.candidates.map((cand) => (
                  <button
                    key={cand.candidate_index}
                    type="button"
                    onClick={() => pickCandidate(cand.candidate_index)}
                    className={`rounded-sm border p-2 text-left ${
                      candidateIdx === String(cand.candidate_index)
                        ? "border-accent bg-accent/10"
                        : "border-line bg-surface hover:bg-surface-raised"
                    }`}
                  >
                    <div className="font-mono font-semibold">
                      候选 #{cand.candidate_index} · {cand.tex_path}:{cand.tex_line_start}-
                      {cand.tex_line_end} → p.{cand.pdf_page_start ?? "?"}
                      {cand.printed_line_start
                        ? `, lines ${cand.printed_line_start}-${cand.printed_line_end}`
                        : " (无行号)"}
                    </div>
                    {cand.matched_pdf_excerpt ? (
                      <p className="mt-1 text-muted wrap-anywhere">{cand.matched_pdf_excerpt}</p>
                    ) : null}
                  </button>
                ))}
              </div>
            </div>
          ) : null}

          <label className="flex items-center gap-2">
            <input
              type="checkbox"
              checked={acceptPageOnly}
              onChange={(event) => {
                setAcceptPageOnly(event.target.checked);
                if (event.target.checked) {
                  setLineStart("");
                  setLineEnd("");
                }
              }}
            />
            <span>认可仅页码定位（无印刷行号时允许正式导出）</span>
          </label>

          <div className="grid grid-cols-2 gap-2 sm:grid-cols-3">
            <label className="block space-y-1">
              <span className="text-muted">PDF 起始页</span>
              <input
                aria-label="PDF 起始页"
                type="number"
                min={1}
                className={field}
                value={pageStart}
                onChange={(event) => setPageStart(event.target.value)}
              />
            </label>
            <label className="block space-y-1">
              <span className="text-muted">PDF 结束页</span>
              <input
                aria-label="PDF 结束页"
                type="number"
                min={1}
                className={field}
                value={pageEnd}
                onChange={(event) => setPageEnd(event.target.value)}
              />
            </label>
            <label className="block space-y-1">
              <span className="text-muted">印刷起始行</span>
              <input
                aria-label="印刷起始行"
                type="number"
                min={1}
                className={field}
                value={lineStart}
                onChange={(event) => setLineStart(event.target.value)}
                disabled={acceptPageOnly}
              />
            </label>
            <label className="block space-y-1">
              <span className="text-muted">印刷结束行</span>
              <input
                aria-label="印刷结束行"
                type="number"
                min={1}
                className={field}
                value={lineEnd}
                onChange={(event) => setLineEnd(event.target.value)}
                disabled={acceptPageOnly}
              />
            </label>
            <label className="block space-y-1">
              <span className="text-muted">TeX 起始行</span>
              <input
                aria-label="TeX 起始行"
                type="number"
                min={1}
                className={field}
                value={texLineStart}
                onChange={(event) => setTexLineStart(event.target.value)}
              />
            </label>
            <label className="block space-y-1">
              <span className="text-muted">TeX 结束行</span>
              <input
                aria-label="TeX 结束行"
                type="number"
                min={1}
                className={field}
                value={texLineEnd}
                onChange={(event) => setTexLineEnd(event.target.value)}
              />
            </label>
          </div>

          <label className="block space-y-1">
            <span className="font-medium text-muted">人工复核说明（必填）</span>
            <input
              aria-label="人工复核说明"
              required
              className={field}
              placeholder="例如：核对返修清稿第 2 页第 44-45 行"
              value={note}
              onChange={(event) => setNote(event.target.value)}
            />
          </label>

          {error ? (
            <ErrorBanner
              title="写回人工定位失败"
              code={error.code}
              message={error.message}
              hint={error.hint}
            />
          ) : null}

          <button type="submit" className="primary-action" disabled={busy || !note.trim()}>
            {busy ? "写回中…" : "写回人工定位"}
          </button>
        </form>
      ) : null}
    </div>
  );
}

export function LocationsPanel({
  roundId,
  selectedItem,
  selectedRun,
  locations,
  refreshJob,
  onStartRefresh,
  onReload,
}: {
  roundId: string;
  selectedItem: RebuttalItem | null;
  selectedRun: RebuttalDiffReport | null;
  locations: RebuttalLocationView[];
  refreshJob: JobView | null;
  onStartRefresh: (force: boolean) => Promise<void>;
  onReload: () => Promise<void>;
}) {
  const [showHistorical, setShowHistorical] = useState(false);
  const canRefresh = Boolean(selectedRun && selectedRun.status === "succeeded");
  const jobActive = refreshJob?.status === "queued" || refreshJob?.status === "running";

  const currentForItem = locations.filter(
    (v) =>
      v.is_current &&
      (!selectedItem || v.location.item_id === selectedItem.item_id),
  );
  const currentRoundAll = locations.filter((v) => v.is_current);
  const historicalLocations = locations.filter(
    (v) =>
      !v.is_current &&
      (!selectedItem || v.location.item_id === selectedItem.item_id),
  );

  return (
    <section aria-labelledby="locations-heading" className={panel}>
      <div className="flex flex-wrap items-center justify-between gap-2">
        <div>
          <h2 id="locations-heading" className="text-base font-semibold text-fg">
            定位刷新与人工复核
          </h2>
          <p className="text-xs text-muted">
            绑定所选成功构建、返修 PDF 指纹与当前锚点版本；严格区分当前可用定位与历史定位。
          </p>
        </div>
        <div className="flex flex-wrap items-center gap-2">
          <button
            type="button"
            className="primary-action"
            disabled={!canRefresh || jobActive}
            onClick={() => void onStartRefresh(false)}
          >
            {jobActive ? "刷新中…" : "刷新定位"}
          </button>
          <button
            type="button"
            className={button}
            disabled={!canRefresh || jobActive}
            onClick={() => void onStartRefresh(true)}
          >
            强制重算
          </button>
        </div>
      </div>

      {!canRefresh ? (
        <p className="text-xs text-warn">请先选择一条状态为「构建成功」的 R2 构建版本，再刷新定位。</p>
      ) : null}

      {refreshJob ? (
        <div className="rounded-sm border border-line bg-inspector p-3 text-xs">
          <div className="flex flex-wrap items-center gap-2">
            <span className="font-semibold">定位刷新作业</span>
            <Badge
              tone={
                refreshJob.status === "succeeded"
                  ? "ok"
                  : refreshJob.status === "failed"
                    ? "error"
                    : "accent"
              }
            >
              {JOB_LABEL[refreshJob.status]}
            </Badge>
            <code className="break-all text-muted">{refreshJob.job_id}</code>
          </div>
          {refreshJob.logs.map((line, index) => (
            <p key={index} className="mt-1 text-muted wrap-anywhere">
              {line}
            </p>
          ))}
          {refreshJob.error ? (
            <ErrorBanner
              title="定位刷新失败"
              code={refreshJob.error.error_code}
              message={refreshJob.error.message}
              hint={refreshJob.error.hint}
            />
          ) : null}
        </div>
      ) : null}

      <div className="flex flex-wrap gap-2 text-xs">
        <Badge tone="muted">全批次当前有效 {currentRoundAll.length} 条</Badge>
        <Badge tone="ok">
          已核实行号{" "}
          {currentRoundAll.filter((v) => v.location.status === "verified_line").length}
        </Badge>
        <Badge tone="warn">
          仅页码 {currentRoundAll.filter((v) => v.location.status === "page_only").length}
        </Badge>
        <Badge tone="orange">
          多解 {currentRoundAll.filter((v) => v.location.status === "ambiguous").length}
        </Badge>
        <Badge tone="error">
          未解决 {currentRoundAll.filter((v) => v.location.status === "unresolved").length}
        </Badge>
      </div>

      <div className="space-y-3">
        <h3 className="text-sm font-semibold text-fg">
          {selectedItem
            ? `当前条目可用定位（${selectedItem.reviewer} #${selectedItem.order}）`
            : "当前可用定位"}
        </h3>
        {currentForItem.length === 0 ? (
          <p className="text-xs text-muted">
            当前条目在所选构建下暂无当前版本的有效定位（纯解释条目无需定位，或修改锚点/切换构建后请点击「刷新定位」）。
          </p>
        ) : (
          <ul className="space-y-3">
            {currentForItem.map((view) => {
              const loc = view.location;
              return (
                <li
                  key={loc.location_id}
                  className="rounded-sm border border-line bg-inspector p-3 text-xs"
                >
                  <div className="flex flex-wrap items-center gap-2">
                    <Badge tone={LOC_TONE[loc.status]}>{LOC_LABEL[loc.status]}</Badge>
                    <Badge tone={loc.source === "manual" ? "accent" : "muted"}>
                      {loc.source === "manual" ? "人工确认" : "自动识别"}
                    </Badge>
                    {loc.page_only_approved ? <Badge tone="ok">已认可仅页码</Badge> : null}
                    <span className="font-mono text-muted">
                      anchor {loc.anchor_id.slice(0, 8)} · loc_v{loc.location_version}
                    </span>
                  </div>
                  <dl className="mt-2 grid gap-2 sm:grid-cols-3">
                    <div>
                      <dt className="text-muted">TeX 源行</dt>
                      <dd className="font-mono break-all text-fg">{formatTexCoord(loc)}</dd>
                    </div>
                    <div>
                      <dt className="text-muted">返修清稿位置</dt>
                      <dd className="font-semibold text-fg">{formatPdfCoord(loc)}</dd>
                    </div>
                    <div>
                      <dt className="text-muted">绑定 PDF 指纹</dt>
                      <dd className="font-mono text-muted">{shortHash(loc.revised_pdf_sha256)}</dd>
                    </div>
                  </dl>
                  {loc.matched_pdf_excerpt ? (
                    <p className="mt-2 rounded-sm border border-line bg-surface p-2 text-fg wrap-anywhere">
                      “{loc.matched_pdf_excerpt}”
                    </p>
                  ) : null}
                  {loc.diagnostic_message ? (
                    <p className="mt-1 text-muted wrap-anywhere">{loc.diagnostic_message}</p>
                  ) : null}
                  {loc.manual_note ? (
                    <p className="mt-1 text-accent wrap-anywhere">人工说明：{loc.manual_note}</p>
                  ) : null}
                  {selectedRun && selectedRun.status === "succeeded" ? (
                    <ManualConfirmForm
                      roundId={roundId}
                      runId={selectedRun.run_id}
                      view={view}
                      onConfirmed={onReload}
                    />
                  ) : null}
                </li>
              );
            })}
          </ul>
        )}
      </div>

      <div className="border-t border-line pt-3">
        <button
          type="button"
          className="text-xs font-semibold text-muted hover:text-fg"
          onClick={() => setShowHistorical((prev) => !prev)}
        >
          {showHistorical ? "隐藏" : "查看"}历史或过期定位（{historicalLocations.length} 条 · 不可用于当前正式导出）
        </button>
        {showHistorical && historicalLocations.length > 0 ? (
          <ul className="mt-3 space-y-2">
            {historicalLocations.map((view) => {
              const loc = view.location;
              return (
                <li
                  key={loc.location_id}
                  className="rounded-sm border border-warn/40 bg-warn/5 p-3 text-xs"
                >
                  <div className="flex flex-wrap items-center gap-2">
                    <Badge tone="warn">历史 / 过期</Badge>
                    <Badge tone="muted">{LOC_LABEL[loc.status]}</Badge>
                    <span className="font-mono text-muted">
                      loc_v{loc.location_version} · run {loc.run_id.slice(0, 8)} ·{" "}
                      {view.stale_reasons.join(", ")}
                    </span>
                  </div>
                  <p className="mt-1 text-muted wrap-anywhere">
                    {formatTexCoord(loc)} → {formatPdfCoord(loc)} · PDF{" "}
                    <code>{shortHash(loc.revised_pdf_sha256)}</code>
                  </p>
                </li>
              );
            })}
          </ul>
        ) : null}
      </div>
    </section>
  );
}

export function LetterExportPanel({
  roundId,
  items,
  selectedRun,
  exportsList,
  onExported,
  onJumpToItem,
}: {
  roundId: string;
  items: RebuttalItem[];
  selectedRun: RebuttalDiffReport | null;
  exportsList: RebuttalLetterExportRecord[];
  onExported: () => Promise<void>;
  onJumpToItem: (itemId: string) => void;
}) {
  const [busyMode, setBusyMode] = useState<RebuttalLetterMode | null>(null);
  const [omitRunForExplainOnly, setOmitRunForExplainOnly] = useState(false);
  const [error, setError] = useState<ApiError | null>(null);
  const [activeExport, setActiveExport] = useState<RebuttalLetterExportRecord | null>(
    exportsList[0] ?? null,
  );

  const isExplainOnlyBatch = items.every(
    (item) => item.treatment === "explain_only" && item.anchors.length === 0,
  );
  const shownExport =
    activeExport && exportsList.some((ex) => ex.export_id === activeExport.export_id)
      ? activeExport
      : (exportsList[0] ?? activeExport);

  const blockers: RebuttalExportBlocker[] = Array.isArray(error?.details?.blockers)
    ? (error.details.blockers as RebuttalExportBlocker[])
    : [];

  async function runExport(mode: RebuttalLetterMode) {
    setBusyMode(mode);
    setError(null);
    try {
      const useRunId =
        omitRunForExplainOnly && isExplainOnlyBatch
          ? null
          : selectedRun && selectedRun.status === "succeeded"
            ? selectedRun.run_id
            : null;
      const data = await api.exportRebuttalLetter(roundId, { mode, run_id: useRunId });
      setActiveExport(data.export);
      await onExported();
    } catch (cause) {
      setError(toApiError(cause));
    } finally {
      setBusyMode(null);
    }
  }

  return (
    <section aria-labelledby="letter-export-heading" className={panel}>
      <div className="flex flex-wrap items-center justify-between gap-2">
        <div>
          <h2 id="letter-export-heading" className="text-base font-semibold text-fg">
            逐点回复信导出
          </h2>
          <p className="text-xs text-muted">
            草稿模式列出未完成项与未解决定位；正式信要求全部条目完成且全部修订锚点具备可用定位。
          </p>
        </div>
      </div>

      {isExplainOnlyBatch ? (
        <label className="flex items-center gap-2 text-xs">
          <input
            type="checkbox"
            checked={omitRunForExplainOnly}
            onChange={(event) => setOmitRunForExplainOnly(event.target.checked)}
          />
          <span>当前批次全部为「仅解释」且无锚点，导出时省略 R2 构建 ID</span>
        </label>
      ) : null}

      <div className="flex flex-wrap items-center gap-3">
        <button
          type="button"
          className={button}
          disabled={busyMode !== null}
          onClick={() => void runExport("draft")}
        >
          {busyMode === "draft" ? "导出草稿中…" : "导出草稿信 (Draft)"}
        </button>
        <button
          type="button"
          className="primary-action"
          disabled={busyMode !== null}
          onClick={() => void runExport("final")}
        >
          {busyMode === "final" ? "校验并导出中…" : "导出正式信 (Final)"}
        </button>
      </div>

      {error ? (
        <div className="space-y-3">
          <ErrorBanner
            title="回复信导出受阻"
            code={error.code}
            message={error.message}
            hint={error.hint}
          />
          {blockers.length > 0 ? (
            <ul aria-label="正式导出阻塞清单" className="space-y-2 text-xs">
              {blockers.map((blocker, index) => (
                <li
                  key={`${blocker.item_id}-${blocker.anchor_id ?? index}`}
                  className="flex flex-wrap items-center justify-between gap-2 rounded-sm border border-error/40 bg-error/5 p-2.5"
                >
                  <div className="min-w-0 wrap-anywhere">
                    <span className="font-semibold text-error">
                      {blocker.reviewer} #{blocker.order} · {blocker.reason}
                    </span>
                    <p className="text-fg">{blocker.message}</p>
                  </div>
                  <button
                    type="button"
                    className="rounded-sm border border-line-strong bg-surface px-2 py-1 text-xs font-medium text-accent hover:bg-surface-raised"
                    onClick={() => onJumpToItem(blocker.item_id)}
                  >
                    定位到此条目
                  </button>
                </li>
              ))}
            </ul>
          ) : null}
        </div>
      ) : null}

      {shownExport ? (
        <div className="space-y-3 rounded-sm border border-line bg-inspector p-4 text-xs">
          <div className="flex flex-wrap items-center justify-between gap-2">
            <div className="flex flex-wrap items-center gap-2">
              <Badge tone={shownExport.mode === "final" ? "ok" : "warn"}>
                {shownExport.mode === "final" ? "正式信 Final" : "草稿信 Draft"}
              </Badge>
              <code className="text-muted">export_id: {shownExport.export_id}</code>
            </div>
            <a
              href={api.rebuttalExportDownloadUrl(shownExport.export_id)}
              download
              className="rounded-sm border border-accent/40 bg-surface px-3 py-1.5 font-semibold text-accent hover:bg-accent/10"
            >
              下载 Markdown 回复信
            </a>
          </div>
          <p className="font-mono text-muted wrap-anywhere">
            文件: {shownExport.output_path} · SHA-256: {shownExport.markdown_sha256}
          </p>
          <pre className="max-h-96 overflow-auto rounded-sm border border-line bg-surface p-4 font-mono text-xs leading-6 whitespace-pre-wrap wrap-anywhere text-fg">
            {shownExport.markdown}
          </pre>
        </div>
      ) : null}

      {exportsList.length > 0 ? (
        <div className="space-y-2 border-t border-line pt-3 text-xs">
          <h3 className="font-semibold text-muted">导出记录（重启后可读）</h3>
          <ul className="space-y-1.5">
            {exportsList.map((entry) => (
              <li key={entry.export_id}>
                <button
                  type="button"
                  onClick={() => setActiveExport(entry)}
                  className={`flex w-full flex-wrap items-center justify-between gap-2 rounded-sm border px-3 py-2 text-left ${
                    shownExport?.export_id === entry.export_id
                      ? "border-accent bg-accent/10"
                      : "border-line bg-surface hover:bg-surface-raised"
                  }`}
                >
                  <span className="font-medium">
                    [{entry.mode.toUpperCase()}] {entry.export_id.slice(0, 8)} ·{" "}
                    {new Date(entry.exported_at).toLocaleString()}
                  </span>
                  <span className="font-mono text-muted">{entry.output_path}</span>
                </button>
              </li>
            ))}
          </ul>
        </div>
      ) : null}
    </section>
  );
}
