import { useCallback, useEffect, useRef, useState } from "react";

import { api, ApiError, toApiError } from "./api/client";
import type {
  AgentRunnerKind,
  AgentSkill,
  AgentTaskScope,
  AuditCounts,
  AuditRound,
  DocumentSection,
  DocumentSnapshot,
  RebuttalItem,
  SlotRow,
  TaskInput,
  TaskRetryRequest,
  WorkspaceSnapshot,
} from "./api/types";
import { DocumentCanvas } from "./components/workbench/DocumentCanvas";
import { LatexExportModal } from "./components/workbench/LatexExportModal";
import {
  isSidebarDocked,
  LeftSidebar,
  type LeftSidebarTab,
} from "./components/workbench/LeftSidebar";
import {
  RightInspector,
  type EvidenceTarget,
  type RightInspectorMode,
  type RightInspectorTab,
} from "./components/workbench/RightInspector";
import { SettingsModal, type SettingsTab } from "./components/workbench/SettingsModal";
import { withinConfirmation, type SendConfirmation } from "./lib/sendConfirmation";
import { DispatchContext, type ConfirmDispatch, TaskPreviewModal, type TaskPreviewSession } from "./components/workbench/TaskPreviewModal";
import type { EditorSelectionInfo } from "./components/workbench/TiptapDocumentEditor";
import { TopBar, type WorkbenchView } from "./components/workbench/TopBar";
import { WordExportModal } from "./components/workbench/WordExportModal";
import { APPROVED_RUNNERS, RUNNER_LABELS } from "./lib/agentConfig";
import { useDocumentEditor } from "./hooks/useDocumentEditor";
import { useMaterialsAndJobs } from "./hooks/useMaterialsAndJobs";
import { useTaskStream } from "./hooks/useTaskStream";
import { useWatermarkGuard } from "./hooks/useWatermarkGuard";
import { useWorkbenchSse } from "./hooks/useWorkbenchSse";
import { useWorktreeAndAnnotations } from "./hooks/useWorktreeAndAnnotations";
import type { SnapshotCursor } from "./lib/sse";
import {
  isCurrentAudit,
  resolveInitialState,
  slotPath,
  type WorkbenchInitialState,
} from "./lib/workbenchRouting";
import Rebuttal from "./Rebuttal";
import Review from "./Review";

export { resolveInitialState, type WorkbenchInitialState };

function App({ initialOverride }: { initialOverride?: WorkbenchInitialState } = {}) {
  const routeDefaults =
    typeof window !== "undefined"
      ? resolveInitialState(window.location.pathname, window.location.search)
      : { view: "write" as const };
  const init = { ...routeDefaults, ...initialOverride };
  const legacySectionId = typeof window !== "undefined" ? slotPath(window.location.pathname) : null;

  const [workspace, setWorkspace] = useState<WorkspaceSnapshot | null>(null);
  const [sections, setSections] = useState<SlotRow[]>([]);
  const [auditsBySection, setAuditsBySection] = useState<Record<string, AuditRound[]> | null>(null);
  const [signedCitations, setSignedCitations] = useState<{ auditId: string; keys: string[] } | null>(null);
  const [busy, setBusy] = useState(true);
  const [loadError, setLoadError] = useState<ApiError | null>(null);

  const [pendingAttachment, setPendingAttachment] = useState<{
    kind: "figure" | "metric" | "ref";
    id: string;
    seq: number;
  } | null>(null);
  const [activeView, setActiveView] = useState<WorkbenchView>(init.view ?? "write");
  const [leftOpen, setLeftOpen] = useState<boolean>(init.leftOpen ?? isSidebarDocked());
  const [leftTab, setLeftTab] = useState<LeftSidebarTab>(init.leftTab ?? "outline");
  const [rightMode, setRightMode] = useState<RightInspectorMode>(init.rightMode ?? "collapsed");
  const [lastOpenRightMode, setLastOpenRightMode] = useState<"dock" | "float">("dock");
  const [rightTab, setRightTab] = useState<RightInspectorTab>(init.rightTab ?? "evidence");
  const [evidenceTarget, setEvidenceTarget] = useState<EvidenceTarget>(
    init.evidenceTarget ?? { kind: "section" },
  );
  const [selectedSectionId, setSelectedSectionId] = useState<string | null>(
    init.selectedSectionId ?? null,
  );
  const [scrollSectionId, setScrollSectionId] = useState<string | null>(legacySectionId);
  const [prefillPrompt, setPrefillPrompt] = useState("");

  const [settingsOpen, setSettingsOpen] = useState(Boolean(init.settingsOpen));
  const [settingsTab, setSettingsTab] = useState<SettingsTab>(init.settingsTab ?? "typography");
  const [wordModalOpen, setWordModalOpen] = useState(false);
  const [latexModalOpen, setLatexModalOpen] = useState(Boolean(init.latexModalOpen));
  const [healthMode, setHealthMode] = useState<string>("workbench");
  const [demoBusy, setDemoBusy] = useState(false);
  const [rebuttalRefreshSeq, setRebuttalRefreshSeq] = useState(0);
  const [reviewTaskFilter, setReviewTaskFilter] = useState<string | null>(null);
  const [wordReviewRefresh, setWordReviewRefresh] = useState(0);
  const [selectedWordProposal, setSelectedWordProposal] = useState<string | null>(null);

  const [pendingCrossRestore, setPendingCrossRestore] = useState<{
    draftId: string;
    filePath: string;
    resolve: (ok: boolean) => void;
  } | null>(null);
  const [taskPreviewDialog, setTaskPreviewDialog] = useState<{
    session: TaskPreviewSession;
    resolve: (submitted: boolean) => void;
  } | null>(null);

  const configEpoch = useRef(0);
  const approvedReceiver = useRef<SendConfirmation | null>(null);
  const clearApprovedReceiver = useCallback(() => {
    approvedReceiver.current = null;
  }, []);
  const pendingWrite = useRef<Promise<unknown>>(Promise.resolve());
  const configBlocked = useRef(false);
  const requireConfig = useCallback((epoch = configEpoch.current) => {
    if (configBlocked.current || epoch !== configEpoch.current) {
      throw new Error("引擎配置正在更新或未能生效，请在设置中刷新后重新预览。");
    }
  }, []);
  const confirmDispatch = useCallback<ConfirmDispatch>((path, body, send, tables) => {
    return new Promise((resolve) => {
      if (configBlocked.current) {
        throw new Error("请在设置中刷新引擎配置后重新预览。");
      }
      const epoch = configEpoch.current;
      const cancel = () => resolve(null);
      setTaskPreviewDialog({
        resolve: cancel,
        session: {
          mode: "create",
          input: { skill: "custom", metric_table_ids: tables },
          forget: clearApprovedReceiver,
          dispatch: {
            path, body,
            submit: async (options) => {
              requireConfig(epoch);
              const result = await send(options);
              resolve(result);
              setTaskPreviewDialog((cur) => cur?.resolve === cancel ? null : cur);
            },
          },
          onCompleted: () => {},
        },
      });
    });
  }, [clearApprovedReceiver, requireConfig]);
  const attachSeqRef = useRef(0);
  const auditEvidenceScopeSeqRef = useRef(0);
  const loadM2DataRef = useRef<
    (
      requestedFilePath?: string | null,
      options?: { forceReplaceEditor?: boolean; coalesceMs?: number },
    ) => Promise<SnapshotCursor[]>
  >(async () => []);
  const setDiffErrorRef = useRef<(err: ApiError | null) => void>(() => {});
  const clearAnnotationDraftRef = useRef<() => void>(() => {});

  const handleSectionSelectionSync = useCallback(
    (docSecs: DocumentSnapshot["sections"], resolvedFilePath: string | null) => {
      setSelectedSectionId((current) => {
        if (resolvedFilePath) {
          if (
            current &&
            docSecs.some(
              (sec) => sec.section_id === current && sec.file_path === resolvedFilePath,
            )
          ) {
            return current;
          }
          return docSecs.find((sec) => sec.file_path === resolvedFilePath)?.section_id ?? null;
        }
        if (current && docSecs.some((sec) => sec.section_id === current)) {
          return current;
        }
        return docSecs[0]?.section_id ?? current;
      });
    },
    [],
  );

  const {
    docState,
    useDiskVersion,
    failDocumentLoad,
    refreshFilePathRef,
    activeFilePath,
    editorMarkdown,
    editorDocKey,
    saveStatus,
    saveError,
    conflictDocSha256,
    conflictSnapshot,
    loadFailure,
    recoveryDrafts,
    recoveryError,
    restoreDraft,
    discardDraft,
    editorSelection,
    setEditorSelection,
    historyCommits,
    isDirtyRef,
    latestMarkdownRef,
    activeFilePathRef,
    docSha256Ref,
    docSourceModeRef,
    loadHistory,
    applyServerDocument,
    flushSave,
    handleChangeMarkdown,
    handleForceOverwrite,
  } = useDocumentEditor({ onSectionSelectionSync: handleSectionSelectionSync });
  const [showWritingSelection, setShowWritingSelection] = useState(true);

  const { sseRef, resourceWatermarks, acceptSnapshot } = useWatermarkGuard();

  const handleRightModeChange = useCallback((next: RightInspectorMode) => {
    if (next !== "collapsed") {
      setLastOpenRightMode(next);
    }
    setRightMode(next);
  }, []);

  const handleToggleRight = useCallback(() => {
    setRightMode((prev) => (prev === "collapsed" ? lastOpenRightMode : "collapsed"));
  }, [lastOpenRightMode]);

  const changeView = useCallback(
    (view: WorkbenchView) => {
      setReviewTaskFilter(null);
      setSelectedWordProposal(null);
      setActiveView((prev) => {
        if (view !== prev) {
          const path = view === "diff" ? "/review" : view === "rebuttal" ? "/rebuttal" : "/";
          if (!legacySectionId) window.history.replaceState(null, "", path);
        }
        return view;
      });
    },
    [legacySectionId],
  );

  const openRightInspector = useCallback(
    (tab: RightInspectorTab, target?: EvidenceTarget) => {
      setRightTab(tab);
      if (target) {
        setEvidenceTarget(target);
      }
      setRightMode((prev) => (prev === "collapsed" ? lastOpenRightMode : prev));
      if (!isSidebarDocked()) setLeftOpen(false);
    },
    [lastOpenRightMode],
  );

  const handleSelectFile = useCallback(
    async (filePath: string): Promise<boolean> => {
      if (filePath === activeFilePathRef.current) return true;
      if (isDirtyRef.current && (!await flushSave() || isDirtyRef.current)) return false;
      clearAnnotationDraftRef.current();
      await loadM2DataRef.current(filePath);
      return activeFilePathRef.current === filePath;
    },
    [activeFilePathRef, flushSave, isDirtyRef],
  );

  const handleRestoreCrossFileDraft = useCallback(
    (draft: (typeof recoveryDrafts)[number]): Promise<boolean> => {
      return new Promise<boolean>((resolve) => {
        if (draft.file_path === activeFilePathRef.current) {
          resolve(restoreDraft(draft));
          return;
        }
        setPendingCrossRestore({
          draftId: draft.draft_id,
          filePath: draft.file_path,
          resolve,
        });
        void handleSelectFile(draft.file_path).then((switched) => {
          if (!switched) {
            setPendingCrossRestore((prev) => {
              if (prev && prev.draftId === draft.draft_id) {
                prev.resolve(false);
                return null;
              }
              return prev;
            });
          }
        });
      });
    },
    [activeFilePathRef, handleSelectFile, restoreDraft],
  );

  useEffect(() => {
    if (!pendingCrossRestore) return;
    if (loadFailure && loadFailure.file === pendingCrossRestore.filePath) {
      pendingCrossRestore.resolve(false);
      setPendingCrossRestore(null);
      return;
    }
    if (
      activeFilePath === pendingCrossRestore.filePath &&
      docState &&
      !docState.read_only &&
      !loadFailure
    ) {
      const liveDraft = recoveryDrafts.find(
        (item) => item.draft_id === pendingCrossRestore.draftId,
      );
      const ok = liveDraft ? restoreDraft(liveDraft) : false;
      pendingCrossRestore.resolve(ok);
      setPendingCrossRestore(null);
    }
  }, [activeFilePath, docState, loadFailure, pendingCrossRestore, recoveryDrafts, restoreDraft]);

  const handleMigrateV1ToV2 = useCallback(
    async (layout: "single_file" | "by_section") => {
      await api.migrateDocument({ confirm: "MIGRATE_TO_V2", target_layout: layout });
      await loadM2DataRef.current(undefined, { forceReplaceEditor: true });
      await loadHistory();
    },
    [loadHistory],
  );

  const setDiffErrorStable = useCallback((err: ApiError | null) => {
    setDiffErrorRef.current(err);
  }, []);

  const {
    agentTasks,
    setAgentTasks,
    tasksTotal,
    tasksHasMore,
    tasksLoading,
    tasksLoadingMore,
    tasksError,
    activeInstances,
    currentInstanceId,
    taskRunnerFilter,
    taskStatusFilter,
    taskSearchQuery,
    selectedTaskId,
    taskDetailsById,
    taskLogs,
    taskTokens,
    taskSseConnected,
    dispatchedTaskIdsRef,
    taskRunnerFilterRef,
    taskStatusFilterRef,
    taskSearchQueryRef,
    selectTask,
    registerTask,
    syncTasksSnapshot,
    applyTaskSseEvent,
    handleChangeTaskFilters,
    handleClearTaskFilters,
    handleLoadMoreTasks,
    handleChangeTaskRunnerFilter,
    handleAbortTask,
    handleReplyPermission,
  } = useTaskStream({
    rightMode,
    rightTab,
    activeFilePathRef,
    loadM2DataRef,
    acceptSnapshot,
    changeView,
    setDiffError: setDiffErrorStable,
  });

  const {
    doctorPassed,
    doctorError,
    references,
    assets,
    metricsTables,
    setMetricsTables,
    metricsTablesRef,
    metricsError,
    metricsRefreshSeq,
    setMetricsRefreshSeq,
    metricDrift,
    setMetricDrift,
    syncMetricsBusy,
    figures,
    setFigures,
    figuresError,
    agentOptions,
    agentOptionsLoading,
    agentOptionsError,
    refreshAgentOptions,
    materialsLoading,
    referencesError,
    assetsError,
    trackedJobs,
    activeJobId,
    setActiveJobId,
    jobLookupBusy,
    jobLookupError,
    wordProposals,
    setWordProposals,
    loadKnownJobs,
    loadMaterials,
    handleImportMetrics,
    handlePatchedMetricsTable,
    handleSyncMetricsDiff,
    handleUploadFigures,
    handleReorderFigures,
    handleDeleteFigure,
    handleUpdateFigure,
    handleLookupJob,
  } = useMaterialsAndJobs({
    confirmDispatch,
    legacySectionId,
    docSourceModeRef,
    isDirtyRef,
    activeFilePathRef,
    acceptSnapshot,
    flushSave,
    openRightInspector,
    changeView,
    selectTask,
    setAgentTasks,
    dispatchedTaskIdsRef,
    loadM2DataRef,
  });

  const {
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
  } = useWorktreeAndAnnotations({
    confirmDispatch,
    docState,
    assets,
    isDirtyRef,
    latestMarkdownRef,
    activeFilePathRef,
    docSha256Ref,
    metricsTablesRef,
    dispatchedTaskIdsRef,
    auditScopeSeqRef: auditEvidenceScopeSeqRef,
    workspaceKey: workspace?.path ?? null,
    flushSave,
    loadM2DataRef,
    loadHistory,
    selectTask,
    setAgentTasks,
    setSelectedSectionId,
    openRightInspector,
    changeView,
    handleSelectFile: async (fp) => {
      await handleSelectFile(fp);
    },
  });

  setDiffErrorRef.current = setDiffError;
  clearAnnotationDraftRef.current = () => setAnnotationDraftTarget(null);

  const { loadM2Data } = useWorkbenchSse({
    sseRef,
    resourceWatermarks,
    acceptSnapshot,
    workspace,
    refreshFilePathRef,
    docSha256Ref,
    failDocumentLoad,
    applyServerDocument,
    taskRunnerFilterRef,
    taskStatusFilterRef,
    taskSearchQueryRef,
    syncTasksSnapshot,
    applyTaskSseEvent,
    dispatchedTaskIdsRef,
    setPendingDiffs,
    setAuditAnnotations,
    setAuditMetricCoverage,
    setReviewAnnotations,
    setMetricsTables,
    metricsTablesRef,
    setMetricDrift,
    setMetricsRefreshSeq,
    setFigures,
    setRebuttalRefreshSeq,
    setWordReviewRefresh,
    setWordProposals,
    setHealthMode,
    loadHistory,
    changeView,
  });
  loadM2DataRef.current = loadM2Data;

  const loadWorkspace = useCallback(async () => {
    setBusy(true);
    setLoadError(null);
    setAuditsBySection(null);
    try {
      const [workspacePayload, slotsPayload] = await Promise.all([
        api.workspace(),
        api.slots(),
      ]);
      const loadedSections = slotsPayload.slots;
      if (legacySectionId) {
        const detailIndex = loadedSections.findIndex((section) => section.slot_id === legacySectionId);
        if (detailIndex !== -1) {
          const detail = await api.slot(legacySectionId);
          loadedSections[detailIndex] = detail.slot;
        }
      }
      setWorkspace(workspacePayload);
      setSections(loadedSections);
      setSelectedSectionId((current) => {
        if (current && slotsPayload.slots.some((item) => item.slot_id === current)) {
          return current;
        }
        return legacySectionId ?? slotsPayload.slots[0]?.slot_id ?? null;
      });
      // Agent/model discovery is independent of snapshot/diff loading; start it
      // immediately so a large history of pending diffs cannot starve the picker.
      void refreshAgentOptions();
      if (workspacePayload.initialized && workspacePayload.document_available !== false) {
        await loadM2Data(activeFilePathRef.current);
      }
      if (typeof api.health === "function") {
        void api
          .health()
          .then((h) => {
            if (h?.mode) setHealthMode(h.mode);
          })
          .catch(() => {});
      }
      if (workspacePayload.document_available !== false) {
        void loadMaterials(docSourceModeRef.current, { skipAgentOptions: true });
      }
      void loadKnownJobs(loadedSections);
      const snapshots = await Promise.allSettled(
        loadedSections.map(async (section) => {
          const result = await api.audits(section.slot_id);
          return [
            section.slot_id,
            result.audits.filter((round) => isCurrentAudit(round, section.content_hash)),
          ] as const;
        }),
      );
      if (snapshots.every((snapshot) => snapshot.status === "fulfilled")) {
        setAuditsBySection(
          Object.fromEntries(
            snapshots.flatMap((snapshot) =>
              snapshot.status === "fulfilled" ? [snapshot.value] : [],
            ),
          ),
        );
      }
    } catch (cause) {
      setLoadError(toApiError(cause));
    } finally {
      setBusy(false);
    }
  }, [activeFilePathRef, docSourceModeRef, legacySectionId, loadKnownJobs, loadM2Data, loadMaterials, refreshAgentOptions]);

  useEffect(() => {
    void loadWorkspace();
  }, [loadWorkspace]);

  // 全局快捷键：Cmd/Ctrl + \ 收放左栏，Cmd/Ctrl + J 呼出/收起右栏
  useEffect(() => {
    const onKeyDown = (event: KeyboardEvent) => {
      if (!(event.ctrlKey || event.metaKey) || event.altKey) return;
      if (event.key === "\\") {
        event.preventDefault();
        setLeftOpen((prev) => !prev);
      } else if (event.key.toLowerCase() === "j") {
        event.preventDefault();
        setRightMode((prev) => (prev === "collapsed" ? lastOpenRightMode : "collapsed"));
      }
    };
    window.addEventListener("keydown", onKeyDown);
    return () => window.removeEventListener("keydown", onKeyDown);
  }, [lastOpenRightMode]);

  const handleInsertFigure = useCallback(
    (figKey: string) => {
      if (
        !docState ||
        docState.source_mode !== "v2_manuscript" ||
        docState.read_only ||
        !activeFilePathRef.current
      ) {
        return;
      }
      const current = latestMarkdownRef.current;
      const token = `[Fig:${figKey}]`;
      const activeSec =
        docState.sections.find(
          (sec) =>
            sec.section_id === selectedSectionId &&
            (!activeFilePathRef.current || sec.file_path === activeFilePathRef.current),
        ) ?? null;

      let nextMarkdown: string;
      if (activeSec && activeSec.end_line >= 1) {
        const lines = current.replace(/\r\n/g, "\n").split("\n");
        const insertAt = Math.min(lines.length, activeSec.end_line);
        lines.splice(insertAt, 0, "", token);
        nextMarkdown = lines.join("\n");
      } else {
        const trimmed = current.replace(/\s+$/, "");
        nextMarkdown = trimmed ? `${trimmed}\n\n${token}\n` : `${token}\n`;
      }
      changeView("write");
      handleChangeMarkdown(nextMarkdown);
    },
    [activeFilePathRef, changeView, docState, handleChangeMarkdown, latestMarkdownRef, selectedSectionId],
  );

  const handleAttachChip = useCallback(
    (kind: "figure" | "metric" | "ref", id: string) => {
      attachSeqRef.current += 1;
      setPendingAttachment({ kind, id, seq: attachSeqRef.current });
      openRightInspector("ai");
    },
    [openRightInspector],
  );

  const handleSelectionPolish = useCallback(
    (selection: EditorSelectionInfo) => {
      setPrefillPrompt(`/custom 学术润色此句并保持专业术语准确：${selection.text}`);
      openRightInspector("ai");
    },
    [openRightInspector],
  );

  const handleSelectSection = useCallback(
    async (sectionId: string, filePath?: string) => {
      if (filePath && filePath !== activeFilePathRef.current && docState?.files.includes(filePath)) {
        const switched = await handleSelectFile(filePath);
        if (!switched) return;
      }
      setSelectedSectionId(sectionId);
      setScrollSectionId(sectionId);
    },
    [activeFilePathRef, docState?.files, handleSelectFile],
  );

  useEffect(() => {
    if (activeView !== "write" || !scrollSectionId) return;
    const anchorEl =
      document.querySelector(`[data-pf-sec="${CSS.escape(scrollSectionId)}"]`) ??
      document.getElementById(`paper-section-${scrollSectionId}`);
    if (!anchorEl) return;
    anchorEl.scrollIntoView?.({ block: "nearest" });
    setScrollSectionId(null);
  }, [activeView, editorDocKey, scrollSectionId, sections]);

  const handleInspectSection = useCallback(
    (sectionId: string, tab: RightInspectorTab) => {
      setSelectedSectionId(sectionId);
      openRightInspector(tab, tab === "evidence" ? { kind: "section" } : undefined);
    },
    [openRightInspector],
  );

  function focusNewDocument() {
    requestAnimationFrame(() => {
      if (document.activeElement === document.body) {
        document.querySelector<HTMLElement>('.ProseMirror[contenteditable="true"]')?.focus();
      }
    });
  }

  const handleBootstrapDemo = useCallback(
    async (force = false) => {
      setDemoBusy(true);
      setLoadError(null);
      try {
        await api.bootstrapDemo(force);
        setHealthMode("demo");
        await loadWorkspace();
        focusNewDocument();
      } catch (cause) {
        setLoadError(toApiError(cause));
      } finally {
        setDemoBusy(false);
      }
    },
    [loadWorkspace],
  );

  const handleCreateBlankPaper = useCallback(
    async (title?: string) => {
      setDemoBusy(true);
      try {
        await api.createBlankPaper(title);
        setHealthMode("workbench");
        await loadWorkspace();
        focusNewDocument();
      } finally {
        setDemoBusy(false);
      }
    },
    [loadWorkspace],
  );

  const handleImportMarkdown = useCallback(
    async (filename: string, content: string) => {
      setDemoBusy(true);
      try {
        await api.importMarkdown(filename, content);
        setHealthMode("workbench");
        await loadWorkspace();
        focusNewDocument();
      } finally {
        setDemoBusy(false);
      }
    },
    [loadWorkspace],
  );

  const handleOpenExisting = useCallback(async () => {
    setDemoBusy(true);
    try {
      const desktop = window.paperflowWorkbench;
      if (desktop?.chooseWorkspace) {
        await desktop.chooseWorkspace();
        return;
      }
      await loadWorkspace();
    } finally {
      setDemoBusy(false);
    }
  }, [loadWorkspace]);

  const requestCreateTaskWithPreview = useCallback(
    async (req: {
      composer?: boolean;
      inspect?: boolean;
      skill: AgentSkill;
      instruction: string;
      scope: AgentTaskScope;
      refKeys: string[];
      metricTableIds: string[];
      figureKeys?: string[];
      runner?: AgentRunnerKind;
      model?: string | null;
    }): Promise<boolean> => {
      const epoch = configEpoch.current;
      if (isDirtyRef.current && (!(await flushSave()) || isDirtyRef.current)) {
        throw new Error("请先保存当前文稿，再生成候选修改。");
      }
      requireConfig(epoch);
      const input: TaskInput = {
        skill: req.skill,
        instruction: req.instruction,
        scope: req.scope.selection ? {
          ...req.scope,
          selection: { ...req.scope.selection, doc_sha256: docSha256Ref.current },
        } : req.scope,
        runner: req.runner,
        model: req.model,
        ref_keys: req.refKeys,
        metric_table_ids: req.metricTableIds,
      };
      const compact = !!req.composer && !req.inspect &&
        (req.skill === "draft-section" || req.skill === "polish");
      if (compact && approvedReceiver.current && req.model &&
          (req.scope.selection || req.scope.section_id) &&
          !req.scope.materials?.include_context && !req.scope.annotation_ids?.length &&
          !req.refKeys.length && !req.metricTableIds.length && !req.figureKeys?.length) {
        const preview = await api.previewTask(input);
        requireConfig(epoch);
        if (!isDirtyRef.current && preview.doc_sha256 === docSha256Ref.current &&
            !preview.reanchored && !preview.automatic.length && !preview.omitted.length &&
            !preview.references.length && !preview.tables.length && !preview.figures.length &&
            preview.runner === req.runner && preview.model === req.model &&
            withinConfirmation(approvedReceiver.current, preview)) {
          try {
            const result = await api.createTask({ ...input, preview_sha256: preview.preview_sha256 });
            registerTask(result.task);
            return true;
          } catch (error) {
            if (toApiError(error).code !== "ERR_TASK_PREVIEW_CHANGED") throw error;
            clearApprovedReceiver();
            throw new ApiError("ERR_TASK_PREVIEW_CHANGED", "资料或接收方已变化，已停止发送。",
              "请重新查看实际发送内容并确认。", 409);
          }
        }
      }
      return new Promise<boolean>((resolve) => {
        setTaskPreviewDialog({
          resolve,
          session: {
            mode: "create",
            compact,
            remember: req.composer ? (value) => { approvedReceiver.current = value; } : undefined,
            forget: clearApprovedReceiver,
            input,
            onCompleted: (task) => {
              registerTask(task);
              resolve(true);
              setTaskPreviewDialog((cur) => (cur?.resolve === resolve ? null : cur));
            },
          },
        });
      });
    },
    [clearApprovedReceiver, docSha256Ref, flushSave, isDirtyRef, registerTask, requireConfig],
  );

  const requestRetryTaskWithPreview = useCallback(
    async (taskId: string, body: TaskRetryRequest): Promise<void> => {
      const epoch = configEpoch.current;
      if (isDirtyRef.current && (!(await flushSave()) || isDirtyRef.current)) {
        throw new Error("请先保存当前文稿，再重新定位并重试任务。");
      }
      const original = agentTasks.find((item) => item.task_id === taskId) ?? (await api.task(taskId)).task;
      requireConfig(epoch);
      const prior = original.scope.selection;
      if (prior && (!prior.selected_text || !prior.doc_sha256) && !body.selection?.selected_text) {
        throw new ApiError(
          "ERR_SELECTION_RELOCATE_REQUIRED",
          "旧任务缺少选区原文或文稿版本，请重新划选。",
          "请选择当前文稿中的目标文字，然后按当前新选区重试。",
          409,
        );
      }
      const nextRunner = body.runner ?? original.runner;
      const nextModel =
        body.model !== undefined
          ? body.model
          : nextRunner === original.runner
            ? original.model
            : null;
      const nextScope =
        body.file_path !== undefined || body.selection !== undefined
          ? {
              ...original.scope,
              ...(body.file_path !== undefined ? { file_path: body.file_path } : {}),
              ...(body.selection ? {
                selection: { ...body.selection, doc_sha256: docSha256Ref.current },
                section_id: null,
              } : {}),
            }
          : original.scope;
      const input: TaskInput = {
        skill: original.skill,
        instruction: body.instruction ?? original.instruction,
        scope: {
          ...nextScope,
          effort: body.effort !== undefined ? body.effort :
            nextRunner === original.runner && nextModel === original.model ? original.scope.effort : null,
        },
        runner: nextRunner,
        model: nextModel,
        ref_keys: original.ref_keys,
        metric_table_ids: original.metric_table_ids,
      };
      await new Promise<boolean>((resolve, reject) => {
        setTaskPreviewDialog({
          resolve,
          session: {
            mode: "retry",
            forget: clearApprovedReceiver,
            onReselect: (error) => {
              setTaskPreviewDialog((cur) => cur?.resolve === resolve ? null : cur);
              changeView("write");
              const path = original.scope.file_path;
              if (path && docState?.files.includes(path) && path !== activeFilePathRef.current) {
                void handleSelectFile(path);
              }
              reject(error);
            },
            taskId,
            input,
            onCompleted: (task) => {
              registerTask(task);
              resolve(true);
              setTaskPreviewDialog((cur) => (cur?.resolve === resolve ? null : cur));
            },
          },
        });
      });
    },
    [activeFilePathRef, agentTasks, changeView, clearApprovedReceiver, docSha256Ref, docState, flushSave, handleSelectFile, isDirtyRef, registerTask, requireConfig],
  );

  const prepareDocumentForExport = useCallback(async () => {
    if (loadFailure) {
      return {
        ready: false,
        docSha256: null,
        reason: loadFailure.error.message || "主稿加载失败，无法确认当前导出版本。",
      };
    }
    if (conflictDocSha256 || saveStatus === "conflict") {
      return {
        ready: false,
        docSha256: null,
        reason: "存在未解决的磁盘版本冲突，请先选择保留本地修改还是采用磁盘最新版本。",
        conflictDiskSha256: conflictDocSha256,
      };
    }
    if (isDirtyRef.current || saveStatus === "dirty" || saveStatus === "saving" || saveError) {
      const ok = await flushSave();
      if (!ok || isDirtyRef.current) {
        return {
          ready: false,
          docSha256: null,
          reason:
            saveError?.message ||
            "当前最新改动尚未保存成功，已阻止导出旧版本，请重试保存或处理版本冲突。",
          conflictDiskSha256: conflictDocSha256,
          saveFailed: true,
        };
      }
    }
    return {
      ready: true,
      docSha256: docSha256Ref.current ?? docState?.doc_sha256 ?? null,
    };
  }, [
    conflictDocSha256,
    docSha256Ref,
    docState?.doc_sha256,
    flushSave,
    isDirtyRef,
    loadFailure,
    saveError,
    saveStatus,
  ]);

  const refreshDocumentForExport = useCallback(async (): Promise<string | null> => {
    await loadWorkspace();
    return docSha256Ref.current ?? null;
  }, [docSha256Ref, loadWorkspace]);

  const handleDraftRebuttalWithAi = useCallback(
    async (item: RebuttalItem, targetSec: DocumentSection | null) => {
      const scope: AgentTaskScope = {
        file_path: targetSec?.file_path ?? null,
        section_id: targetSec?.section_id ?? null,
        rebuttal_round_id: item.round_id,
        rebuttal_item_id: item.item_id,
        rebuttal_mode: "item",
        rebuttal_expected_version: item.version,
      };
      openRightInspector("ai");
      const created = await requestCreateTaskWithPreview({
        skill: "rebuttal-draft",
        instruction: `Draft an evidence-grounded point-by-point reply for ${item.reviewer} #${item.order}: ${item.comment}`,
        scope,
        refKeys: [],
        metricTableIds: [],
      });
      if (created) {
        setRebuttalRefreshSeq((n) => n + 1);
      }
    },
    [openRightInspector, requestCreateTaskWithPreview],
  );

  const selectedIndex = sections.findIndex((item) => item.slot_id === selectedSectionId);
  const selectedSection = selectedIndex >= 0 ? sections[selectedIndex] : null;
  const docSections: DocumentSection[] = docState?.sections ?? [];
  const activeFileDocSections = activeFilePath
    ? docSections.filter((sec) => sec.file_path === activeFilePath)
    : docSections;
  const selectedDocSection =
    activeFileDocSections.find((sec) => sec.section_id === selectedSectionId) ??
    activeFileDocSections[0] ??
    null;
  const activeAgentTask =
    selectedTaskId !== null
      ? agentTasks.find((task) => task.task_id === selectedTaskId) ?? taskDetailsById[selectedTaskId]?.task ?? null
      : null;

  const selectedAudit = selectedSectionId
    ? auditsBySection?.[selectedSectionId]?.find((round) => round.total_cards > 0)
    : null;
  useEffect(() => {
    if (!selectedSectionId || !selectedAudit) return;
    let active = true;
    void api
      .auditCards(selectedSectionId, selectedAudit.audit_id)
      .then((result) => {
        if (!active || !isCurrentAudit(result.audit, result.current_content_hash)) return;
        setSignedCitations({
          auditId: selectedAudit.audit_id,
          keys: result.cards.flatMap((card) =>
            card.quote_match?.verified ? [card.quote_match.cite_key] : [],
          ),
        });
      })
      .catch(() => {
        if (active) setSignedCitations(null);
      });
    return () => {
      active = false;
    };
  }, [selectedAudit, selectedSectionId]);

  const currentAuditAnnotations = saveStatus === "saved" ? auditAnnotations.filter(
    (item) => item.doc_sha256 === docState?.doc_sha256,
  ) : [];
  const auditCounts: AuditCounts = { verified: 0, warning: 0, mismatch: 0, risk: 0 };
  for (const item of currentAuditAnnotations) auditCounts[item.status] += 1;

  const verifiedSections = auditsBySection
    ? Object.values(auditsBySection).filter((rounds) =>
        rounds.some((round) => round.status === "passed"),
      ).length
    : null;

  const m2PendingHunkCount = pendingDiffs.reduce(
    (sum, diff) => sum + diff.hunks.filter((hunk) => hunk.status === "pending").length,
    0,
  );
  const wordPendingDiffCount = wordProposals?.filter((item) => item.status === "pending").length ?? null;
  const pendingDiffCount =
    docState?.source_mode === "v2_manuscript"
      ? m2PendingHunkCount + (wordPendingDiffCount ?? 0)
      : wordPendingDiffCount;

  const openCitation = useCallback(
    async (citeKey: string, sectionId: string) => {
      setSelectedSectionId(sectionId);
      const section = sections.find((row) => row.slot_id === sectionId);
      const target = { kind: "pdf", citeKey, page: 1 } as const;
      openRightInspector("evidence", target);
      const round = auditsBySection?.[sectionId]?.find((candidate) => candidate.total_cards > 0);
      if (!round || !section) return;
      try {
        const result = await api.auditCards(sectionId, round.audit_id);
        if (
          result.current_content_hash !== section.content_hash ||
          !isCurrentAudit(result.audit, section.content_hash)
        ) {
          return;
        }
        const quotes = result.cards.flatMap((card) =>
          card.quote_match?.verified && card.quote_match.cite_key === citeKey
            ? [card.quote_match]
            : [],
        );
        if (quotes.length !== 1) return;
        const [quote] = quotes;
        setEvidenceTarget((current) =>
          current === target
            ? {
                ...target,
                page: quote.physical_page,
                excerpt: quote.matched_pdf_excerpt,
                excerptSha256: quote.pdf_sha256,
              }
            : current,
        );
      } catch {
        // The general PDF browser remains available when evidence could not be read.
      }
    },
    [auditsBySection, openRightInspector, sections],
  );

  return (
    <DispatchContext.Provider value={confirmDispatch}>
    <div className="flex h-dvh w-screen overflow-hidden bg-desk text-fg">
      <a
        href="#workbench-main"
        className="sr-only focus:not-sr-only focus:fixed focus:top-2 focus:left-2 focus:z-50 focus:rounded-md focus:border focus:border-accent focus:bg-surface focus:px-3 focus:py-1.5 focus:text-xs"
      >
        跳到工作区正文
      </a>

      {/* 1. 左栏：260px 独立全高侧边栏 */}
      <LeftSidebar
        open={leftOpen}
        onClose={() => setLeftOpen(false)}
        tab={leftTab}
        onChangeTab={setLeftTab}
        workspace={workspace}
        engineReady={doctorPassed}
        doctorError={doctorError}
        agentOptions={agentOptions}
        agentOptionsLoading={agentOptionsLoading}
        agentOptionsError={agentOptionsError}
        docSections={docSections}
        activeFilePath={activeFilePath}
        loadFailureFile={loadFailure?.file ?? null}
        auditAnnotations={currentAuditAnnotations}
        sections={sections}
        selectedSectionId={selectedSectionId}
        onSelectSection={(sectionId, filePath) => {
          changeView("write");
          void handleSelectSection(sectionId, filePath);
        }}
        onInspectSection={(sectionId, tab) => {
          changeView("write");
          handleInspectSection(sectionId, tab);
        }}
        references={references}
        signedCitationKeys={
          signedCitations?.auditId === selectedAudit?.audit_id ? signedCitations?.keys ?? [] : []
        }
        assets={assets}
        metricsTables={metricsTables}
        metricsError={metricsError}
        onOpenMetricsTable={(tableId) => {
          openRightInspector("evidence", { kind: "metrics", tableId });
        }}
        onImportMetrics={handleImportMetrics}
        onAttachMetricTable={(tableId) => handleAttachChip("metric", tableId)}
        figures={figures}
        figuresError={figuresError}
        onOpenFigure={(figKey) => {
          openRightInspector("evidence", { kind: "figure", figKey });
        }}
        onUploadFigures={handleUploadFigures}
        onReorderFigures={handleReorderFigures}
        onDeleteFigure={handleDeleteFigure}
        onAttachFigure={(figKey) => handleAttachChip("figure", figKey)}
        onInsertFigure={handleInsertFigure}
        materialsLoading={materialsLoading}
        referencesError={referencesError}
        assetsError={assetsError}
        onRetryMaterials={() => void loadMaterials()}
        onOpenSearch={() => {
          if (!isSidebarDocked()) setLeftOpen(false);
          setSettingsTab("search");
          setSettingsOpen(true);
        }}
        onOpenSearchResult={(citeKey, page, excerpt, pdfSha256) => {
          openRightInspector("evidence", {
            kind: "pdf",
            citeKey,
            page,
            excerpt: excerpt ?? null,
            excerptSha256: pdfSha256,
            autoRender: true,
          });
        }}
        isV1Legacy={docState?.source_mode === "v1_readonly_compat"}
        agentTasks={agentTasks}
        tasksTotal={tasksTotal}
        tasksHasMore={tasksHasMore}
        tasksLoading={tasksLoading}
        tasksLoadingMore={tasksLoadingMore}
        tasksError={tasksError}
        activeInstances={activeInstances}
        currentInstanceId={currentInstanceId}
        selectedTaskId={selectedTaskId}
        taskRunnerFilter={taskRunnerFilter}
        taskStatusFilter={taskStatusFilter}
        taskSearchQuery={taskSearchQuery}
        onChangeTaskRunnerFilter={(runner) => void handleChangeTaskRunnerFilter(runner)}
        onChangeTaskStatusFilter={(status) => void handleChangeTaskFilters({ status })}
        onChangeTaskSearchQuery={(q) => void handleChangeTaskFilters({ q })}
        onClearTaskFilters={() => void handleClearTaskFilters()}
        onLoadMoreTasks={() => void handleLoadMoreTasks()}
        onRetryLoadTasks={() => void handleChangeTaskFilters({})}
        onSelectAgentTask={(tid) => {
          selectTask(tid);
          openRightInspector("ai");
        }}
        onAbortAgentTask={handleAbortTask}
        onOpenDiffForTask={() => {
          changeView("diff");
        }}
        trackedJobs={trackedJobs}
        activeJobId={activeJobId}
        onOpenReference={(citeKey) => {
          openRightInspector("evidence", { kind: "pdf", citeKey, page: 1 });
        }}
        onOpenAsset={(assetId) => {
          openRightInspector("evidence", { kind: "csv", assetId });
        }}
        onOpenFigureEmpty={() => {
          openRightInspector("evidence", { kind: "figure" });
        }}
        onOpenJob={(entry) => {
          setActiveJobId(entry.job.job_id);
          if (entry.sectionId) {
            setSelectedSectionId(entry.sectionId);
          }
        }}
        onLookupJob={handleLookupJob}
        jobLookupError={jobLookupError}
        jobLookupBusy={jobLookupBusy}
        onOpenSettings={() => {
          setSettingsTab("typography");
          setSettingsOpen(true);
        }}
        onOpenAgentSettings={() => {
          setSettingsTab("agent");
          setSettingsOpen(true);
        }}
        onOpenLibrarySettings={() => {
          setSettingsTab("library");
          setSettingsOpen(true);
        }}
      />

      {/* 2. 中栏：44px 顶栏 + 连续白纸画布 / 次级视图 */}
      <div className="flex min-w-0 flex-1 flex-col overflow-hidden">
        <TopBar
          paperTitle={workspace?.name ?? "未命名论文"}
          activeView={activeView}
          onChangeView={changeView}
          pendingDiffCount={pendingDiffCount}
          leftOpen={leftOpen}
          onToggleLeft={() => setLeftOpen((prev) => !prev)}
          rightOpen={rightMode !== "collapsed"}
          onToggleRight={handleToggleRight}
          onOpenWordModal={() => setWordModalOpen(true)}
          onOpenLatexModal={() => setLatexModalOpen(true)}
        />

        <main id="workbench-main" className="flex min-h-0 flex-1 flex-col overflow-hidden">
          {activeView === "write" ? (
            <DocumentCanvas
              workspace={workspace}
              docState={docState}
              activeFilePath={activeFilePath}
              editorMarkdown={editorMarkdown}
              editorDocKey={editorDocKey}
              saveStatus={saveStatus}
              saveError={saveError}
              conflictDocSha256={conflictDocSha256}
              conflictSnapshot={conflictSnapshot}
              loadFailure={loadFailure}
              recoveryDrafts={recoveryDrafts}
              recoveryError={recoveryError}
              pendingDiffs={pendingDiffs}
              wordProposals={wordProposals ?? []}
              onOpenWordProposal={(id) => {
                changeView("diff");
                setSelectedWordProposal(id);
              }}
              diffBusy={diffBusy}
              acceptTarget={acceptTarget}
              diffError={diffError}
              historyCommits={historyCommits}
              onSelectFile={(fp) => void handleSelectFile(fp)}
              onChangeMarkdown={handleChangeMarkdown}
              onSaveNow={() => void flushSave()}
              onReloadLatest={() => useDiskVersion()}
              onRefreshConflict={async () => {
                await loadM2DataRef.current(activeFilePathRef.current ?? refreshFilePathRef.current);
              }}
              onForceOverwrite={(sha) => handleForceOverwrite(sha)}
              onRetryLoadFailure={async () => {
                await loadM2DataRef.current(loadFailure?.file ?? refreshFilePathRef.current, {
                  forceReplaceEditor: true,
                });
              }}
              onRestoreDraft={restoreDraft}
              onRestoreCrossFileDraft={handleRestoreCrossFileDraft}
              onDiscardDraft={discardDraft}
              onMigrateV1ToV2={handleMigrateV1ToV2}
              onSelectionChange={setEditorSelection}
              editorSelection={showWritingSelection ? editorSelection : null}
              inspectorMode={rightMode}
              auditAnnotations={currentAuditAnnotations}
              auditCounts={auditCounts}
              onOpenAuditEvidence={() => {
                auditEvidenceScopeSeqRef.current += 1;
                openRightInspector("evidence", {
                  kind: "section",
                  scope: "all",
                  scopeSeq: auditEvidenceScopeSeqRef.current,
                });
              }}
              reviewAnnotations={reviewAnnotations}
              healthMode={healthMode}
              demoBusy={demoBusy}
              onBootstrapDemo={handleBootstrapDemo}
              onCreateBlankPaper={handleCreateBlankPaper}
              onImportMarkdown={handleImportMarkdown}
              onOpenExisting={handleOpenExisting}
              focusedAnnotationId={focusedAnnotationId}
              focusAnnotationSeq={focusAnnotationSeq}
              onOpenAnnotationComposer={handleOpenAnnotationComposer}
              onFocusAnnotation={handleFocusAnnotationById}
              onSelectionPolish={handleSelectionPolish}
              onRunAudit={handleRunAudit}
              onRetryAudit={handleRetryAudit}
              auditNotice={auditNotice}
              onDismissAuditError={clearAuditNotice}
              onOpenAuditAnnotation={handleOpenAuditAnnotation}
              onAcceptHunk={handleAcceptHunk}
              onRejectHunk={handleRejectHunk}
              onCommentHunk={handleCommentHunk}
              onUndoCommit={handleUndoCommit}
              onLoadHistory={loadHistory}
              figures={figures}
              onOpenFigure={(figKey) => {
                openRightInspector("evidence", { kind: "figure", figKey });
              }}
              metricDrift={metricDrift}
              syncMetricsBusy={syncMetricsBusy}
              onSyncMetricsDiff={handleSyncMetricsDiff}
              onDismissMetricDrift={() => setMetricDrift(null)}
              sections={sections}
              verifiedSections={verifiedSections}
              selectedSectionId={selectedSectionId}
              loading={busy}
              loadError={loadError}
              onSelectSection={(id) => void handleSelectSection(id)}
              onInspectSection={handleInspectSection}
              onClickCitation={(citeKey, sectionId) => void openCitation(citeKey, sectionId)}
              onRefresh={() => void loadWorkspace()}
              onOpenSettings={() => {
                setSettingsTab("typography");
                setSettingsOpen(true);
              }}
            />
          ) : null}

          {activeView === "diff" ? (
            <div className="min-h-0 flex-1 overflow-y-auto bg-desk">
              {reviewTaskFilter ? (
                <button type="button" className="p-3 text-sm text-accent" onClick={() => setReviewTaskFilter(null)}>
                  查看全部候选修订
                </button>
              ) : null}
              <Review
                onProposalsChanged={loadWorkspace}
                refreshSeq={wordReviewRefresh}
                demoMode={healthMode === "demo"}
                initialSelection={reviewTaskFilter ?? selectedWordProposal}
                sections={sections}
                docSections={docState?.sections ?? []}
                docSha256={docState?.doc_sha256 ?? null}
                saveError={saveError}
                conflictDocSha256={conflictDocSha256}
                onPrepareExport={prepareDocumentForExport}
                onForceOverwriteSave={handleForceOverwrite}
                onUseDiskVersion={useDiskVersion}
                onRefreshDocument={refreshDocumentForExport}
                onFiguresChanged={() => loadMaterials()}
                pendingDiffs={reviewTaskFilter ? pendingDiffs.filter((diff) => diff.task_id === reviewTaskFilter) : pendingDiffs}
                historyCommits={historyCommits}
                diffBusy={diffBusy}
                diffError={diffError}
                onAcceptAll={(tid) => handleAcceptHunk(tid)}
                onRejectAll={(tid) => handleRejectHunk(tid)}
                onAcceptHunk={handleAcceptHunk}
                onRejectHunk={handleRejectHunk}
                onCommentHunk={handleCommentHunk}
                onUndoCommit={handleUndoCommit}
              />
            </div>
          ) : null}

          {activeView === "rebuttal" ? (
            <div className="min-h-0 flex-1 overflow-y-auto bg-desk">
              <Rebuttal
                docSections={docState?.sections ?? []}
                docSha256={docState?.doc_sha256}
                pendingDiffs={pendingDiffs}
                agentTasks={agentTasks}
                rebuttalRefreshSeq={rebuttalRefreshSeq}
                onJumpToManuscript={(filePath, secId) => {
                  changeView("write");
                  if (secId) handleSelectSection(secId, filePath);
                }}
                onOpenDiff={(taskId) => {
                  changeView("diff");
                  setReviewTaskFilter(taskId);
                }}
                onOpenEvidence={(section) => {
                  handleSelectSection(section.section_id, section.file_path);
                  openRightInspector("evidence", { kind: "section" });
                }}
                onDraftReplyWithAi={handleDraftRebuttalWithAi}
              />
            </div>
          ) : null}
        </main>
      </div>

      {/* 3. 右栏：364px 停靠 / 376px 浮动 双 Tab 检查器 */}
      <RightInspector
        workspaceKey={workspace?.path}
        mode={rightMode}
        onChangeMode={handleRightModeChange}
        tab={rightTab}
        onChangeTab={setRightTab}
        evidenceTarget={evidenceTarget}
        onChangeEvidenceTarget={setEvidenceTarget}
        docState={docState}
        activeFilePath={activeFilePath}
        selectedDocSection={selectedDocSection}
        editorSelection={editorSelection}
        onSelectionActiveChange={setShowWritingSelection}
        onClearSelection={() => setEditorSelection(null)}
        activeAgentTask={activeAgentTask}
        taskDetail={activeAgentTask ? taskDetailsById[activeAgentTask.task_id] ?? null : null}
        currentInstanceId={currentInstanceId}
        taskLogs={taskLogs}
        taskTokens={taskTokens}
        taskSseConnected={taskSseConnected}
        onCreateTask={requestCreateTaskWithPreview}
        onAbortTask={handleAbortTask}
        onRetryTask={requestRetryTaskWithPreview}
        onNewChatTask={() => selectTask(null)}
        onOpenDiffForTask={() => changeView("diff")}
        onSelectTaskById={(tid) => {
          selectTask(tid);
          openRightInspector("ai");
        }}
        onJumpToManuscript={(filePath) => {
          changeView("write");
          if (filePath && filePath !== activeFilePathRef.current) {
            void handleSelectFile(filePath);
          }
        }}
        onReplyPermission={handleReplyPermission}
        auditAnnotations={currentAuditAnnotations}
        auditMetricCoverage={auditMetricCoverage}
        reviewAnnotations={reviewAnnotations}
        annotationDraftTarget={annotationDraftTarget}
        focusedAnnotationId={focusedAnnotationId}
        onCancelAnnotationDraft={() => setAnnotationDraftTarget(null)}
        onCreateAnnotation={handleCreateAnnotation}
        onFocusAnnotation={handleFocusAnnotation}
        onRunAudit={handleRunAudit}
        onDispatchAnnotations={handleDispatchAnnotations}
        onUpdateAnnotation={handleUpdateAnnotation}
        onDeleteAnnotation={handleDeleteAnnotation}
        selectedSection={selectedSection}
        selectedIndex={selectedIndex}
        legacySectionId={legacySectionId}
        references={references}
        assets={assets}
        metricsTables={metricsTables}
        metricsRefreshSeq={metricsRefreshSeq}
        syncMetricsBusy={syncMetricsBusy}
        onPatchedMetricsTable={handlePatchedMetricsTable}
        onSyncMetricsDiff={handleSyncMetricsDiff}
        figures={figures}
        onUpdateFigure={handleUpdateFigure}
        onInsertFigure={handleInsertFigure}
        agentOptions={agentOptions}
        rebuttalRefreshSeq={rebuttalRefreshSeq}
        onRebuttalChanged={() => setRebuttalRefreshSeq((n) => n + 1)}
        pendingAttachment={pendingAttachment}
        prefillPrompt={prefillPrompt}
        onUsePrompt={setPrefillPrompt}
        onPublished={async () => {
          await loadWorkspace();
        }}
        onOpenSettings={() => {
          setSettingsTab("agent");
          setSettingsOpen(true);
        }}
        onOpenLibrarySettings={() => {
          setSettingsTab("library");
          setSettingsOpen(true);
        }}
      />

      <SettingsModal
        open={settingsOpen}
        initialTab={settingsTab}
        runnerOptions={agentOptions?.runners ?? []}
        workspaceKey={workspace?.path ?? null}
        onClose={() => setSettingsOpen(false)}
        onMaterialsChanged={() => void loadMaterials()}
        onAgentChanged={async (write) => {
          const epoch = ++configEpoch.current;
          configBlocked.current = true;
          clearApprovedReceiver();
          taskPreviewDialog?.resolve(false);
          setTaskPreviewDialog(null);
          try {
            const operation = pendingWrite.current.then(() => write?.());
            pendingWrite.current = operation.catch(() => undefined);
            await operation;
          } finally {
            const applied = epoch === configEpoch.current && await refreshAgentOptions({ refresh: true });
            if (epoch === configEpoch.current) configBlocked.current = !applied;
          }
          return epoch === configEpoch.current && !configBlocked.current;
        }}
        sections={sections}
        sectionsLoading={busy}
        docSections={docState?.sections ?? []}
        selectedDocSectionId={selectedSectionId}
        references={references}
        isV1Legacy={docState?.source_mode === "v1_readonly_compat"}
        onSearchResult={(citeKey, page, excerpt, pdfSha256) => {
          setSettingsOpen(false);
          openRightInspector("evidence", {
            kind: "pdf",
            citeKey,
            page,
            excerpt: excerpt ?? null,
            excerptSha256: pdfSha256,
            autoRender: true,
          });
        }}
      />

      <TaskPreviewModal
        sections={docState?.sections ?? []}
        session={taskPreviewDialog?.session ?? null}
        runnerOptions={
          agentOptions?.runners && agentOptions.runners.length > 0
            ? agentOptions.runners
            : APPROVED_RUNNERS.map((r) => ({
                runner: r,
                label: RUNNER_LABELS[r],
                available: true,
                models: [],
              }))
        }
        agentOptions={agentOptions}
        onClose={() => {
          if (taskPreviewDialog) {
            taskPreviewDialog.resolve(false);
            setTaskPreviewDialog(null);
          }
        }}
      />

      <WordExportModal
        open={wordModalOpen}
        onClose={() => setWordModalOpen(false)}
        onImportedToDiff={async () => {
          await loadMaterials();
          setWordModalOpen(false);
          changeView("diff");
        }}
        docSha256={docState?.doc_sha256 ?? null}
        saveError={saveError}
        conflictDocSha256={conflictDocSha256}
        onPrepareExport={prepareDocumentForExport}
        onForceOverwriteSave={handleForceOverwrite}
        onUseDiskVersion={useDiskVersion}
        onRefreshDocument={refreshDocumentForExport}
        onFiguresChanged={() => loadMaterials()}
      />

      <LatexExportModal
        open={latexModalOpen}
        onClose={() => setLatexModalOpen(false)}
        docSha256={docState?.doc_sha256 ?? null}
        saveError={saveError}
        conflictDocSha256={conflictDocSha256}
        onPrepareExport={prepareDocumentForExport}
        onForceOverwriteSave={handleForceOverwrite}
        onUseDiskVersion={useDiskVersion}
        onRefreshDocument={refreshDocumentForExport}
      />
    </div>
    </DispatchContext.Provider>
  );
}

export default App;
