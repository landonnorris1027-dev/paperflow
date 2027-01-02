import { useEffect, useMemo, useRef, useState } from "react";
import {
  AlertTriangle,
  ArrowUpRight,
  BookOpen,
  Check,
  FilePlus2,
  FileUp,
  FolderOpen,
  History,
  RefreshCw,
  RotateCcw,
  ShieldCheck,
  Sparkles,
} from "lucide-react";

import { ApiError, toApiError } from "../../api/client";
import type {
  AuditAnnotation,
  AuditCounts,
  BlockDiffDocument,
  DiffHunk,
  DocumentHistoryCommit,
  DocumentSection,
  DocumentSnapshot,
  FigureRecord,
  ReviewAnnotation,
  SlotRow,
  WorkspaceSnapshot,
  WordProposal,
} from "../../api/types";
import type { AuditMode, AuditNotice } from "../../hooks/useWorktreeAndAnnotations";
import type { EditorRecoveryDraft } from "../../lib/editorRecovery";
import { useTypography } from "../../lib/typography";
import {
  composeSectionParagraphs,
  formatAuditErrorMessage,
  sanitizeWriterMessage,
  sectionTitle,
} from "../../lib/uiText";
import { cn } from "../../lib/utils";
import { EmptyState, ErrorBanner, Warnings } from "../Feedback";
import { Button } from "../ui/button";
import { ModalDialog } from "../ui/dialog";
import { StatusDot, type StatusDotKind } from "../ui/status-dot";
import {
  LoadFailureBanner,
  RecoveryDraftsBar,
  RecoveryErrorBanner,
  VersionConflictBar,
  describeLoadFailure,
} from "./DocumentProtectionPanels";
import { InlineDiffBox } from "./InlineDiffBox";
import { TiptapDocumentEditor, type EditorSelectionInfo } from "./TiptapDocumentEditor";

const CITE_KEY = /(?<![\p{L}\p{N}_\\])@(?:\{([^{}\s]+)\}|([\p{L}\p{N}_](?:[\p{L}\p{N}_:.#$%&+?<>~/!-]*[\p{L}\p{N}_])?))/gu;

function renderParagraphWithCitations(
  text: string,
  section: SlotRow,
  onClickCitation: (citeKey: string) => void,
) {
  const parts: Array<string | React.ReactNode> = [];
  let cursor = 0;
  for (const match of text.matchAll(CITE_KEY)) {
    const citeKey = match[1] ?? match[2];
    if (!section.citations.includes(citeKey)) continue;
    parts.push(text.slice(cursor, match.index));
    cursor = match.index + match[0].length;
    const hasRisk = section.citations_outside_allowed_refs.includes(citeKey);
    parts.push(
      <button
        key={match.index}
        type="button"
        onClick={(event) => {
          event.stopPropagation();
          onClickCitation(citeKey);
        }}
        title={`查看引用 ${citeKey}`}
        className={cn(
          "mx-0.5 inline-flex cursor-pointer items-center gap-1 rounded px-1.5 py-0.5 align-baseline font-sans text-[12.5px] font-medium transition-colors",
          hasRisk
            ? "bg-warn-soft text-warn hover:bg-warn/15"
            : "bg-accent-soft text-accent hover:bg-accent/15",
        )}
      >
        {hasRisk ? <StatusDot kind="risk" label="引用超出旧稿允许范围" /> : null}
        <span>{match[0]}</span>
      </button>,
    );
  }
  parts.push(text.slice(cursor));
  return parts;
}

export type DocumentSaveStatus = "saved" | "dirty" | "saving" | "conflict";

export function DocumentCanvas({
  workspace,
  docState,
  activeFilePath,
  editorMarkdown,
  editorDocKey,
  saveStatus,
  saveError,
  conflictDocSha256,
  conflictSnapshot = null,
  loadFailure = null,
  recoveryDrafts = [],
  recoveryError = null,
  pendingDiffs,
  wordProposals = [],
  onOpenWordProposal,
  diffBusy,
  acceptTarget,
  diffError,
  historyCommits,
  onSelectFile,
  onChangeMarkdown,
  onSaveNow,
  onReloadLatest,
  onRefreshConflict,
  onForceOverwrite,
  onRetryLoadFailure,
  onRestoreDraft,
  onRestoreCrossFileDraft,
  onDiscardDraft,
  onMigrateV1ToV2,
  onSelectionChange,
  editorSelection = null,
  inspectorMode,
  auditAnnotations = [],
  auditCounts,
  onOpenAuditEvidence,
  reviewAnnotations = [],
  healthMode,
  demoBusy = false,
  onBootstrapDemo,
  onCreateBlankPaper,
  onImportMarkdown,
  onOpenExisting,
  focusedAnnotationId = null,
  focusAnnotationSeq = 0,
  onOpenAnnotationComposer,
  onFocusAnnotation,
  onSelectionPolish,
  onRunAudit,
  onRetryAudit,
  auditNotice: controlledAuditNotice,
  onDismissAuditError,
  onOpenAuditAnnotation,
  onAcceptHunk,
  onRejectHunk,
  onCommentHunk,
  onUndoCommit,
  onLoadHistory,
  figures = [],
  onOpenFigure,
  metricDrift = null,
  syncMetricsBusy = false,
  onSyncMetricsDiff,
  onDismissMetricDrift,
  sections,
  verifiedSections,
  selectedSectionId,
  loading,
  loadError,
  onSelectSection,
  onInspectSection,
  onClickCitation,
  onRefresh,
  onOpenSettings,
}: {
  workspace: WorkspaceSnapshot | null;
  docState: DocumentSnapshot | null;
  activeFilePath: string | null;
  editorMarkdown: string;
  editorDocKey: string;
  saveStatus: DocumentSaveStatus;
  saveError: ApiError | null;
  conflictDocSha256: string | null;
  conflictSnapshot?: DocumentSnapshot | null;
  loadFailure?: { file: string | null; error: ApiError } | null;
  recoveryDrafts?: EditorRecoveryDraft[];
  recoveryError?: string | null;
  pendingDiffs: BlockDiffDocument[];
  wordProposals?: WordProposal[];
  onOpenWordProposal?: (proposalId: string) => void;
  diffBusy: boolean;
  acceptTarget?: { taskId: string; hunkId?: string } | null;
  diffError?: ApiError | null;
  historyCommits: DocumentHistoryCommit[];
  onSelectFile: (filePath: string) => void;
  onChangeMarkdown: (nextMarkdown: string) => void;
  onSaveNow: () => void;
  onReloadLatest: () => Promise<boolean> | boolean | void;
  onRefreshConflict?: () => Promise<void>;
  onForceOverwrite: (latestSha: string) => Promise<boolean> | boolean | void;
  onRetryLoadFailure?: () => Promise<void> | void;
  onRestoreDraft?: (draft: EditorRecoveryDraft) => boolean;
  onRestoreCrossFileDraft?: (draft: EditorRecoveryDraft) => Promise<boolean>;
  onDiscardDraft?: (draft: EditorRecoveryDraft) => void;
  onMigrateV1ToV2: (layout: "single_file" | "by_section") => Promise<void>;
  onSelectionChange: (sel: EditorSelectionInfo | null) => void;
  editorSelection?: EditorSelectionInfo | null;
  inspectorMode?: "collapsed" | "dock" | "float";
  auditAnnotations?: AuditAnnotation[];
  auditCounts?: AuditCounts;
  onOpenAuditEvidence?: () => void;
  reviewAnnotations?: ReviewAnnotation[];
  healthMode?: string;
  demoBusy?: boolean;
  onBootstrapDemo?: (force?: boolean) => Promise<void> | void;
  onCreateBlankPaper?: (title?: string) => Promise<void> | void;
  onImportMarkdown?: (filename: string, content: string) => Promise<void> | void;
  onOpenExisting?: () => Promise<void> | void;
  focusedAnnotationId?: string | null;
  focusAnnotationSeq?: number;
  onOpenAnnotationComposer?: (selection: EditorSelectionInfo) => void;
  onFocusAnnotation?: (annotationId: string) => void;
  onSelectionPolish?: (selection: EditorSelectionInfo) => void;
  onRunAudit?: (mode: AuditMode, sectionId?: string | null) => Promise<void>;
  onRetryAudit?: () => void | Promise<void>;
  auditNotice?: AuditNotice | null;
  onDismissAuditError?: () => void;
  onOpenAuditAnnotation?: (annotation: AuditAnnotation) => void;
  onAcceptHunk: (taskId: string, hunkId: string) => Promise<void>;
  onRejectHunk: (taskId: string, hunkId: string) => Promise<void>;
  onCommentHunk: (
    taskId: string,
    hunkId: string,
    comment: string,
    action: "save_only" | "revise_now",
  ) => Promise<void>;
  onUndoCommit: (commitSha: string) => Promise<void>;
  onLoadHistory: () => Promise<void>;
  figures?: FigureRecord[];
  onOpenFigure?: (figKey: string) => void;
  metricDrift?: { tableId: string; tableName: string; affectedCount: number } | null;
  syncMetricsBusy?: boolean;
  onSyncMetricsDiff?: (tableId: string) => Promise<void>;
  onDismissMetricDrift?: () => void;
  sections: SlotRow[];
  verifiedSections: number | null;
  selectedSectionId: string | null;
  loading: boolean;
  loadError: ApiError | null;
  onSelectSection: (sectionId: string) => void;
  onInspectSection: (sectionId: string, tab: "evidence" | "ai") => void;
  onClickCitation: (citeKey: string, sectionId: string) => void;
  onRefresh: () => void;
  onOpenSettings: () => void;
}) {
  const { paperFont } = useTypography();
  const [migrateModalOpen, setMigrateModalOpen] = useState(false);
  const [migrateLayout, setMigrateLayout] = useState<"single_file" | "by_section">("single_file");
  const [migrating, setMigrating] = useState(false);
  const [migrateError, setMigrateError] = useState<ApiError | null>(null);
  const [historyOpen, setHistoryOpen] = useState(false);
  const [retryingLoad, setRetryingLoad] = useState(false);
  const [onboardError, setOnboardError] = useState<ApiError | null>(null);
  const [onboardBusy, setOnboardBusy] = useState(false);
  const [paperTitle, setPaperTitle] = useState("");
  const [localAuditNotice, setLocalAuditNotice] = useState<AuditNotice | null>(null);
  const [auditCodeExpanded, setAuditCodeExpanded] = useState(false);
  const lastAuditAttemptRef = useRef<{ mode: AuditMode; sectionId: string | null } | null>(null);
  const importInputRef = useRef<HTMLInputElement | null>(null);
  const hasControlledAuditNotice = controlledAuditNotice !== undefined;

  useEffect(() => {
    // The hook-owned notice is the single source of truth in production wiring;
    // drop any standalone fallback notice once a controlled update arrives.
    if (hasControlledAuditNotice) setLocalAuditNotice(null);
  }, [hasControlledAuditNotice, controlledAuditNotice]);

  const isV2Doc = docState?.source_mode === "v2_manuscript";
  const isV1Compat = docState?.source_mode === "v1_readonly_compat";
  const isV2Editable = Boolean(
    isV2Doc && docState && !docState.read_only && activeFilePath && !loadFailure,
  );

  const hasExplicitDocumentLoadFailure = Boolean(
    loadFailure && (docState !== null || workspace?.document_available === true || loadFailure.file !== null),
  );

  const readyLegacy = Boolean(
    !isV2Doc &&
      !hasExplicitDocumentLoadFailure &&
      workspace?.initialized &&
      workspace.outline.status === "ok",
  );
  const uninitialized = Boolean(!docState && workspace && !workspace.initialized);
  const outlineMissing = Boolean(
    !docState &&
      !hasExplicitDocumentLoadFailure &&
      workspace?.initialized &&
      workspace.outline.status === "missing",
  );
  const outlineInvalid = Boolean(
    !docState &&
      !hasExplicitDocumentLoadFailure &&
      workspace?.initialized &&
      workspace.outline.status === "error",
  );

  const totalWords = sections.reduce(
    (sum, sec) => sum + (sec.unit === "words" ? sec.count ?? 0 : 0),
    0,
  );
  const totalCharacters = sections.reduce(
    (sum, sec) => sum + (sec.unit === "characters" ? sec.count ?? 0 : 0),
    0,
  );
  const counts = [
    sections.some((sec) => sec.unit === "words") && `${totalWords} 词`,
    sections.some((sec) => sec.unit === "characters") && `${totalCharacters} 字`,
  ]
    .filter(Boolean)
    .join(" · ");

  const v2WordCount = editorMarkdown
    ? (editorMarkdown.match(/[\u4e00-\u9fff]|[A-Za-z0-9_'-]+/g) ?? []).length
    : 0;
  const docSections: DocumentSection[] = docState?.sections ?? [];
  const auditCapsuleParts = useMemo(() => {
    if (!auditCounts) return [];
    const parts: Array<{ kind: StatusDotKind; label: string; count: number }> = [
      { kind: "verified", label: "通过", count: auditCounts.verified },
      { kind: "mismatch", label: "冲突", count: auditCounts.mismatch },
      { kind: "risk", label: "风险", count: auditCounts.risk },
      { kind: "metric", label: "待复核", count: auditCounts.warning },
    ];
    return parts.filter((item) => item.count > 0);
  }, [auditCounts]);
  const auditCapsuleSummary = auditCapsuleParts
    .map((item) => `${item.label} ${item.count}`)
    .join("，");
  const editorFile = activeFilePath ?? docState?.file_path ?? null;
  const editorSections = useMemo(
    () =>
      editorFile
        ? docSections.filter((section) => section.file_path === editorFile)
        : docSections,
    [docSections, editorFile],
  );
  const activeSection =
    editorSections.find((sec) => sec.section_id === selectedSectionId) ??
    editorSections[0] ??
    null;
  const activePendingHunks = useMemo(() => {
    const hunks = pendingDiffs.flatMap((diff) => diff.hunks.filter(
      (hunk) => hunk.file_path === editorFile && (hunk.status === "pending" || hunk.status === "conflicted"),
    ).map((hunk) => ({ taskId: diff.task_id, hunk })));
    const lines = editorMarkdown.split(/\r?\n/);
    for (const proposal of wordProposals) {
      const blocks = proposal.target_blocks ?? [];
      if (proposal.mode !== "v2_manuscript" || proposal.status !== "pending" ||
          proposal.mapping_status !== "mapped" || !proposal.before_markdown || !blocks.length ||
          blocks.some((block) => block.file_path !== editorFile)) continue;
      const first = blocks[0];
      const last = blocks[blocks.length - 1];
      const before = lines.slice(first.start_line - 1, last.end_line).join("\n");
      if (before !== proposal.before_markdown) continue;
      const hunk: DiffHunk = {
        hunk_id: proposal.proposal_id,
        file_path: first.file_path,
        section_id: first.section_id ?? null,
        op: "replace",
        before_start_line: first.start_line,
        before_end_line: last.end_line,
        after_start_line: first.start_line,
        after_end_line: last.end_line,
        before_markdown: before,
        after_markdown: proposal.kind === "comment" ? proposal.proposed_text : proposal.after_markdown ?? "",
        unified_patch: "",
        status: "pending",
        comments: [],
      };
      const kind = proposal.kind === "comment" ? "advice" : "word";
      hunks.push({ taskId: `${kind}:${proposal.proposal_id}`, hunk });
    }
    return hunks;
  }, [editorFile, editorMarkdown, pendingDiffs, wordProposals]);

  const fileAuditAnnotations = useMemo(
    () => auditAnnotations.filter((item) => !editorFile || item.file_path === editorFile),
    [auditAnnotations, editorFile],
  );
  const fileReviewAnnotations = useMemo(
    () => reviewAnnotations.filter((item) => !editorFile || item.file_path === editorFile),
    [reviewAnnotations, editorFile],
  );

  const effectiveAuditNotice = hasControlledAuditNotice
    ? controlledAuditNotice ?? localAuditNotice
    : localAuditNotice;
  const visibleAuditError =
    effectiveAuditNotice?.tone === "error" ? effectiveAuditNotice.error : null;
  const auditRetryMode: AuditMode =
    effectiveAuditNotice?.tone === "error"
      ? effectiveAuditNotice.mode
      : lastAuditAttemptRef.current?.mode ?? "fact_check";
  const auditRetrySectionId =
    effectiveAuditNotice?.tone === "error"
      ? effectiveAuditNotice.section_id
      : lastAuditAttemptRef.current
        ? lastAuditAttemptRef.current.sectionId
        : activeSection?.section_id ?? selectedSectionId ?? null;
  const auditErrorReason = visibleAuditError
    ? formatAuditErrorMessage({
        code: visibleAuditError.code,
        message: visibleAuditError.message,
        hint: visibleAuditError.hint,
      })
    : "";
  const auditErrorCode =
    visibleAuditError && visibleAuditError.code && visibleAuditError.code !== "ERR_UNKNOWN"
      ? visibleAuditError.code
      : "";
  const showAuditSuccess = effectiveAuditNotice?.tone === "ok" && !visibleAuditError;
  const auditNoticeFilePath = effectiveAuditNotice?.file_path ?? null;
  const auditTargetFileMatches =
    effectiveAuditNotice?.tone !== "error" ||
    !effectiveAuditNotice.file_path ||
    effectiveAuditNotice.file_path === activeFilePath;
  const showTargetChangedActions =
    effectiveAuditNotice?.tone === "error" &&
    effectiveAuditNotice.context_issue === "file_changed" &&
    !auditTargetFileMatches;
  const auditRetryAllowed =
    effectiveAuditNotice?.tone !== "error" ||
    effectiveAuditNotice.retryable !== false ||
    (effectiveAuditNotice.context_issue === "file_changed" && auditTargetFileMatches);

  useEffect(() => {
    setAuditCodeExpanded(false);
  }, [visibleAuditError]);

  async function triggerAudit(mode: AuditMode, sectionId?: string | null) {
    if (!onRunAudit) return;
    const targetSectionId = sectionId ?? null;
    lastAuditAttemptRef.current = { mode, sectionId: targetSectionId };
    if (!hasControlledAuditNotice) {
      setLocalAuditNotice(null);
    }
    onDismissAuditError?.();
    try {
      await onRunAudit(mode, targetSectionId);
      if (!hasControlledAuditNotice) {
        setLocalAuditNotice({
          tone: "ok",
          mode,
          section_id: targetSectionId,
          file_path: activeFilePath,
          workspace_key: workspace?.path ?? null,
        });
      }
    } catch (cause) {
      setLocalAuditNotice({
        tone: "error",
        error: toApiError(cause),
        mode,
        section_id: targetSectionId,
        file_path: activeFilePath,
        workspace_key: workspace?.path ?? null,
        retryable: true,
      });
    }
  }

  async function retryAudit() {
    if (onRetryAudit) {
      try {
        await onRetryAudit();
      } catch (cause) {
        setLocalAuditNotice({
          tone: "error",
          error: toApiError(cause),
          mode: auditRetryMode,
          section_id: auditRetrySectionId,
          file_path: activeFilePath,
          workspace_key: workspace?.path ?? null,
          retryable: true,
        });
      }
      return;
    }
    await triggerAudit(auditRetryMode, auditRetrySectionId);
  }

  function dismissAuditNotice() {
    setLocalAuditNotice(null);
    onDismissAuditError?.();
  }

  async function confirmMigration() {
    if (migrating) return;
    setMigrating(true);
    setMigrateError(null);
    try {
      await onMigrateV1ToV2(migrateLayout);
      setMigrateModalOpen(false);
    } catch (cause) {
      setMigrateError(cause as ApiError);
    } finally {
      setMigrating(false);
    }
  }

  async function runOnboarding(action: () => Promise<void> | void) {
    if (onboardBusy || demoBusy) return;
    setOnboardBusy(true);
    setOnboardError(null);
    try {
      await action();
    } catch (cause) {
      setOnboardError(toApiError(cause));
    } finally {
      setOnboardBusy(false);
    }
  }

  async function handleImportFile(file: File | null) {
    if (!file) return;
    if (!/\.md$/i.test(file.name)) {
      setOnboardError(
        new ApiError(
          "ERR_IMPORT_INVALID",
          "请选择单个 Markdown（.md）文件导入。",
          "其他格式请先转换为 UTF-8 编码的 Markdown 文件。",
          422,
        ),
      );
      return;
    }
    await runOnboarding(async () => {
      let content: string;
      try {
        const bytes = new Uint8Array(await file.arrayBuffer());
        content = new TextDecoder("utf-8", { fatal: true }).decode(bytes);
      } catch {
        throw new ApiError(
          "ERR_IMPORT_INVALID",
          "所选文件不是有效的 UTF-8 文本。",
          "请将文件另存为 UTF-8 编码后重新导入；原始文件不会被修改。",
          422,
        );
      }
      if (!onImportMarkdown) {
        throw new ApiError("ERR_INTERNAL", "当前界面未连接导入接口。", "", 500);
      }
      await onImportMarkdown(file.name, content);
    });
  }

  return (
    <div className="flex min-h-0 flex-1 flex-col overflow-hidden bg-desk">
      {/* 旧稿只读兼容模式提示条 */}
      {isV1Compat ? (
        <div
          role="status"
          className="flex shrink-0 flex-wrap items-center justify-between gap-3 border-b border-accent-border bg-accent-soft px-4 py-2 text-xs text-fg"
        >
          <span>
            当前处于旧稿只读兼容模式。确认升级后即可在画布直接编辑、使用 AI 整章起草与内联 Diff，原旧稿与大纲将原样保留。
          </span>
          <Button
            type="button"
            variant="primary"
            size="xs"
            onClick={() => {
              setMigrateError(null);
              setMigrateModalOpen(true);
            }}
          >
            <ArrowUpRight className="h-3.5 w-3.5" />
            <span>升级为可编辑文稿</span>
          </Button>
        </div>
      ) : null}

      {/* 01 分章加载失败只读保护提示条 */}
      {hasExplicitDocumentLoadFailure && loadFailure ? (
        <LoadFailureBanner
          failure={loadFailure}
          retrying={retryingLoad}
          onRetry={() => {
            if (!onRetryLoadFailure || retryingLoad) return;
            setRetryingLoad(true);
            void Promise.resolve(onRetryLoadFailure()).finally(() => setRetryingLoad(false));
          }}
        />
      ) : null}

      {/* 02 本地草稿写入/清理异常提示 */}
      {recoveryError ? <RecoveryErrorBanner error={recoveryError} /> : null}

      {/* 02 可恢复本地草稿入口 */}
      {recoveryDrafts.length > 0 && onRestoreDraft && onDiscardDraft ? (
        <RecoveryDraftsBar
          drafts={recoveryDrafts}
          activeFilePath={activeFilePath}
          currentContent={editorMarkdown}
          currentDocSha256={docState?.doc_sha256 ?? null}
          readOnly={!isV2Editable}
          onRestoreDraft={onRestoreDraft}
          onRestoreCrossFileDraft={
            onRestoreCrossFileDraft ?? (async (draft) => onRestoreDraft(draft))
          }
          onDiscardDraft={onDiscardDraft}
        />
      ) : null}

      {/* 02 版本冲突 / 外部编辑通知条与对照对话框 */}
      {saveStatus === "conflict" ||
      (saveStatus === "saving" && (conflictSnapshot !== null || conflictDocSha256 !== null)) ? (
        <VersionConflictBar
          activeFilePath={activeFilePath}
          localContent={editorMarkdown}
          conflictSnapshot={conflictSnapshot}
          conflictDocSha256={conflictDocSha256}
          onRefreshConflict={
            onRefreshConflict ??
            (async () => {
              await Promise.resolve(onRetryLoadFailure?.());
            })
          }
          onReloadLatest={async () => Boolean(await Promise.resolve(onReloadLatest()))}
          onForceOverwrite={async (sha) => Boolean(await Promise.resolve(onForceOverwrite(sha)))}
        />
      ) : null}

      {/* M4 实验数据更新温和同步提示条（非阻塞） */}
      {metricDrift && metricDrift.affectedCount > 0 ? (
        <div
          role="status"
          aria-label="实验数据更新同步提醒"
          className="flex shrink-0 flex-wrap items-center justify-between gap-3 border-b border-accent-border bg-accent-soft px-4 py-2 text-xs text-fg"
        >
          <span>
            检测到实验数据表「{metricDrift.tableName}」已更新，涉及 {metricDrift.affectedCount} 处正文数值引用。
          </span>
          <div className="flex items-center gap-2">
            <Button
              type="button"
              variant="primary"
              size="xs"
              disabled={syncMetricsBusy}
              onClick={() => void onSyncMetricsDiff?.(metricDrift.tableId)}
            >
              {syncMetricsBusy ? "正在生成同步 Diff…" : "一键生成同步 Diff"}
            </Button>
            <Button
              type="button"
              variant="ghost"
              size="xs"
              onClick={() => onDismissMetricDrift?.()}
            >
              稍后
            </Button>
          </div>
        </div>
      ) : null}

      {/* Task 12 候选大幅删改提醒 */}
      {pendingDiffs.some((d) => d.warnings && d.warnings.length > 0) ? (
        <div
          role="alert"
          aria-label="候选内容大幅删改提醒"
          className="flex shrink-0 flex-col gap-1 border-b border-warn/40 bg-warn-soft px-4 py-2 text-xs text-fg"
        >
          <div className="flex items-center gap-1.5 font-semibold text-warn">
            <AlertTriangle className="h-3.5 w-3.5 shrink-0" />
            <span>待审阅候选中存在大幅删改，请确认是否符合预期</span>
          </div>
          {pendingDiffs.flatMap((d) => d.warnings ?? []).map((w, idx) => (
            <p key={idx} className="text-[11px] text-fg-soft">
              {w}
            </p>
          ))}
        </div>
      ) : null}

      {/* 非阻塞核验提示条：固定于滚动容器上方，长文稿后部核验失败也始终可见 */}
      {visibleAuditError ? (
        <div
          role="alert"
          aria-label="核验未能启动"
          className="flex shrink-0 flex-col gap-1.5 border-b border-error/30 bg-error-soft px-4 py-2 text-xs text-fg"
        >
          <div className="flex items-center gap-1.5 font-semibold text-error">
            <AlertTriangle className="h-3.5 w-3.5 shrink-0" />
            <span>核验未能启动，正文编辑与保存不受影响</span>
          </div>
          <p className="text-[11px] leading-5 text-fg-soft">{auditErrorReason}</p>
          {auditErrorCode ? (
            <div className="text-[10.5px] text-muted">
              <button
                type="button"
                aria-expanded={auditCodeExpanded}
                onClick={() => setAuditCodeExpanded((prev) => !prev)}
                className="cursor-pointer font-medium text-muted underline-offset-2 hover:text-fg hover:underline"
              >
                技术详情
              </button>
              {auditCodeExpanded ? (
                <span className="ml-1.5 break-all font-mono">{auditErrorCode}</span>
              ) : null}
            </div>
          ) : null}
          <div className="flex flex-wrap items-center gap-1.5">
            {showTargetChangedActions ? (
              <>
                {auditNoticeFilePath ? (
                  <Button
                    type="button"
                    variant="outline"
                    size="xs"
                    onClick={() => onSelectFile(auditNoticeFilePath)}
                  >
                    切回原文件
                  </Button>
                ) : null}
                {onRunAudit ? (
                  <Button
                    type="button"
                    variant="outline"
                    size="xs"
                    onClick={() =>
                      void triggerAudit(auditRetryMode, activeSection?.section_id ?? null)
                    }
                  >
                    在当前文稿核验
                  </Button>
                ) : null}
              </>
            ) : (onRetryAudit || onRunAudit) && auditRetryAllowed ? (
              <Button
                type="button"
                variant="outline"
                size="xs"
                onClick={() => void retryAudit()}
              >
                重试核验
              </Button>
            ) : null}
            <Button
              type="button"
              variant="soft"
              size="xs"
              disabled={!onOpenAuditEvidence}
              onClick={() => onOpenAuditEvidence?.()}
            >
              打开证据溯源
            </Button>
            <Button
              type="button"
              variant="ghost"
              size="xs"
              onClick={dismissAuditNotice}
            >
              关闭
            </Button>
          </div>
        </div>
      ) : showAuditSuccess ? (
        <div
          role="status"
          aria-label="核验已启动"
          className="flex shrink-0 flex-wrap items-center justify-between gap-2 border-b border-accent-border bg-accent-soft px-4 py-2 text-xs text-fg"
        >
          <span>后台核验已启动（非阻塞），已切换至「证据溯源」查看当前结果。</span>
          <div className="flex items-center gap-1.5">
            <Button
              type="button"
              variant="soft"
              size="xs"
              disabled={!onOpenAuditEvidence}
              onClick={() => onOpenAuditEvidence?.()}
            >
              打开证据溯源
            </Button>
            <Button
              type="button"
              variant="ghost"
              size="xs"
              onClick={dismissAuditNotice}
            >
              关闭
            </Button>
          </div>
        </div>
      ) : null}

      <div className="min-h-0 flex-1 overflow-y-auto px-6 pt-7 pb-16">
        {loadError ? (
          <div className="mx-auto mb-5 max-w-[760px]">
            <ErrorBanner
              title="无法读取论文工作区"
              code={loadError.code}
              message={sanitizeWriterMessage(loadError.message)}
              hint={sanitizeWriterMessage(loadError.hint)}
              onRetry={onRefresh}
            />
          </div>
        ) : null}

        {saveError && saveStatus !== "conflict" ? (
          <div className="mx-auto mb-5 max-w-[760px]">
            <ErrorBanner
              title="文稿保存未完成"
              code={saveError.code}
              message={sanitizeWriterMessage(saveError.message)}
              hint={sanitizeWriterMessage(saveError.hint)}
              onRetry={isV2Editable ? onSaveNow : undefined}
            />
          </div>
        ) : null}

        {!docState && hasExplicitDocumentLoadFailure && loadFailure ? (
          <div className="mx-auto mb-5 max-w-[760px]">
            <ErrorBanner
              title={describeLoadFailure(loadFailure).title}
              code={loadFailure.error.code}
              message={describeLoadFailure(loadFailure).detail}
              hint={sanitizeWriterMessage(loadFailure.error.hint)}
              onRetry={
                onRetryLoadFailure
                  ? () => {
                      if (retryingLoad) return;
                      setRetryingLoad(true);
                      void Promise.resolve(onRetryLoadFailure()).finally(() =>
                        setRetryingLoad(false),
                      );
                    }
                  : undefined
              }
            />
          </div>
        ) : null}

        {!isV2Doc && workspace && workspace.warnings.length > 0 ? (
          <div className="mx-auto mb-5 max-w-[760px]">
            <Warnings items={workspace.warnings.map(sanitizeWriterMessage)} />
          </div>
        ) : null}

        {!docState && (uninitialized || outlineMissing) ? (
          <section
            aria-label="开始一篇新论文"
            className="mx-auto max-w-2xl rounded-lg border border-line bg-surface p-6 paper-sheet sm:p-8"
          >
            <p className="text-[11px] font-semibold uppercase tracking-[0.14em] text-muted">
              欢迎使用 PaperFlow
            </p>
            <h2 className="mt-2 text-lg font-semibold text-fg">开始一篇新论文</h2>
            <p className="mt-2 text-sm leading-6 text-muted">
              当前工作区还没有正文。你可以直接新建空白论文开始输入，导入已有 Markdown，打开另一篇论文，或先体验离线示例。所有入口都不会覆盖已有文件，真实工作区也不会自动写入演示数据。
            </p>
            {onboardError ? (
              <div
                role="alert"
                className="mt-4 rounded-md border border-error/30 bg-error/5 p-3 text-sm"
              >
                <p className="font-medium text-error">{sanitizeWriterMessage(onboardError.message)}</p>
                {onboardError.hint ? (
                  <p className="mt-1 text-xs leading-5 text-muted">
                    {sanitizeWriterMessage(onboardError.hint)}
                  </p>
                ) : null}
              </div>
            ) : null}
            <div className="mt-5 grid gap-3 sm:grid-cols-2">
              <div className="rounded-md border border-line bg-surface-subtle p-4">
                <h3 className="flex items-center gap-2 text-sm font-semibold text-fg">
                  <FilePlus2 className="h-4 w-4 text-accent" />
                  <span>新建空白论文</span>
                </h3>
                <p className="mt-1.5 text-xs leading-5 text-muted">
                  创建 manuscript/paper.md，保存后可直接输入并重新打开。
                </p>
                <label
                  htmlFor="pf-onboarding-title"
                  className="mt-3 block text-xs font-medium text-fg-soft"
                >
                  论文标题（可选）
                </label>
                <input
                  id="pf-onboarding-title"
                  type="text"
                  value={paperTitle}
                  onChange={(event) => setPaperTitle(event.target.value)}
                  placeholder="例如：城市热岛效应研究"
                  disabled={onboardBusy || demoBusy}
                  className="mt-1 w-full rounded-md border border-line bg-surface px-2.5 py-1.5 text-xs text-fg outline-none focus:border-accent"
                />
                <Button
                  type="button"
                  variant="primary"
                  size="sm"
                  className="mt-3"
                  disabled={onboardBusy || demoBusy || !onCreateBlankPaper}
                  onClick={() =>
                    void runOnboarding(() =>
                      onCreateBlankPaper?.(paperTitle.trim() || undefined),
                    )
                  }
                >
                  {onboardBusy ? "正在准备…" : "新建空白论文"}
                </Button>
              </div>

              <div className="rounded-md border border-line bg-surface-subtle p-4">
                <h3 className="flex items-center gap-2 text-sm font-semibold text-fg">
                  <FileUp className="h-4 w-4 text-accent" />
                  <span>导入 Markdown</span>
                </h3>
                <p className="mt-1.5 text-xs leading-5 text-muted">
                  选择单个 UTF-8 编码的 .md 文件导入为 manuscript/ 下的文稿，原文件保持不变。
                </p>
                <input
                  ref={importInputRef}
                  type="file"
                  accept=".md,text/markdown"
                  aria-label="选择 Markdown 文件"
                  className="sr-only"
                  tabIndex={-1}
                  disabled={onboardBusy || demoBusy}
                  onChange={(event) => {
                    const file = event.target.files?.[0] ?? null;
                    event.target.value = "";
                    void handleImportFile(file);
                  }}
                />
                <Button
                  type="button"
                  variant="outline"
                  size="sm"
                  className="mt-3"
                  disabled={onboardBusy || demoBusy || !onImportMarkdown}
                  onClick={() => importInputRef.current?.click()}
                >
                  导入 Markdown 文件
                </Button>
              </div>

              <div className="rounded-md border border-line bg-surface-subtle p-4">
                <h3 className="flex items-center gap-2 text-sm font-semibold text-fg">
                  <FolderOpen className="h-4 w-4 text-accent" />
                  <span>打开已有论文</span>
                </h3>
                <p className="mt-1.5 text-xs leading-5 text-muted">
                  重新读取当前工作区中的已有论文；桌面版可弹出目录选择器切换到其他论文文件夹。
                </p>
                <Button
                  type="button"
                  variant="outline"
                  size="sm"
                  className="mt-3"
                  disabled={onboardBusy || demoBusy || !onOpenExisting}
                  onClick={() => void runOnboarding(() => onOpenExisting?.())}
                >
                  打开已有论文
                </Button>
              </div>

              <div className="rounded-md border border-line bg-surface-subtle p-4">
                <h3 className="flex items-center gap-2 text-sm font-semibold text-fg">
                  <BookOpen className="h-4 w-4 text-accent" />
                  <span>体验离线示例</span>
                </h3>
                <p className="mt-1.5 text-xs leading-5 text-muted">
                  无需账号或 API Key，立即生成带文献原页、实验数据、核验批注与只读差异的示例论文。
                </p>
                <Button
                  type="button"
                  variant="primary"
                  size="sm"
                  className="mt-3"
                  disabled={demoBusy || onboardBusy || !onBootstrapDemo}
                  onClick={() => void onBootstrapDemo?.(false)}
                >
                  {demoBusy ? "正在加载示例论文…" : "体验示例论文"}
                </Button>
              </div>
            </div>
          </section>
        ) : null}

        {healthMode === "demo" && isV2Doc ? (
          <div className="mx-auto mb-4 flex max-w-[760px] flex-wrap items-center justify-between gap-2 rounded-md border border-accent/25 bg-accent-soft px-3.5 py-2 text-xs text-fg-soft">
            <span>示例模式 · 已内置离线 PDF 文献原页、实验表数据、待审阅 Diff 与审稿意见回复。</span>
          </div>
        ) : null}

        {outlineInvalid ? (
          <EmptyState
            eyebrow="结构文件待修正"
            title="论文结构配置无法读取"
            description={
              workspace?.outline.error?.message
                ? sanitizeWriterMessage(workspace.outline.error.message)
                : "请检查大纲语法与正文结构标记后重新读取。"
            }
            steps={[
              "检查大纲配置的缩进与章节声明",
              "确认正文中对应的起止标记完整配对",
              "点击底部「重新读取」刷新画布",
            ]}
          />
        ) : null}

        {loading && !workspace && !docState ? (
          <p role="status" className="text-sm text-muted">
            正在读取论文…
          </p>
        ) : null}

        {/* v2 Document-First 连续画布（Tiptap） */}
        {isV2Doc && docState ? (
          <article
            aria-label="论文正文画布"
            className="mx-auto w-full max-w-[760px] rounded-[4px] border border-line bg-surface px-14 py-12 text-fg-body paper-sheet"
          >
            <header className="mb-7 border-b border-line pb-[18px]">
                <div className="flex flex-wrap items-start justify-between gap-2">
                  <div>
                    <h2 className="text-[22px] font-bold leading-[1.35] tracking-[-0.015em] text-fg">
                      {workspace?.name ?? "论文文稿"}
                    </h2>
                    <p className="mt-1.5 text-xs text-muted">
                      共 {docSections.length} 节 · {v2WordCount} 词/字 ·{" "}
                      {isV2Editable
                        ? activeFilePath
                        : loadFailure
                          ? `只读保护${loadFailure.file ? ` · ${loadFailure.file} 读取失败` : ""}`
                          : docState.files.length > 1 && !docState.file_path
                            ? `全文只读预览（${docState.files.length} 个分章，请选择章节编辑）`
                            : docState.file_path ?? "全文只读预览"}
                    </p>
                  </div>
                  <div className="flex flex-wrap items-center gap-1.5">
                    {onRunAudit && isV2Editable ? (
                      <Button
                        type="button"
                        variant="outline"
                        size="xs"
                        onClick={() => void triggerAudit("fact_check", activeSection?.section_id)}
                      >
                        <ShieldCheck className="h-3.5 w-3.5" />
                        <span>核验引用</span>
                      </Button>
                    ) : null}
                    <Button
                      type="button"
                      variant="outline"
                      size="xs"
                      onClick={() => {
                        void onLoadHistory();
                        setHistoryOpen(true);
                      }}
                    >
                      <History className="h-3.5 w-3.5" />
                      <span>修订历史</span>
                    </Button>
                    {activeSection && isV2Editable ? (
                      <Button
                        type="button"
                        variant="outline"
                        size="xs"
                        className="border-accent-border bg-accent-soft text-accent hover:bg-accent/15"
                        onClick={() => onInspectSection(activeSection.section_id, "ai")}
                      >
                        <Sparkles className="h-3.5 w-3.5" />
                        <span>AI 起草 / 改写</span>
                      </Button>
                    ) : null}
                  </div>
                </div>

                {docState.files.length > 1 ? (
                  <div className="mt-3 flex flex-wrap items-center gap-1.5" role="group" aria-label="论文分章切换">
                    {docState.files.map((file) => {
                      const isCurrent = activeFilePath === file && isV2Editable;
                      const isFailed = loadFailure?.file === file;
                      return (
                        <Button
                          key={file}
                          type="button"
                          variant={isCurrent ? "soft" : "ghost"}
                          size="xs"
                          aria-pressed={isCurrent}
                          className={
                            isFailed
                              ? "border border-error/35 bg-error-soft text-error hover:bg-error/15"
                              : undefined
                          }
                          onClick={() => onSelectFile(file)}
                        >
                          {file.replace(/^manuscript\//, "")}
                          {isFailed ? "（读取失败）" : ""}
                        </Button>
                      );
                    })}
                  </div>
                ) : null}
                {activePendingHunks.length > 0 ? (
                  <p className="mt-3 text-xs font-medium text-muted">
                    待审阅候选修改（{activePendingHunks.length} 处）
                  </p>
                ) : null}

              </header>

              <div
                className={cn(
                  "text-fg-body",
                  paperFont === "serif" ? "paper-prose-serif" : "paper-prose-sans",
                )}
              >
                <TiptapDocumentEditor
                  markdown={editorMarkdown}
                  editable={isV2Editable}
                  docKey={editorDocKey}
                  diffs={activePendingHunks}
                  sections={editorSections}
                  activeSelection={editorSelection}
                  inspectorMode={inspectorMode}
                  auditAnnotations={fileAuditAnnotations}
                  onOpenAuditAnnotation={onOpenAuditAnnotation}
                  reviewAnnotations={fileReviewAnnotations}
                  focusedAnnotationId={focusedAnnotationId}
                  focusAnnotationSeq={focusAnnotationSeq}
                  figures={figures}
                  onOpenFigure={onOpenFigure}
                  renderDiff={({ taskId, hunk }) => (
                    <InlineDiffBox
                      taskId={taskId}
                      hunk={hunk}
                      sourceLabel={taskId.includes(":") ? "导师 Word" : `AI 候选 · ${taskId.slice(0, 8)}`}
                      onOpenReview={taskId.includes(":") ? () => onOpenWordProposal?.(hunk.hunk_id) : undefined}
                      advice={taskId.startsWith("advice:")}
                      busy={diffBusy}
                      accepting={diffBusy && acceptTarget?.taskId === taskId && acceptTarget.hunkId === hunk.hunk_id}
                      errorMessage={
                        diffError && acceptTarget?.taskId === taskId && acceptTarget.hunkId === hunk.hunk_id
                          ? sanitizeWriterMessage([diffError.message, diffError.hint].filter(Boolean).join(" "))
                          : undefined
                      }
                      onAccept={onAcceptHunk}
                      onReject={onRejectHunk}
                      onComment={onCommentHunk}
                    />
                  )}
                  onChangeMarkdown={onChangeMarkdown}
                  onSaveNow={onSaveNow}
                  onSelectionChange={onSelectionChange}
                  onActiveSectionChange={(secId) => {
                    if (secId) onSelectSection(secId);
                  }}
                  onOpenAnnotationComposer={isV2Editable ? onOpenAnnotationComposer : undefined}
                  onSelectionPolish={isV2Editable ? onSelectionPolish : undefined}
                  onSelectionVerify={
                    isV2Editable
                      ? (sel) => {
                          void triggerAudit("fact_check", sel.sectionId);
                        }
                      : undefined
                  }
                  onFocusAnnotation={onFocusAnnotation}
                />
              </div>

            </article>
        ) : null}

        {/* v1 只读兼容画布（旧稿模式） */}
        {!isV2Doc && (isV1Compat || readyLegacy) ? (
          <article
            aria-label="论文正文画布"
            className="mx-auto w-full max-w-[760px] rounded-[4px] border border-line bg-surface px-14 py-12 text-fg-body paper-sheet"
          >
            <header className="mb-7 border-b border-line pb-[18px]">
              <h2 className="text-[22px] font-bold leading-[1.35] tracking-[-0.015em] text-fg">
                {workspace?.name ?? "论文文稿"}
              </h2>
              <p className="mt-1.5 text-xs text-muted">
                共 {sections.length > 0 ? sections.length : docSections.length} 节
                {counts ? ` · 正文 ${counts}` : ""} · 旧稿只读
              </p>
            </header>

            {sections.length === 0 && docSections.length === 0 ? (
              <p className="py-10 text-center text-sm text-muted">
                当前论文大纲尚未添加任何章节。
              </p>
            ) : sections.length > 0 ? (
              <div
                className={cn(
                  "space-y-[30px] text-fg-body",
                  paperFont === "serif" ? "paper-prose-serif" : "paper-prose-sans",
                )}
              >
                {sections.map((section, index) => {
                  const selected = selectedSectionId === section.slot_id;
                  const paragraphs = composeSectionParagraphs(section);
                  const heading = sectionTitle(section, index);
                  const hasIssue =
                    Boolean(section.error) ||
                    !section.fence_ok ||
                    section.citations_outside_allowed_refs.length > 0;

                  return (
                    <section
                      key={section.slot_id}
                      id={`paper-section-${section.slot_id}`}
                      tabIndex={0}
                      aria-label={heading}
                      onClick={() => onSelectSection(section.slot_id)}
                      onKeyDown={(event) => {
                        if (event.key === "Enter") {
                          onSelectSection(section.slot_id);
                        }
                      }}
                      className="group relative scroll-mt-6 cursor-text outline-none"
                    >
                      <span
                        aria-hidden="true"
                        className={cn(
                          "pointer-events-none absolute -left-6 top-1 bottom-1 w-0.5 rounded-full transition-opacity",
                          selected
                            ? "bg-accent opacity-100"
                            : "bg-accent/35 opacity-0 group-hover:opacity-100",
                        )}
                      />

                      <div className="mb-2.5 flex flex-wrap items-center justify-between gap-2">
                        <h3 className="font-sans text-[16.5px] font-bold text-fg">
                          {index + 1}. {heading}
                        </h3>
                        <div
                          className={cn(
                            "flex shrink-0 items-center gap-1 transition-opacity",
                            selected
                              ? "opacity-100"
                              : "opacity-0 group-hover:opacity-100 group-focus-within:opacity-100",
                          )}
                        >
                          <Button
                            variant="ghost"
                            size="xs"
                            onClick={(event) => {
                              event.stopPropagation();
                              onInspectSection(section.slot_id, "evidence");
                            }}
                            className="h-6 px-2 text-[11px] text-muted hover:text-accent"
                          >
                            <ShieldCheck className="h-3 w-3" />
                            <span>核验溯源</span>
                            {hasIssue ? <StatusDot kind="risk" /> : null}
                          </Button>
                          <Button
                            variant="outline"
                            size="xs"
                            onClick={(event) => {
                              event.stopPropagation();
                              onInspectSection(section.slot_id, "ai");
                            }}
                            className="h-6 border-accent-border bg-accent-soft px-2 text-[11px] text-accent hover:bg-accent/15"
                          >
                            <Sparkles className="h-3 w-3" />
                            <span>AI 起草 / 改写本节</span>
                          </Button>
                        </div>
                      </div>

                      {paragraphs.length > 0 ? (
                        paragraphs.map((text, pIndex) => (
                          <p key={pIndex} className="whitespace-pre-wrap break-words text-fg-body">
                            {renderParagraphWithCitations(
                              text,
                              section,
                              (citeKey) => onClickCitation(citeKey, section.slot_id),
                            )}
                          </p>
                        ))
                      ) : (
                        <p className="italic text-muted">本节暂无正文。</p>
                      )}

                      {section.error ? (
                        <p className="mt-2 flex items-center gap-1.5 font-sans text-xs text-error">
                          <StatusDot kind="mismatch" />
                          <span>{sanitizeWriterMessage(section.error.message)}</span>
                        </p>
                      ) : null}
                    </section>
                  );
                })}
              </div>
            ) : (
              <pre className="whitespace-pre-wrap font-paper text-sm leading-relaxed text-fg-body">
                {docState?.content}
              </pre>
            )}
          </article>
        ) : null}
      </div>

      {/* 底部 30px 极简状态条 */}
      <footer className="flex h-[30px] shrink-0 items-center justify-between gap-2 overflow-hidden border-t border-line bg-surface px-4 text-[11px] text-muted">
        <div className="flex min-w-0 flex-1 items-center gap-2 overflow-hidden">
          {isV2Doc ? (
            <>
              <span className="min-w-0 truncate">
                {docSections.length} 节 · {v2WordCount} 词/字
                {figures.length > 0 ? ` · ${figures.length} 图` : ""} ·{" "}
                {!isV2Editable
                  ? loadFailure
                    ? "只读保护（读取失败）"
                    : "全文只读预览"
                  : saveStatus === "saving"
                    ? "正在保存…"
                    : saveStatus === "conflict"
                      ? "存在版本冲突"
                      : saveError && saveStatus === "dirty"
                        ? "保存失败"
                        : saveStatus === "dirty"
                          ? "未保存更改"
                          : "已保存"}
              </span>
              {activePendingHunks.length > 0 ? (
                <span className="shrink-0 whitespace-nowrap text-[10.5px] font-medium text-fg-soft">
                  · {activePendingHunks.length} 处待审阅 Diff
                </span>
              ) : null}
            </>
          ) : readyLegacy || isV1Compat ? (
            <span className="min-w-0 truncate">
              {sections.length} 节{counts ? ` · 正文 ${counts}` : ""}
              {verifiedSections !== null ? ` · 旧稿已核验 ${verifiedSections} 节` : ""}
            </span>
          ) : (
            <span className="min-w-0 truncate">
              {loadFailure
                ? "只读保护（读取失败）"
                : !docState && (uninitialized || outlineMissing)
                  ? "空工作区 · 未加载文稿"
                  : "准备就绪"}
            </span>
          )}
          {auditCapsuleParts.length > 0 ? (
            <button
              type="button"
              onClick={() => onOpenAuditEvidence?.()}
              aria-label={`打开证据溯源：${auditCapsuleSummary}`}
              title={`点击打开证据溯源（${auditCapsuleSummary}）`}
              className="inline-flex h-5 shrink-0 cursor-pointer items-center gap-1.5 whitespace-nowrap rounded-full border border-line bg-surface-subtle px-2 text-[10.5px] font-medium text-fg-soft transition-colors hover:border-accent hover:bg-accent-soft hover:text-accent"
            >
              {auditCapsuleParts.map((part) => (
                <span key={part.kind} className="inline-flex items-center gap-1">
                  <StatusDot kind={part.kind} />
                  <span>{part.count}</span>
                </span>
              ))}
            </button>
          ) : null}
        </div>
        <div className="flex shrink-0 items-center gap-2 whitespace-nowrap">
          <span className="hidden xl:inline">Ctrl+\ 左栏 · Ctrl+J 右栏</span>
          {isV2Editable ? (
            <button
              type="button"
              onClick={onSaveNow}
              className="inline-flex cursor-pointer items-center gap-1 text-[11px] font-medium text-accent hover:underline"
            >
              <Check className="h-3 w-3" />
              <span>保存</span>
            </button>
          ) : null}
          {!isV2Doc ? (
            <button
              type="button"
              onClick={onOpenSettings}
              className="hidden cursor-pointer text-[11px] font-medium text-fg-soft hover:text-accent xl:inline"
            >
              排版设置
            </button>
          ) : null}
          <button
            type="button"
            onClick={onRefresh}
            aria-label="重新读取"
            title="重新读取"
            className="inline-flex cursor-pointer items-center gap-1 text-[11px] font-medium text-fg-soft hover:text-accent"
          >
            <RefreshCw className="h-3 w-3" />
            <span>刷新</span>
          </button>
        </div>
      </footer>

      {/* 旧稿迁徙确认弹窗 */}
      <ModalDialog
        open={migrateModalOpen}
        onClose={() => setMigrateModalOpen(false)}
        title="升级为可编辑文稿"
        description="系统将把旧稿复制生成到 manuscript/ 目录，原 draft_md/draft.md 与大纲文件将字节原样保留用于回退。"
      >
        <div className="space-y-4">
          <div className="grid gap-2 sm:grid-cols-2">
            <button
              type="button"
              onClick={() => setMigrateLayout("single_file")}
              className={cn(
                "cursor-pointer rounded-md border p-3 text-left text-xs",
                migrateLayout === "single_file"
                  ? "border-accent bg-accent-soft text-fg"
                  : "border-line bg-surface text-fg-soft",
              )}
            >
              <div className="font-semibold">单文件主稿（推荐）</div>
              <div className="mt-1 text-muted">生成 manuscript/paper.md，连续阅读与编辑。</div>
            </button>
            <button
              type="button"
              onClick={() => setMigrateLayout("by_section")}
              className={cn(
                "cursor-pointer rounded-md border p-3 text-left text-xs",
                migrateLayout === "by_section"
                  ? "border-accent bg-accent-soft text-fg"
                  : "border-line bg-surface text-fg-soft",
              )}
            >
              <div className="font-semibold">按章节分文件</div>
              <div className="mt-1 text-muted">按大纲章节拆分到 manuscript/*.md。</div>
            </button>
          </div>

          {migrateError ? (
            <ErrorBanner
              title="迁徙未完成"
              code={migrateError.code}
              message={sanitizeWriterMessage(migrateError.message)}
              hint={sanitizeWriterMessage(migrateError.hint)}
            />
          ) : null}

          <div className="flex justify-end gap-2">
            <Button
              type="button"
              variant="outline"
              size="sm"
              disabled={migrating}
              onClick={() => setMigrateModalOpen(false)}
            >
              取消
            </Button>
            <Button
              type="button"
              variant="primary"
              size="sm"
              disabled={migrating}
              onClick={() => void confirmMigration()}
            >
              {migrating ? "正在迁徙…" : "确认复制并开始编辑"}
            </Button>
          </div>
        </div>
      </ModalDialog>

      {/* 修订历史与安全撤销弹窗 */}
      <ModalDialog
        open={historyOpen}
        onClose={() => setHistoryOpen(false)}
        title="文稿提交历史与安全撤销"
        description="仅对 PaperFlow 合并产生的提交提供一键孤立逆向撤销，保留您后续的全部手动修改。"
      >
        <div className="space-y-2 max-h-80 overflow-y-auto">
          {historyCommits.length === 0 ? (
            <p className="text-xs text-muted">当前文稿暂无提交记录。</p>
          ) : (
            historyCommits.map((commit) => (
              <div
                key={commit.commit_sha}
                className="flex items-center justify-between gap-3 rounded-md border border-line bg-surface px-3 py-2 text-xs"
              >
                <div className="min-w-0">
                  <div className="truncate font-medium text-fg">{commit.subject}</div>
                  <div className="font-mono text-[11px] text-muted">
                    {commit.commit_sha.slice(0, 12)}
                  </div>
                </div>
                {commit.can_undo ? (
                  <Button
                    type="button"
                    variant="outline"
                    size="xs"
                    disabled={diffBusy}
                    onClick={() => {
                      void onUndoCommit(commit.commit_sha).then(() => setHistoryOpen(false));
                    }}
                  >
                    <RotateCcw className="h-3 w-3" />
                    <span>安全撤销</span>
                  </Button>
                ) : null}
              </div>
            ))
          )}
        </div>
      </ModalDialog>
    </div>
  );
}
