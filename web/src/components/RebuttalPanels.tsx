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
import { sanitizeWriterMessage } from "../lib/uiText";
import { Badge, shortHash, type Tone } from "./Badge";
import { ErrorBanner } from "./Feedback";
import { Button } from "./ui/button";
import { Input } from "./ui/input";
import { Select } from "./ui/select";

const panel = "min-w-0 space-y-4 rounded-lg border border-line bg-surface p-5 paper-sheet";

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
  unresolved: "未定位",
};

const ARTIFACT_LABELS: Array<[string, string]> = [
  ["revised_pdf", "返修清稿 revised.pdf"],
  ["original_pdf", "原投稿 original.pdf"],
  ["changes_pdf", "对比稿 changes.pdf"],
  ["changes_tex", "对比源码 changes.tex"],
  ["revised_synctex", "同步索引 SyncTeX"],
  ["revised_recorder", "编译记录 revised.fls"],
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
      setPreviewBusy(true);
      setPreviewError(null);
      try {
        setVersions((await api.previewRebuttalVersions(selected)).versions);
      } catch (cause) {
        setPreviewError(toApiError(cause));
      } finally {
        setPreviewBusy(false);
      }
      return;
    }
    await onStartDiff(
      versions
        ? {
            migration_id: versions.migration_id,
            base_ref: versions.base_commit,
            revised_ref: versions.revised_commit,
          }
        : selected,
    );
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
          <h2 id="diff-build-heading" className="text-sm font-semibold text-fg">
            3. 双版本构建与修订对比 PDF
          </h2>
          <p className="text-xs text-muted">
            选择期刊投稿分支与原稿／返修提交，编译并生成变化对比 PDF。
          </p>
        </div>
        <Badge tone="muted">批次 {roundId.slice(0, 8)}</Badge>
      </div>

      <form onSubmit={(event) => void handleSubmit(event)} className="grid gap-3 md:grid-cols-4">
        <label className="block space-y-1 text-xs md:col-span-2">
          <span className="font-medium text-muted">期刊投稿版本</span>
          {migrations.length > 0 ? (
            <Select
              aria-label="期刊投稿版本"
              className="font-mono text-xs"
              value={effectiveMigrationId}
              onChange={(event) => {
                setMigrationId(event.target.value);
                setVersions(null);
              }}
              disabled={disabled || jobActive || previewBusy}
            >
              {migrations.map((m) => (
                <option key={m.migration_id} value={m.migration_id}>
                  {m.branch} · {m.submission_dir}
                </option>
              ))}
            </Select>
          ) : (
            <Input
              aria-label="投稿版本编号"
              className="font-mono text-xs"
              placeholder="请先通过顶部「Papilot / LaTeX」生成投稿分支"
              value={migrationId}
              onChange={(event) => {
                setMigrationId(event.target.value);
                setVersions(null);
              }}
              disabled={disabled || jobActive || previewBusy}
            />
          )}
        </label>
        <label className="block space-y-1 text-xs">
          <span className="font-medium text-muted">原投稿提交</span>
          <Input
            aria-label="原投稿提交"
            className="font-mono text-xs"
            value={baseRef}
            onChange={(event) => {
              setBaseRef(event.target.value);
              setVersions(null);
            }}
            required
            disabled={disabled || jobActive || previewBusy}
          />
        </label>
        <label className="block space-y-1 text-xs">
          <span className="font-medium text-muted">返修版提交</span>
          <Input
            aria-label="返修版提交"
            className="font-mono text-xs"
            value={revisedRef}
            onChange={(event) => {
              setRevisedRef(event.target.value);
              setVersions(null);
            }}
            required
            disabled={disabled || jobActive || previewBusy}
          />
        </label>

        {versions ? (
          <div className="space-y-1 wrap-anywhere text-xs md:col-span-4">
            <p>
              <code>{versions.base_commit}</code> → <code>{versions.revised_commit}</code>
            </p>
            <p className="text-muted">分支 {versions.branch} · 主文件 {versions.main_file}</p>
          </div>
        ) : null}

        {previewError ? (
          <div className="md:col-span-4">
            <ErrorBanner
              title="无法核对提交"
              code={previewError.code}
              message={previewError.message}
              hint={previewError.hint}
            />
          </div>
        ) : null}

        <div className="flex flex-wrap items-center gap-2 md:col-span-4">
          <Button
            type="submit"
            variant="primary"
            size="sm"
            disabled={disabled || jobActive || previewBusy || !effectiveMigrationId.trim()}
          >
            {jobActive
              ? "构建中…"
              : previewBusy
                ? "核对提交中…"
                : window.paperflowWorkbench
                  ? versions
                    ? "确认并构建对比稿"
                    : "核对双版本"
                  : "启动对比构建"}
          </Button>
        </div>
      </form>

      {diffJob ? (
        <div className="rounded-md border border-line bg-surface-subtle p-3 text-xs">
          <div className="flex flex-wrap items-center gap-2">
            <span className="font-semibold text-fg">构建进度</span>
            <Badge
              tone={
                diffJob.status === "succeeded"
                  ? "ok"
                  : diffJob.status === "failed"
                    ? "error"
                    : "accent"
              }
              showDot
            >
              {JOB_LABEL[diffJob.status]}
            </Badge>
          </div>
          {diffJob.error ? (
            <div className="mt-2">
              <ErrorBanner
                title="构建失败"
                code={diffJob.error.error_code}
                message={diffJob.error.message}
                hint={diffJob.error.hint}
              />
            </div>
          ) : null}
        </div>
      ) : null}

      <div className="space-y-3 border-t border-line pt-4">
        <label className="flex flex-wrap items-center gap-2 text-xs">
          <span className="font-semibold text-fg">历史构建结果</span>
          <Select
            aria-label="选择构建记录"
            className="h-8 flex-1 font-mono text-xs"
            value={selectedRunId}
            onChange={(event) => {
              setLogContent(null);
              onSelectRun(event.target.value);
            }}
          >
            {runs.length === 0 ? <option value="">暂无构建记录</option> : null}
            {runs.map((run) => (
              <option key={run.run_id} value={run.run_id}>
                {run.status === "succeeded" ? "成功" : "失败"} · {run.base_ref} → {run.revised_ref} (
                {new Date(run.started_at).toLocaleString()})
              </option>
            ))}
          </Select>
        </label>

        {selectedRun ? (
          <div className="space-y-3 rounded-md border border-line bg-surface-subtle p-4 text-xs">
            <Badge tone={selectedRun.status === "succeeded" ? "ok" : "error"} showDot>
              {selectedRun.status === "succeeded" ? "构建成功" : "构建失败"}
            </Badge>
            {selectedRun.failure ? (
              <div className="rounded border border-error/30 bg-error/5 p-3 text-error">
                <p className="font-semibold">
                  {selectedRun.failure.stage} · {selectedRun.failure.code}
                </p>
                <p className="mt-1">{sanitizeWriterMessage(selectedRun.failure.message)}</p>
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
                      className="rounded-md border border-accent/30 bg-surface px-2.5 py-1.5 text-xs font-medium text-accent hover:bg-accent-soft"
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
                  <Button
                    key={path}
                    variant="outline"
                    size="xs"
                    disabled={loadingLog}
                    onClick={() => void openLog(selectedRun.run_id, path)}
                  >
                    {path}
                  </Button>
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
              <pre className="max-h-60 overflow-auto rounded border border-line bg-surface p-3 font-mono text-[11px] leading-5 whitespace-pre-wrap wrap-anywhere">
                {logContent.content}
              </pre>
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
        className="cursor-pointer text-xs font-medium text-accent hover:underline"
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
                    className={`cursor-pointer rounded-md border p-2 text-left ${
                      candidateIdx === String(cand.candidate_index)
                        ? "border-accent bg-accent-soft"
                        : "border-line bg-surface hover:bg-surface-subtle"
                    }`}
                  >
                    <div className="font-mono font-semibold">
                      候选 #{cand.candidate_index} · {cand.tex_path}:{cand.tex_line_start}-
                      {cand.tex_line_end} → p.{cand.pdf_page_start ?? "?"}
                      {cand.printed_line_start
                        ? `, lines ${cand.printed_line_start}-${cand.printed_line_end}`
                        : " (无行号)"}
                    </div>
                  </button>
                ))}
              </div>
            </div>
          ) : null}

          <label className="flex cursor-pointer items-center gap-2">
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
            <span>认可仅页码定位</span>
          </label>

          <div className="grid grid-cols-2 gap-2 sm:grid-cols-3">
            <Input type="number" min={1} placeholder="PDF 起始页" value={pageStart} onChange={(e) => setPageStart(e.target.value)} />
            <Input type="number" min={1} placeholder="PDF 结束页" value={pageEnd} onChange={(e) => setPageEnd(e.target.value)} />
            <Input type="number" min={1} placeholder="印刷起始行" value={lineStart} onChange={(e) => setLineStart(e.target.value)} disabled={acceptPageOnly} />
            <Input type="number" min={1} placeholder="印刷结束行" value={lineEnd} onChange={(e) => setLineEnd(e.target.value)} disabled={acceptPageOnly} />
            <Input type="number" min={1} placeholder="TeX 起始行" value={texLineStart} onChange={(e) => setTexLineStart(e.target.value)} />
            <Input type="number" min={1} placeholder="TeX 结束行" value={texLineEnd} onChange={(e) => setTexLineEnd(e.target.value)} />
          </div>

          <Input
            aria-label="人工复核说明"
            required
            placeholder="填写人工核对说明（必填）"
            value={note}
            onChange={(event) => setNote(event.target.value)}
          />

          {error ? (
            <ErrorBanner title="写回人工定位失败" code={error.code} message={error.message} hint={error.hint} />
          ) : null}

          <Button type="submit" variant="primary" size="sm" disabled={busy || !note.trim()}>
            {busy ? "写回中…" : "写回人工定位"}
          </Button>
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
  const canRefresh = Boolean(selectedRun && selectedRun.status === "succeeded");
  const jobActive = refreshJob?.status === "queued" || refreshJob?.status === "running";
  const currentForItem = locations.filter(
    (v) => v.is_current && (!selectedItem || v.location.item_id === selectedItem.item_id),
  );
  const currentRoundAll = locations.filter((v) => v.is_current);
  const archivedForItem = locations.filter(
    (v) => !v.is_current && (!selectedItem || v.location.item_id === selectedItem.item_id),
  );

  return (
    <section aria-labelledby="locations-heading" className={panel}>
      <div className="flex flex-wrap items-center justify-between gap-2">
        <div>
          <h2 id="locations-heading" className="text-sm font-semibold text-fg">
            4. 返修页码与行号定位
          </h2>
          <p className="text-xs text-muted">自动校准返修清稿 PDF 页码与行号。</p>
        </div>
        <div className="flex flex-wrap items-center gap-2">
          <Button
            variant="primary"
            size="sm"
            disabled={!canRefresh || jobActive}
            onClick={() => void onStartRefresh(false)}
          >
            {jobActive ? "刷新中…" : "刷新定位"}
          </Button>
          <Button
            variant="outline"
            size="sm"
            disabled={!canRefresh || jobActive}
            onClick={() => void onStartRefresh(true)}
          >
            强制重算
          </Button>
        </div>
      </div>

      {!canRefresh ? (
        <p className="text-xs text-warn">请先完成并选择一条「构建成功」的双版本构建记录。</p>
      ) : null}

      <div className="flex flex-wrap gap-2 text-xs">
        <Badge tone="muted">有效定位 {currentRoundAll.length}</Badge>
        <Badge tone="ok" showDot>
          已核实 {currentRoundAll.filter((v) => v.location.status === "verified_line").length}
        </Badge>
        <Badge tone="warn" showDot>
          仅页码 {currentRoundAll.filter((v) => v.location.status === "page_only").length}
        </Badge>
        <Badge tone="error" showDot>
          未定位 {currentRoundAll.filter((v) => v.location.status === "unresolved").length}
        </Badge>
      </div>

      {currentForItem.length === 0 ? (
        <p className="text-xs text-muted">当前条目在所选构建下暂无定位记录。</p>
      ) : (
        <ul className="space-y-3">
          {currentForItem.map((view) => {
            const loc = view.location;
            return (
              <li key={loc.location_id} className="rounded-md border border-line bg-surface-subtle p-3 text-xs">
                <div className="flex flex-wrap items-center gap-2">
                  <Badge tone={LOC_TONE[loc.status]} showDot>{LOC_LABEL[loc.status]}</Badge>
                  <Badge tone={loc.source === "manual" ? "accent" : "muted"}>
                    {loc.source === "manual" ? "人工确认" : "自动识别"}
                  </Badge>
                  <span className="font-mono text-muted">{shortHash(loc.revised_pdf_sha256)}</span>
                </div>
                <dl className="mt-2 grid gap-2 sm:grid-cols-2">
                  <div>
                    <dt className="text-muted">源码位置</dt>
                    <dd className="font-mono text-fg">{formatTexCoord(loc)}</dd>
                  </div>
                  <div>
                    <dt className="text-muted">返修 PDF 位置</dt>
                    <dd className="font-semibold text-fg">{formatPdfCoord(loc)}</dd>
                  </div>
                </dl>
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
      {archivedForItem.length > 0 ? (
        <details className="space-y-2 text-xs">
          <summary className="cursor-pointer font-medium text-fg">历史定位（{archivedForItem.length}）</summary>
          <ul className="space-y-1 text-muted">
            {archivedForItem.map(({ location }) => (
              <li key={location.location_id} className="break-words">
                {LOC_LABEL[location.status]} · {formatTexCoord(location)} · {formatPdfCoord(location)}
                {" · "}{shortHash(location.revised_pdf_sha256)}
              </li>
            ))}
          </ul>
        </details>
      ) : null}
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
      <div>
        <h2 id="letter-export-heading" className="text-sm font-semibold text-fg">
          5. 逐点回复信导出
        </h2>
        <p className="text-xs text-muted">
          支持导出草稿信审阅，或在全部定位核验完成后导出正式回复信。
        </p>
      </div>

      {isExplainOnlyBatch ? (
        <label className="flex cursor-pointer items-center gap-2 text-xs">
          <input
            type="checkbox"
            checked={omitRunForExplainOnly}
            onChange={(event) => setOmitRunForExplainOnly(event.target.checked)}
          />
          <span>全部为仅作解释条目，导出时不绑定对比构建版本</span>
        </label>
      ) : null}

      <div className="flex flex-wrap items-center gap-2">
        <Button variant="outline" size="sm" disabled={busyMode !== null} onClick={() => void runExport("draft")}>
          {busyMode === "draft" ? "导出中…" : "导出草稿信"}
        </Button>
        <Button variant="primary" size="sm" disabled={busyMode !== null} onClick={() => void runExport("final")}>
          {busyMode === "final" ? "校验并导出…" : "导出正式信"}
        </Button>
      </div>

      {error ? (
        <div className="space-y-2">
          <ErrorBanner title="回复信导出受阻" code={error.code} message={error.message} hint={error.hint} />
          {blockers.length > 0 ? (
            <ul className="space-y-1.5 text-xs">
              {blockers.map((blocker, index) => (
                <li
                  key={`${blocker.item_id}-${blocker.anchor_id ?? index}`}
                  className="flex flex-wrap items-center justify-between gap-2 rounded border border-error/30 bg-error/5 p-2.5"
                >
                  <span>
                    {blocker.reviewer} #{blocker.order} · {sanitizeWriterMessage(blocker.message)}
                  </span>
                  <Button variant="ghost" size="xs" onClick={() => onJumpToItem(blocker.item_id)}>
                    跳转条目
                  </Button>
                </li>
              ))}
            </ul>
          ) : null}
        </div>
      ) : null}

      {shownExport ? (
        <div className="space-y-3 rounded-md border border-line bg-surface-subtle p-4 text-xs">
          <div className="flex flex-wrap items-center justify-between gap-2">
            <Badge tone={shownExport.mode === "final" ? "ok" : "warn"} showDot>
              {shownExport.mode === "final" ? "正式信" : "草稿信"}
            </Badge>
            <a
              href={api.rebuttalExportDownloadUrl(shownExport.export_id)}
              download
              className="rounded-md border border-accent/30 bg-surface px-3 py-1 font-medium text-accent hover:bg-accent-soft"
            >
              下载 Markdown 回复信
            </a>
          </div>
          <pre className="max-h-72 overflow-auto rounded border border-line bg-surface p-3.5 font-mono text-xs leading-6 whitespace-pre-wrap wrap-anywhere">
            {shownExport.markdown}
          </pre>
        </div>
      ) : null}
    </section>
  );
}
