import { DispatchContext } from "./components/workbench/TaskPreviewModal";
import { useContext, useCallback, useEffect, useState } from "react";
import type { FormEvent, ReactNode } from "react";

import { AlertTriangle, CheckCheck, MessageSquarePlus, RotateCcw, XCircle } from "lucide-react";

import { api, toApiError, type ApiError } from "./api/client";
import type {
  BlockDiffDocument,
  DemoReadonlyDiff,
  DocumentHistoryCommit,
  DocumentSection,
  SlotRow,
  WordExportMissingFigure,
  WordExportResult,
  WordImport,
  WordProposal,
} from "./api/types";
import { Badge } from "./components/Badge";
import { ErrorBanner } from "./components/Feedback";
import {
  ExportConflictRecoveryBar,
  type ExportDocumentGuardProps,
  WordExportOutcomeBanner,
  WordMissingFiguresPanel,
  extractMissingFigures,
} from "./components/workbench/ExportGuardPanel";
import { InlineDiffBox } from "./components/workbench/InlineDiffBox";
import { Button } from "./components/ui/button";
import { ModalDialog } from "./components/ui/dialog";
import { Input } from "./components/ui/input";
import { Textarea } from "./components/ui/textarea";
import { sanitizeWriterMessage, sectionTitle } from "./lib/uiText";

const mappingTone = { mapped: "ok", partial: "warn", protected: "orange", unmapped: "muted" } as const;
const mappingLabel = { mapped: "已定位", partial: "部分定位", protected: "锁定区", unmapped: "待人工确认" } as const;
const kindLabel = { comment: "批注", insert: "新增", delete: "删除", replace: "修改" } as const;
const statusLabel = { pending: "待处理", accepted: "已采纳", rejected: "已拒绝" } as const;

function Failure({ error }: { error: ApiError | null }) {
  return error ? (
    <ErrorBanner
      title="审阅操作未完成"
      code={error.code}
      message={sanitizeWriterMessage(error.message)}
      hint={sanitizeWriterMessage(error.hint)}
    />
  ) : null;
}

function Transfer({
  onImport,
  docSha256,
  saveError,
  conflictDocSha256,
  onPrepareExport,
  onForceOverwriteSave,
  onUseDiskVersion,
  onRefreshDocument,
  onFiguresChanged,
}: { onImport: () => Promise<void> } & ExportDocumentGuardProps) {
  const [busy, setBusy] = useState<"export" | "import" | null>(null);
  const [stageText, setStageText] = useState("");
  const [exportPathInput, setExportPathInput] = useState("");
  const [error, setError] = useState<ApiError | null>(null);
  const [guardMessage, setGuardMessage] = useState<string | null>(null);
  const [guardConflictSha, setGuardConflictSha] = useState<string | null>(null);
  const [missingFigures, setMissingFigures] = useState<WordExportMissingFigure[]>([]);
  const [exported, setExported] = useState<WordExportResult | null>(null);
  const [report, setReport] = useState<WordImport | null>(null);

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
        setStageText("正在保存改动并锁定版本…");
        const prep = await onPrepareExport();
        if (!prep.ready) {
          setGuardMessage(prep.reason ?? "保存未完成，已阻止导出旧版本。");
          setGuardConflictSha(prep.conflictDiskSha256 ?? conflictDocSha256 ?? null);
          return;
        }
        lockedSha = prep.docSha256 ?? lockedSha;
      }
      setStageText(options?.allowMissingFigures ? "正在生成占位符版本…" : "正在生成 Word…");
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

  async function exportDraft(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const path = String(new FormData(event.currentTarget).get("path") ?? "").trim();
    setExportPathInput(path);
    await runExport({ pathOverride: path });
  }

  async function importDraft(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (busy) return;
    const data = new FormData(event.currentTarget);
    const path = String(data.get("path") ?? "").trim();
    const source = String(data.get("source") ?? "").trim();
    setBusy("import");
    setError(null);
    setReport(null);
    try {
      setReport(await api.wordImport(path, source || undefined));
      await onImport();
    } catch (cause) {
      setError(toApiError(cause));
    } finally {
      setBusy(null);
    }
  }

  const outputExists =
    error?.code === "ERR_WORD_OUTPUT_EXISTS" || error?.code === "ERR_WORD_BASELINE_EXISTS";

  return (
    <section aria-label="Word 导入导出" className="space-y-4 border-t border-line bg-surface-subtle p-4">
      <p className="text-xs text-muted">填写当前论文工作区内的相对 DOCX 路径。</p>
      <div className="grid gap-4 md:grid-cols-2">
        <form onSubmit={(event) => void exportDraft(event)} className="space-y-2.5">
          <h3 className="text-xs font-semibold text-fg">导出导师审阅稿</h3>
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
          <Button type="submit" variant="outline" size="sm" disabled={busy !== null}>
            {busy === "export" ? (stageText || "导出中…") : "导出 Word"}
          </Button>
          {exported ? <WordExportOutcomeBanner result={exported} /> : null}
        </form>

        <form onSubmit={(event) => void importDraft(event)} className="space-y-2.5">
          <h3 className="text-xs font-semibold text-fg">导入导师修订稿</h3>
          <label className="block space-y-1 text-xs">
            <span className="text-muted">修订 DOCX 路径</span>
            <Input name="path" placeholder="submissions/reviewed.docx" required disabled={busy !== null} />
          </label>
          <label className="block space-y-1 text-xs">
            <span className="text-muted">原导出 DOCX（可留空）</span>
            <Input name="source" disabled={busy !== null} />
          </label>
          <Button type="submit" variant="primary" size="sm" disabled={busy !== null}>
            {busy === "import" ? "导入中…" : "导入审阅提案"}
          </Button>
          {report ? (
            <div role="status" className="space-y-1 text-xs text-fg-soft">
              <p>新增 {report.inserted} 条 · 跳过 {report.skipped} 条</p>
              <p className="text-muted">
                已定位 {report.mapped} · 部分定位 {report.partial} · 锁定区 {report.protected} · 待人工确认 {report.unmapped}
              </p>
              {report.warnings.map((warning, index) => (
                <p key={index} className="break-words text-warn">
                  {sanitizeWriterMessage(warning)}
                </p>
              ))}
            </div>
          ) : null}
        </form>
      </div>
      <ExportConflictRecoveryBar
        guardMessage={guardMessage ?? (saveError ? saveError.message : null)}
        conflictDocSha256={guardConflictSha ?? conflictDocSha256 ?? null}
        error={error}
        busy={busy !== null}
        onRetry={() => void runExport()}
        onForceOverwriteSave={onForceOverwriteSave}
        onUseDiskVersion={onUseDiskVersion}
        onRefreshAndRetry={
          onRefreshDocument
            ? async () => {
                const refreshedSha = await onRefreshDocument();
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
        <Failure error={error} />
      ) : null}
    </section>
  );
}

function Line({ label, children }: { label: string; children: ReactNode }) {
  return (
    <div>
      <dt className="text-[11px] font-medium text-muted">{label}</dt>
      <dd className="mt-1 whitespace-pre-wrap wrap-anywhere text-xs leading-5 text-fg-soft">{children}</dd>
    </div>
  );
}

function ProposalDiff({ proposal }: { proposal: WordProposal }) {
  const isV2 = proposal.mode === "v2_manuscript" && Boolean(proposal.before_markdown);
  const before = proposal.context_before.split("\n").at(-1);
  const after = proposal.context_after.split("\n")[0];
  const comment = proposal.kind === "comment";

  if (isV2) {
    return (
      <div className="my-4 space-y-2 rounded-lg border border-line bg-surface p-3.5" aria-label="Word 统一块级 Diff">
        <div className="flex flex-wrap items-center justify-between gap-2 text-[11px] text-muted">
          <span className="font-mono">
            {proposal.file_path ?? "manuscript"}
            {proposal.section_id ? ` · ${proposal.section_id}` : ""}
            {proposal.target_blocks && proposal.target_blocks.length > 1
              ? ` · 跨段修订（${proposal.target_blocks.length} 块）`
              : ""}
          </span>
          {proposal.block_id ? <code className="text-[11px]">{proposal.block_id}</code> : null}
        </div>
        <div className="divide-y divide-line overflow-hidden rounded-md border border-line bg-surface-subtle">
          <div className="bg-error/5 px-3.5 py-2.5">
            <h3 className="text-[11px] font-medium text-error">Before · 原文内容</h3>
            <pre className="mt-1.5 whitespace-pre-wrap wrap-anywhere font-paper text-sm leading-relaxed text-fg">
              {proposal.before_markdown || proposal.original_text || proposal.anchor_text || "—"}
            </pre>
          </div>
          {comment ? (
            <div className="bg-accent-soft px-3.5 py-2.5">
              <h3 className="text-[11px] font-medium text-accent">导师批注意见</h3>
              <p className="mt-1.5 whitespace-pre-wrap wrap-anywhere text-sm leading-relaxed text-fg">
                {proposal.proposed_text || "—"}
              </p>
            </div>
          ) : (
            <div className="bg-ok/5 px-3.5 py-2.5">
              <h3 className="text-[11px] font-medium text-ok">After · 建议修订</h3>
              <pre className="mt-1.5 whitespace-pre-wrap wrap-anywhere font-paper text-sm leading-relaxed text-fg">
                {proposal.after_markdown || proposal.proposed_text || "［删除此段］"}
              </pre>
            </div>
          )}
        </div>
      </div>
    );
  }

  return (
    <div className="my-4 divide-y divide-line overflow-hidden rounded-lg border border-line bg-surface">
      <div className="px-4 py-3.5">
        <h3 className="text-xs font-medium text-muted">{comment ? "批注定位原文" : "− 修改前"}</h3>
        <p className="mt-2 font-paper text-base leading-relaxed whitespace-pre-wrap wrap-anywhere text-fg">
          {before}
          {comment ? (
            proposal.anchor_text || proposal.original_text || "—"
          ) : proposal.original_text ? (
            <del className="rounded bg-error/10 px-0.5 text-error">{proposal.original_text}</del>
          ) : (
            <span className="font-sans text-xs text-muted">［插入位置］</span>
          )}
          {after}
        </p>
      </div>
      <div className="px-4 py-3.5">
        <h3 className="text-xs font-medium text-muted">{comment ? "导师批注意见" : "+ 建议修订为"}</h3>
        <p className="mt-2 font-paper text-base leading-relaxed whitespace-pre-wrap wrap-anywhere text-fg">
          {comment ? (
            proposal.proposed_text
          ) : (
            <>
              {before}
              {proposal.proposed_text ? (
                <ins className="rounded bg-ok/10 px-0.5 text-ok no-underline">{proposal.proposed_text}</ins>
              ) : (
                <span className="font-sans text-xs text-muted">［删除此段］</span>
              )}
              {after}
            </>
          )}
        </p>
      </div>
    </div>
  );
}

function ProposalDetail({ id, onDecide, sections, docSha256, docSections }: {
  id: string;
  onDecide: () => Promise<void>;
  sections: SlotRow[];
  docSha256: string | null;
  docSections: DocumentSection[];
}) {
  const [proposal, setProposal] = useState<WordProposal | null>(null);
  const [error, setError] = useState<ApiError | null>(null);
  const [busy, setBusy] = useState(false);
  const [refresh, setRefresh] = useState(false);
  const [replacement, setReplacement] = useState("");
  const [afterOverride, setAfterOverride] = useState("");
  const [targetBlockId, setTargetBlockId] = useState("");
  const [commentOpen, setCommentOpen] = useState(false);
  const [commentText, setCommentText] = useState("");
  const [notice, setNotice] = useState("");
  const [confirmOpen, setConfirmOpen] = useState(false);

  useEffect(() => {
    let active = true;
    void api
      .wordProposal(id)
      .then(({ proposal: item }) => {
        if (active) {
          setProposal(item);
          setAfterOverride(item.after_markdown ?? "");
        }
      })
      .catch((cause: unknown) => {
        if (active) setError(toApiError(cause));
      });
    return () => {
      active = false;
    };
  }, [id]);

  async function decide(action: "apply" | "acknowledge" | "reject") {
    if (!proposal || busy) return;
    if (action === "apply" && proposal.mapping_status === "protected" && !refresh) return;
    setBusy(true);
    setError(null);
    setNotice("");
    try {
      if (action === "reject") {
        const result = await api.wordReject(id);
        setProposal(result.proposal);
        setNotice("已拒绝此修订，正文未改动。");
      } else {
        const isV2 = proposal.mode === "v2_manuscript";
        const editedMarkdown = isV2 && afterOverride !== (proposal.after_markdown ?? "")
          ? afterOverride
          : undefined;
        const result = await api.wordApprove(
          id,
          action === "acknowledge"
            ? { acknowledge: true }
            : {
                replacement: proposal.kind === "comment" && editedMarkdown === undefined
                  ? replacement
                  : undefined,
                refresh_baseline: refresh,
                expected_doc_sha256: isV2 && docSha256 ? docSha256 : undefined,
                target_block_id:
                  proposal.mapping_status === "unmapped" && targetBlockId.trim()
                    ? targetBlockId.trim()
                    : undefined,
                after_markdown: editedMarkdown,
              },
        );
        setProposal({ ...proposal, status: "accepted" });
        setNotice(
          result.baseline_refreshed
            ? "已采纳修订并更新锁定区基线。"
            : result.draft_changed
              ? "已采纳修订并经三方合并写回文稿。"
              : "已确认该意见，正文未修改。",
        );
      }
      await onDecide();
    } catch (cause) {
      setError(toApiError(cause));
    } finally {
      setBusy(false);
    }
  }

  const confirmDispatch = useContext(DispatchContext);
  async function submitComment(mode: "save_only" | "revise_now") {
    if (!proposal || busy || !commentText.trim()) return;
    setBusy(true);
    setError(null);
    setNotice("");
    try {
      const body = { comment: commentText.trim(), action: mode };
      const res = mode === "save_only" ? await api.wordComment(id, body)
        : await confirmDispatch(`/api/word/proposals/${encodeURIComponent(id)}/comment`, body,
          (options) => api.wordComment(id, { ...body, ...options }));
      if (!res) return;
      setProposal(res.proposal);
      setCommentText("");
      setCommentOpen(false);
      setNotice(
        mode === "revise_now" && res.task
          ? `已保存批注并发起修订任务（${res.task.task_id.slice(0, 8)}）。`
          : "已保存审阅评论。",
      );
      await onDecide();
    } catch (cause) {
      setError(toApiError(cause));
    } finally {
      setBusy(false);
    }
  }

  return (
    <section className="grid min-w-0 bg-surface xl:grid-cols-[minmax(0,1fr)_minmax(14rem,28%)]" aria-label="提案详情">
      <div className="min-w-0 p-5 sm:p-6">
        <div className="flex flex-wrap items-center justify-between gap-2 border-b border-line pb-3">
          <h2 className="text-sm font-semibold text-fg">修订与批注对比</h2>
          {proposal ? (
            <div className="flex flex-wrap gap-1.5">
              <Badge tone={mappingTone[proposal.mapping_status]} showDot>
                {mappingLabel[proposal.mapping_status]}
              </Badge>
              <Badge>{kindLabel[proposal.kind]}</Badge>
              <Badge>{statusLabel[proposal.status]}</Badge>
            </div>
          ) : null}
        </div>

        <div className="mt-3">
          <Failure error={error} />
        </div>
        {!proposal && !error ? <p role="status" className="mt-4 text-xs text-muted">正在读取对比详情…</p> : null}

        {proposal ? (
          <>
            <ProposalDiff proposal={proposal} />
            {proposal.status === "pending" ? (
              <div className="mt-4 space-y-3 border-t border-line pt-4">
                {proposal.mapping_status !== "unmapped" ? (
                  <form
                    id="word-apply"
                    className="space-y-3"
                    onSubmit={(event) => {
                      event.preventDefault();
                      if (proposal.mapping_status === "protected") {
                        setRefresh(false);
                        setConfirmOpen(true);
                      } else {
                        void decide("apply");
                      }
                    }}
                  >
                    {proposal.kind === "comment" ? (
                      <label className="block space-y-1 text-xs">
                        <span className="font-medium text-muted">人工修改后的替代文本</span>
                        <Textarea
                          rows={3}
                          value={replacement}
                          onChange={(event) => setReplacement(event.target.value)}
                          required={proposal.mode !== "v2_manuscript" || afterOverride === (proposal.after_markdown ?? "")}
                          disabled={busy}
                        />
                      </label>
                    ) : null}
                    {proposal.mode === "v2_manuscript" ? (
                      <details className="text-xs">
                        <summary className="cursor-pointer text-muted">编辑拟采纳的修订</summary>
                        <Textarea
                          aria-label="拟采纳的修订正文"
                          className="mt-2"
                          rows={4}
                          value={afterOverride}
                          onChange={(event) => setAfterOverride(event.target.value)}
                          disabled={busy}
                        />
                      </details>
                    ) : null}
                    {proposal.mapping_status === "protected" ? (
                      <p className="rounded-md border border-warn/30 bg-warn/5 p-3 text-xs text-warn">
                        该修改涉及受保护的首尾句段，采纳时将同步刷新导出基线。
                      </p>
                    ) : null}
                  </form>
                ) : (
                  <div className="space-y-2 rounded-md border border-warn/30 bg-warn/5 p-3 text-xs">
                    <p className="font-medium text-warn">该条意见尚未自动定位到正文段落（已原样保留）。</p>
                    {proposal.mode === "v2_manuscript" ? (
                      <label className="block space-y-1">
                        <span className="text-muted">可选：输入目标块 ID（例如 {docSections[0]?.file_path ?? "manuscript/paper.md"}:{docSections[0]?.section_id ?? "intro"}:b0）手动定位并采纳</span>
                        <Input
                          value={targetBlockId}
                          onChange={(event) => setTargetBlockId(event.target.value)}
                          placeholder="manuscript/paper.md:intro:b0"
                          disabled={busy}
                        />
                      </label>
                    ) : null}
                    {proposal.kind === "comment" && proposal.mode === "v2_manuscript" ? (
                      <label className="block space-y-1">
                        <span className="text-muted">若需同时写回替代文本：</span>
                        <Textarea
                          rows={2}
                          value={replacement}
                          onChange={(event) => setReplacement(event.target.value)}
                          disabled={busy}
                        />
                      </label>
                    ) : null}
                  </div>
                )}

                {commentOpen ? (
                  <div className="space-y-2 rounded-md border border-line bg-surface-subtle p-3 text-xs">
                    <label className="block space-y-1">
                      <span className="font-medium text-fg">作者审阅评论 / 改写要求</span>
                      <Textarea
                        rows={2}
                        value={commentText}
                        onChange={(event) => setCommentText(event.target.value)}
                        placeholder="写下保留意见或 AI 自动修订要求…"
                        disabled={busy}
                      />
                    </label>
                    <div className="flex flex-wrap justify-end gap-2">
                      <Button variant="ghost" size="xs" disabled={busy} onClick={() => setCommentOpen(false)}>
                        取消
                      </Button>
                      <Button variant="outline" size="xs" disabled={busy || !commentText.trim()} onClick={() => void submitComment("save_only")}>
                        保存评论
                      </Button>
                      {proposal.mode === "v2_manuscript" && proposal.file_path ? (
                        <Button variant="soft" size="xs" disabled={busy || !commentText.trim()} onClick={() => void submitComment("revise_now")}>
                          保存并触发 AI 改写
                        </Button>
                      ) : null}
                    </div>
                  </div>
                ) : null}

                <div className="flex flex-wrap justify-end gap-2">
                  <Button variant="outline" size="sm" disabled={busy} onClick={() => setCommentOpen((prev) => !prev)}>
                    <MessageSquarePlus className="h-3.5 w-3.5" aria-hidden="true" />
                    Comment
                  </Button>
                  <Button variant="reject" size="sm" disabled={busy} onClick={() => void decide("reject")}>
                    Reject
                  </Button>
                  {proposal.kind === "comment" || proposal.mapping_status === "unmapped" ? (
                    <Button
                      variant={proposal.mapping_status === "unmapped" ? "primary" : "outline"}
                      size="sm"
                      disabled={busy}
                      onClick={() => void decide("acknowledge")}
                    >
                      仅确认意见
                    </Button>
                  ) : null}
                  {proposal.mapping_status !== "unmapped" ? (
                    <Button type="submit" form="word-apply" variant="accept" size="sm" disabled={busy}>
                      Accept 并写回
                    </Button>
                  ) : targetBlockId.trim() ? (
                    <Button variant="accept" size="sm" disabled={busy} onClick={() => void decide("apply")}>
                      手动定位并采纳
                    </Button>
                  ) : null}
                </div>
              </div>
            ) : null}
            {proposal.comments && proposal.comments.length > 0 ? (
              <div className="mt-4 space-y-2 border-t border-line pt-3 text-xs">
                <h3 className="font-semibold text-fg">作者评论记录</h3>
                {proposal.comments.map((entry) => (
                  <div key={entry.comment_id} className="rounded border border-line bg-surface-subtle p-2.5">
                    <p className="text-fg-soft">{entry.comment}</p>
                    <p className="mt-1 text-[11px] text-muted">{new Date(entry.created_at).toLocaleString()}</p>
                  </div>
                ))}
              </div>
            ) : null}
            {notice ? <p role="status" className="mt-3 text-xs font-medium text-ok">{notice}</p> : null}
          </>
        ) : null}
      </div>

      {proposal ? (
        <aside aria-label="来源信息" className="min-w-0 border-t border-line bg-sidebar p-5 xl:border-t-0 xl:border-l">
          <h3 className="border-b border-line pb-2.5 text-xs font-semibold text-fg">来源与上下文</h3>
          <dl className="mt-3.5 space-y-3">
            <Line label="审阅来源">
              <code>{proposal.docx_path}</code>
              {proposal.author ? ` · ${proposal.author}` : ""}
            </Line>
            <Line label="定位状态">
              <Badge tone={mappingTone[proposal.mapping_status]} showDot>
                {mappingLabel[proposal.mapping_status]}
              </Badge>
            </Line>
            <Line label="定位说明">{sanitizeWriterMessage(proposal.mapping_reason) || "—"}</Line>
            <Line label="涉及章节数">
              {proposal.mode === "v2_manuscript"
                ? new Set(proposal.target_blocks?.map((block) => `${block.file_path}:${block.section_id}`)).size
                : proposal.affected_slots.length} 节
            </Line>
            <Line label="可识别的章节">
              {(proposal.mode === "v2_manuscript"
                ? docSections.filter((section) => proposal.target_blocks?.some((block) =>
                  block.file_path === section.file_path && block.section_id === section.section_id,
                )).map((section) => section.title)
                : sections.flatMap((section, index) => proposal.affected_slots.includes(section.slot_id)
                  ? [sectionTitle(section, index)] : [])).join("、") || "—"}
            </Line>
          </dl>
          <details className="mt-3 text-xs">
            <summary className="cursor-pointer font-medium text-fg">Word 锚点与完整上下文</summary>
            <dl className="mt-2 space-y-2">
              <Line label="定位原文">{proposal.anchor_text || "—"}</Line>
              <Line label="前文">{proposal.context_before || "—"}</Line>
              <Line label="后文">{proposal.context_after || "—"}</Line>
            </dl>
          </details>
        </aside>
      ) : null}

      <ModalDialog
        open={confirmOpen}
        onClose={() => setConfirmOpen(false)}
        title="确认修改受保护句段"
        description="采纳此修改将更新锁定句段及对应基线记录。"
        maxWidthClass="max-w-md"
      >
        <form
          className="space-y-4"
          onSubmit={(event) => {
            event.preventDefault();
            if (!refresh) return;
            setConfirmOpen(false);
            void decide("apply");
          }}
        >
          <label className="flex cursor-pointer items-start gap-2 rounded-md border border-line bg-surface-subtle p-3 text-xs text-fg-soft">
            <input
              type="checkbox"
              className="mt-0.5 accent-accent"
              checked={refresh}
              onChange={(event) => setRefresh(event.target.checked)}
              required
            />
            <span>确认修改受保护句段并同步更新导出基线</span>
          </label>
          <div className="flex justify-end gap-2">
            <Button variant="outline" size="sm" onClick={() => setConfirmOpen(false)}>
              取消
            </Button>
            <Button type="submit" variant="accept" size="sm" disabled={!refresh || busy}>
              确认 Accept
            </Button>
          </div>
        </form>
      </ModalDialog>
    </section>
  );
}

export default function Review({
  onProposalsChanged,
  demoMode = false,
  sections = [],
  docSections = [],
  docSha256 = null,
  saveError = null,
  conflictDocSha256 = null,
  onPrepareExport,
  onForceOverwriteSave,
  onUseDiskVersion,
  onRefreshDocument,
  onFiguresChanged,
  pendingDiffs = [],
  refreshSeq = 0,
  initialSelection = null,
  historyCommits = [],
  diffBusy = false,
  diffError = null,
  onAcceptAll,
  onRejectAll,
  onAcceptHunk,
  onRejectHunk,
  onCommentHunk,
  onUndoCommit,
}: {
  onProposalsChanged?: () => Promise<void>;
  demoMode?: boolean;
  sections?: SlotRow[];
  docSections?: DocumentSection[];
  docSha256?: string | null;
  pendingDiffs?: BlockDiffDocument[];
  refreshSeq?: number;
  initialSelection?: string | null;
  historyCommits?: DocumentHistoryCommit[];
  diffBusy?: boolean;
  diffError?: ApiError | null;
  onAcceptAll?: (taskId: string) => Promise<void>;
  onRejectAll?: (taskId: string) => Promise<void>;
  onAcceptHunk?: (taskId: string, hunkId: string) => Promise<void>;
  onRejectHunk?: (taskId: string, hunkId: string) => Promise<void>;
  onCommentHunk?: (
    taskId: string,
    hunkId: string,
    comment: string,
    action: "save_only" | "revise_now",
  ) => Promise<void>;
  onUndoCommit?: (commitSha: string) => Promise<void>;
} & ExportDocumentGuardProps = {}) {
  const [proposals, setProposals] = useState<WordProposal[] | null>(null);
  const [error, setError] = useState<ApiError | null>(null);
  const [selected, setSelected] = useState<string | null>(initialSelection);
  const [readonlyDiff, setReadonlyDiff] = useState<DemoReadonlyDiff | null>(null);

  useEffect(() => {
    let active = true;
    if (!demoMode) {
      setReadonlyDiff(null);
      return;
    }
    void api
      .demoReadonlyDiff()
      .then((payload) => {
        if (active) setReadonlyDiff(payload);
      })
      .catch(() => {
        if (active) setReadonlyDiff(null);
      });
    return () => {
      active = false;
    };
  }, [demoMode, refreshSeq]);

  const load = useCallback(async () => {
    setError(null);
    try {
      const res = await api.wordProposals();
      setProposals(res.proposals);
      await onProposalsChanged?.();
    } catch (cause) {
      setError(toApiError(cause));
    }
  }, [onProposalsChanged]);

  useEffect(() => {
    void load();
  }, [load, refreshSeq]);

  const activeWorktreeDiffs = pendingDiffs.filter((diff) =>
    diff.hunks.some((h) => h.status === "pending" || h.status === "conflicted"),
  );
  const undoableCommits = historyCommits.filter((c) => c.can_undo);
  const selectedDiff = activeWorktreeDiffs.find((diff) => diff.task_id === selected)
    ?? (selected ? undefined : activeWorktreeDiffs[0]);
  const selectedWord = proposals?.find((proposal) => proposal.proposal_id === selected);
  const showReadonlyExample = Boolean(
    readonlyDiff &&
      selected !== "demo-readonly" &&
      !selectedDiff &&
      !selectedWord &&
      selected === null,
  );
  const readonlyPanelVisible = Boolean(
    readonlyDiff && (selected === "demo-readonly" || showReadonlyExample),
  );
  const pendingWord = proposals?.filter((proposal) => proposal.status === "pending") ?? [];
  const pendingCount = pendingWord.length + activeWorktreeDiffs.reduce((sum, diff) =>
    sum + diff.hunks.filter((hunk) => hunk.status === "pending" || hunk.status === "conflicted").length,
  0);
  const wordBatch = selectedWord?.import_id ? pendingWord.filter((proposal) =>
    proposal.mode === "v2_manuscript" && proposal.import_id === selectedWord.import_id
  ) : [];
  const wordBatchAcceptable = wordBatch.filter((proposal) =>
    proposal.kind !== "comment" && proposal.mapping_status === "mapped" &&
    proposal.before_markdown !== proposal.after_markdown
  );
  const [wordBatchBusy, setWordBatchBusy] = useState(false);

  async function decideWordBatch(action: "accept" | "reject") {
    if (wordBatchBusy || diffBusy) return;
    setWordBatchBusy(true);
    setError(null);
    try {
      for (const proposal of action === "accept" ? wordBatchAcceptable : wordBatch) {
        if (action === "accept") await api.wordApprove(proposal.proposal_id, {});
        else await api.wordReject(proposal.proposal_id);
      }
      await load();
    } catch (cause) {
      await load();
      setError(toApiError(cause));
    } finally {
      setWordBatchBusy(false);
    }
  }

  return (
    <div className="mx-auto max-w-6xl space-y-5 px-4 py-6 sm:px-6">
      {undoableCommits.length > 0 && onUndoCommit ? (
        <section
          aria-label="已采纳合入记录与撤销"
          className="rounded-lg border border-line bg-surface p-4"
        >
          <h3 className="mb-2 text-xs font-semibold text-fg">最近已采纳合入（支持安全撤销）</h3>
          <div className="space-y-2">
            {undoableCommits.slice(0, 5).map((commit) => (
              <div
                key={commit.commit_sha}
                className="flex items-center justify-between gap-2 rounded-md border border-line bg-sidebar px-3 py-2 text-xs"
              >
                <div className="min-w-0">
                  <div className="truncate font-medium text-fg">{commit.subject}</div>
                  <div className="font-mono text-[11px] text-muted">
                    {commit.commit_sha.slice(0, 12)}
                  </div>
                </div>
                <Button
                  type="button"
                  variant="outline"
                  size="xs"
                  disabled={diffBusy}
                  onClick={() => void onUndoCommit(commit.commit_sha)}
                >
                  <RotateCcw className="h-3 w-3" />
                  <span>安全撤销</span>
                </Button>
              </div>
            ))}
          </div>
        </section>
      ) : null}

      <details className="overflow-hidden rounded-lg border border-line bg-surface">
        <summary className="cursor-pointer px-4 py-3 text-xs font-semibold text-fg hover:bg-surface-subtle">
          导入导师 Word 修订稿或导出新审阅稿
        </summary>
        <Transfer
          onImport={load}
          docSha256={docSha256}
          saveError={saveError}
          conflictDocSha256={conflictDocSha256}
          onPrepareExport={onPrepareExport}
          onForceOverwriteSave={onForceOverwriteSave}
          onUseDiskVersion={onUseDiskVersion}
          onRefreshDocument={onRefreshDocument}
          onFiguresChanged={onFiguresChanged}
        />
      </details>

      <div className="grid min-h-[30rem] overflow-hidden rounded-lg border border-line bg-surface paper-sheet lg:grid-cols-[minmax(15rem,24%)_minmax(0,1fr)]">
        <section
          className="min-w-0 border-b border-line bg-sidebar p-3.5 lg:border-r lg:border-b-0"
          aria-label="待审阅 Diff 列表"
        >
          <div className="flex items-center justify-between gap-2 pb-2.5">
            <h2 className="text-xs font-semibold text-fg">
              待审阅变更（{pendingCount}）
            </h2>
            <Button
              variant="ghost"
              size="xs"
              onClick={() => {
                setSelected(null);
                void load();
              }}
            >
              刷新
            </Button>
          </div>

          <Failure error={error} />
          {proposals !== null && pendingCount === 0 && !readonlyDiff ? (
            <p className="py-6 text-center text-xs text-muted">暂无待处理的修订或批注。</p>
          ) : null}

          <ul className="max-h-72 space-y-1.5 overflow-y-auto lg:max-h-[40rem]">
            {readonlyDiff ? (
              <li>
                <button
                  type="button"
                  aria-pressed={selected === "demo-readonly"}
                  onClick={() => setSelected("demo-readonly")}
                  className="w-full cursor-pointer rounded-md border border-dashed border-line bg-surface p-2.5 text-left aria-pressed:border-accent aria-pressed:bg-accent-soft"
                >
                  <Badge tone="muted">只读示例</Badge>
                  <span className="mt-1.5 block truncate text-xs text-fg">
                    {readonlyDiff.task_label}
                  </span>
                  <span className="mt-1 block text-[11px] leading-4 text-muted">
                    非真实审批，仅供查看修改前后对照
                  </span>
                </button>
              </li>
            ) : null}
            {activeWorktreeDiffs.map((diff) => (
              <li key={diff.task_id}>
                <button
                  type="button"
                  aria-pressed={selectedDiff?.task_id === diff.task_id}
                  onClick={() => setSelected(diff.task_id)}
                  className="w-full cursor-pointer rounded-md border border-line bg-surface p-2.5 text-left aria-pressed:border-accent aria-pressed:bg-accent-soft"
                >
                  <Badge>AI 候选</Badge>
                  <span className="mt-1.5 block truncate text-xs text-fg">
                    {diff.hunks[0]?.file_path}
                  </span>
                </button>
              </li>
            ))}
            {pendingWord.map((proposal) => {
              const active = selected === proposal.proposal_id;
              return (
                <li key={proposal.proposal_id}>
                  <button
                    type="button"
                    aria-pressed={active}
                    onClick={() => setSelected(proposal.proposal_id)}
                    className={`w-full cursor-pointer rounded-md border p-2.5 text-left transition-colors ${
                      active
                        ? "border-accent/40 bg-accent-soft"
                        : "border-line bg-surface hover:bg-surface-subtle"
                    }`}
                  >
                    <span className="flex flex-wrap gap-1">
                      <Badge>导师 Word</Badge>
                      <Badge tone={mappingTone[proposal.mapping_status]} showDot>
                        {mappingLabel[proposal.mapping_status]}
                      </Badge>
                      <Badge>{kindLabel[proposal.kind]}</Badge>
                      <Badge>{statusLabel[proposal.status]}</Badge>
                    </span>
                    <span className="mt-1.5 block line-clamp-2 text-xs text-fg">
                      {proposal.proposed_text || proposal.original_text}
                    </span>
                    <span className="mt-1 block truncate font-mono text-[11px] text-muted">
                      {proposal.docx_path}
                    </span>
                  </button>
                </li>
              );
            })}
          </ul>
        </section>

        {selectedDiff ? (
          <section aria-label="AI 候选视觉 Diff 审阅" className="min-w-0">
            {diffError ? <Failure error={diffError} /> : null}
          {[selectedDiff].map((diff) => {
            const pendingCount = diff.hunks.filter(
              (h) => h.status === "pending" || h.status === "conflicted",
            ).length;
            return (
              <div
                key={diff.task_id}
                className="overflow-hidden rounded-lg border border-line bg-surface p-4 paper-sheet"
              >
                <div className="mb-3 flex flex-wrap items-center justify-between gap-2 border-b border-line pb-3">
                  <div>
                    <h2 className="text-sm font-semibold text-fg">
                      候选修订批次 · {diff.task_id.slice(0, 8)}（{pendingCount} 处待审阅）
                    </h2>
                    <p className="mt-0.5 text-xs text-muted">
                      {diff.has_concurrent_user_edits
                        ? "检测到您有并发手动修改，采纳时将自动执行隔离三方合并。"
                        : "上下文视觉 Diff：支持逐块或批量采纳、拒绝与批注。"}
                    </p>
                  </div>
                  <div className="flex items-center gap-2">
                    {onRejectAll ? (
                      <Button
                        type="button"
                        variant="outline"
                        size="xs"
                        disabled={diffBusy}
                        className="border-error/30 text-error hover:bg-error-soft"
                        onClick={() => void onRejectAll(diff.task_id)}
                      >
                        <XCircle className="h-3.5 w-3.5" />
                        <span>全部拒绝</span>
                      </Button>
                    ) : null}
                    {onAcceptAll ? (
                      <Button
                        type="button"
                        size="xs"
                        disabled={diffBusy}
                        className="bg-ok text-white hover:bg-ok/90"
                        onClick={() => void onAcceptAll(diff.task_id)}
                      >
                        <CheckCheck className="h-3.5 w-3.5" />
                        <span>全部采纳</span>
                      </Button>
                    ) : null}
                  </div>
                </div>

                {diff.warnings && diff.warnings.length > 0 ? (
                  <div
                    role="alert"
                    className="mb-3 space-y-1 rounded-md border border-warn/40 bg-warn-soft p-3 text-xs text-fg"
                  >
                    <div className="flex items-center gap-1.5 font-semibold text-warn">
                      <AlertTriangle className="h-4 w-4 shrink-0" />
                      <span>候选完整性与删改范围提醒</span>
                    </div>
                    {diff.warnings.map((w, idx) => (
                      <p key={idx} className="leading-5 text-fg-soft">
                        {w}
                      </p>
                    ))}
                  </div>
                ) : null}

                <div className="space-y-3">
                  {diff.hunks.map((hunk) => (
                    <InlineDiffBox
                      key={hunk.hunk_id}
                      taskId={diff.task_id}
                      hunk={hunk}
                      sourceLabel={`AI 候选 · ${diff.task_id.slice(0, 8)}`}
                      busy={diffBusy}
                      onAccept={onAcceptHunk ?? (async () => {})}
                      onReject={onRejectHunk ?? (async () => {})}
                      onComment={onCommentHunk ?? (async () => {})}
                    />
                  ))}
                </div>
              </div>
            );
          })}

          </section>
        ) : selectedWord ? (
          <div className="min-w-0">
            {wordBatch.length > 1 ? (
              <div className="flex flex-wrap items-center gap-2 border-b border-line p-3">
                <Button variant="outline" size="xs" disabled={wordBatchBusy}
                  onClick={() => void decideWordBatch("reject")}>
                  拒绝本次导入的待审提案
                </Button>
                {wordBatchAcceptable.length > 1 ? (
                  <Button variant="soft" size="xs" disabled={wordBatchBusy}
                    onClick={() => void decideWordBatch("accept")}>
                    采纳本次导入的 {wordBatchAcceptable.length} 处已定位修订
                  </Button>
                ) : null}
              </div>
            ) : null}
            <ProposalDetail
              key={`${selectedWord.proposal_id}:${selectedWord.status}`}
              id={selectedWord.proposal_id}
              onDecide={load}
              sections={sections}
              docSha256={docSha256}
              docSections={docSections}
            />
          </div>
        ) : readonlyPanelVisible && readonlyDiff ? (
          <section
            aria-label="只读示例修改前后对照"
            className="min-w-0 space-y-4 p-4 paper-sheet"
          >
            <div className="rounded-md border border-dashed border-warn/40 bg-warn-soft/40 p-3.5">
              <div className="flex flex-wrap items-center gap-2">
                <Badge tone="warn">只读示例</Badge>
                <h2 className="text-sm font-semibold text-fg">{readonlyDiff.task_label}</h2>
              </div>
              <p className="mt-2 text-xs leading-5 text-fg-soft">
                {readonlyDiff.unavailable_reason}
              </p>
              <p className="mt-1.5 text-xs leading-5 text-muted">
                {readonlyDiff.explanation}
              </p>
            </div>
            {readonlyDiff.sections.map((section) => (
              <article
                key={`${section.section_id}:${section.file_path}`}
                className="rounded-lg border border-line bg-surface p-4"
              >
                <h3 className="text-sm font-semibold text-fg">{section.title}</h3>
                <p className="mt-1 text-xs leading-5 text-muted">{section.summary}</p>
                <div className="mt-3 grid gap-3 md:grid-cols-2">
                  <div className="rounded-md border border-error/25 bg-error/5 p-3">
                    <p className="text-[11px] font-semibold uppercase tracking-wide text-error">
                      修改前
                    </p>
                    <p className="mt-1.5 whitespace-pre-wrap text-xs leading-6 text-fg">
                      {section.before}
                    </p>
                  </div>
                  <div className="rounded-md border border-ok/30 bg-ok/5 p-3">
                    <p className="text-[11px] font-semibold uppercase tracking-wide text-ok">
                      修改后
                    </p>
                    <p className="mt-1.5 whitespace-pre-wrap text-xs leading-6 text-fg">
                      {section.after}
                    </p>
                  </div>
                </div>
                <div className="mt-3 flex flex-wrap gap-2 text-[11px]">
                  {section.removed.map((item) => (
                    <span key={`removed:${item}`} className="rounded bg-error/10 px-2 py-0.5 text-error line-through">
                      删除：{item}
                    </span>
                  ))}
                  {section.added.map((item) => (
                    <span key={`added:${item}`} className="rounded bg-ok/10 px-2 py-0.5 text-ok">
                      新增：{item}
                    </span>
                  ))}
                </div>
                <div className="mt-3 flex flex-wrap items-center gap-2 border-t border-line pt-3">
                  <Button type="button" variant="outline" size="xs" disabled>
                    接受（只读示例不可操作）
                  </Button>
                  <Button type="button" variant="outline" size="xs" disabled>
                    拒绝（只读示例不可操作）
                  </Button>
                  <Button type="button" variant="ghost" size="xs" disabled>
                    撤销（只读示例不可操作）
                  </Button>
                  <span className="text-[11px] leading-4 text-muted">
                    安装 Git 并配置可用写作引擎后，真实候选修改会出现在左侧列表并支持采纳、拒绝与撤销。
                  </span>
                </div>
              </article>
            ))}
          </section>
        ) : (
          <div className="flex items-center justify-center p-8 text-xs text-muted">
            从左侧选择一条修订或批注以查看 Before / After 对比。
          </div>
        )}
      </div>
    </div>
  );
}
