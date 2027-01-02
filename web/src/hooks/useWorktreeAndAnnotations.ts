import type { ConfirmDispatch } from "../components/workbench/TaskPreviewModal";
import { useCallback, useRef, useState } from "react";
import type { MutableRefObject } from "react";

import { api, toApiError, ApiError } from "../api/client";
import type {
  AgentTask,
  AuditAnnotation,
  AuditMetricCoverage,
  BlockDiffDocument,
  DocumentSnapshot,
  ExperimentAsset,
  MetricsTableSummary,
  ReviewAnnotation,
  ReviewAnnotationColor,
} from "../api/types";
import type {
  AnnotationDraftTarget,
  EvidenceTarget,
  RightInspectorTab,
} from "../components/workbench/RightInspector";
import type { EditorSelectionInfo } from "../components/workbench/TiptapDocumentEditor";
import type { WorkbenchView } from "../components/workbench/TopBar";
import type { SnapshotCursor } from "../lib/sse";
import { upsertAgentTask } from "../lib/workbenchRouting";

export type AuditMode = "fact_check" | "reviewer_attack";

export interface AuditRequestContext {
  mode: AuditMode;
  file_path: string | null;
  section_id: string | null;
  workspace_key: string | null;
}

export type AuditNotice =
  | ({
      tone: "ok";
    } & AuditRequestContext)
  | ({
      tone: "error";
      error: ApiError;
      retryable: boolean;
      context_issue?: "workspace_changed" | "file_changed";
    } & AuditRequestContext);

export function useWorktreeAndAnnotations({
  confirmDispatch,
  docState,
  assets,
  isDirtyRef,
  latestMarkdownRef,
  activeFilePathRef,
  docSha256Ref,
  metricsTablesRef,
  dispatchedTaskIdsRef,
  auditScopeSeqRef,
  workspaceKey = null,
  flushSave,
  loadM2DataRef,
  loadHistory,
  selectTask,
  setAgentTasks,
  setSelectedSectionId,
  openRightInspector,
  changeView,
  handleSelectFile,
}: {
  confirmDispatch: ConfirmDispatch;
  docState: DocumentSnapshot | null;
  assets: ExperimentAsset[];
  isDirtyRef: MutableRefObject<boolean>;
  latestMarkdownRef: MutableRefObject<string>;
  activeFilePathRef: MutableRefObject<string | null>;
  docSha256Ref: MutableRefObject<string | null>;
  metricsTablesRef: MutableRefObject<MetricsTableSummary[]>;
  dispatchedTaskIdsRef: MutableRefObject<Set<string>>;
  auditScopeSeqRef: MutableRefObject<number>;
  workspaceKey?: string | null;
  flushSave: (overrideExpectedSha256?: string) => Promise<boolean>;
  loadM2DataRef: MutableRefObject<
    (
      requestedFilePath?: string | null,
      options?: { forceReplaceEditor?: boolean; coalesceMs?: number },
    ) => Promise<SnapshotCursor[]>
  >;
  loadHistory: () => Promise<void>;
  selectTask: (taskId: string | null) => void;
  setAgentTasks: (updater: (prev: AgentTask[]) => AgentTask[]) => void;
  setSelectedSectionId: (sectionId: string) => void;
  openRightInspector: (tab: RightInspectorTab, target?: EvidenceTarget) => void;
  changeView: (view: WorkbenchView) => void;
  handleSelectFile: (filePath: string) => Promise<void>;
}) {
  const [pendingDiffs, setPendingDiffs] = useState<BlockDiffDocument[]>([]);
  const [diffBusy, setDiffBusy] = useState(false);
  const [diffError, setDiffError] = useState<ApiError | null>(null);
  const [auditNotice, setAuditNotice] = useState<AuditNotice | null>(null);
  const auditNoticeRef = useRef<AuditNotice | null>(null);
  const auditReqSeqRef = useRef(0);
  const workspaceKeyRef = useRef<string | null>(workspaceKey);
  workspaceKeyRef.current = workspaceKey;

  const applyAuditNotice = useCallback((next: AuditNotice | null) => {
    auditNoticeRef.current = next;
    setAuditNotice(next);
  }, []);
  const [auditAnnotations, setAuditAnnotations] = useState<AuditAnnotation[]>([]);
  const [auditMetricCoverage, setAuditMetricCoverage] = useState<AuditMetricCoverage | null>(null);
  const [reviewAnnotations, setReviewAnnotations] = useState<ReviewAnnotation[]>([]);
  const [annotationDraftTarget, setAnnotationDraftTarget] = useState<AnnotationDraftTarget | null>(null);
  const [focusedAnnotationId, setFocusedAnnotationId] = useState<string | null>(null);
  const [focusAnnotationSeq, setFocusAnnotationSeq] = useState(0);

  const accepting = useRef(false);
  const [acceptTarget, setAcceptTarget] = useState<{ taskId: string; hunkId?: string } | null>(null);
  const handleAcceptHunk = useCallback(
    async (taskId: string, hunkId?: string) => {
      if (accepting.current) return;
      accepting.current = true;
      setAcceptTarget({ taskId, hunkId });
      setDiffBusy(true);
      setDiffError(null);
      let applied = false;
      try {
        if (isDirtyRef.current && (!await flushSave() || isDirtyRef.current)) {
          throw new ApiError("ERR_SAVE", "请先保存当前正文，再采纳修改。", "", 0);
        }
        const diff = await api.worktreeDiff(taskId);
        await api.acceptWorktree(taskId, {
          scope: hunkId ? "hunk" : "task",
          hunk_ids: hunkId ? [hunkId] : undefined,
          expected_base_commit: diff.base_commit,
          expected_head_commit: diff.current_head_commit,
          expected_doc_sha256: diff.current_doc_sha256,
        });
        applied = true;
        await loadM2DataRef.current(activeFilePathRef.current);
        await loadHistory();
        setAcceptTarget(null);
      } catch (cause) {
        const error = toApiError(cause);
        if (applied) {
          setDiffError(new ApiError(error.code, "修改已采纳，界面刷新失败。", "请重新读取正文，勿重复采纳。", error.status));
        } else if (error.code === "ERR_MERGE_CONFLICT") {
          setDiffError(new ApiError(error.code, "此处正文与候选修改有冲突，已保留当前正文。", "请对照原文与候选内容，手动处理重叠部分。", error.status, error.details));
        } else if (!error.status && error.code !== "ERR_SAVE") {
          setDiffError(new ApiError(error.code, "无法确认采纳结果。", "请检查本地服务连接，重新读取正文后再决定是否重试。", 0));
        } else {
          setDiffError(error);
        }
      } finally {
        accepting.current = false;
        setDiffBusy(false);
      }
    },
    [activeFilePathRef, flushSave, isDirtyRef, loadHistory, loadM2DataRef],
  );

  const handleRejectHunk = useCallback(
    async (taskId: string, hunkId?: string) => {
      setDiffBusy(true);
      setDiffError(null);
      try {
        await api.rejectWorktree(taskId, {
          scope: hunkId ? "hunk" : "task",
          hunk_ids: hunkId ? [hunkId] : undefined,
        });
        await loadM2DataRef.current(activeFilePathRef.current);
      } catch (cause) {
        setDiffError(toApiError(cause));
      } finally {
        setDiffBusy(false);
      }
    },
    [activeFilePathRef, loadM2DataRef],
  );

  const handleCommentHunk = useCallback(
    async (
      taskId: string,
      hunkId: string,
      comment: string,
      action: "save_only" | "revise_now",
    ) => {
      setDiffBusy(true);
      setDiffError(null);
      try {
        const body = { hunk_id: hunkId, comment, action };
        if (action === "revise_now" && isDirtyRef.current && (!await flushSave() || isDirtyRef.current)) return;
        const res = action === "save_only" ? await api.commentWorktree(taskId, body)
          : await confirmDispatch(`/api/worktrees/${encodeURIComponent(taskId)}/comment`, body,
            (options) => api.commentWorktree(taskId, { ...body, ...options }));
        if (!res) return;
        if (res.followup_task) {
          const followup = res.followup_task;
          setAgentTasks((prev) => upsertAgentTask(prev, followup));
          selectTask(followup.task_id);
        }
        await loadM2DataRef.current(activeFilePathRef.current);
      } catch (cause) {
        setDiffError(toApiError(cause));
      } finally {
        setDiffBusy(false);
      }
    },
    [activeFilePathRef, loadM2DataRef, selectTask, setAgentTasks, confirmDispatch, isDirtyRef, flushSave],
  );

  const handleUndoCommit = useCallback(
    async (commitSha: string) => {
      setDiffBusy(true);
      setDiffError(null);
      try {
        if (isDirtyRef.current && (!await flushSave() || isDirtyRef.current)) return;
        const current = await api.document(activeFilePathRef.current ?? undefined);
        await api.undoWorktree({
          commit_sha: commitSha,
          expected_head_commit: current.head_commit ?? undefined,
        });
        await loadM2DataRef.current(activeFilePathRef.current);
        await loadHistory();
      } catch (cause) {
        setDiffError(toApiError(cause));
      } finally {
        setDiffBusy(false);
      }
    },
    [activeFilePathRef, flushSave, isDirtyRef, loadHistory, loadM2DataRef],
  );

  const handleCreateAnnotation = useCallback(
    async (body: {
      file_path: string;
      doc_sha256: string;
      color: ReviewAnnotationColor;
      char_start: number;
      char_end: number;
      comment: string;
    }, selectedSource?: string) => {
      if (isDirtyRef.current && (!(await flushSave()) || isDirtyRef.current)) {
        throw new Error("请先保存当前文稿，再保存批注。");
      }
      const currentSource = Array.from(latestMarkdownRef.current)
        .slice(body.char_start, body.char_end).join("");
      if (
        activeFilePathRef.current !== body.file_path ||
        (selectedSource !== undefined && selectedSource !== currentSource)
      ) {
        throw new Error("划选的正文已变更，请重新划选后保存批注。");
      }
      const res = await api.createAnnotation({
        ...body,
        doc_sha256: docSha256Ref.current ?? body.doc_sha256,
      });
      setReviewAnnotations((prev) => [
        ...prev.filter((item) => item.annotation_id !== res.annotation.annotation_id),
        res.annotation,
      ]);
    },
    [activeFilePathRef, docSha256Ref, flushSave, isDirtyRef, latestMarkdownRef],
  );

  const handleUpdateAnnotation = useCallback(
    async (
      annotationId: string,
      body: { comment?: string; color?: ReviewAnnotationColor },
    ) => {
      const res = await api.updateAnnotation(annotationId, body);
      setReviewAnnotations((prev) =>
        prev.map((item) => (item.annotation_id === annotationId ? res.annotation : item)),
      );
    },
    [],
  );

  const handleDeleteAnnotation = useCallback(async (annotationId: string) => {
    await api.deleteAnnotation(annotationId);
    setReviewAnnotations((prev) => prev.filter((item) => item.annotation_id !== annotationId));
  }, []);

  const handleOpenAnnotationComposer = useCallback(
    (selection: EditorSelectionInfo) => {
      const filePath = activeFilePathRef.current;
      const docSha = docSha256Ref.current ?? docState?.doc_sha256 ?? "";
      if (!filePath || docState?.read_only || !docSha) return;
      if (isDirtyRef.current) {
        void flushSave();
      }
      setAnnotationDraftTarget({
        file_path: filePath,
        doc_sha256: docSha,
        text: selection.text,
        selectedSource: Array.from(latestMarkdownRef.current)
          .slice(selection.start, selection.end)
          .join(""),
        start: selection.start,
        end: selection.end,
        sectionId: selection.sectionId,
      });
      openRightInspector("annotations");
    },
    [
      activeFilePathRef,
      docSha256Ref,
      docState?.doc_sha256,
      docState?.read_only,
      flushSave,
      isDirtyRef,
      latestMarkdownRef,
      openRightInspector,
    ],
  );

  const handleFocusAnnotationById = useCallback(
    (annotationId: string) => {
      setFocusedAnnotationId(annotationId);
      setFocusAnnotationSeq((seq) => seq + 1);
      openRightInspector("annotations");
    },
    [openRightInspector],
  );

  const handleFocusAnnotation = useCallback(
    (ann: ReviewAnnotation) => {
      setFocusedAnnotationId(ann.annotation_id);
      setFocusAnnotationSeq((seq) => seq + 1);
      changeView("write");
      if (
        ann.file_path &&
        ann.file_path !== activeFilePathRef.current &&
        docState?.files.includes(ann.file_path)
      ) {
        void handleSelectFile(ann.file_path);
      }
    },
    [activeFilePathRef, changeView, docState?.files, handleSelectFile],
  );

  const handleDispatchAnnotations = useCallback(
    async (opts: { color?: ReviewAnnotationColor; annotation_ids?: string[] }) => {
      if (isDirtyRef.current && (!await flushSave() || isDirtyRef.current)) {
        throw new Error("请先保存当前文稿，再派发批注。");
      }
      const res = await confirmDispatch("/api/annotations/dispatch", opts,
        (options) => api.dispatchAnnotations({ ...opts, ...options }));
      if (!res) return;
      dispatchedTaskIdsRef.current.add(res.task.task_id);
      setAgentTasks((prev) => upsertAgentTask(prev, res.task));
      selectTask(res.task.task_id);
      await loadM2DataRef.current(activeFilePathRef.current);
      openRightInspector("ai");
      if (res.task.status === "succeeded" && res.task.worktree_task_id) {
        dispatchedTaskIdsRef.current.delete(res.task.task_id);
        changeView("diff");
      }
    },
    [
      activeFilePathRef,
      changeView,
      confirmDispatch,
      dispatchedTaskIdsRef,
      flushSave,
      isDirtyRef,
      loadM2DataRef,
      openRightInspector,
      selectTask,
      setAgentTasks,
    ],
  );

  const clearAuditNotice = useCallback(() => {
    applyAuditNotice(null);
  }, [applyAuditNotice]);

  const startAuditRequest = useCallback(
    async (request: AuditRequestContext) => {
      const reqSeq = ++auditReqSeqRef.current;
      const requestWorkspaceKey = request.workspace_key;
      if (isDirtyRef.current && (!(await flushSave()) || isDirtyRef.current)) {
        if (
          reqSeq !== auditReqSeqRef.current ||
          workspaceKeyRef.current !== requestWorkspaceKey
        ) {
          return;
        }
        applyAuditNotice({
          tone: "error",
          error: new ApiError(
            "ERR_AUDIT_SAVE_REQUIRED",
            "核验未能启动：当前正文尚未保存成功。",
            "正文编辑与保存不受影响。请先处理保存提示后重试核验。",
            0,
          ),
          retryable: true,
          mode: request.mode,
          file_path: request.file_path,
          section_id: request.section_id,
          workspace_key: request.workspace_key,
        });
        return;
      }
      if (reqSeq !== auditReqSeqRef.current) return;
      if (workspaceKeyRef.current !== requestWorkspaceKey) {
        // The workspace switched while saving; never submit the old workspace's audit.
        return;
      }
      applyAuditNotice(null);
      try {
        const res = await api.runAudit({
          file_path: request.file_path,
          section_id: request.section_id,
          mode: request.mode,
        });
        // Never register a task from another workspace into the active workspace list.
        if (workspaceKeyRef.current !== requestWorkspaceKey) {
          return;
        }
        // Same-workspace tasks stay registered even when their response is stale for the UI.
        setAgentTasks((prev) => upsertAgentTask(prev, res.task));
        if (
          reqSeq !== auditReqSeqRef.current ||
          workspaceKeyRef.current !== requestWorkspaceKey ||
          activeFilePathRef.current !== request.file_path
        ) {
          return;
        }
        if (request.section_id) {
          setSelectedSectionId(request.section_id);
        }
        auditScopeSeqRef.current += 1;
        openRightInspector("evidence", {
          kind: "section",
          scope: request.section_id ? "section" : "all",
          scopeSeq: auditScopeSeqRef.current,
        });
        applyAuditNotice({
          tone: "ok",
          mode: request.mode,
          file_path: request.file_path,
          section_id: request.section_id,
          workspace_key: request.workspace_key,
        });
      } catch (cause) {
        if (
          reqSeq !== auditReqSeqRef.current ||
          workspaceKeyRef.current !== requestWorkspaceKey ||
          activeFilePathRef.current !== request.file_path
        ) {
          return;
        }
        applyAuditNotice({
          tone: "error",
          error: toApiError(cause),
          retryable: true,
          mode: request.mode,
          file_path: request.file_path,
          section_id: request.section_id,
          workspace_key: request.workspace_key,
        });
      }
    },
    [
      activeFilePathRef,
      applyAuditNotice,
      auditScopeSeqRef,
      flushSave,
      isDirtyRef,
      openRightInspector,
      setAgentTasks,
      setSelectedSectionId,
    ],
  );

  const handleRunAudit = useCallback(
    async (mode: AuditMode, sectionId?: string | null) => {
      await startAuditRequest({
        mode,
        file_path: activeFilePathRef.current,
        section_id: sectionId ?? null,
        workspace_key: workspaceKeyRef.current,
      });
    },
    [activeFilePathRef, startAuditRequest],
  );

  const handleRetryAudit = useCallback(async () => {
    const failed = auditNoticeRef.current;
    if (!failed || failed.tone !== "error") return;
    if (failed.workspace_key !== workspaceKeyRef.current) {
      applyAuditNotice({
        tone: "error",
        error: new ApiError(
          "ERR_AUDIT_WORKSPACE_CHANGED",
          "工作区已切换，请在当前文稿重新发起核验。",
          "旧核验请求不属于当前论文工作区，未自动重试。",
          0,
        ),
        retryable: false,
        context_issue: "workspace_changed",
        mode: failed.mode,
        file_path: failed.file_path,
        section_id: failed.section_id,
        workspace_key: failed.workspace_key,
      });
      return;
    }
    if (failed.file_path !== activeFilePathRef.current) {
      applyAuditNotice({
        tone: "error",
        error: new ApiError(
          "ERR_AUDIT_TARGET_FILE_CHANGED",
          "核验目标文稿已切换，未使用旧核验记录重试。",
          failed.file_path
            ? `请切回原文件「${failed.file_path}」后重试，或在当前文稿重新发起核验。`
            : "请切回原文件后重试，或在当前文稿重新发起核验。",
          0,
        ),
        retryable: false,
        context_issue: "file_changed",
        mode: failed.mode,
        file_path: failed.file_path,
        section_id: failed.section_id,
        workspace_key: failed.workspace_key,
      });
      return;
    }
    // Retry with the exact original request context; never mix the old section_id
    // with whatever file happens to be active now.
    await startAuditRequest({
      mode: failed.mode,
      file_path: failed.file_path,
      section_id: failed.section_id,
      workspace_key: failed.workspace_key,
    });
  }, [activeFilePathRef, applyAuditNotice, startAuditRequest]);

  const handleOpenAuditAnnotation = useCallback(
    (item: AuditAnnotation) => {
      if (item.section_id) {
        setSelectedSectionId(item.section_id);
      }
      if (item.kind === "citation" && item.cite_key) {
        openRightInspector("evidence", {
          kind: "pdf",
          citeKey: item.cite_key,
          page: item.physical_page ?? 1,
          excerpt: item.matched_pdf_excerpt,
          excerptSha256: item.pdf_sha256 ?? undefined,
          auditAnnotationId: item.annotation_id,
          highlightBoxes: item.highlight_boxes,
          autoRender: true,
        });
      } else if (item.kind === "metric" && item.metric_ref) {
        const tid = item.metric_ref.table_id;
        const isAmbiguous =
          item.metric_ref.binding_status === "ambiguous" ||
          !tid ||
          tid === "?" ||
          item.metric_ref.row_id === "?";
        if (isAmbiguous) {
          openRightInspector("evidence", { kind: "section" });
        } else if (metricsTablesRef.current.length > 0 || !assets.some((a) => a.asset_id === tid)) {
          openRightInspector("evidence", { kind: "metrics", tableId: tid });
        } else {
          openRightInspector("evidence", { kind: "csv", assetId: tid });
        }
      } else {
        openRightInspector("evidence", { kind: "section" });
      }
    },
    [assets, metricsTablesRef, openRightInspector, setSelectedSectionId],
  );

  return {
    pendingDiffs,
    setPendingDiffs,
    diffBusy,
    acceptTarget,
    diffError,
    setDiffError,
    auditNotice,
    clearAuditNotice,
    auditAnnotations,
    setAuditAnnotations,
    auditMetricCoverage,
    setAuditMetricCoverage,
    reviewAnnotations,
    setReviewAnnotations,
    annotationDraftTarget,
    setAnnotationDraftTarget,
    focusedAnnotationId,
    focusAnnotationSeq,
    handleAcceptHunk,
    handleRejectHunk,
    handleCommentHunk,
    handleUndoCommit,
    handleCreateAnnotation,
    handleUpdateAnnotation,
    handleDeleteAnnotation,
    handleOpenAnnotationComposer,
    handleFocusAnnotationById,
    handleFocusAnnotation,
    handleDispatchAnnotations,
    handleRunAudit,
    handleRetryAudit,
    handleOpenAuditAnnotation,
  };
}
