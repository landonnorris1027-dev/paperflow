import { useCallback, useEffect, useRef, useState } from "react";
import { AlertCircle, Check, ExternalLink, FileSpreadsheet, Image as ImageIcon, Pencil, Sparkles, Upload } from "lucide-react";

import { ApiError, api, toApiError } from "../../api/client";
import type {
  FigureRecord,
  MetricsColumnReadiness,
  MetricsPatchUpdate,
  MetricsTableDetailResponse,
  MetricsTableSummary,
  MetricsUnitKind,
} from "../../api/types";
import { getDynamicFigureNumber } from "../../lib/editorFigures";
import { sanitizeWriterMessage } from "../../lib/uiText";
import { Badge, type Tone } from "../Badge";
import { ErrorBanner } from "../Feedback";
import { Button } from "../ui/button";
import { Input } from "../ui/input";
import { Select } from "../ui/select";
import { StatusDot } from "../ui/status-dot";
import { Textarea } from "../ui/textarea";

const UNIT_KIND_LABELS: Record<MetricsUnitKind, string> = {
  missing_unit: "缺单位",
  dimensionless: "明确无量纲",
  percentage: "百分比 (%)",
  decimal: "小数",
  physical_unit: "物理单位",
  not_applicable: "标识列",
};

function readinessTone(status?: "ready" | "partial" | "not_ready" | null): Tone {
  if (status === "ready") return "ok";
  if (status === "partial") return "warn";
  return "error";
}

export function MetricsTablePreview({
  tableId,
  tables,
  refreshSeq = 0,
  syncBusy = false,
  onSelectTable,
  onPatchedTable,
  onSyncMetricsDiff,
  onUsePrompt,
}: {
  tableId: string;
  tables: MetricsTableSummary[];
  refreshSeq?: number;
  syncBusy?: boolean;
  onSelectTable: (tableId: string) => void;
  onPatchedTable?: (res: MetricsTableDetailResponse) => void;
  onSyncMetricsDiff?: (tableId: string) => Promise<void>;
  onUsePrompt: (prompt: string) => void;
}) {
  const targetId = tableId || tables[0]?.table_id || "";
  const [detail, setDetail] = useState<MetricsTableDetailResponse | null>(null);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState<ApiError | null>(null);
  const [editing, setEditing] = useState(false);
  const [draftBaseSha, setDraftBaseSha] = useState<string | null>(null);
  const [staleWhileEditing, setStaleWhileEditing] = useState(false);
  const [cellDrafts, setCellDrafts] = useState<Record<string, string>>({});
  const [unitDrafts, setUnitDrafts] = useState<Record<string, string>>({});
  const [statDrafts, setStatDrafts] = useState<Record<string, string>>({});
  const [saving, setSaving] = useState(false);
  const [saveNote, setSaveNote] = useState<string | null>(null);
  const editingRef = useRef(false);
  editingRef.current = editing;
  const loadedTableIdRef = useRef<string>("");
  loadedTableIdRef.current = detail?.table.table_id ?? "";
  const targetIdRef = useRef(targetId);
  targetIdRef.current = targetId;
  const detailRequestRef = useRef(0);

  const loadDetail = useCallback(async (id: string, discardDraft = false) => {
    const request = ++detailRequestRef.current;
    const isCurrent = () => request === detailRequestRef.current && id === targetIdRef.current;
    if (!id) {
      setDetail(null);
      setEditing(false);
      setDraftBaseSha(null);
      setStaleWhileEditing(false);
      return;
    }
    setLoading(true);
    setError(null);
    try {
      const res = await api.metricsTable(id);
      if (!isCurrent()) return;
      if (!discardDraft && editingRef.current && loadedTableIdRef.current === id) {
        setStaleWhileEditing(true);
        return;
      }
      setDetail(res);
      setEditing(false);
      setDraftBaseSha(null);
      setStaleWhileEditing(false);
      setSaveNote(null);
    } catch (cause) {
      if (isCurrent()) setError(toApiError(cause));
    } finally {
      if (isCurrent()) setLoading(false);
    }
  }, []);

  useEffect(() => {
    if (editingRef.current && loadedTableIdRef.current === targetId) {
      setStaleWhileEditing(true);
      return;
    }
    void loadDetail(targetId);
  }, [targetId, refreshSeq, loadDetail]);

  function startEditing() {
    if (!detail) return;
    const nextCells: Record<string, string> = {};
    for (const row of detail.table.rows) {
      for (const col of detail.table.columns) {
        nextCells[`${row.row_id}::${col.key}`] = String(row.values[col.key] ?? "");
      }
    }
    const nextUnits: Record<string, string> = {};
    const nextStats: Record<string, string> = {};
    for (const col of detail.table.columns) {
      nextUnits[col.key] = col.unit ?? "";
      nextStats[col.key] = col.stat_method ?? "";
    }
    setCellDrafts(nextCells);
    setUnitDrafts(nextUnits);
    setStatDrafts(nextStats);
    setDraftBaseSha(detail.manifest_sha256);
    setStaleWhileEditing(false);
    setSaveNote(null);
    setError(null);
    setEditing(true);
  }

  async function saveEdits() {
    if (!detail || detail.table.table_id !== targetId || !draftBaseSha || saving) return;
    const updates: MetricsPatchUpdate[] = [];
    for (const row of detail.table.rows) {
      for (const col of detail.table.columns) {
        const key = `${row.row_id}::${col.key}`;
        const origVal = row.values[col.key];
        const draftRaw = cellDrafts[key] ?? String(origVal ?? "");
        const unitChanged = (unitDrafts[col.key] ?? "") !== (col.unit ?? "");
        const statChanged = (statDrafts[col.key] ?? "") !== (col.stat_method ?? "");
        const valChanged = draftRaw !== String(origVal ?? "");
        if (!valChanged && !unitChanged && !statChanged) continue;

        let parsedValue: number | string = draftRaw;
        if (typeof origVal === "number" || (draftRaw.trim() !== "" && Number.isFinite(Number(draftRaw)))) {
          const num = Number(draftRaw);
          if (draftRaw.trim() !== "" && Number.isFinite(num)) {
            parsedValue = num;
          }
        }
        const update: MetricsPatchUpdate = {
          row_id: row.row_id,
          column: col.key,
          value: parsedValue,
        };
        if (unitChanged) update.unit = unitDrafts[col.key] ?? "";
        if (statChanged) update.stat_method = statDrafts[col.key] ?? "";
        updates.push(update);
      }
    }
    if (updates.length === 0) {
      if (staleWhileEditing) void loadDetail(targetId, true);
      else {
        setEditing(false);
        setDraftBaseSha(null);
      }
      return;
    }

    if (draftBaseSha !== detail.manifest_sha256) {
      setError(
        new ApiError(
          "ERR_METRICS_VERSION_CONFLICT",
          "实验表基线已变更，当前草稿基于旧版本。",
          "请先刷新最新实验表后再重新修改。",
          409,
        ),
      );
      setStaleWhileEditing(true);
      return;
    }

    detailRequestRef.current += 1;
    setLoading(false);
    setSaving(true);
    setError(null);
    setSaveNote(null);
    try {
      const res = await api.patchMetricsTable(detail.table.table_id, {
        expected_manifest_sha256: draftBaseSha,
        updates,
      });
      if (targetIdRef.current !== detail.table.table_id) {
        onPatchedTable?.(res);
        return;
      }
      setDetail(res);
      setEditing(false);
      setDraftBaseSha(null);
      setStaleWhileEditing(false);
      setSaveNote("实验数值已更新并校验保存。");
      onPatchedTable?.(res);
    } catch (cause) {
      if (targetIdRef.current !== detail.table.table_id) return;
      const err = toApiError(cause);
      setError(err);
      if (err.code === "ERR_METRICS_VERSION_CONFLICT") {
        setStaleWhileEditing(true);
      }
    } finally {
      setSaving(false);
    }
  }

  if (!targetId) {
    return (
      <div className="space-y-3">
        <div className="flex items-center justify-between gap-2">
          <strong className="text-[13px] font-semibold text-fg">实验数据表 · 预览</strong>
          <span className="inline-flex items-center gap-1.5 text-[11px] text-muted">
            <StatusDot kind="neutral" />
            暂无数据表
          </span>
        </div>
        <div className="rounded-md border border-line bg-surface p-3.5">
          <span className="mb-2 inline-block rounded bg-surface-raised px-2 py-0.5 text-[10.5px] font-semibold text-muted">
            结构化实验数据表 · 温和同步
          </span>
          <p className="text-xs leading-6 text-muted">
            暂无已导入的实验数据表。请在左栏「资料 → 实验数据表」上传 CSV、Excel (.xlsx) 或 JSON 文件。
          </p>
        </div>
      </div>
    );
  }

  return (
    <div className="space-y-3">
      <div className="flex items-center justify-between gap-2">
        <strong className="inline-flex min-w-0 items-center gap-1.5 truncate text-[13px] font-semibold text-fg">
          <FileSpreadsheet className="h-4 w-4 shrink-0 text-metric" />
          <span className="truncate">{detail?.table.name ?? targetId}</span>
        </strong>
        <span className="inline-flex shrink-0 items-center gap-1.5 text-[11px] text-muted">
          <StatusDot kind={detail?.affected_references.length ? "risk" : "metric"} />
          {detail?.affected_references.length
            ? `${detail.affected_references.length} 处正文待同步`
            : "实验数值对齐"}
        </span>
      </div>

      {tables.length > 1 ? (
        <Select
          aria-label="切换实验数据表"
          value={targetId}
          onChange={(event) => onSelectTable(event.target.value)}
          className="h-8 text-xs"
        >
          {tables.map((t) => (
            <option key={t.table_id} value={t.table_id}>
              {t.name} ({t.row_count} 行)
            </option>
          ))}
        </Select>
      ) : null}

      {error ? (
        <ErrorBanner
          title="实验表操作未完成"
          code={error.code}
          message={sanitizeWriterMessage(error.message)}
          hint={sanitizeWriterMessage(error.hint)}
        />
      ) : null}

      {saveNote ? (
        <p role="status" className="rounded border border-ok/30 bg-ok-soft px-2.5 py-1.5 text-xs text-ok">
          {saveNote}
        </p>
      ) : null}

      {editing && staleWhileEditing ? (
        <div
          role="status"
          className="flex items-center justify-between gap-2 rounded border border-warn/30 bg-warn-soft px-2.5 py-1.5 text-[11px] text-warn"
        >
          <span>后台实验表已更新，当前保留您的编辑草稿。</span>
          <Button
            type="button"
            variant="outline"
            size="xs"
            onClick={() => void loadDetail(targetId, true)}
          >
            刷新最新
          </Button>
        </div>
      ) : null}

      <div className="space-y-2.5 rounded-md border border-line bg-surface p-3">
        <div className="flex flex-wrap items-center justify-between gap-2">
          <span className="inline-block rounded bg-surface-raised px-2 py-0.5 text-[10.5px] font-semibold text-muted">
            结构化实验数据表 · 在线核对与编辑
          </span>
          <div className="flex items-center gap-1.5">
            {detail?.manifest_sha256 ? (
              <span className="font-mono text-[10.5px] text-muted" title={detail.manifest_sha256}>
                {detail.manifest_sha256.slice(0, 10)}…
              </span>
            ) : null}
            {detail && !editing ? (
              <Button type="button" variant="outline" size="xs" onClick={startEditing}>
                <Pencil className="h-3 w-3" />
                <span>编辑数值</span>
              </Button>
            ) : null}
          </div>
        </div>

        {detail?.projection_pending ? (
          <p className="rounded bg-warn-soft px-2 py-1 text-[11px] text-warn">
            数据已提交，本地导出镜像正在后台同步，不影响继续写作。
          </p>
        ) : null}

        {detail?.readiness ? (
          <div className="space-y-1.5 rounded border border-line bg-surface-raised p-2.5 text-[11px]">
            <div className="flex flex-wrap items-center justify-between gap-2">
              <div className="flex flex-wrap items-center gap-1.5">
                <Badge tone={readinessTone(detail.readiness.status)}>
                  {detail.readiness.status === "ready"
                    ? "可全面核验"
                    : detail.readiness.status === "partial"
                      ? "部分列可核验"
                      : "暂不可核验"}
                </Badge>
                <span className="font-medium text-fg">
                  可核验 {detail.readiness.verifiable_cells}/{detail.readiness.total_metric_cells} 格
                </span>
              </div>
              {!editing && detail.readiness.status !== "ready" ? (
                <Button
                  type="button"
                  variant="primary"
                  size="xs"
                  onClick={startEditing}
                >
                  补全单位与统计口径
                </Button>
              ) : null}
            </div>
            <p className="text-fg-soft">{detail.readiness.summary}</p>
            {detail.readiness.columns.some((col: MetricsColumnReadiness) => col.role === "metric") ? (
              <div className="flex flex-wrap gap-1 pt-0.5">
                {detail.readiness.columns
                  .filter((col: MetricsColumnReadiness) => col.role === "metric")
                  .map((col: MetricsColumnReadiness) => (
                    <span
                      key={col.column_key}
                      title={col.detail}
                      className={
                        col.verifiable
                          ? "rounded border border-ok/30 bg-ok-soft px-1.5 py-0.5 text-[10px] text-ok"
                          : "rounded border border-warn/30 bg-warn-soft px-1.5 py-0.5 text-[10px] text-warn"
                      }
                    >
                      {col.column_key} · {UNIT_KIND_LABELS[col.unit_classification]}
                      {col.skip_reasons.includes("missing_stat_method") ? " · 缺口径" : ""}
                      {col.skip_reasons.includes("invalid_value") ? ` · ${col.invalid_cells} 无效值` : ""}
                    </span>
                  ))}
              </div>
            ) : null}
          </div>
        ) : null}

        {loading && !detail ? (
          <p role="status" className="text-xs text-muted">
            正在读取实验数据表…
          </p>
        ) : detail ? (
          <>
            <div className="overflow-x-auto rounded border border-line">
              <table className="w-full border-collapse text-left text-[11.5px]">
                <thead>
                  <tr className="border-b border-line bg-sidebar text-muted">
                    {detail.table.columns.map((col) => (
                      <th key={col.key} className="px-2 py-1.5 align-top font-semibold">
                        <div className="font-mono text-fg">{col.key}</div>
                        {editing ? (
                          <div className="mt-1 space-y-1">
                            <Input
                              aria-label={`单位 ${col.key}`}
                              value={unitDrafts[col.key] ?? ""}
                              placeholder="单位（如 % / ms / dimensionless）"
                              onChange={(event) =>
                                setUnitDrafts((prev) => ({
                                  ...prev,
                                  [col.key]: event.target.value,
                                }))
                              }
                              className="h-6 px-1.5 text-[10.5px]"
                            />
                            <div className="flex flex-wrap gap-1 text-[10px]">
                              <button
                                type="button"
                                className="cursor-pointer rounded border border-line bg-surface px-1 py-0.5 text-muted hover:border-accent hover:text-accent"
                                onClick={() =>
                                  setUnitDrafts((prev) => ({ ...prev, [col.key]: "dimensionless" }))
                                }
                              >
                                明确无量纲
                              </button>
                              <button
                                type="button"
                                className="cursor-pointer rounded border border-line bg-surface px-1 py-0.5 text-muted hover:border-accent hover:text-accent"
                                onClick={() =>
                                  setUnitDrafts((prev) => ({ ...prev, [col.key]: "%" }))
                                }
                              >
                                %
                              </button>
                              <button
                                type="button"
                                className="cursor-pointer rounded border border-line bg-surface px-1 py-0.5 text-muted hover:border-accent hover:text-accent"
                                onClick={() =>
                                  setUnitDrafts((prev) => ({ ...prev, [col.key]: "ms" }))
                                }
                              >
                                ms
                              </button>
                            </div>
                            <Input
                              aria-label={`统计口径 ${col.key}`}
                              value={statDrafts[col.key] ?? ""}
                              placeholder="统计口径（如 mean）"
                              onChange={(event) =>
                                setStatDrafts((prev) => ({
                                  ...prev,
                                  [col.key]: event.target.value,
                                }))
                              }
                              className="h-6 px-1.5 text-[10.5px]"
                            />
                          </div>
                        ) : col.unit || col.stat_method ? (
                          <div className="mt-0.5 text-[10px] font-normal text-muted">
                            {[
                              col.unit === "dimensionless" ? "无量纲" : col.unit,
                              col.stat_method,
                            ]
                              .filter(Boolean)
                              .join(" · ")}
                          </div>
                        ) : (
                          <div className="mt-0.5 text-[10px] font-normal text-warn">
                            缺单位与口径
                          </div>
                        )}
                      </th>
                    ))}
                  </tr>
                </thead>
                <tbody>
                  {detail.table.rows.map((row) => (
                    <tr key={row.row_id} className="border-b border-line last:border-b-0">
                      {detail.table.columns.map((col) => {
                        const cellKey = `${row.row_id}::${col.key}`;
                        const rawVal = row.values[col.key];
                        const isAffected = detail.affected_references.some(
                          (ref) => ref.row_id === row.row_id && ref.metric_key === col.key,
                        );
                        return (
                          <td
                            key={cellKey}
                            className={
                              isAffected
                                ? "bg-accent-soft/60 px-2 py-1.5 font-mono text-fg"
                                : "px-2 py-1.5 font-mono text-fg"
                            }
                          >
                            {editing ? (
                              <Input
                                aria-label={`编辑 ${row.row_id} ${col.key}`}
                                value={cellDrafts[cellKey] ?? ""}
                                onChange={(event) =>
                                  setCellDrafts((prev) => ({
                                    ...prev,
                                    [cellKey]: event.target.value,
                                  }))
                                }
                                className="h-6 min-w-[68px] px-1.5 font-mono text-[11px]"
                              />
                            ) : (
                              <span>{rawVal !== undefined ? String(rawVal) : "—"}</span>
                            )}
                          </td>
                        );
                      })}
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>

            {editing ? (
              <div className="flex justify-end gap-1.5">
                <Button
                  type="button"
                  variant="ghost"
                  size="xs"
                  disabled={saving}
                  onClick={() => {
                    if (staleWhileEditing) {
                      void loadDetail(targetId, true);
                    } else {
                      setEditing(false);
                      setDraftBaseSha(null);
                    }
                  }}
                >
                  取消
                </Button>
                <Button
                  type="button"
                  variant="primary"
                  size="xs"
                  disabled={saving}
                  onClick={() => void saveEdits()}
                >
                  <Check className="h-3 w-3" />
                  <span>{saving ? "保存中…" : "保存修改"}</span>
                </Button>
              </div>
            ) : null}
          </>
        ) : null}
      </div>

      {detail && detail.affected_references.length > 0 ? (
        <div className="space-y-2 rounded-md border border-accent-border bg-accent-soft/45 p-3 text-xs">
          <div className="flex items-center gap-1.5 font-semibold text-fg">
            <AlertCircle className="h-3.5 w-3.5 text-accent" />
            <span>检测到 {detail.affected_references.length} 处正文数值引用受影响</span>
          </div>
          <ul className="space-y-1 text-[11px] text-fg-soft">
            {detail.affected_references.map((ref, idx) => (
              <li key={`${ref.block_id}:${ref.metric_key}:${idx}`} className="truncate font-mono">
                {ref.file_path} · {ref.metric_key} ({ref.row_id})
              </li>
            ))}
          </ul>
          {onSyncMetricsDiff ? (
            <Button
              type="button"
              variant="primary"
              size="xs"
              disabled={syncBusy}
              onClick={() => void onSyncMetricsDiff(detail.table.table_id)}
            >
              {syncBusy ? "正在生成同步 Diff…" : "一键生成同步 Diff"}
            </Button>
          ) : null}
        </div>
      ) : null}

      {detail ? (
        <Button
          type="button"
          variant="outline"
          size="xs"
          className="border-accent-border text-accent hover:bg-accent-soft"
          onClick={() =>
            onUsePrompt(`基于实验数据表 ${detail.table.name} (${detail.table.table_id}) 补充或核对本节实验数值解读`)
          }
        >
          一键转为修改指令
        </Button>
      ) : null}
    </div>
  );
}

export function FigurePreview({
  figKey,
  figures,
  onSelectFigure,
  onUpdateFigure,
  onInsertFigure,
  onDescribeFigure,
}: {
  figKey?: string;
  figures: FigureRecord[];
  onSelectFigure: (figKey: string) => void;
  onUpdateFigure: (
    figKey: string,
    body: { caption?: string; ai_summary?: string },
  ) => Promise<FigureRecord>;
  onInsertFigure: (figKey: string) => void;
  onDescribeFigure: (fig: FigureRecord) => void;
}) {
  const requestedMissing = Boolean(
    figKey && !figures.some((item) => item.fig_key === figKey),
  );
  const activeFig =
    (figKey ? figures.find((item) => item.fig_key === figKey) : null) ?? figures[0] ?? null;
  const activeIndex = activeFig
    ? figures.findIndex((item) => item.fig_key === activeFig.fig_key)
    : -1;
  const figNum = activeFig
    ? getDynamicFigureNumber(figures, activeFig.fig_key) ?? activeIndex + 1
    : null;

  const [captionDraft, setCaptionDraft] = useState(activeFig?.caption ?? "");
  const [summaryDraft, setSummaryDraft] = useState(activeFig?.ai_summary ?? "");
  const [saving, setSaving] = useState(false);
  const [saveNote, setSaveNote] = useState<string | null>(null);
  const [error, setError] = useState<ApiError | null>(null);

  useEffect(() => {
    setCaptionDraft(activeFig?.caption ?? "");
    setSummaryDraft(activeFig?.ai_summary ?? "");
    setSaveNote(null);
    setError(null);
  }, [activeFig?.fig_key, activeFig?.caption, activeFig?.ai_summary]);

  if (!activeFig || figNum === null) {
    return (
      <div className="space-y-3">
        <div className="flex items-center justify-between gap-2">
          <strong className="text-[13px] font-semibold text-fg">论文图片库 · 原图预览</strong>
          <span className="inline-flex items-center gap-1.5 text-[11px] text-muted">
            <StatusDot kind="neutral" />
            暂无插图
          </span>
        </div>

        <div className="rounded-md border border-line bg-surface p-3.5 text-center">
          <div className="mb-2 flex justify-start">
            <span className="inline-block rounded bg-surface-raised px-2 py-0.5 text-[10.5px] font-semibold text-muted">
              论文图片原图预览 · 稳定键与动态 Fig. N
            </span>
          </div>
          <div className="flex flex-col items-center justify-center rounded border border-dashed border-line bg-sidebar px-4 py-6">
            <ImageIcon className="mb-2 h-6 w-6 text-muted" />
            <p className="text-xs font-medium text-fg">工作区暂无论文插图</p>
            <p className="mt-1 text-[11px] leading-5 text-muted">
              可在左栏「资料 → 论文图片库」拖拽或上传 PNG、JPG、SVG、PDF 文件，系统将自动分配 Fig. N 编号并支持图题编辑。
            </p>
          </div>
        </div>
      </div>
    );
  }

  const isSvg = activeFig.mime_type === "image/svg+xml";
  const isPdf = activeFig.mime_type === "application/pdf";
  const hasDpi = activeFig.dpi_x !== null && activeFig.dpi_y !== null;
  const minDpi = hasDpi ? Math.min(activeFig.dpi_x ?? 0, activeFig.dpi_y ?? 0) : null;
  const dpiLabel = isSvg
    ? "矢量图 · 印刷级清晰度"
    : hasDpi
      ? `${Math.round(activeFig.dpi_x ?? 0)} × ${Math.round(activeFig.dpi_y ?? 0)} DPI`
      : "DPI: 未知";
  const dpiStatusKind = isSvg
    ? "verified"
    : minDpi !== null && minDpi >= 300
      ? "verified"
      : "risk";
  const dpiBadgeText = isSvg
    ? "投稿清晰度合格"
    : minDpi === null
      ? "DPI 未知"
      : minDpi >= 300
        ? "投稿清晰度合格"
        : "建议 ≥300 DPI";
  const resolutionText =
    activeFig.width !== null && activeFig.height !== null
      ? `${activeFig.width} × ${activeFig.height} px`
      : isSvg
        ? "矢量尺寸"
        : "尺寸未知";

  async function saveFigureMeta() {
    if (!activeFig || saving) return;
    setSaving(true);
    setError(null);
    setSaveNote(null);
    try {
      await onUpdateFigure(activeFig.fig_key, {
        caption: captionDraft,
        ai_summary: summaryDraft,
      });
      setSaveNote("图题与图表要点已保存。");
    } catch (cause) {
      setError(toApiError(cause));
    } finally {
      setSaving(false);
    }
  }

  return (
    <div className="space-y-3">
      <div className="flex items-center justify-between gap-2">
        <strong className="min-w-0 truncate text-[13px] font-semibold text-fg">
          Fig. {figNum} · {activeFig.original_filename}
        </strong>
        <span className="inline-flex shrink-0 items-center gap-1.5 text-[11px] text-muted">
          <StatusDot kind={dpiStatusKind} />
          {dpiBadgeText}
        </span>
      </div>

      {requestedMissing ? (
        <p role="status" className="rounded border border-warn/30 bg-warn-soft px-2.5 py-1.5 text-xs text-warn">
          正文引用的插图 {figKey} 在当前图库中未找到（可能已被删除），已为您展示当前首张插图。
        </p>
      ) : null}

      {figures.length > 1 ? (
        <Select
          aria-label="切换预览插图"
          value={activeFig.fig_key}
          onChange={(event) => onSelectFigure(event.target.value)}
          className="h-8 text-xs"
        >
          {figures.map((item, idx) => (
            <option key={item.fig_key} value={item.fig_key}>
              Fig. {getDynamicFigureNumber(figures, item.fig_key) ?? idx + 1} · {item.fig_key}
            </option>
          ))}
        </Select>
      ) : null}

      <div className="rounded-md border border-line bg-sidebar p-2.5 text-center">
        <div className="mb-2 flex justify-start">
          <span className="inline-block rounded bg-surface-raised px-2 py-0.5 text-[10.5px] font-semibold text-muted">
            论文图片原图预览 · 稳定键 {activeFig.fig_key}
          </span>
        </div>
        {isPdf ? (
          <div className="flex flex-col items-center justify-center gap-2 rounded border border-line bg-surface px-4 py-6">
            <Upload className="h-5 w-5 text-accent" />
            <p className="text-xs font-medium text-fg">{activeFig.original_filename}</p>
            <a
              href={api.figureFileUrl(activeFig.fig_key, activeFig.updated_at)}
              target="_blank"
              rel="noreferrer"
              className="inline-flex items-center gap-1 text-xs font-medium text-accent hover:underline"
            >
              <ExternalLink className="h-3 w-3" />
              <span>在新标签页打开 PDF 原图</span>
            </a>
          </div>
        ) : (
          <img
            src={api.figureFileUrl(activeFig.fig_key, activeFig.updated_at)}
            alt={activeFig.caption || activeFig.fig_key}
            className="mx-auto max-h-48 max-w-full rounded border border-line bg-surface"
          />
        )}
        <div className="mt-2 text-[11px] text-muted">
          {resolutionText} · {dpiLabel}
        </div>
      </div>

      {error ? (
        <ErrorBanner
          title="插图信息保存失败"
          code={error.code}
          message={sanitizeWriterMessage(error.message)}
          hint={sanitizeWriterMessage(error.hint)}
        />
      ) : null}
      {saveNote ? (
        <p role="status" className="text-xs text-ok">
          {saveNote}
        </p>
      ) : null}

      <div className="space-y-1">
        <label className="block text-[11px] font-semibold text-muted">
          图题 Caption（同步正文与导出编号）
          <Textarea
            aria-label="图题 Caption"
            rows={2}
            value={captionDraft}
            onChange={(event) => setCaptionDraft(event.target.value)}
            placeholder="输入正式图题…"
            className="mt-1 bg-surface text-xs"
          />
        </label>
      </div>

      <div className="space-y-1">
        <label className="block text-[11px] font-semibold text-muted">
          AI 图表要点说明（辅助写作与防幻觉）
          <Textarea
            aria-label="AI 图表要点说明"
            rows={2}
            value={summaryDraft}
            onChange={(event) => setSummaryDraft(event.target.value)}
            placeholder="补充关键曲线趋势、对比结论或结构要点…"
            className="mt-1 bg-surface text-xs"
          />
        </label>
      </div>

      <div className="flex flex-wrap items-center gap-2">
        <Button
          type="button"
          variant="primary"
          size="xs"
          disabled={saving}
          onClick={() => void saveFigureMeta()}
        >
          <Check className="h-3 w-3" />
          <span>{saving ? "保存中…" : "保存图题与要点"}</span>
        </Button>
        <Button
          type="button"
          variant="outline"
          size="xs"
          onClick={() => onInsertFigure(activeFig.fig_key)}
        >
          插入当前章节
        </Button>
        <Button
          type="button"
          variant="outline"
          size="xs"
          className="border-accent-border text-accent hover:bg-accent-soft"
          onClick={() => onDescribeFigure(activeFig)}
        >
          <Sparkles className="h-3 w-3" />
          <span>结合此图写作</span>
        </Button>
      </div>
    </div>
  );
}
