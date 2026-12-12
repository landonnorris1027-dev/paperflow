import { useEffect, useMemo, useState } from "react";
import {
  AlertTriangle,
  Check,
  FileWarning,
  History,
  RefreshCw,
  RotateCcw,
  Trash2,
} from "lucide-react";

import type { ApiError } from "../../api/client";
import type { DocumentSnapshot } from "../../api/types";
import type { EditorRecoveryDraft } from "../../lib/editorRecovery";
import { sanitizeWriterMessage } from "../../lib/uiText";
import { Button } from "../ui/button";
import { ModalDialog } from "../ui/dialog";

export function describeLoadFailure(failure: { file: string | null; error: ApiError }): {
  title: string;
  detail: string;
} {
  const { file, error } = failure;
  const target = file ? `「${file}」` : "论文文稿";
  if (error.code === "ERR_DOC_NOT_FOUND" || error.status === 404) {
    return {
      title: `${target}不存在或已被移动（只读保护）`,
      detail: "目标章节在磁盘上未找到或已被移走。已锁定只读预览，不会向其他章节自动保存或覆盖。",
    };
  }
  if (error.code === "ERR_DOC_PATH_INVALID") {
    return {
      title: `${target}路径校验未通过（只读保护）`,
      detail: sanitizeWriterMessage(error.message) || "返回的章节路径或工作区与请求目标不一致，已阻断写入。",
    };
  }
  if (error.code === "ERR_NETWORK" && /timeout|timed out|aborted/i.test(error.message)) {
    return {
      title: `${target}读取超时（超过 15 秒，只读保护）`,
      detail: "等待本地服务响应超时。当前保持只读预览，您可以检查服务后重新加载目标章节。",
    };
  }
  if (error.code === "ERR_NETWORK") {
    return {
      title: `${target}读取中断（只读保护）`,
      detail: "未能从本地服务获取目标章节内容，已禁止编辑与自动保存，避免误写其他文件。",
    };
  }
  return {
    title: `${target}读取失败（只读保护）`,
    detail: sanitizeWriterMessage(error.message) || "未能确认目标章节内容，当前保持只读状态。",
  };
}

function formatDraftTime(iso: string): string {
  const parsed = new Date(iso);
  if (Number.isNaN(parsed.getTime())) return iso;
  return parsed.toLocaleString("zh-CN", {
    month: "2-digit",
    day: "2-digit",
    hour: "2-digit",
    minute: "2-digit",
    second: "2-digit",
    hour12: false,
  });
}

function summarizeLineDiff(localText: string, diskText: string): {
  localLines: number;
  diskLines: number;
  onlyLocalCount: number;
  onlyDiskCount: number;
} {
  const local = localText.replace(/\r\n/g, "\n").split("\n");
  const disk = diskText.replace(/\r\n/g, "\n").split("\n");
  const diskSet = new Set(disk);
  const localSet = new Set(local);
  return {
    localLines: local.length,
    diskLines: disk.length,
    onlyLocalCount: local.filter((line) => !diskSet.has(line)).length,
    onlyDiskCount: disk.filter((line) => !localSet.has(line)).length,
  };
}

export function LoadFailureBanner({
  failure,
  retrying = false,
  onRetry,
}: {
  failure: { file: string | null; error: ApiError };
  retrying?: boolean;
  onRetry: () => void;
}) {
  const info = describeLoadFailure(failure);
  return (
    <div
      role="alert"
      aria-label="章节读取失败只读保护提示"
      className="flex shrink-0 flex-wrap items-center justify-between gap-3 border-b border-error/25 bg-error-soft px-4 py-2 text-xs text-fg"
    >
      <div className="min-w-0 flex-1 space-y-0.5">
        <div className="flex items-center gap-1.5 font-semibold text-error">
          <FileWarning className="h-3.5 w-3.5 shrink-0" />
          <span className="break-words">{info.title}</span>
        </div>
        <p className="break-words text-[11.5px] leading-5 text-fg-soft">{info.detail}</p>
      </div>
      <Button
        type="button"
        variant="outline"
        size="xs"
        disabled={retrying}
        onClick={onRetry}
        className="shrink-0 border-error/30 bg-surface text-fg hover:bg-surface-subtle"
      >
        <RefreshCw className="h-3 w-3" />
        <span>{retrying ? "正在重新加载…" : "重新加载"}</span>
      </Button>
    </div>
  );
}

export function RecoveryErrorBanner({ error }: { error: string }) {
  return (
    <div
      role="alert"
      aria-label="本地恢复草稿异常提示"
      className="flex shrink-0 items-start gap-2 border-b border-warn/30 bg-warn-soft px-4 py-2 text-xs text-fg"
    >
      <AlertTriangle className="mt-0.5 h-3.5 w-3.5 shrink-0 text-warn" />
      <span className="break-words leading-5">{error}</span>
    </div>
  );
}

export function RecoveryDraftsBar({
  drafts,
  activeFilePath,
  currentContent,
  currentDocSha256,
  readOnly,
  onRestoreDraft,
  onRestoreCrossFileDraft,
  onDiscardDraft,
}: {
  drafts: EditorRecoveryDraft[];
  activeFilePath: string | null;
  currentContent: string;
  currentDocSha256: string | null;
  readOnly: boolean;
  onRestoreDraft: (draft: EditorRecoveryDraft) => boolean;
  onRestoreCrossFileDraft: (draft: EditorRecoveryDraft) => Promise<boolean>;
  onDiscardDraft: (draft: EditorRecoveryDraft) => void;
}) {
  const [modalOpen, setModalOpen] = useState(false);
  const [confirmDiscardId, setConfirmDiscardId] = useState<string | null>(null);
  const [restoringId, setRestoringId] = useState<string | null>(null);
  const [feedbackError, setFeedbackError] = useState<string | null>(null);
  const [feedbackSuccess, setFeedbackSuccess] = useState<string | null>(null);

  useEffect(() => {
    if (drafts.length === 0) {
      setConfirmDiscardId(null);
    }
  }, [drafts.length]);

  if (drafts.length === 0 && !feedbackSuccess) return null;

  const currentFileDrafts = activeFilePath
    ? drafts.filter((item) => item.file_path === activeFilePath)
    : [];
  const leadDraft = currentFileDrafts[0] ?? drafts[0] ?? null;

  async function handleRestore(draft: EditorRecoveryDraft) {
    setFeedbackError(null);
    setFeedbackSuccess(null);
    if (draft.file_path === activeFilePath) {
      if (readOnly) {
        setFeedbackError("当前章节处于只读状态，请先重新加载可写章节后再恢复草稿。");
        return;
      }
      const ok = onRestoreDraft(draft);
      if (!ok) {
        setFeedbackError("未能恢复该草稿：请先保存或处理当前未保存更改后再试。");
        return;
      }
      setFeedbackSuccess(`已恢复「${draft.file_path}」的本地草稿，请核对后保存。`);
      setModalOpen(false);
      return;
    }

    setRestoringId(draft.draft_id);
    try {
      const ok = await onRestoreCrossFileDraft(draft);
      if (!ok) {
        setFeedbackError(`跨章节恢复「${draft.file_path}」未成功：请先保存当前更改或确认目标章节可写。`);
        return;
      }
      setFeedbackSuccess(`已切换到「${draft.file_path}」并恢复本地草稿。`);
      setModalOpen(false);
    } finally {
      setRestoringId(null);
    }
  }

  return (
    <>
      {feedbackSuccess ? (
        <div
          role="status"
          className="flex shrink-0 flex-wrap items-center justify-between gap-2 border-b border-ok/30 bg-ok-soft px-4 py-1.5 text-xs text-fg"
        >
          <span className="inline-flex items-center gap-1.5">
            <Check className="h-3.5 w-3.5 text-ok" />
            <span>{feedbackSuccess}</span>
          </span>
          <Button type="button" variant="ghost" size="xs" onClick={() => setFeedbackSuccess(null)}>
            知道了
          </Button>
        </div>
      ) : null}

      {drafts.length > 0 && leadDraft ? (
        <div
          role="region"
          aria-label="可恢复本地草稿"
          className="flex shrink-0 flex-wrap items-center justify-between gap-3 border-b border-accent-border bg-accent-soft px-4 py-2 text-xs text-fg"
        >
          <div className="min-w-0 flex-1">
            <span className="inline-flex items-center gap-1.5 font-medium text-fg">
              <History className="h-3.5 w-3.5 shrink-0 text-accent" />
              <span>
                发现 {drafts.length} 份本地未保存草稿
                {currentFileDrafts.length > 0
                  ? `（含当前章节 ${currentFileDrafts.length} 份）`
                  : `（最近：${leadDraft.file_path}）`}
              </span>
            </span>
            <span className="ml-2 text-[11px] text-muted">
              保存于 {formatDraftTime(leadDraft.saved_at)}
            </span>
          </div>
          <div className="flex shrink-0 items-center gap-2">
            <Button
              type="button"
              variant="primary"
              size="xs"
              onClick={() => {
                setFeedbackError(null);
                setConfirmDiscardId(null);
                setModalOpen(true);
              }}
            >
              查看与恢复 ({drafts.length})
            </Button>
          </div>
        </div>
      ) : null}

      <ModalDialog
        open={modalOpen}
        onClose={() => {
          setConfirmDiscardId(null);
          setModalOpen(false);
        }}
        title="本地未保存草稿恢复"
        description="按工作区与章节独立保存的多份草稿不会自动合并或删除。请逐份预览内容并决定恢复、保留或确认丢弃。"
        maxWidthClass="max-w-3xl"
      >
        <div className="space-y-3">
          {feedbackError ? (
            <div
              role="alert"
              className="rounded-md border border-error/30 bg-error-soft px-3 py-2 text-xs text-error"
            >
              {feedbackError}
            </div>
          ) : null}

          {drafts.length === 0 ? (
            <p className="py-4 text-center text-xs text-muted">当前没有待处理的本地恢复草稿。</p>
          ) : (
            drafts.map((draft) => {
              const isSameFile = draft.file_path === activeFilePath;
              const matchesVersion =
                isSameFile && currentDocSha256 ? draft.base_sha256 === currentDocSha256 : null;
              const diffSummary = isSameFile
                ? summarizeLineDiff(draft.content, currentContent)
                : null;
              const isConfirmingDiscard = confirmDiscardId === draft.draft_id;
              const isRestoring = restoringId === draft.draft_id;

              return (
                <section
                  key={draft.draft_id}
                  aria-label={`恢复草稿 ${draft.file_path}`}
                  className="space-y-2.5 rounded-lg border border-line bg-surface p-3.5 text-xs"
                >
                  <div className="flex flex-wrap items-center justify-between gap-2">
                    <div className="min-w-0 space-y-0.5">
                      <div className="flex flex-wrap items-center gap-1.5">
                        <span className="break-all font-mono font-semibold text-fg">
                          {draft.file_path}
                        </span>
                        <span className="rounded bg-surface-raised px-1.5 py-0.5 text-[10.5px] font-medium text-fg-soft">
                          {isSameFile ? "当前章节" : "其他章节"}
                        </span>
                        {matchesVersion === true ? (
                          <span className="rounded bg-ok-soft px-1.5 py-0.5 text-[10.5px] font-medium text-ok">
                            基于当前版本
                          </span>
                        ) : matchesVersion === false ? (
                          <span className="rounded bg-warn-soft px-1.5 py-0.5 text-[10.5px] font-medium text-warn">
                            磁盘版本已更新（恢复后进入对照）
                          </span>
                        ) : null}
                      </div>
                      <div className="text-[11px] text-muted" title={draft.saved_at}>
                        保存时间：{formatDraftTime(draft.saved_at)} · 基线 {draft.base_sha256.slice(0, 10)}
                        {diffSummary
                          ? ` · 相对当前文稿 +${diffSummary.onlyLocalCount} / -${diffSummary.onlyDiskCount} 行`
                          : ""}
                      </div>
                    </div>

                    <div className="flex flex-wrap items-center gap-1.5">
                      <Button
                        type="button"
                        variant="primary"
                        size="xs"
                        disabled={isRestoring}
                        onClick={() => void handleRestore(draft)}
                      >
                        <RotateCcw className="h-3 w-3" />
                        <span>
                          {isRestoring
                            ? "切换并恢复中…"
                            : isSameFile
                              ? "恢复此草稿"
                              : "切到此章并恢复"}
                        </span>
                      </Button>

                      {isConfirmingDiscard ? (
                        <>
                          <Button
                            type="button"
                            variant="outline"
                            size="xs"
                            className="border-error/40 bg-error-soft text-error hover:bg-error/15"
                            onClick={() => {
                              setConfirmDiscardId(null);
                              onDiscardDraft(draft);
                            }}
                          >
                            确认丢弃
                          </Button>
                          <Button
                            type="button"
                            variant="ghost"
                            size="xs"
                            onClick={() => setConfirmDiscardId(null)}
                          >
                            取消
                          </Button>
                        </>
                      ) : (
                        <Button
                          type="button"
                          variant="outline"
                          size="xs"
                          onClick={() => setConfirmDiscardId(draft.draft_id)}
                        >
                          <Trash2 className="h-3 w-3" />
                          <span>丢弃</span>
                        </Button>
                      )}
                    </div>
                  </div>

                  {isSameFile ? (
                    <div className="grid gap-2 md:grid-cols-2">
                      <div className="rounded border border-line bg-sidebar p-2">
                        <div className="mb-1 text-[10.5px] font-semibold text-muted">
                          草稿内容预览（{draft.content.length} 字符）
                        </div>
                        <pre className="max-h-32 overflow-y-auto whitespace-pre-wrap break-words font-paper text-[11.5px] leading-relaxed text-fg-body">
                          {draft.content || "（空白草稿）"}
                        </pre>
                      </div>
                      <div className="rounded border border-line bg-surface-subtle p-2">
                        <div className="mb-1 text-[10.5px] font-semibold text-muted">
                          当前正文（{currentContent.length} 字符）
                        </div>
                        <pre className="max-h-32 overflow-y-auto whitespace-pre-wrap break-words font-paper text-[11.5px] leading-relaxed text-fg-soft">
                          {currentContent || "（当前正文为空）"}
                        </pre>
                      </div>
                    </div>
                  ) : (
                    <div className="rounded border border-line bg-sidebar p-2">
                      <div className="mb-1 text-[10.5px] font-semibold text-muted">
                        草稿内容预览（{draft.content.length} 字符）
                      </div>
                      <pre className="max-h-32 overflow-y-auto whitespace-pre-wrap break-words font-paper text-[11.5px] leading-relaxed text-fg-body">
                        {draft.content || "（空白草稿）"}
                      </pre>
                    </div>
                  )}
                </section>
              );
            })
          )}

          <div className="flex justify-end pt-1">
            <Button
              type="button"
              variant="outline"
              size="sm"
              onClick={() => {
                setConfirmDiscardId(null);
                setModalOpen(false);
              }}
            >
              保留待处理并关闭
            </Button>
          </div>
        </div>
      </ModalDialog>
    </>
  );
}

export function VersionConflictBar({
  activeFilePath,
  localContent,
  conflictSnapshot,
  conflictDocSha256,
  onRefreshConflict,
  onReloadLatest,
  onForceOverwrite,
}: {
  activeFilePath: string | null;
  localContent: string;
  conflictSnapshot: DocumentSnapshot | null;
  conflictDocSha256: string | null;
  onRefreshConflict: () => Promise<void>;
  onReloadLatest: () => Promise<boolean>;
  onForceOverwrite: (sha: string) => Promise<boolean>;
}) {
  const [compareOpen, setCompareOpen] = useState(false);
  const [confirmSha, setConfirmSha] = useState<string | null>(null);
  const [staleConfirmWarning, setStaleConfirmWarning] = useState(false);
  const [busyAction, setBusyAction] = useState<"refresh" | "reload" | "overwrite" | null>(null);

  // If the disk snapshot changes again while a confirmation is open, invalidate the old confirmation.
  useEffect(() => {
    if (confirmSha && conflictDocSha256 !== confirmSha) {
      setConfirmSha(null);
      setStaleConfirmWarning(true);
    }
  }, [conflictDocSha256, confirmSha]);

  const canOverwrite = Boolean(conflictSnapshot && conflictDocSha256);
  const diffSummary = useMemo(
    () => (conflictSnapshot ? summarizeLineDiff(localContent, conflictSnapshot.content) : null),
    [conflictSnapshot, localContent],
  );

  async function handleRefresh() {
    setBusyAction("refresh");
    setStaleConfirmWarning(false);
    try {
      await onRefreshConflict();
    } finally {
      setBusyAction(null);
    }
  }

  async function handleReload() {
    setBusyAction("reload");
    try {
      const ok = await onReloadLatest();
      if (ok) {
        setConfirmSha(null);
        setCompareOpen(false);
      }
    } finally {
      setBusyAction(null);
    }
  }

  async function handleConfirmOverwrite() {
    if (!confirmSha || !canOverwrite || confirmSha !== conflictDocSha256) {
      setConfirmSha(null);
      setStaleConfirmWarning(true);
      return;
    }
    setBusyAction("overwrite");
    try {
      const ok = await onForceOverwrite(confirmSha);
      if (ok) {
        setConfirmSha(null);
        setCompareOpen(false);
      } else {
        setConfirmSha(null);
      }
    } finally {
      setBusyAction(null);
    }
  }

  return (
    <>
      <div
        role="alert"
        aria-label="文稿版本冲突提示"
        className="flex shrink-0 flex-wrap items-center justify-between gap-3 border-b border-warn/30 bg-warn-soft px-4 py-2 text-xs text-fg"
      >
        <div className="min-w-0 flex-1 space-y-0.5">
          <div className="flex items-center gap-1.5 font-medium text-fg">
            <AlertTriangle className="h-3.5 w-3.5 shrink-0 text-warn" />
            <span>
              {canOverwrite
                ? `检测到文稿在外部被修改（${activeFilePath ?? "当前文稿"}），当前编辑尚未保存以免覆盖外部变更。`
                : `检测到「${activeFilePath ?? "当前文稿"}」存在版本冲突，但尚未读取到最新磁盘版本，当前禁止覆盖。`}
            </span>
          </div>
          {canOverwrite && diffSummary ? (
            <p className="text-[11px] text-muted">
              磁盘版本 {conflictDocSha256?.slice(0, 10)} · 差异约 +{diffSummary.onlyLocalCount} / -
              {diffSummary.onlyDiskCount} 行（加载磁盘版本仍会在本地草稿列表保留您的当前副本）
            </p>
          ) : null}
        </div>
        <div className="flex shrink-0 flex-wrap items-center gap-2">
          {canOverwrite ? (
            <>
              <Button
                type="button"
                variant="primary"
                size="xs"
                onClick={() => {
                  setConfirmSha(null);
                  setStaleConfirmWarning(false);
                  setCompareOpen(true);
                }}
              >
                用当前编辑覆盖 / 对比版本
              </Button>
              <Button
                type="button"
                variant="outline"
                size="xs"
                disabled={busyAction !== null}
                onClick={() => void handleReload()}
              >
                {busyAction === "reload" ? "加载中…" : "加载最新版本"}
              </Button>
            </>
          ) : (
            <>
              <Button
                type="button"
                variant="primary"
                size="xs"
                disabled={busyAction !== null}
                onClick={() => void handleRefresh()}
              >
                <RefreshCw className="h-3 w-3" />
                <span>{busyAction === "refresh" ? "读取中…" : "重新读取磁盘版本"}</span>
              </Button>
              <Button
                type="button"
                variant="outline"
                size="xs"
                disabled={busyAction !== null}
                onClick={() => void handleReload()}
              >
                加载最新版本
              </Button>
            </>
          )}
        </div>
      </div>

      <ModalDialog
        open={compareOpen}
        onClose={() => {
          setConfirmSha(null);
          setCompareOpen(false);
        }}
        title={`版本冲突对照 · ${activeFilePath ?? "当前文稿"}`}
        description="请对照本地编辑与磁盘最新内容，决定加载磁盘版本、保留本地草稿继续处理，或二次确认覆盖磁盘版本。"
        maxWidthClass="max-w-4xl"
      >
        <div className="space-y-4">
          {staleConfirmWarning ? (
            <div
              role="alert"
              className="rounded-md border border-error/30 bg-error-soft px-3 py-2 text-xs text-error"
            >
              磁盘版本在确认期间已再次变化，旧覆盖确认已失效。请重新对照最新磁盘内容后再操作。
            </div>
          ) : null}

          {!canOverwrite || !conflictSnapshot || !conflictDocSha256 ? (
            <div className="space-y-3 rounded-md border border-warn/30 bg-warn-soft p-4 text-xs">
              <p className="font-medium text-fg">当前缺少最新磁盘版本快照，禁止覆盖写入。</p>
              <Button
                type="button"
                variant="primary"
                size="xs"
                disabled={busyAction !== null}
                onClick={() => void handleRefresh()}
              >
                <RefreshCw className="h-3 w-3" />
                <span>{busyAction === "refresh" ? "读取中…" : "重新读取磁盘版本"}</span>
              </Button>
            </div>
          ) : (
            <>
              <div className="grid gap-3 md:grid-cols-2">
                <section aria-label="本地编辑版本" className="rounded-md border border-accent-border bg-surface p-3">
                  <div className="mb-2 flex items-center justify-between gap-2 text-xs">
                    <span className="font-semibold text-fg">本地编辑版本（待决策）</span>
                    <span className="text-[11px] text-muted">
                      {localContent.length} 字符 · {diffSummary?.localLines ?? 0} 行
                    </span>
                  </div>
                  <pre className="max-h-64 overflow-y-auto whitespace-pre-wrap break-words rounded border border-line bg-sidebar p-2.5 font-paper text-xs leading-relaxed text-fg-body">
                    {localContent || "（空内容）"}
                  </pre>
                </section>

                <section aria-label="磁盘最新版本" className="rounded-md border border-line bg-surface p-3">
                  <div className="mb-2 flex items-center justify-between gap-2 text-xs">
                    <span className="font-semibold text-fg">磁盘最新版本</span>
                    <span className="font-mono text-[11px] text-muted" title={conflictDocSha256}>
                      {conflictDocSha256.slice(0, 12)} · {conflictSnapshot.content.length} 字符
                    </span>
                  </div>
                  <pre className="max-h-64 overflow-y-auto whitespace-pre-wrap break-words rounded border border-line bg-surface-subtle p-2.5 font-paper text-xs leading-relaxed text-fg-body">
                    {conflictSnapshot.content || "（空内容）"}
                  </pre>
                </section>
              </div>

              {confirmSha && confirmSha === conflictDocSha256 ? (
                <div
                  role="alertdialog"
                  aria-label="确认覆盖磁盘版本"
                  className="space-y-2.5 rounded-md border border-error/35 bg-error-soft p-3 text-xs"
                >
                  <p className="font-semibold text-error">
                    二次确认：确定用当前本地编辑覆盖「{activeFilePath}」的磁盘版本（{confirmSha.slice(0, 12)}）吗？
                  </p>
                  <p className="text-fg-soft">
                    如果外部程序在此期间再次修改磁盘，系统会拒绝本次覆盖并要求重新比较。
                  </p>
                  <div className="flex flex-wrap items-center gap-2">
                    <Button
                      type="button"
                      variant="primary"
                      size="xs"
                      disabled={busyAction !== null}
                      onClick={() => void handleConfirmOverwrite()}
                      className="bg-error hover:bg-error/90"
                    >
                      {busyAction === "overwrite" ? "覆盖写入中…" : "确认覆盖磁盘版本"}
                    </Button>
                    <Button
                      type="button"
                      variant="outline"
                      size="xs"
                      disabled={busyAction !== null}
                      onClick={() => setConfirmSha(null)}
                    >
                      取消覆盖
                    </Button>
                  </div>
                </div>
              ) : null}

              <div className="flex flex-wrap items-center justify-between gap-2 border-t border-line pt-3">
                <div className="flex flex-wrap items-center gap-2">
                  <Button
                    type="button"
                    variant="outline"
                    size="sm"
                    disabled={busyAction !== null}
                    onClick={() => void handleRefresh()}
                  >
                    <RefreshCw className="h-3.5 w-3.5" />
                    <span>刷新磁盘版本</span>
                  </Button>
                  <Button
                    type="button"
                    variant="ghost"
                    size="sm"
                    disabled={busyAction !== null}
                    onClick={() => setCompareOpen(false)}
                  >
                    继续保留本地草稿
                  </Button>
                </div>

                <div className="flex flex-wrap items-center gap-2">
                  <Button
                    type="button"
                    variant="outline"
                    size="sm"
                    disabled={busyAction !== null}
                    onClick={() => void handleReload()}
                  >
                    {busyAction === "reload" ? "加载中…" : "加载磁盘版本（保留草稿）"}
                  </Button>
                  {!confirmSha ? (
                    <Button
                      type="button"
                      variant="primary"
                      size="sm"
                      disabled={busyAction !== null || !canOverwrite}
                      onClick={() => {
                        setStaleConfirmWarning(false);
                        setConfirmSha(conflictDocSha256);
                      }}
                    >
                      用当前编辑覆盖
                    </Button>
                  ) : null}
                </div>
              </div>
            </>
          )}
        </div>
      </ModalDialog>
    </>
  );
}
