import { useState } from "react";
import type { FormEvent } from "react";

import { api, toApiError, type ApiError } from "../../api/client";
import type { WordImport } from "../../api/types";
import { sanitizeWriterMessage } from "../../lib/uiText";
import { ErrorBanner } from "../Feedback";
import { Button } from "../ui/button";
import { ModalDialog } from "../ui/dialog";
import { Input } from "../ui/input";

export function WordExportModal({
  open,
  onClose,
  onImportedToDiff,
}: {
  open: boolean;
  onClose: () => void;
  onImportedToDiff: () => Promise<void>;
}) {
  const [busy, setBusy] = useState<"export" | "import" | null>(null);
  const [error, setError] = useState<ApiError | null>(null);
  const [exported, setExported] = useState<{ docx_path: string } | null>(null);
  const [importReport, setImportReport] = useState<WordImport | null>(null);

  async function handleExport(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (busy) return;
    const path = String(new FormData(event.currentTarget).get("path") ?? "").trim();
    setBusy("export");
    setError(null);
    setExported(null);
    try {
      const res = await api.wordExport(path || undefined);
      setExported({ docx_path: res.docx_path });
    } catch (cause) {
      setError(toApiError(cause));
    } finally {
      setBusy(null);
    }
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

  return (
    <ModalDialog
      open={open}
      onClose={onClose}
      title="导师审阅 (Word)"
      description="导出用于导师批注修订的 Word 文档，或回传导师修订稿并在「Diff 审阅」逐条决策。"
      maxWidthClass="max-w-2xl"
    >
      <div className="space-y-5">
        <div className="grid gap-4 sm:grid-cols-2">
          <form
            onSubmit={(event) => void handleExport(event)}
            className="space-y-3 rounded-md border border-line bg-surface-subtle p-4"
          >
            <h3 className="text-sm font-semibold text-fg">导出审阅稿</h3>
            <label className="block space-y-1 text-xs">
              <span className="text-muted">输出文件路径（可留空）</span>
              <Input
                name="path"
                placeholder="submissions/draft_advisor.docx"
                disabled={busy !== null}
              />
            </label>
            <Button type="submit" variant="primary" size="sm" disabled={busy !== null}>
              {busy === "export" ? "正在导出…" : "导出 Word"}
            </Button>
            {exported ? (
              <p role="status" className="break-all text-xs text-ok">
                已导出：<code>{exported.docx_path}</code>
              </p>
            ) : null}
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

        {error ? (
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
