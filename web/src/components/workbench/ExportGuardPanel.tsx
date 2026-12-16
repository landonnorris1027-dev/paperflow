import { useEffect, useState } from "react";
import { AlertTriangle, FileWarning, RefreshCw, Upload } from "lucide-react";

import { api, toApiError, type ApiError } from "../../api/client";
import type { WordExportMissingFigure, WordExportResult } from "../../api/types";
import { sanitizeWriterMessage } from "../../lib/uiText";
import { Badge } from "../Badge";
import { Button } from "../ui/button";
import type { DocumentSaveStatus } from "./DocumentCanvas";

export interface ExportPreparationResult {
  ready: boolean;
  docSha256: string | null;
  reason?: string;
  conflictDiskSha256?: string | null;
  saveFailed?: boolean;
}

export interface ExportDocumentGuardProps {
  docSha256?: string | null;
  saveStatus?: DocumentSaveStatus;
  saveError?: ApiError | null;
  conflictDocSha256?: string | null;
  onPrepareExport?: () => Promise<ExportPreparationResult>;
  onForceOverwriteSave?: (conflictSha: string) => Promise<boolean>;
  onUseDiskVersion?: () => Promise<boolean>;
  onRefreshDocument?: () => Promise<string | null | void>;
  onFiguresChanged?: () => Promise<void>;
}

const MISSING_REASON_LABELS: Record<WordExportMissingFigure["reason"], string> = {
  missing_file: "原图文件缺失或已被移动",
  corrupted: "图片文件已损坏或无法解析",
  unregistered_key: "图库中未注册该引用键",
  invalid_path: "图片路径越界或非法",
  convert_failed: "不支持或无法转换为 Word 嵌图",
  ooxml_missing: "Word 转换后未实际嵌入媒体关系",
};

export function extractMissingFigures(error: ApiError | null): WordExportMissingFigure[] {
  if (!error || error.code !== "ERR_WORD_MISSING_FIGURES") return [];
  const raw = error.details?.missing_figures;
  return Array.isArray(raw) ? (raw as WordExportMissingFigure[]) : [];
}

export function ExportConflictRecoveryBar({
  guardMessage,
  conflictDocSha256,
  error,
  busy,
  onRetry,
  onForceOverwriteSave,
  onUseDiskVersion,
  onRefreshAndRetry,
}: {
  guardMessage: string | null;
  conflictDocSha256?: string | null;
  error: ApiError | null;
  busy: boolean;
  onRetry: () => void;
  onForceOverwriteSave?: (conflictSha: string) => Promise<boolean>;
  onUseDiskVersion?: () => Promise<boolean>;
  onRefreshAndRetry?: () => Promise<void>;
}) {
  // Retry after React commits the resolved version and the new preparation callback.
  const [resolved, setResolved] = useState(false);
  useEffect(() => {
    if (!resolved || busy) return;
    setResolved(false);
    onRetry();
  }, [resolved, busy, onRetry]);
  const isDocConflict = Boolean(conflictDocSha256) || error?.code === "ERR_DOC_VERSION_CONFLICT";
  const expectedSha = typeof error?.details?.expected_doc_sha256 === "string"
    ? error.details.expected_doc_sha256
    : null;
  const actualSha = typeof error?.details?.actual_doc_sha256 === "string"
    ? error.details.actual_doc_sha256
    : null;

  if (!guardMessage && !isDocConflict) return null;

  return (
    <div
      role="alert"
      className="space-y-2 rounded-md border border-warn/40 bg-warn-soft p-3 text-xs text-fg"
    >
      <div className="flex items-start gap-2 font-semibold text-warn">
        <AlertTriangle className="mt-0.5 h-4 w-4 shrink-0" />
        <span>
          {isDocConflict
            ? "检测到文稿版本冲突或未保存修改，已停止导出以避免生成旧版本"
            : "当前文稿尚未完成保存，已阻止导出"}
        </span>
      </div>
      {guardMessage ? (
        <p className="text-[11px] leading-relaxed text-fg-soft">
          {sanitizeWriterMessage(guardMessage)}
        </p>
      ) : null}
      {expectedSha || actualSha ? (
        <p className="font-mono text-[10.5px] text-muted">
          当前请求版本：{expectedSha?.slice(0, 12) ?? "-"} · 磁盘最新版本：{actualSha?.slice(0, 12) ?? "-"}
        </p>
      ) : null}
      <div className="flex flex-wrap gap-2">
        <Button type="button" variant="outline" size="xs" disabled={busy} onClick={onRetry}>
          <RefreshCw className="h-3 w-3" />
          <span>重试保存并导出</span>
        </Button>
        {conflictDocSha256 && onForceOverwriteSave ? (
          <Button
            type="button"
            variant="soft"
            size="xs"
            disabled={busy}
            onClick={() => void onForceOverwriteSave(conflictDocSha256).then((ok) => {
              if (ok) setResolved(true);
            })}
          >
            保留本地修改覆盖并导出
          </Button>
        ) : null}
        {conflictDocSha256 && onUseDiskVersion ? (
          <Button
            type="button"
            variant="outline"
            size="xs"
            disabled={busy}
            onClick={() => void onUseDiskVersion().then((ok) => {
              if (ok) setResolved(true);
            })}
          >
            改用磁盘最新版本并导出
          </Button>
        ) : null}
        {error?.code === "ERR_DOC_VERSION_CONFLICT" && onRefreshAndRetry ? (
          <Button
            type="button"
            variant="outline"
            size="xs"
            disabled={busy}
            onClick={() => void onRefreshAndRetry()}
          >
            刷新文稿并以最新版本重导
          </Button>
        ) : null}
      </div>
    </div>
  );
}

export function WordMissingFiguresPanel({
  missingFigures,
  busy,
  onRelinked,
  onExportWithPlaceholders,
  onFiguresChanged,
}: {
  missingFigures: WordExportMissingFigure[];
  busy: boolean;
  onRelinked: (figKey: string) => void;
  onExportWithPlaceholders: () => void;
  onFiguresChanged?: () => Promise<void>;
}) {
  const [relinkBusyKey, setRelinkBusyKey] = useState<string | null>(null);
  const [relinkError, setRelinkError] = useState<ApiError | null>(null);
  const [relinkNotice, setRelinkNotice] = useState<string>("");

  if (missingFigures.length === 0 && !relinkNotice && !relinkError) return null;

  async function handleRelinkFile(figKey: string, file: File | undefined) {
    if (!file) return;
    setRelinkBusyKey(figKey);
    setRelinkError(null);
    setRelinkNotice("");
    try {
      const res = await api.relinkFigure(figKey, file);
      await onFiguresChanged?.();
      setRelinkNotice(
        `已为 ${res.figure.fig_key}（Fig. ${res.figure.display_number ?? "?"}）重新关联文件 ${res.figure.original_filename}，请重新导出 Word。`,
      );
      onRelinked(figKey);
    } catch (cause) {
      setRelinkError(toApiError(cause));
    } finally {
      setRelinkBusyKey(null);
    }
  }

  return (
    <div
      role="alert"
      aria-label="缺失或异常图片诊断"
      className="space-y-3 rounded-md border border-warn/40 bg-warn-soft p-3.5 text-xs text-fg"
    >
      {missingFigures.length > 0 ? (
        <>
          <div className="flex items-start justify-between gap-2">
            <div className="flex items-start gap-2 font-semibold text-warn">
              <FileWarning className="mt-0.5 h-4 w-4 shrink-0" />
              <span>检测到 {missingFigures.length} 张引用图片缺失或异常，已阻止完整导出</span>
            </div>
            <Button
              type="button"
              variant="soft"
              size="xs"
              disabled={busy || relinkBusyKey !== null}
              onClick={onExportWithPlaceholders}
            >
              继续导出（带可见缺图占位符）
            </Button>
          </div>

          <ul className="space-y-2">
            {missingFigures.map((item, idx) => {
              const keyLabel = item.fig_key || item.file_path || `fig-${idx}`;
              const isRelinking = relinkBusyKey === item.fig_key;
              return (
                <li
                  key={`${keyLabel}-${idx}`}
                  className="space-y-1.5 rounded border border-line bg-surface p-2.5"
                >
                  <div className="flex flex-wrap items-center justify-between gap-2">
                    <div className="flex flex-wrap items-center gap-1.5">
                      {item.display_number ? (
                        <Badge tone="warn">Fig. {item.display_number}</Badge>
                      ) : null}
                      <span className="font-semibold text-fg">{item.figure_name}</span>
                      {item.fig_key ? (
                        <code className="rounded bg-surface-subtle px-1.5 py-0.5 font-mono text-[10.5px] text-muted">
                          {item.fig_key}
                        </code>
                      ) : null}
                      <Badge tone="muted">{MISSING_REASON_LABELS[item.reason] ?? item.reason}</Badge>
                    </div>

                    {item.has_record && item.fig_key ? (
                      <label className="inline-flex cursor-pointer items-center gap-1 rounded border border-accent-border bg-accent-soft px-2 py-1 text-[11px] font-medium text-accent hover:bg-accent/10">
                        <Upload className="h-3 w-3" />
                        <span>{isRelinking ? "正在关联…" : "重新关联原图"}</span>
                        <input
                          type="file"
                          accept=".png,.jpg,.jpeg,.svg,.pdf"
                          className="sr-only"
                          disabled={busy || isRelinking}
                          aria-label={`重新关联 ${item.fig_key}`}
                          onChange={(event) => {
                            const chosen = event.currentTarget.files?.[0];
                            event.currentTarget.value = "";
                            void handleRelinkFile(item.fig_key!, chosen);
                          }}
                        />
                      </label>
                    ) : null}
                  </div>

                  <p className="text-[11px] text-fg-soft">{sanitizeWriterMessage(item.message)}</p>
                  {item.locations.length > 0 ? (
                    <p className="text-[11px] text-muted">
                      正文引用位置：
                      {item.locations
                        .map((loc) => `${loc.file_path}:${loc.line}`)
                        .join("、")}
                    </p>
                  ) : null}
                </li>
              );
            })}
          </ul>
        </>
      ) : null}

      {relinkNotice ? (
        <p role="status" className="text-[11px] font-medium text-ok">
          {relinkNotice}
        </p>
      ) : null}
      {relinkError ? (
        <p role="alert" className="text-[11px] text-error">
          重新关联失败：{sanitizeWriterMessage(relinkError.message)}
        </p>
      ) : null}
    </div>
  );
}

export function WordExportOutcomeBanner({ result }: { result: WordExportResult }) {
  const shortSha = result.doc_sha256 ? result.doc_sha256.slice(0, 12) : "-";
  if (result.has_missing_figures) {
    return (
      <div
        role="status"
        className="space-y-1.5 rounded-md border border-warn/40 bg-warn-soft p-3 text-xs text-fg"
      >
        <div className="flex items-center gap-1.5 font-semibold text-warn">
          <AlertTriangle className="h-4 w-4 shrink-0" />
          <span>已导出带缺图占位符的版本（非完整版）</span>
        </div>
        <p className="break-all text-[11px] text-fg-soft">
          产物：<code>{result.docx_path}</code> · 源稿版本：<code>{shortSha}</code>
        </p>
        {result.missing_figures && result.missing_figures.length > 0 ? (
          <p className="text-[11px] text-muted">
            已写入占位符的图片：
            {result.missing_figures
              .map((m) => `${m.figure_name}${m.fig_key ? ` (${m.fig_key})` : ""}`)
              .join("、")}
          </p>
        ) : null}
      </div>
    );
  }

  return (
    <div role="status" className="space-y-1 rounded-md border border-ok/35 bg-ok-soft p-2.5 text-xs text-fg">
      <p className="font-semibold text-ok">
        已完整导出：<code>{result.docx_path}</code>
      </p>
      <p className="text-[11px] text-muted">
        源稿版本：<code>{shortSha}</code>
        {result.embedded_figures && result.embedded_figures.length > 0
          ? ` · 已校验嵌入 ${result.embedded_figures.length} 张图片`
          : ""}
      </p>
    </div>
  );
}
