import { useCallback, useEffect, useRef, useState } from "react";

import type { ApiError } from "./api/client";
import { api, toApiError } from "./api/client";
import type {
  AgentPermissionChoice,
  AgentSkill,
  AgentTask,
  AgentTaskScope,
  AuditAnnotation,
  AuditCounts,
  AuditRound,
  BlockDiffDocument,
  DocumentHistoryCommit,
  DocumentSection,
  DocumentSnapshot,
  EventCursor,
  ExperimentAsset,
  ReferenceSummary,
  ReviewAnnotation,
  ReviewAnnotationColor,
  SlotRow,
  WorkspaceSnapshot,
} from "./api/types";
import { DocumentCanvas, type DocumentSaveStatus } from "./components/workbench/DocumentCanvas";
import { LatexExportModal } from "./components/workbench/LatexExportModal";
import {
  isSidebarDocked,
  LeftSidebar,
  type LeftSidebarTab,
  type TrackedJobEntry,
} from "./components/workbench/LeftSidebar";
import {
  RightInspector,
  type AnnotationDraftTarget,
  type EvidenceTarget,
  type RightInspectorMode,
  type RightInspectorTab,
} from "./components/workbench/RightInspector";
import { SettingsModal, type SettingsTab } from "./components/workbench/SettingsModal";
import type { EditorSelectionInfo } from "./components/workbench/TiptapDocumentEditor";
import { TopBar, type WorkbenchView } from "./components/workbench/TopBar";
import { WordExportModal } from "./components/workbench/WordExportModal";
import { WorkspaceSseController, type SnapshotCursor, type SseEventMessage } from "./lib/sse";
import { sanitizeWriterMessage } from "./lib/uiText";
import Rebuttal from "./Rebuttal";
import Review from "./Review";

function slotPath(pathname: string): string | null {
  const match = /^\/slots\/([^/]+)$/.exec(pathname);
  return match ? decodeURIComponent(match[1]) : null;
}

export interface WorkbenchInitialState {
  view?: WorkbenchView;
  leftOpen?: boolean;
  leftTab?: LeftSidebarTab;
  rightMode?: RightInspectorMode;
  rightTab?: RightInspectorTab;
  evidenceTarget?: EvidenceTarget;
  settingsOpen?: boolean;
  settingsTab?: SettingsTab;
  latexModalOpen?: boolean;
  selectedSectionId?: string | null;
}

export function resolveInitialState(pathname: string, search = ""): WorkbenchInitialState {
  const normalized = pathname.replace(/\/+$/, "") || "/";
  const routeSlot = slotPath(pathname);
  if (normalized === "/review") {
    return { view: "diff" };
  }
  if (normalized === "/rebuttal") {
    return { view: "rebuttal" };
  }
  if (normalized === "/submission") {
    return { view: "write", latexModalOpen: true };
  }
  if (normalized === "/search") {
    return { view: "write", settingsOpen: true, settingsTab: "search" };
  }
  if (normalized === "/library") {
    const params = new URLSearchParams(search);
    const citeKey = params.get("cite_key") ?? params.get("ref");
    if (citeKey) {
      const page = Math.max(1, Number.parseInt(params.get("page") ?? "1", 10) || 1);
      return {
        view: "write",
        leftTab: "sources",
        rightMode: "dock",
        rightTab: "evidence",
        evidenceTarget: { kind: "pdf", citeKey, page },
      };
    }
    return { view: "write", leftOpen: true, leftTab: "sources" };
  }
  if (normalized === "/assets") {
    return {
      view: "write",
      leftTab: "sources",
      rightMode: "dock",
      rightTab: "evidence",
      evidenceTarget: { kind: "csv", assetId: "" },
    };
  }
  if (routeSlot) {
    return { view: "write", selectedSectionId: routeSlot, rightMode: "dock", rightTab: "ai" };
  }
  return { view: "write" };
}

function jobKindLabel(kind: string): string {
  if (kind.includes("expand")) return "AI 章节起草";
  if (kind.includes("index")) return "文献索引构建";
  if (kind.includes("migration")) return "期刊 LaTeX 导出";
  if (kind.includes("rebuttal")) return "审稿回复对比/定位";
  return `后台任务 (${kind})`;
}

function mergeTrackedJobs(
  existing: TrackedJobEntry[],
  incoming: TrackedJobEntry[],
): TrackedJobEntry[] {
  const byId = new Map<string, TrackedJobEntry>();
  for (const item of existing) {
    byId.set(item.job.job_id, item);
  }
  for (const item of incoming) {
    byId.set(item.job.job_id, item);
  }
  return Array.from(byId.values()).sort((a, b) =>
    b.job.created_at.localeCompare(a.job.created_at),
  );
}

function isCurrentAudit(audit: AuditRound, contentHash: string | null): boolean {
  return Boolean(contentHash && audit.content_hash === contentHash && audit.stale === false);
}

function upsertAgentTask(list: AgentTask[], incoming: AgentTask): AgentTask[] {
  const idx = list.findIndex((item) => item.task_id === incoming.task_id);
  if (idx === -1) {
    return [incoming, ...list];
  }
  const next = [...list];
  next[idx] = incoming;
  return next;
}

function App({ initialOverride }: { initialOverride?: WorkbenchInitialState } = {}) {
  const routeDefaults =
    typeof window !== "undefined"
      ? resolveInitialState(window.location.pathname, window.location.search)
      : { view: "write" as const };
  const init = { ...routeDefaults, ...initialOverride };
  const legacySectionId = typeof window !== "undefined" ? slotPath(window.location.pathname) : null;

  const [workspace, setWorkspace] = useState<WorkspaceSnapshot | null>(null);
  const [doctorPassed, setDoctorPassed] = useState<boolean | null>(null);
  const [doctorError, setDoctorError] = useState(false);
  const [sections, setSections] = useState<SlotRow[]>([]);
  const [auditsBySection, setAuditsBySection] = useState<Record<string, AuditRound[]> | null>(null);
  const [signedCitations, setSignedCitations] = useState<{ auditId: string; keys: string[] } | null>(null);
  const [references, setReferences] = useState<ReferenceSummary[]>([]);
  const [assets, setAssets] = useState<ExperimentAsset[]>([]);
  const [materialsLoading, setMaterialsLoading] = useState(true);
  const [referencesError, setReferencesError] = useState<string | null>(null);
  const [assetsError, setAssetsError] = useState<string | null>(null);
  const [trackedJobs, setTrackedJobs] = useState<TrackedJobEntry[]>([]);
  const [activeJobId, setActiveJobId] = useState<string | null>(null);
  const [jobLookupBusy, setJobLookupBusy] = useState(false);
  const [jobLookupError, setJobLookupError] = useState<string | null>(null);
  const [wordPendingDiffCount, setWordPendingDiffCount] = useState<number | null>(null);
  const [busy, setBusy] = useState(true);
  const [loadError, setLoadError] = useState<ApiError | null>(null);

  // M2 Document-First, Worktree Diff, and Persistent AgentTasks state
  const [docState, setDocState] = useState<DocumentSnapshot | null>(null);
  const [activeFilePath, setActiveFilePath] = useState<string | null>(null);
  const [editorMarkdown, setEditorMarkdown] = useState("");
  const [editorDocKey, setEditorDocKey] = useState("init-0");
  const [saveStatus, setSaveStatus] = useState<DocumentSaveStatus>("saved");
  const [saveError, setSaveError] = useState<ApiError | null>(null);
  const [conflictDocSha256, setConflictDocSha256] = useState<string | null>(null);
  const [editorSelection, setEditorSelection] = useState<EditorSelectionInfo | null>(null);

  const [pendingDiffs, setPendingDiffs] = useState<BlockDiffDocument[]>([]);
  const [diffBusy, setDiffBusy] = useState(false);
  const [diffError, setDiffError] = useState<ApiError | null>(null);
  const [historyCommits, setHistoryCommits] = useState<DocumentHistoryCommit[]>([]);

  const [agentTasks, setAgentTasks] = useState<AgentTask[]>([]);
  const [selectedTaskId, setSelectedTaskId] = useState<string | null>(null);
  const [taskLogs, setTaskLogs] = useState<Record<string, string[]>>({});
  const [auditAnnotations, setAuditAnnotations] = useState<AuditAnnotation[]>([]);
  const [reviewAnnotations, setReviewAnnotations] = useState<ReviewAnnotation[]>([]);
  const [annotationDraftTarget, setAnnotationDraftTarget] = useState<AnnotationDraftTarget | null>(null);
  const [focusedAnnotationId, setFocusedAnnotationId] = useState<string | null>(null);
  const [focusAnnotationSeq, setFocusAnnotationSeq] = useState(0);

  const [activeView, setActiveView] = useState<WorkbenchView>(init.view ?? "write");
  const [leftOpen, setLeftOpen] = useState<boolean>(
    init.leftOpen ?? isSidebarDocked(),
  );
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

  const isDirtyRef = useRef(false);
  const latestMarkdownRef = useRef("");
  const activeFilePathRef = useRef<string | null>(null);
  const docSha256Ref = useRef<string | null>(null);
  const saveTimerRef = useRef<number | null>(null);
  const saveRequestRef = useRef<Promise<boolean> | null>(null);
  const sseRef = useRef<WorkspaceSseController | null>(null);
  const resourceWatermarks = useRef(new Map<string, EventCursor>());
  const docVersionSeqRef = useRef(0);
  const dispatchedTaskIdsRef = useRef<Set<string>>(new Set());

  const acceptSnapshot = useCallback((path: string, cursor?: EventCursor) => {
    if (!cursor) return true;
    const stream = sseRef.current?.getState();
    if (stream?.serverEpoch &&
        (stream.workspaceId !== cursor.workspace_id || stream.serverEpoch !== cursor.server_epoch)) {
      return false;
    }
    const previous = resourceWatermarks.current.get(path);
    if (previous?.workspace_id === cursor.workspace_id &&
        previous.server_epoch === cursor.server_epoch && previous.event_id > cursor.event_id) {
      return false;
    }
    resourceWatermarks.current.set(path, cursor);
    return true;
  }, []);

  const applyAuditSnapshot = useCallback((snapshot: Awaited<ReturnType<typeof api.auditAnnotations>>) => {
    if (!acceptSnapshot("/api/audit/annotations", snapshot.event_cursor)) return;
    setAuditAnnotations(snapshot.annotations);
  }, [acceptSnapshot]);

  const applyReviewSnapshot = useCallback((snapshot: Awaited<ReturnType<typeof api.annotations>>) => {
    if (acceptSnapshot("/api/annotations", snapshot.event_cursor)) {
      setReviewAnnotations(snapshot.annotations);
    }
  }, [acceptSnapshot]);

  const loadKnownJobs = useCallback(async (loadedSections: SlotRow[]) => {
    const rebuttalOptions = api.rebuttalOptions();
    const probes: Promise<TrackedJobEntry | null>[] = [
      api.searchStatus().then((res) =>
        res.last_job ? { job: res.last_job, label: "文献检索索引构建" } : null,
      ),
      api.migrationOptions().then((res) =>
        res.last_job ? { job: res.last_job, label: "期刊 LaTeX 导出" } : null,
      ),
      ...(["last_diff_job", "last_refresh_job"] as const).map((key) =>
        rebuttalOptions.then((res) =>
          res[key] ? { job: res[key], label: jobKindLabel(res[key].kind) } : null,
        ),
      ),
      ...loadedSections
        .filter((sec) => sec.slot_id === legacySectionId)
        .map((sec) =>
          api.latestExpansion(sec.slot_id).then((res) =>
            res.job
              ? {
                  job: res.job,
                  label: "旧稿章节起草",
                  sectionId: sec.slot_id,
                }
              : null,
          ),
        ),
    ];

    const results = await Promise.allSettled(probes);
    const found: TrackedJobEntry[] = [];
    for (const item of results) {
      if (item.status === "fulfilled" && item.value) {
        found.push(item.value);
      }
    }
    if (found.length > 0) {
      setTrackedJobs((prev) => mergeTrackedJobs(prev, found));
    }
  }, [legacySectionId]);

  const loadMaterials = useCallback(async () => {
    setMaterialsLoading(true);
    const [refsRes, assetsRes, proposalsRes, doctorRes] = await Promise.allSettled([
      api.references(),
      api.assets(),
      api.wordProposals(),
      api.doctor(false),
    ]);
    setReferences(refsRes.status === "fulfilled" ? refsRes.value.references : []);
    setReferencesError(refsRes.status === "rejected" ? toApiError(refsRes.reason).message : null);
    const assetsFailure = assetsRes.status === "rejected" ? toApiError(assetsRes.reason) : null;
    setAssets(assetsRes.status === "fulfilled" ? assetsRes.value.assets : []);
    setAssetsError(
      assetsFailure &&
        !["ERR_MANIFEST_NOT_LOCKED", "ERR_MANIFEST_NOT_FOUND", "ERR_WORKSPACE_NOT_INITIALIZED"].includes(
          assetsFailure.code,
        )
        ? assetsFailure.message
        : null,
    );
    setWordPendingDiffCount(
      proposalsRes.status === "fulfilled"
        ? proposalsRes.value.proposals.filter((item) => item.status === "pending").length
        : null,
    );
    setDoctorPassed(doctorRes.status === "fulfilled" ? doctorRes.value.passed : null);
    setDoctorError(doctorRes.status === "rejected");
    setMaterialsLoading(false);
  }, []);

  const refreshDiffsForWorktrees = useCallback(
    async (tasks: Array<{ task_id: string; status: string }>): Promise<SnapshotCursor[]> => {
    const cursors: SnapshotCursor[] = [];
    const active = tasks.filter((item) => item.status === "diff_ready" || item.status === "partial");
    if (active.length === 0) {
      setPendingDiffs([]);
      return cursors;
    }
    const diffs = await Promise.allSettled(active.map((item) => api.worktreeDiff(item.task_id)));
    const loaded: BlockDiffDocument[] = [];
    for (const res of diffs) {
      if (res.status === "fulfilled") {
        const path = "/api/worktrees/" + res.value.task_id + "/diff";
        if (acceptSnapshot(path, res.value.event_cursor)) loaded.push(res.value);
        if (res.value.event_cursor) {
          cursors.push({ ...res.value.event_cursor, resource: path });
        }
      }
    }
    setPendingDiffs(loaded);
    return cursors;
  }, [acceptSnapshot]);

  const loadHistory = useCallback(async () => {
    try {
      const res = await api.documentHistory();
      setHistoryCommits(res.commits);
    } catch {
      // Ignore if workspace has no git history yet
    }
  }, []);

  const applyServerDocument = useCallback(
    (snap: DocumentSnapshot, targetFile: string | null, forceReplaceEditor: boolean) => {
      const resolvedFile = targetFile ?? snap.file_path ?? snap.files[0] ?? null;
      if (!forceReplaceEditor && isDirtyRef.current && resolvedFile !== activeFilePathRef.current) return;
      setDocState(snap);
      if (forceReplaceEditor || !isDirtyRef.current) {
        const contentOrFileChanged =
          forceReplaceEditor ||
          resolvedFile !== activeFilePathRef.current ||
          snap.content !== latestMarkdownRef.current;
        if (contentOrFileChanged) {
          setEditorSelection(null);
        }
        activeFilePathRef.current = resolvedFile;
        docSha256Ref.current = snap.doc_sha256;
        latestMarkdownRef.current = snap.content;
        isDirtyRef.current = false;
        setActiveFilePath(resolvedFile);
        setEditorMarkdown(snap.content);
        setSaveStatus("saved");
        setSaveError(null);
        setConflictDocSha256(null);
        if (contentOrFileChanged) {
          docVersionSeqRef.current += 1;
          setEditorDocKey(`${resolvedFile ?? "doc"}:${docVersionSeqRef.current}`);
        }
      } else if (docSha256Ref.current && snap.doc_sha256 !== docSha256Ref.current) {
        setSaveStatus("conflict");
        setConflictDocSha256(snap.doc_sha256);
      }
      setSelectedSectionId((current) => {
        if (current && snap.sections.some((sec) => sec.section_id === current)) {
          return current;
        }
        return snap.sections[0]?.section_id ?? current;
      });
    },
    [],
  );

  const loadM2Data = useCallback(
    async (
      requestedFilePath?: string | null,
      options?: { forceReplaceEditor?: boolean },
    ): Promise<SnapshotCursor[]> => {
      const cursors: SnapshotCursor[] = [];
      const [docRes, wtRes, tasksRes, auditRes, annRes] = await Promise.allSettled([
        api.document(requestedFilePath ?? undefined),
        api.worktrees(),
        api.tasks(0, 50),
        api.auditAnnotations(),
        api.annotations(),
      ]);

      if (docRes.status === "fulfilled") {
        let snap = docRes.value;
        let targetFile = requestedFilePath ?? snap.file_path;
        if (
          snap.source_mode === "v2_manuscript" &&
          snap.files.length > 1 &&
          !requestedFilePath
        ) {
          targetFile =
            activeFilePathRef.current && snap.files.includes(activeFilePathRef.current)
              ? activeFilePathRef.current
              : snap.files[0];
          if (targetFile) {
            try {
              const singleFileSnap = await api.document(targetFile);
              snap = singleFileSnap;
            } catch {
              // Fall back to concatenated snapshot if individual file fetch fails
            }
          }
        }
        if (snap.event_cursor) cursors.push({ ...snap.event_cursor, resource: "/api/document" });
        if (acceptSnapshot("/api/document", snap.event_cursor)) {
          applyServerDocument(snap, targetFile, Boolean(options?.forceReplaceEditor));
        }
      } else {
        const err = toApiError(docRes.reason);
        if (err.code === "ERR_DOC_NOT_FOUND" || err.code === "ERR_WORKSPACE_NOT_INITIALIZED") {
          setDocState(null);
        }
      }

      if (wtRes.status === "fulfilled") {
        const cursor = wtRes.value.event_cursor;
        if (cursor) cursors.push({ ...cursor, resource: "/api/worktrees" });
        if (acceptSnapshot("/api/worktrees", cursor)) {
          cursors.push(...await refreshDiffsForWorktrees(wtRes.value.tasks));
        }
      }

      if (tasksRes.status === "fulfilled") {
        const cursor = tasksRes.value.event_cursor;
        if (cursor) cursors.push({ ...cursor, resource: "/api/tasks" });
        if (acceptSnapshot("/api/tasks", cursor)) {
          setAgentTasks(tasksRes.value.tasks);
          setSelectedTaskId((current) => current ?? tasksRes.value.tasks[0]?.task_id ?? null);
        }
      }

      if (auditRes.status === "fulfilled") {
        applyAuditSnapshot(auditRes.value);
        if (auditRes.value.event_cursor) {
          cursors.push({ ...auditRes.value.event_cursor, resource: "/api/audit/annotations" });
        }
      }

      if (annRes.status === "fulfilled") {
        applyReviewSnapshot(annRes.value);
        if (annRes.value.event_cursor) {
          cursors.push({ ...annRes.value.event_cursor, resource: "/api/annotations" });
        }
      }

      return cursors;
    },
    [acceptSnapshot, applyAuditSnapshot, applyReviewSnapshot, applyServerDocument, refreshDiffsForWorktrees],
  );

  const loadWorkspace = useCallback(async () => {
    setBusy(true);
    setLoadError(null);
    setAuditsBySection(null);
    void loadMaterials();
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
      await loadM2Data(activeFilePathRef.current);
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
  }, [legacySectionId, loadKnownJobs, loadM2Data, loadMaterials]);

  useEffect(() => {
    void loadWorkspace();
  }, [loadWorkspace]);

  const flushSave = useCallback(
    async function save(overrideExpectedSha256?: string): Promise<boolean> {
      if (saveTimerRef.current !== null) {
        window.clearTimeout(saveTimerRef.current);
        saveTimerRef.current = null;
      }
      if (saveRequestRef.current) {
        const saved = await saveRequestRef.current;
        if (!saved || (!isDirtyRef.current && !overrideExpectedSha256)) return saved;
        return save(overrideExpectedSha256);
      }
      const expected = overrideExpectedSha256 ?? docSha256Ref.current;
      if (!expected) return false;
      const content = latestMarkdownRef.current;
      const filePath = activeFilePathRef.current;
      setSaveStatus("saving");
      setSaveError(null);
      const request = (async () => {
        try {
          const res = await api.saveDocument({
            content,
            file_path: filePath,
            expected_doc_sha256: expected,
          });
          if (activeFilePathRef.current !== filePath) return false;
          docSha256Ref.current = res.doc_sha256;
          isDirtyRef.current = latestMarkdownRef.current !== content;
          setSaveStatus(isDirtyRef.current ? "dirty" : "saved");
          setConflictDocSha256(null);
          setDocState((prev) => (prev ? { ...prev, doc_sha256: res.doc_sha256 } : prev));
          try {
            const outlineRes = await api.documentOutline();
            setDocState((prev) => (prev ? { ...prev, sections: outlineRes.sections } : prev));
          } catch {
            // Outline refresh failure does not fail save
          }
          return true;
        } catch (cause) {
          const err = toApiError(cause);
          if (err.code === "ERR_DOC_VERSION_CONFLICT") {
            setSaveStatus("conflict");
            try {
              const latest = await api.document(filePath ?? undefined);
              setConflictDocSha256(latest.doc_sha256);
            } catch {
              setConflictDocSha256(expected);
            }
            return false;
          }
          setSaveStatus("dirty");
          setSaveError(err);
          return false;
        }
      })();
      saveRequestRef.current = request;
      try {
        return await request;
      } finally {
        saveRequestRef.current = null;
      }
    },
    [],
  );

  const handleChangeMarkdown = useCallback(
    (nextMarkdown: string) => {
      if (nextMarkdown === latestMarkdownRef.current) return;
      latestMarkdownRef.current = nextMarkdown;
      isDirtyRef.current = true;
      setEditorMarkdown(nextMarkdown);
      setSaveStatus((prev) => (prev === "conflict" ? "conflict" : "dirty"));
      if (saveTimerRef.current !== null) {
        window.clearTimeout(saveTimerRef.current);
      }
      saveTimerRef.current = window.setTimeout(() => {
        saveTimerRef.current = null;
        if (docSha256Ref.current && isDirtyRef.current) {
          void flushSave();
        }
      }, 800);
    },
    [flushSave],
  );

  useEffect(() => {
    return () => {
      if (saveTimerRef.current !== null) {
        window.clearTimeout(saveTimerRef.current);
      }
    };
  }, []);

  const handleSelectFile = useCallback(
    async (filePath: string) => {
      if (filePath === activeFilePathRef.current) return;
      if (isDirtyRef.current && (!await flushSave() || isDirtyRef.current)) return;
      setAnnotationDraftTarget(null);
      await loadM2Data(filePath);
    },
    [flushSave, loadM2Data],
  );

  const handleReloadLatest = useCallback(async () => {
    isDirtyRef.current = false;
    await loadM2Data(activeFilePathRef.current, { forceReplaceEditor: true });
  }, [loadM2Data]);

  const handleForceOverwrite = useCallback(
    async (latestSha256: string) => {
      await flushSave(latestSha256);
    },
    [flushSave],
  );

  const handleMigrateV1ToV2 = useCallback(
    async (layout: "single_file" | "by_section") => {
      await api.migrateDocument({ confirm: "MIGRATE_TO_V2", target_layout: layout });
      await loadM2Data(undefined, { forceReplaceEditor: true });
      await loadHistory();
    },
    [loadHistory, loadM2Data],
  );

  const handleAcceptHunk = useCallback(
    async (taskId: string, hunkId?: string) => {
      setDiffBusy(true);
      setDiffError(null);
      try {
        if (isDirtyRef.current && (!await flushSave() || isDirtyRef.current)) return;
        const diff = await api.worktreeDiff(taskId);
        await api.acceptWorktree(taskId, {
          scope: hunkId ? "hunk" : "task",
          hunk_ids: hunkId ? [hunkId] : undefined,
          expected_base_commit: diff.base_commit,
          expected_head_commit: diff.current_head_commit,
          expected_doc_sha256: diff.current_doc_sha256,
        });
        await loadM2Data(activeFilePathRef.current);
        await loadHistory();
      } catch (cause) {
        setDiffError(toApiError(cause));
      } finally {
        setDiffBusy(false);
      }
    },
    [flushSave, loadHistory, loadM2Data],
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
        await loadM2Data(activeFilePathRef.current);
      } catch (cause) {
        setDiffError(toApiError(cause));
      } finally {
        setDiffBusy(false);
      }
    },
    [loadM2Data],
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
        const res = await api.commentWorktree(taskId, { hunk_id: hunkId, comment, action });
        if (res.followup_task) {
          const followup = res.followup_task;
          setAgentTasks((prev) => upsertAgentTask(prev, followup));
          setSelectedTaskId(followup.task_id);
        }
        await loadM2Data(activeFilePathRef.current);
      } catch (cause) {
        setDiffError(toApiError(cause));
      } finally {
        setDiffBusy(false);
      }
    },
    [loadM2Data],
  );

  const handleUndoCommit = useCallback(
    async (commitSha: string) => {
      setDiffBusy(true);
      setDiffError(null);
      try {
        if (isDirtyRef.current && (!await flushSave() || isDirtyRef.current)) return;
        await api.undoWorktree({
          commit_sha: commitSha,
          expected_head_commit: docState?.head_commit ?? undefined,
        });
        await loadM2Data(activeFilePathRef.current);
        await loadHistory();
      } catch (cause) {
        setDiffError(toApiError(cause));
      } finally {
        setDiffBusy(false);
      }
    },
    [docState?.head_commit, flushSave, loadHistory, loadM2Data],
  );

  const handleCreateTask = useCallback(
    async (req: {
      skill: AgentSkill;
      instruction: string;
      scope: AgentTaskScope;
      refKeys: string[];
      metricTableIds: string[];
    }) => {
      if (isDirtyRef.current && (!await flushSave() || isDirtyRef.current)) {
        throw new Error("请先保存当前文稿，再生成候选修改。");
      }
      const res = await api.createTask({
        skill: req.skill,
        instruction: req.instruction,
        scope: req.scope,
        ref_keys: req.refKeys,
        metric_table_ids: req.metricTableIds,
      });
      setAgentTasks((prev) => upsertAgentTask(prev, res.task));
      setSelectedTaskId(res.task.task_id);
    },
    [flushSave],
  );

  const handleAbortTask = useCallback(
    async (taskId: string) => {
      try {
        const res = await api.abortTask(taskId);
        setAgentTasks((prev) => upsertAgentTask(prev, res.task));
        await loadM2Data(activeFilePathRef.current);
      } catch (cause) {
        setDiffError(toApiError(cause));
      }
    },
    [loadM2Data],
  );

  const handleReplyPermission = useCallback(
    async (taskId: string, requestId: string, decision: AgentPermissionChoice) => {
      const res = await api.replyTaskPermission(taskId, { request_id: requestId, decision });
      setAgentTasks((prev) => upsertAgentTask(prev, res.task));
    },
    [],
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
      if (activeFilePathRef.current !== body.file_path ||
          (selectedSource !== undefined && selectedSource !== currentSource)) {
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
    [flushSave],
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

  const handleOpenAnnotationComposer = useCallback(
    (selection: EditorSelectionInfo) => {
      if (isDirtyRef.current) {
        void flushSave();
      }
      const filePath = activeFilePathRef.current ?? docState?.file_path ?? "manuscript/paper.md";
      const docSha = docSha256Ref.current ?? docState?.doc_sha256 ?? "";
      if (!docSha) return;
      setAnnotationDraftTarget({
        file_path: filePath,
        doc_sha256: docSha,
        text: selection.text,
        selectedSource: Array.from(latestMarkdownRef.current).slice(selection.start, selection.end).join(""),
        start: selection.start,
        end: selection.end,
        sectionId: selection.sectionId,
      });
      openRightInspector("annotations");
    },
    [docState?.doc_sha256, docState?.file_path, flushSave, openRightInspector],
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
    [changeView, docState?.files, handleSelectFile],
  );

  const handleDispatchAnnotations = useCallback(
    async (opts: { color?: ReviewAnnotationColor; annotation_ids?: string[] }) => {
      if (isDirtyRef.current && (!await flushSave() || isDirtyRef.current)) {
        throw new Error("请先保存当前文稿，再派发批注。");
      }
      const res = await api.dispatchAnnotations(opts);
      dispatchedTaskIdsRef.current.add(res.task.task_id);
      setAgentTasks((prev) => upsertAgentTask(prev, res.task));
      setSelectedTaskId(res.task.task_id);
      await loadM2Data(activeFilePathRef.current);
      openRightInspector("ai");
      if (res.task.status === "succeeded" && res.task.worktree_task_id) {
        dispatchedTaskIdsRef.current.delete(res.task.task_id);
        changeView("diff");
      }
    },
    [changeView, flushSave, loadM2Data, openRightInspector],
  );

  const handleRunAudit = useCallback(
    async (mode: "fact_check" | "reviewer_attack", sectionId?: string | null) => {
      if (isDirtyRef.current && (!await flushSave() || isDirtyRef.current)) {
        return;
      }
      const res = await api.runAudit({
        file_path: activeFilePathRef.current,
        section_id: sectionId ?? null,
        mode,
      });
      setAgentTasks((prev) => upsertAgentTask(prev, res.task));
      openRightInspector("evidence", { kind: "section" });
    },
    [flushSave, openRightInspector],
  );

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
        openRightInspector("evidence", {
          kind: "csv",
          assetId: item.metric_ref.table_id,
        });
      } else {
        openRightInspector("evidence", { kind: "section" });
      }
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

  // Live SSE Event Stream with atomic Snapshot Handoff
  useEffect(() => {
    if (typeof ReadableStream === "undefined") return;
    const handleSseEvent = (evt: SseEventMessage) => {
      const data = evt.data;
      if (evt.event === "task.log") {
        const taskId = typeof data.task_id === "string" ? data.task_id : null;
        const payload = (data.payload ?? {}) as Record<string, unknown>;
        const line = typeof payload.line === "string" ? payload.line : null;
        if (taskId && line) {
          setTaskLogs((prev) => {
            const existing = prev[taskId] ?? [];
            const next = [...existing, line].slice(-120);
            return { ...prev, [taskId]: next };
          });
        }
        return;
      }

      if (
        evt.event === "task.queued" ||
        evt.event === "task.started" ||
        evt.event === "task.permission_required" ||
        evt.event === "task.completed" ||
        evt.event === "task.failed" ||
        evt.event === "task.aborted"
      ) {
        const taskId = typeof data.task_id === "string" ? data.task_id : null;
        const payload = (data.payload ?? {}) as Record<string, unknown>;
        const worktreeTaskId =
          typeof payload.worktree_task_id === "string" ? payload.worktree_task_id : null;
        if (taskId) {
          void api
            .task(taskId)
            .then((res) => {
              setAgentTasks((prev) => upsertAgentTask(prev, res.task));
            })
            .catch(() => {});
        }
        if (evt.event === "task.completed") {
          void loadM2Data(activeFilePathRef.current).then(() => {
            if (taskId && worktreeTaskId && dispatchedTaskIdsRef.current.has(taskId)) {
              dispatchedTaskIdsRef.current.delete(taskId);
              changeView("diff");
            }
          });
        } else if (evt.event === "task.failed" || evt.event === "task.aborted") {
          if (taskId) dispatchedTaskIdsRef.current.delete(taskId);
          void loadM2Data(activeFilePathRef.current);
        }
        return;
      }

      if (evt.event === "worktree.diff_ready" || evt.event === "worktree.comment_added") {
        const taskId = typeof data.task_id === "string" ? data.task_id : null;
        void loadM2Data(activeFilePathRef.current).then(() => {
          if (
            evt.event === "worktree.diff_ready" &&
            taskId &&
            dispatchedTaskIdsRef.current.has(taskId)
          ) {
            dispatchedTaskIdsRef.current.delete(taskId);
            changeView("diff");
          }
        });
        return;
      }

      if (evt.event === "audit.updated") {
        if (data.payload.doc_sha256 === docSha256Ref.current) {
          void api.auditAnnotations().then(applyAuditSnapshot).catch(() => {});
        }
        return;
      }

      if (evt.event === "resource.invalidated") {
        const payload = (data.payload ?? {}) as Record<string, unknown>;
        const paths = Array.isArray(payload.paths)
          ? payload.paths.filter((p): p is string => typeof p === "string")
          : [];
        const refreshWorkspace = paths.some((p) =>
          p.startsWith("/api/document") || p.startsWith("/api/worktrees") || p.startsWith("/api/tasks"),
        );
        if (refreshWorkspace) {
          void loadM2Data(activeFilePathRef.current);
        } else {
          if (paths.includes("/api/audit/annotations")) {
            void api.auditAnnotations().then(applyAuditSnapshot).catch(() => {});
          }
          if (paths.includes("/api/annotations")) {
            void api.annotations().then(applyReviewSnapshot).catch(() => {});
          }
        }
        if (paths.includes("/api/document/history")) {
          void loadHistory();
        }
      }
    };

    const controller = new WorkspaceSseController("/api/events", {
      onControlReset: () => {
        resourceWatermarks.current.clear();
        setAuditAnnotations([]);
        setReviewAnnotations([]);
      },
      onSyncRequired: async () => {
        const cursors = await loadM2Data(activeFilePathRef.current);
        controller.completeSnapshotHandoff(cursors);
      },
      onEvent: handleSseEvent,
    });
    sseRef.current = controller;
    controller.start();
    return () => {
      controller.stop();
      if (sseRef.current === controller) {
        sseRef.current = null;
      }
    };
  }, [applyAuditSnapshot, applyReviewSnapshot, changeView, loadHistory, loadM2Data]);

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

  const handleSelectSection = useCallback(
    (sectionId: string, filePath?: string) => {
      setSelectedSectionId(sectionId);
      setScrollSectionId(sectionId);
      if (filePath && filePath !== activeFilePathRef.current && docState?.files.includes(filePath)) {
        void handleSelectFile(filePath);
      }
    },
    [docState?.files, handleSelectFile],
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

  const handleLookupJob = useCallback(async (jobId: string) => {
    setJobLookupBusy(true);
    setJobLookupError(null);
    try {
      const res = await api.job(jobId);
      const entry: TrackedJobEntry = {
        job: res.job,
        label: jobKindLabel(res.job.kind),
      };
      setTrackedJobs((prev) => mergeTrackedJobs(prev, [entry]));
      setActiveJobId(res.job.job_id);
    } catch (cause) {
      setJobLookupError(sanitizeWriterMessage(toApiError(cause).message));
    } finally {
      setJobLookupBusy(false);
    }
  }, []);

  const activeJob = trackedJobs.find((entry) => entry.job.job_id === activeJobId)?.job ?? null;
  const activeJobRunning = activeJob?.status === "running" || activeJob?.status === "queued";
  useEffect(() => {
    if (!activeJobId || !activeJobRunning) return;
    let cancelled = false;
    let timer: number;
    async function refreshJob(jobId: string) {
      try {
        const { job } = await api.job(jobId);
        if (cancelled) return;
        setTrackedJobs((jobs) =>
          jobs.map((entry) => (entry.job.job_id === jobId ? { ...entry, job } : entry)),
        );
        setJobLookupError(null);
      } catch (cause) {
        if (!cancelled) setJobLookupError(sanitizeWriterMessage(toApiError(cause).message));
      } finally {
        if (!cancelled) timer = window.setTimeout(() => void refreshJob(jobId), 1200);
      }
    }
    timer = window.setTimeout(() => void refreshJob(activeJobId), 800);
    return () => {
      cancelled = true;
      window.clearTimeout(timer);
    };
  }, [activeJobId, activeJobRunning]);

  const selectedIndex = sections.findIndex((item) => item.slot_id === selectedSectionId);
  const selectedSection = selectedIndex >= 0 ? sections[selectedIndex] : null;
  const docSections: DocumentSection[] = docState?.sections ?? [];
  const selectedDocSection =
    docSections.find((sec) => sec.section_id === selectedSectionId) ?? docSections[0] ?? null;
  const activeAgentTask =
    agentTasks.find((task) => task.task_id === selectedTaskId) ?? agentTasks[0] ?? null;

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
        docSections={docSections}
        auditAnnotations={currentAuditAnnotations}
        sections={sections}
        selectedSectionId={selectedSectionId}
        onSelectSection={(sectionId, filePath) => {
          changeView("write");
          handleSelectSection(sectionId, filePath);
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
        materialsLoading={materialsLoading}
        referencesError={referencesError}
        assetsError={assetsError}
        onRetryMaterials={() => void loadMaterials()}
        onOpenSearch={() => {
          if (!isSidebarDocked()) setLeftOpen(false);
          setSettingsTab("search");
          setSettingsOpen(true);
        }}
        agentTasks={agentTasks}
        selectedTaskId={selectedTaskId}
        onSelectAgentTask={(tid) => {
          setSelectedTaskId(tid);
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
              pendingDiffs={pendingDiffs}
              diffBusy={diffBusy}
              historyCommits={historyCommits}
              onSelectFile={(fp) => void handleSelectFile(fp)}
              onChangeMarkdown={handleChangeMarkdown}
              onSaveNow={() => void flushSave()}
              onReloadLatest={() => void handleReloadLatest()}
              onForceOverwrite={(sha) => void handleForceOverwrite(sha)}
              onMigrateV1ToV2={handleMigrateV1ToV2}
              onSelectionChange={setEditorSelection}
              editorSelection={editorSelection}
              inspectorMode={rightMode}
              auditAnnotations={currentAuditAnnotations}
              auditCounts={auditCounts}
              reviewAnnotations={reviewAnnotations}
              focusedAnnotationId={focusedAnnotationId}
              focusAnnotationSeq={focusAnnotationSeq}
              onOpenAnnotationComposer={handleOpenAnnotationComposer}
              onFocusAnnotation={handleFocusAnnotationById}
              onSelectionPolish={handleSelectionPolish}
              onRunAudit={handleRunAudit}
              onOpenAuditAnnotation={handleOpenAuditAnnotation}
              onAcceptHunk={handleAcceptHunk}
              onRejectHunk={handleRejectHunk}
              onCommentHunk={handleCommentHunk}
              onUndoCommit={handleUndoCommit}
              onLoadHistory={loadHistory}
              sections={sections}
              verifiedSections={verifiedSections}
              selectedSectionId={selectedSectionId}
              loading={busy}
              loadError={loadError}
              onSelectSection={(id) => handleSelectSection(id)}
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
              <Review
                onProposalsChanged={loadWorkspace}
                sections={sections}
                pendingDiffs={pendingDiffs}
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
              <Rebuttal />
            </div>
          ) : null}
        </main>
      </div>

      {/* 3. 右栏：364px 停靠 / 376px 浮动 双 Tab 检查器 */}
      <RightInspector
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
        activeAgentTask={activeAgentTask}
        taskLogs={taskLogs}
        onCreateTask={handleCreateTask}
        onAbortTask={handleAbortTask}
        onNewChatTask={() => setSelectedTaskId(null)}
        onOpenDiffForTask={() => changeView("diff")}
        onReplyPermission={handleReplyPermission}
        auditAnnotations={currentAuditAnnotations}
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
        onClose={() => setSettingsOpen(false)}
        onMaterialsChanged={() => void loadMaterials()}
        sections={sections}
        sectionsLoading={busy}
        onSearchResult={(citeKey, page) => {
          setSettingsOpen(false);
          openRightInspector("evidence", { kind: "pdf", citeKey, page });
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
      />

      <LatexExportModal
        open={latexModalOpen}
        onClose={() => setLatexModalOpen(false)}
      />
    </div>
  );
}

export default App;
