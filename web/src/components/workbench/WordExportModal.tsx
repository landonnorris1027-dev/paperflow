import { useEffect, useState } from "react";
import type { FormEvent } from "react";

import { api, toApiError, type ApiError } from "../../api/client";
import type { WordExportMissingFigure, WordExportResult, WordImport } from "../../api/types";
import { sanitizeWriterMessage } from "../../lib/uiText";
import { ErrorBanner } from "../Feedback";
import { Button } from "../ui/button";
import { ModalDialog } from "../ui/dialog";
import { Input } from "../ui/input";
import {
  ExportConflictRecoveryBar,
  type ExportDocumentGuardProps,
  WordExportOutcomeBanner,
  WordMissingFiguresPanel,
  extractMissingFigures,
} from "./ExportGuardPanel";

export function WordExportModal({
  open,
  onClose,
  onImportedToDiff,
  docSha256,
  saveError,
  conflictDocSha256,
  onPrepareExport,
  onForceOverwriteSave,
  onUseDiskVersion,
  onRefreshDocument,
  onFiguresChanged,
}: {
  open: boolean;
  onClose: () => void;
  onImportedToDiff: () => Promise<void>;
} & ExportDocumentGuardProps) {
  const [busy, setBusy] = useState<"export" | "import" | null>(null);
  const [stageText, setStageText] = useState<string>("");
  const [exportPathInput, setExportPathInput] = useState("");
  const [error, setError] = useState<ApiError | null>(null);
  const [guardMessage, setGuardMessage] = useState<string | null>(null);
  const [guardConflictSha, setGuardConflictSha] = useState<string | null>(null);
  const [missingFigures, setMissingFigures] = useState<WordExportMissingFigure[]>([]);
  const [exported, setExported] = useState<WordExportResult | null>(null);
  const [importReport, setImportReport] = useState<WordImport | null>(null);

  useEffect(() => {
    if (!open) return;
    setError(null);
    setGuardMessage(null);
    setGuardConflictSha(null);
    setMissingFigures([]);
    setExported(null);
    setImportReport(null);
    setStageText("");
  }, [open]);

  async function runExport(options?: {
    pathOverride?: string;
    force?: boolean;
    allowMissingFigures?: boolean;
    skipPrepare?: boolean;
    expectedDocSha256Override?: string | null;
  }) {
    if (busy) return;
    const rawPath = (options?.pathOverride ?? exportPathInput).trim();
    setBusy("export");
    setError(null);
    setGuardMessage(null);
    setGuardConflictSha(null);
    setMissingFigures([]);
    setExported(null);

    try {
      let lockedSha: string | null = options?.expectedDocSha256Override ?? docSha256 ?? null;
      if (onPrepareExport && !options?.skipPrepare) {
        setStageText("正在保存未落盘改动并锁定文稿版本…");
        const prep = await onPrepareExport();
        if (!prep.ready) {
          setGuardMessage(prep.reason ?? "保存未完成，已阻止导出旧版本。");
          setGuardConflictSha(prep.conflictDiskSha256 ?? conflictDocSha256 ?? null);
          return;
        }
        lockedSha = prep.docSha256;
      }
      if (onPrepareExport && !lockedSha) {
        setGuardMessage("未能确认文稿版本，请重新加载文稿后再导出。");
        return;
      }

      setStageText(
        options?.allowMissingFigures
          ? "正在生成带缺图占位符的 Word 文档…"
          : "正在核对图片完整性并生成 Word 文档…",
      );
      const res = await api.wordExport({
        ...(rawPath ? { docx_path: rawPath } : {}),
        ...(lockedSha ? { expected_doc_sha256: lockedSha } : {}),
        ...(options?.force ? { force: true } : {}),
        ...(options?.allowMissingFigures ? { allow_missing_figures: true } : {}),
      });
      setExported(res);
    } catch (cause) {
      const apiErr = toApiError(cause);
      setError(apiErr);
      if (apiErr.code === "ERR_WORD_MISSING_FIGURES") {
        setMissingFigures(extractMissingFigures(apiErr));
      } else if (apiErr.code === "ERR_DOC_VERSION_CONFLICT") {
        setGuardMessage(apiErr.message);
      }
    } finally {
      setStageText("");
      setBusy(null);
    }
  }

  async function handleExport(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const path = String(new FormData(event.currentTarget).get("path") ?? "").trim();
    setExportPathInput(path);
    await runExport({ pathOverride: path });
  }

  async function handleImport(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (busy) return;
    const data = new FormData(event.currentTarget);
    const path = String(data.get("path") ?? "").trim();
    const source = String(data.get("source") ?? "").trim();
    setBusy("import");
    setError(null);
    setImportReport(null);
    try {
      const report = await api.wordImport(path, source || undefined);
      setImportReport(report);
      await onImportedToDiff();
    } catch (cause) {
      setError(toApiError(cause));
    } finally {
      setBusy(null);
    }
  }

  const effectiveConflictSha = guardConflictSha ?? conflictDocSha256 ?? null;
  const outputExists =
    error?.code === "ERR_WORD_OUTPUT_EXISTS" || error?.code === "ERR_WORD_BASELINE_EXISTS";

  return (
    <ModalDialog
      open={open}
      onClose={onClose}
      title="导师审阅 (Word)"
      description="导出用于导师批注修订的 Word 文档，或回传导师修订稿并在「Diff 审阅」逐条决策。"
      maxWidthClass="max-w-2xl"
    >
      <div className="space-y-4">
        <div className="grid gap-4 sm:grid-cols-2">
          <form
            onSubmit={(event) => void handleExport(event)}
            className="space-y-3 rounded-md border border-line bg-surface-subtle p-4"
          >
            <div className="flex items-center justify-between gap-2">
              <h3 className="text-sm font-semibold text-fg">导出审阅稿</h3>
              {docSha256 ? (
                <span className="font-mono text-[10.5px] text-muted">
                  版本 {docSha256.slice(0, 8)}
                </span>
              ) : null}
            </div>
            <label className="block space-y-1 text-xs">
              <span className="text-muted">输出文件路径（可留空）</span>
              <Input
                name="path"
                value={exportPathInput}
                onChange={(event) => setExportPathInput(event.target.value)}
                placeholder="submissions/draft_advisor.docx"
                disabled={busy !== null}
              />
            </label>
            <Button type="submit" variant="primary" size="sm" disabled={busy !== null}>
              {busy === "export" ? (stageText || "正在导出…") : "导出 Word"}
            </Button>
            {exported ? <WordExportOutcomeBanner result={exported} /> : null}
          </form>

          <form
            onSubmit={(event) => void handleImport(event)}
            className="space-y-3 rounded-md border border-line bg-surface-subtle p-4"
          >
            <h3 className="text-sm font-semibold text-fg">导入导师修订稿</h3>
            <label className="block space-y-1 text-xs">
              <span className="text-muted">导师回传 DOCX 路径</span>
              <Input
                name="path"
                placeholder="submissions/reviewed.docx"
                required
                disabled={busy !== null}
              />
            </label>
            <label className="block space-y-1 text-xs">
              <span className="text-muted">原导出文件（可留空）</span>
              <Input name="source" disabled={busy !== null} />
            </label>
            <Button type="submit" variant="outline" size="sm" disabled={busy !== null}>
              {busy === "import" ? "正在解析…" : "导入并进入 Diff 审阅"}
            </Button>
            {importReport ? (
              <p role="status" className="text-xs text-ok">
                已导入 {importReport.inserted} 条修订/批注（跳过 {importReport.skipped} 条）。
              </p>
            ) : null}
          </form>
        </div>

        <ExportConflictRecoveryBar
          guardMessage={guardMessage ?? (saveError ? saveError.message : null)}
          conflictDocSha256={effectiveConflictSha}
          error={error}
          busy={busy !== null}
          onRetry={() => void runExport()}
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
                  await runExport({
                    skipPrepare: true,
                    ...(typeof refreshedSha === "string"
                      ? { expectedDocSha256Override: refreshedSha }
                      : {}),
                  });
                }
              : undefined
          }
        />

        <WordMissingFiguresPanel
          missingFigures={missingFigures}
          busy={busy !== null}
          onRelinked={(relinkedKey) => {
            setError(null);
            setMissingFigures((prev) => prev.filter((item) => item.fig_key !== relinkedKey));
          }}
          onExportWithPlaceholders={() => void runExport({ allowMissingFigures: true })}
          onFiguresChanged={onFiguresChanged}
        />

        {outputExists ? (
          <div className="flex flex-wrap items-center justify-between gap-2 rounded-md border border-warn/40 bg-warn-soft px-3 py-2 text-xs">
            <span className="text-fg-soft">目标 Word 文件或基线已存在，可覆盖并更新为当前版本。</span>
            <Button
              type="button"
              variant="soft"
              size="xs"
              disabled={busy !== null}
              onClick={() => void runExport({ force: true })}
            >
              覆盖已有文件并重新导出
            </Button>
          </div>
        ) : null}

        {error &&
        error.code !== "ERR_WORD_MISSING_FIGURES" &&
        error.code !== "ERR_DOC_VERSION_CONFLICT" ? (
          <ErrorBanner
            title="Word 处理失败"
            code={error.code}
            message={sanitizeWriterMessage(error.message)}
            hint={sanitizeWriterMessage(error.hint)}
          />
        ) : null}
      </div>
    </ModalDialog>
  );
}
