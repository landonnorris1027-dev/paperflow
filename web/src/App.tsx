import { useCallback, useEffect, useRef, useState } from "react";

import type { ApiError } from "./api/client";
import { api, toApiError } from "./api/client";
import type {
  AgentOptionsResponse,
  AgentPermissionChoice,
  AgentRunnerKind,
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
  DocumentSourceMode,
  EventCursor,
  ExperimentAsset,
  FigureRecord,
  MetricsTableDetailResponse,
  MetricsTableSummary,
  RebuttalItem,
  ReferenceSummary,
  ReviewAnnotation,
  ReviewAnnotationColor,
  SlotRow,
  TaskRetryRequest,
  WorkspaceSnapshot,
  WordProposal,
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

const MAX_SEEN_TASK_EVENTS = 2000;
const MAX_TASK_TOKEN_CHARS = 120_000;
const MAX_CACHED_TASK_STREAMS = 8;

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
  const [metricsTables, setMetricsTables] = useState<MetricsTableSummary[]>([]);
  const [metricsError, setMetricsError] = useState<string | null>(null);
  const [metricsRefreshSeq, setMetricsRefreshSeq] = useState(0);
  const [metricDrift, setMetricDrift] = useState<{
    tableId: string;
    tableName: string;
    affectedCount: number;
  } | null>(null);
  const [syncMetricsBusy, setSyncMetricsBusy] = useState(false);
  const [figures, setFigures] = useState<FigureRecord[]>([]);
  const [figuresError, setFiguresError] = useState<string | null>(null);
  const [agentOptions, setAgentOptions] = useState<AgentOptionsResponse | null>(null);
  const [materialsLoading, setMaterialsLoading] = useState(true);
  const [referencesError, setReferencesError] = useState<string | null>(null);
  const [assetsError, setAssetsError] = useState<string | null>(null);
  const [trackedJobs, setTrackedJobs] = useState<TrackedJobEntry[]>([]);
  const [activeJobId, setActiveJobId] = useState<string | null>(null);
  const [jobLookupBusy, setJobLookupBusy] = useState(false);
  const [jobLookupError, setJobLookupError] = useState<string | null>(null);
  const [wordProposals, setWordProposals] = useState<WordProposal[] | null>(null);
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
  const [taskRunnerFilter, setTaskRunnerFilter] = useState<AgentRunnerKind | "all">("all");
  const [selectedTaskId, setSelectedTaskId] = useState<string | null>(null);
  const [taskLogs, setTaskLogs] = useState<Record<string, string[]>>({});
  const [taskTokens, setTaskTokens] = useState<Record<string, string>>({});
  const [taskSseConnected, setTaskSseConnected] = useState(false);
  const [pendingAttachment, setPendingAttachment] = useState<{
    kind: "figure" | "metric" | "ref";
    id: string;
    seq: number;
  } | null>(null);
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
  const [healthMode, setHealthMode] = useState<string>("workbench");
  const [demoBusy, setDemoBusy] = useState(false);
  const [rebuttalRefreshSeq, setRebuttalRefreshSeq] = useState(0);
  const [reviewTaskFilter, setReviewTaskFilter] = useState<string | null>(null);
  const [wordReviewRefresh, setWordReviewRefresh] = useState(0);
  const [selectedWordProposal, setSelectedWordProposal] = useState<string | null>(null);

  const isDirtyRef = useRef(false);
  const latestMarkdownRef = useRef("");
  const activeFilePathRef = useRef<string | null>(null);
  const docSha256Ref = useRef<string | null>(null);
  const docSourceModeRef = useRef<DocumentSourceMode | null>(null);
  const saveTimerRef = useRef<number | null>(null);
  const saveRequestRef = useRef<Promise<boolean> | null>(null);
  const sseRef = useRef<WorkspaceSseController | null>(null);
  const resourceWatermarks = useRef(new Map<string, EventCursor>());
  const docVersionSeqRef = useRef(0);
  const dispatchedTaskIdsRef = useRef<Set<string>>(new Set());
  const seenTaskEventsRef = useRef<Set<string>>(new Set());
  const selectedTaskIdRef = useRef<string | null>(null);
  selectedTaskIdRef.current = selectedTaskId;
  const userClearedTaskSelectionRef = useRef(false);
  const taskWorkspaceIdRef = useRef<string | null>(null);
  const attachSeqRef = useRef(0);
  const taskRunnerFilterRef = useRef<AgentRunnerKind | "all">("all");
  const metricsTablesRef = useRef<MetricsTableSummary[]>([]);
  metricsTablesRef.current = metricsTables;
  const m2InFlightRef = useRef<Promise<SnapshotCursor[]> | null>(null);
  const m2PendingRerunRef = useRef<{
    requestedFilePath?: string | null;
    forceReplaceEditor: boolean;
    waiters: Array<(cursors: SnapshotCursor[]) => void>;
  } | null>(null);
  const m2DebounceRef = useRef<{
    timer: number;
    requestedFilePath?: string | null;
    forceReplaceEditor: boolean;
    waiters: Array<(cursors: SnapshotCursor[]) => void>;
  } | null>(null);

  const selectTask = useCallback((taskId: string | null) => {
    userClearedTaskSelectionRef.current = taskId === null;
    if (taskWorkspaceIdRef.current) {
      const key = `paperflow.empty-chat.${taskWorkspaceIdRef.current}`;
      if (taskId === null) window.sessionStorage.setItem(key, "true");
      else window.sessionStorage.removeItem(key);
    }
    setSelectedTaskId(taskId);
  }, []);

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

  const loadMaterials = useCallback(async (explicitSourceMode?: DocumentSourceMode | null) => {
    setMaterialsLoading(true);
    const resolvedMode =
      explicitSourceMode !== undefined ? explicitSourceMode : docSourceModeRef.current;
    const probeLegacyAssets = resolvedMode !== "v2_manuscript";
    const [
      refsRes,
      assetsRes,
      proposalsRes,
      doctorRes,
      metricsRes,
      figuresRes,
      agentOptsRes,
    ] = await Promise.allSettled([
      api.references(),
      probeLegacyAssets
        ? api.assets()
        : Promise.resolve({
            manifest_path: "",
            manifest_sha256: "",
            registered_at: null,
            manifest_version: 2,
            assets: [],
          }),
      api.wordProposals(),
      api.doctor(false),
      api.metricsTables(),
      api.figures(),
      api.agentOptions(),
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
    if (metricsRes.status === "fulfilled") {
      if (acceptSnapshot("/api/metrics/tables", metricsRes.value.event_cursor)) {
        setMetricsTables(metricsRes.value.tables);
      }
      setMetricsError(null);
    } else {
      const mErr = toApiError(metricsRes.reason);
      if (mErr.code !== "ERR_NETWORK" && mErr.code !== "ERR_NOT_FOUND") {
        setMetricsError(mErr.message);
      }
    }
    if (figuresRes.status === "fulfilled") {
      if (acceptSnapshot("/api/figures", figuresRes.value.event_cursor)) {
        setFigures(figuresRes.value.figures);
      }
      setFiguresError(null);
    } else {
      const fErr = toApiError(figuresRes.reason);
      if (fErr.code !== "ERR_NETWORK" && fErr.code !== "ERR_NOT_FOUND") {
        setFiguresError(fErr.message);
      }
    }
    if (agentOptsRes.status === "fulfilled") {
      setAgentOptions(agentOptsRes.value);
    }
    setWordProposals(proposalsRes.status === "fulfilled" ? proposalsRes.value.proposals : null);
    setDoctorPassed(doctorRes.status === "fulfilled" ? doctorRes.value.passed : null);
    setDoctorError(doctorRes.status === "rejected");
    setMaterialsLoading(false);
  }, [acceptSnapshot]);

  const refreshDiffsForWorktrees = useCallback(
    async (
      tasks: Array<{ task_id: string; status: string }>,
      worktreesCursor?: EventCursor,
    ): Promise<SnapshotCursor[]> => {
      const cursors: SnapshotCursor[] = [];
      if (worktreesCursor && !acceptSnapshot("/api/worktrees", worktreesCursor)) {
        return cursors;
      }
      const active = tasks.filter((item) => item.status === "diff_ready" || item.status === "partial");
      if (active.length === 0) {
        setPendingDiffs([]);
        return cursors;
      }
      const diffs = await Promise.allSettled(active.map((item) => api.worktreeDiff(item.task_id)));
      if (worktreesCursor && !acceptSnapshot("/api/worktrees", worktreesCursor)) return cursors;
      const acceptedById = new Map<string, BlockDiffDocument>();
      const preservedIds = new Set<string>();
      diffs.forEach((res, idx) => {
        const taskId = active[idx]?.task_id;
        if (res.status === "fulfilled") {
          const path = "/api/worktrees/" + res.value.task_id + "/diff";
          if (res.value.event_cursor) {
            cursors.push({ ...res.value.event_cursor, resource: path });
          }
          if (acceptSnapshot(path, res.value.event_cursor)) {
            acceptedById.set(res.value.task_id, res.value);
          } else {
            preservedIds.add(res.value.task_id);
          }
        } else if (taskId) {
          preservedIds.add(taskId);
        }
      });
      setPendingDiffs((prev) => {
        const prevById = new Map(prev.map((item) => [item.task_id, item]));
        const loaded: BlockDiffDocument[] = [];
        for (const item of active) {
          const fresh = acceptedById.get(item.task_id);
          if (fresh) {
            loaded.push(fresh);
          } else if (preservedIds.has(item.task_id)) {
            const existing = prevById.get(item.task_id);
            if (existing) loaded.push(existing);
          }
        }
        return loaded;
      });
      return cursors;
    },
    [acceptSnapshot],
  );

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
      docSourceModeRef.current = snap.source_mode;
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

  const executeLoadM2Data = useCallback(
    async (
      requestedFilePath?: string | null,
      options?: { forceReplaceEditor?: boolean },
    ): Promise<SnapshotCursor[]> => {
      const cursors: SnapshotCursor[] = [];
      const runnerArg = taskRunnerFilterRef.current === "all" ? undefined : taskRunnerFilterRef.current;
      const [docRes, wtRes, tasksRes, auditRes, annRes, metricsRes] = await Promise.allSettled([
        api.document(requestedFilePath === undefined ? activeFilePathRef.current ?? undefined : requestedFilePath ?? undefined),
        api.worktrees(),
        api.tasks(0, 50, runnerArg),
        api.auditAnnotations(),
        api.annotations(),
        api.metricsTables(),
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
          docSourceModeRef.current = null;
          setDocState(null);
        }
      }

      if (wtRes.status === "fulfilled") {
        const cursor = wtRes.value.event_cursor;
        if (cursor) cursors.push({ ...cursor, resource: "/api/worktrees" });
        if (acceptSnapshot("/api/worktrees", cursor)) {
          cursors.push(...(await refreshDiffsForWorktrees(wtRes.value.tasks, cursor)));
        }
      }

      if (tasksRes.status === "fulfilled") {
        const cursor = tasksRes.value.event_cursor;
        if (cursor) cursors.push({ ...cursor, resource: "/api/tasks" });
        if (acceptSnapshot("/api/tasks", cursor)) {
          if (cursor && cursor.workspace_id !== taskWorkspaceIdRef.current) {
            const previousWorkspace = taskWorkspaceIdRef.current;
            taskWorkspaceIdRef.current = cursor.workspace_id;
            const key = `paperflow.empty-chat.${cursor.workspace_id}`;
            if (previousWorkspace) {
              setSelectedTaskId(null);
              userClearedTaskSelectionRef.current = false;
            }
            if (userClearedTaskSelectionRef.current) window.sessionStorage.setItem(key, "true");
            else userClearedTaskSelectionRef.current = window.sessionStorage.getItem(key) === "true";
          }
          setAgentTasks(tasksRes.value.tasks);
          setSelectedTaskId((current) => {
            if (current !== null) return current;
            if (userClearedTaskSelectionRef.current) return null;
            return tasksRes.value.tasks[0]?.task_id ?? null;
          });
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

      if (metricsRes.status === "fulfilled") {
        if (acceptSnapshot("/api/metrics/tables", metricsRes.value.event_cursor)) {
          setMetricsTables(metricsRes.value.tables);
        }
        if (metricsRes.value.event_cursor) {
          cursors.push({ ...metricsRes.value.event_cursor, resource: "/api/metrics/tables" });
        }
      }

      return cursors;
    },
    [acceptSnapshot, applyAuditSnapshot, applyReviewSnapshot, applyServerDocument, refreshDiffsForWorktrees],
  );

  const runSingleFlightM2 = useCallback(
    (
      requestedFilePath?: string | null,
      options?: { forceReplaceEditor?: boolean },
    ): Promise<SnapshotCursor[]> => {
      if (m2InFlightRef.current) {
        return new Promise<SnapshotCursor[]>((resolve) => {
          const pending = m2PendingRerunRef.current;
          if (pending) {
            if (requestedFilePath !== undefined) {
              pending.requestedFilePath = requestedFilePath;
            }
            pending.forceReplaceEditor =
              pending.forceReplaceEditor || Boolean(options?.forceReplaceEditor);
            pending.waiters.push(resolve);
          } else {
            m2PendingRerunRef.current = {
              requestedFilePath,
              forceReplaceEditor: Boolean(options?.forceReplaceEditor),
              waiters: [resolve],
            };
          }
        });
      }

      const promise = (async () => {
        let nextReq = requestedFilePath;
        let nextForce = Boolean(options?.forceReplaceEditor);
        let currentWaiters: Array<(cursors: SnapshotCursor[]) => void> = [];
        try {
          while (true) {
            const cursors = await executeLoadM2Data(nextReq, { forceReplaceEditor: nextForce });
            for (const resolve of currentWaiters) {
              resolve(cursors);
            }
            const pending = m2PendingRerunRef.current;
            if (!pending) {
              return cursors;
            }
            m2PendingRerunRef.current = null;
            nextReq = pending.requestedFilePath;
            nextForce = pending.forceReplaceEditor;
            currentWaiters = pending.waiters;
          }
        } finally {
          const dangling = m2PendingRerunRef.current;
          if (dangling) {
            m2PendingRerunRef.current = null;
            for (const resolve of dangling.waiters) {
              resolve([]);
            }
          }
          m2InFlightRef.current = null;
        }
      })();
      m2InFlightRef.current = promise;
      return promise;
    },
    [executeLoadM2Data],
  );

  const loadM2Data = useCallback(
    (
      requestedFilePath?: string | null,
      options?: { forceReplaceEditor?: boolean; coalesceMs?: number },
    ): Promise<SnapshotCursor[]> => {
      const coalesceMs = options?.coalesceMs ?? 0;
      if (coalesceMs > 0) {
        return new Promise<SnapshotCursor[]>((resolve) => {
          const existing = m2DebounceRef.current;
          if (existing) {
            window.clearTimeout(existing.timer);
            if (requestedFilePath !== undefined) {
              existing.requestedFilePath = requestedFilePath;
            }
            existing.forceReplaceEditor =
              existing.forceReplaceEditor || Boolean(options?.forceReplaceEditor);
            existing.waiters.push(resolve);
            existing.timer = window.setTimeout(() => {
              const batch = m2DebounceRef.current;
              m2DebounceRef.current = null;
              if (!batch) return;
              void runSingleFlightM2(batch.requestedFilePath, {
                forceReplaceEditor: batch.forceReplaceEditor,
              }).then((cursors) => {
                for (const w of batch.waiters) w(cursors);
              });
            }, coalesceMs);
            return;
          }
          const waiters = [resolve];
          const timer = window.setTimeout(() => {
            const batch = m2DebounceRef.current;
            m2DebounceRef.current = null;
            if (!batch) return;
            void runSingleFlightM2(batch.requestedFilePath, {
              forceReplaceEditor: batch.forceReplaceEditor,
            }).then((cursors) => {
              for (const w of batch.waiters) w(cursors);
            });
          }, coalesceMs);
          m2DebounceRef.current = {
            timer,
            requestedFilePath,
            forceReplaceEditor: Boolean(options?.forceReplaceEditor),
            waiters,
          };
        });
      }

      const pendingDebounce = m2DebounceRef.current;
      let mergedForce = Boolean(options?.forceReplaceEditor);
      let debouncedWaiters: Array<(cursors: SnapshotCursor[]) => void> = [];
      if (pendingDebounce) {
        window.clearTimeout(pendingDebounce.timer);
        m2DebounceRef.current = null;
        mergedForce = mergedForce || pendingDebounce.forceReplaceEditor;
        debouncedWaiters = pendingDebounce.waiters;
      }

      return runSingleFlightM2(requestedFilePath, { forceReplaceEditor: mergedForce }).then(
        (cursors) => {
          for (const w of debouncedWaiters) w(cursors);
          return cursors;
        },
      );
    },
    [runSingleFlightM2],
  );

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
      if (workspacePayload.document_available !== false) {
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
      if (workspacePayload.initialized || workspacePayload.document_available === undefined) {
        void loadMaterials(docSourceModeRef.current);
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
      if (m2DebounceRef.current) {
        window.clearTimeout(m2DebounceRef.current.timer);
        const waiters = m2DebounceRef.current.waiters;
        m2DebounceRef.current = null;
        for (const w of waiters) w([]);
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
          selectTask(followup.task_id);
        }
        await loadM2Data(activeFilePathRef.current);
      } catch (cause) {
        setDiffError(toApiError(cause));
      } finally {
        setDiffBusy(false);
      }
    },
    [loadM2Data, selectTask],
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

  const handleCreateTask = useCallback(
    async (req: {
      skill: AgentSkill;
      instruction: string;
      scope: AgentTaskScope;
      refKeys: string[];
      metricTableIds: string[];
      figureKeys?: string[];
      runner?: AgentRunnerKind;
      model?: string | null;
    }) => {
      if (isDirtyRef.current && (!await flushSave() || isDirtyRef.current)) {
        throw new Error("请先保存当前文稿，再生成候选修改。");
      }
      const res = await api.createTask({
        skill: req.skill,
        instruction: req.instruction,
        scope: req.scope,
        runner: req.runner,
        model: req.model,
        ref_keys: req.refKeys,
        metric_table_ids: req.metricTableIds,
      });
      setAgentTasks((prev) => upsertAgentTask(prev, res.task));
      selectTask(res.task.task_id);
    },
    [flushSave, selectTask],
  );

  const handleRetryTask = useCallback(
    async (taskId: string, body: TaskRetryRequest) => {
      const res = await api.retryTask(taskId, body);
      setAgentTasks((prev) => upsertAgentTask(prev, res.task));
      selectTask(res.task.task_id);
    },
    [selectTask],
  );

  const handleChangeTaskRunnerFilter = useCallback(async (runner: AgentRunnerKind | "all") => {
    taskRunnerFilterRef.current = runner;
    setTaskRunnerFilter(runner);
    try {
      const res = await api.tasks(0, 50, runner === "all" ? undefined : runner);
      if (acceptSnapshot("/api/tasks", res.event_cursor)) {
        setAgentTasks(res.tasks);
      }
    } catch {
      // Keep current list filtered locally if request fails
    }
  }, [acceptSnapshot]);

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
      selectTask(res.task.task_id);
      await loadM2Data(activeFilePathRef.current);
      openRightInspector("ai");
      if (res.task.status === "succeeded" && res.task.worktree_task_id) {
        dispatchedTaskIdsRef.current.delete(res.task.task_id);
        changeView("diff");
      }
    },
    [changeView, flushSave, loadM2Data, openRightInspector, selectTask],
  );

  const handleRunAudit = useCallback(
    async (mode: "fact_check" | "reviewer_attack", sectionId?: string | null) => {
      if (isDirtyRef.current && (!await flushSave() || isDirtyRef.current)) {
        return;
      }
      setSaveError(null);
      try {
        const res = await api.runAudit({
          file_path: activeFilePathRef.current,
          section_id: sectionId ?? null,
          mode,
        });
        setAgentTasks((prev) => upsertAgentTask(prev, res.task));
        openRightInspector("evidence", { kind: "section" });
      } catch (cause) {
        setSaveError(toApiError(cause));
      }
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
        const tid = item.metric_ref.table_id;
        if (metricsTablesRef.current.length > 0 || !assets.some((a) => a.asset_id === tid)) {
          openRightInspector("evidence", { kind: "metrics", tableId: tid });
        } else {
          openRightInspector("evidence", { kind: "csv", assetId: tid });
        }
      } else {
        openRightInspector("evidence", { kind: "section" });
      }
    },
    [assets, openRightInspector],
  );

  const handleImportMetrics = useCallback(
    async (file: File) => {
      const res = await api.importMetrics(file);
      const listRes = await api.metricsTables().catch(() => null);
      if (listRes) {
        setMetricsTables(listRes.tables);
      } else {
        setMetricsTables((prev) => {
          const rest = prev.filter((t) => t.table_id !== res.table.table_id);
          return [
            ...rest,
            {
              table_id: res.table.table_id,
              name: res.table.name,
              row_count: res.table.rows.length,
              source_filename: res.table.source_filename ?? null,
              updated_at: res.table.updated_at ?? null,
            },
          ];
        });
      }
      setMetricsRefreshSeq((seq) => seq + 1);
      if (res.affected_references.length > 0) {
        setMetricDrift({
          tableId: res.table.table_id,
          tableName: res.table.name,
          affectedCount: res.affected_references.length,
        });
      }
      openRightInspector("evidence", { kind: "metrics", tableId: res.table.table_id });
    },
    [openRightInspector],
  );

  const handlePatchedMetricsTable = useCallback((res: MetricsTableDetailResponse) => {
    setMetricsTables((prev) =>
      prev.map((t) =>
        t.table_id === res.table.table_id
          ? {
              ...t,
              name: res.table.name,
              row_count: res.table.rows.length,
              updated_at: res.table.updated_at ?? t.updated_at,
            }
          : t,
      ),
    );
    if (res.affected_references.length > 0) {
      setMetricDrift({
        tableId: res.table.table_id,
        tableName: res.table.name,
        affectedCount: res.affected_references.length,
      });
    } else {
      setMetricDrift((prev) => (prev?.tableId === res.table.table_id ? null : prev));
    }
  }, []);

  const handleSyncMetricsDiff = useCallback(
    async (tableId: string) => {
      if (syncMetricsBusy) return;
      setSyncMetricsBusy(true);
      try {
        if (isDirtyRef.current && (!(await flushSave()) || isDirtyRef.current)) {
          return;
        }
        const res = await api.syncMetricsDiff({ table_id: tableId });
        dispatchedTaskIdsRef.current.add(res.task.task_id);
        setAgentTasks((prev) => upsertAgentTask(prev, res.task));
        selectTask(res.task.task_id);
        setMetricDrift(null);
        openRightInspector("ai");
        if (res.task.status === "succeeded" && res.task.worktree_task_id) {
          dispatchedTaskIdsRef.current.delete(res.task.task_id);
          await loadM2Data(activeFilePathRef.current);
          changeView("diff");
        }
      } finally {
        setSyncMetricsBusy(false);
      }
    },
    [changeView, flushSave, loadM2Data, openRightInspector, selectTask, syncMetricsBusy],
  );

  const handleUploadFigures = useCallback(
    async (files: File[]) => {
      let lastKey: string | null = null;
      for (const file of files) {
        const res = await api.uploadFigure(file);
        lastKey = res.figure.fig_key;
      }
      const listRes = await api.figures().catch(() => null);
      if (listRes) {
        setFigures(listRes.figures);
      }
      if (lastKey) {
        openRightInspector("evidence", { kind: "figure", figKey: lastKey });
      }
    },
    [openRightInspector],
  );

  const handleReorderFigures = useCallback(async (figKeys: string[]) => {
    const res = await api.reorderFigures(figKeys);
    setFigures(res.figures);
  }, []);

  const handleDeleteFigure = useCallback(async (figKey: string) => {
    const res = await api.deleteFigure(figKey);
    if (res.figures) {
      setFigures(res.figures);
    } else {
      setFigures((prev) => prev.filter((f) => f.fig_key !== figKey));
    }
  }, []);

  const handleUpdateFigure = useCallback(
    async (figKey: string, body: { caption?: string; ai_summary?: string }) => {
      const res = await api.updateFigure(figKey, body);
      setFigures((prev) => prev.map((f) => (f.fig_key === figKey ? res.figure : f)));
      return res.figure;
    },
    [],
  );

  const handleInsertFigure = useCallback(
    (figKey: string) => {
      if (!docState || docState.source_mode !== "v2_manuscript" || docState.read_only) return;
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
    [changeView, docState, handleChangeMarkdown, selectedSectionId],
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

  const recordSeenTaskEvent = useCallback((dedupeKey: string): boolean => {
    const seen = seenTaskEventsRef.current;
    if (seen.has(dedupeKey)) return false;
    seen.add(dedupeKey);
    while (seen.size > MAX_SEEN_TASK_EVENTS) {
      const oldest = seen.values().next().value;
      if (oldest === undefined) break;
      seen.delete(oldest);
    }
    return true;
  }, []);

  const applyTaskSseEvent = useCallback(
    (evt: SseEventMessage) => {
      const data = evt.data;
      const dedupeKey = `${data.workspace_id}:${data.server_epoch}:${data.event_id}:${evt.event}`;
      if (evt.event === "task.log") {
        if (!recordSeenTaskEvent(dedupeKey)) return true;
        const taskId = typeof data.task_id === "string" ? data.task_id : null;
        const payload = (data.payload ?? {}) as Record<string, unknown>;
        const line = typeof payload.line === "string" ? payload.line : null;
        if (taskId && line) {
          setTaskLogs((prev) => {
            const existing = prev[taskId] ?? [];
            const nextLines = [...existing, line].slice(-120);
            const next: Record<string, string[]> = { ...prev, [taskId]: nextLines };
            const keys = Object.keys(next);
            if (keys.length > MAX_CACHED_TASK_STREAMS) {
              for (const key of keys) {
                if (Object.keys(next).length <= MAX_CACHED_TASK_STREAMS) break;
                if (key !== taskId && key !== selectedTaskIdRef.current) {
                  delete next[key];
                }
              }
            }
            return next;
          });
        }
        return true;
      }
      if (evt.event === "task.token") {
        if (!recordSeenTaskEvent(dedupeKey)) return true;
        const taskId = typeof data.task_id === "string" ? data.task_id : null;
        const payload = (data.payload ?? {}) as Record<string, unknown>;
        const delta = typeof payload.delta === "string" ? payload.delta : "";
        if (taskId && delta) {
          setTaskTokens((prev) => {
            const combined = `${prev[taskId] ?? ""}${delta}`;
            const bounded =
              combined.length > MAX_TASK_TOKEN_CHARS
                ? combined.slice(-MAX_TASK_TOKEN_CHARS)
                : combined;
            const next: Record<string, string> = { ...prev, [taskId]: bounded };
            const keys = Object.keys(next);
            if (keys.length > MAX_CACHED_TASK_STREAMS) {
              for (const key of keys) {
                if (Object.keys(next).length <= MAX_CACHED_TASK_STREAMS) break;
                if (key !== taskId && key !== selectedTaskIdRef.current) {
                  delete next[key];
                }
              }
            }
            return next;
          });
        }
        return true;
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
        if (
          evt.event === "task.completed" ||
          evt.event === "task.failed" ||
          evt.event === "task.aborted"
        ) {
          if (taskId && taskId !== selectedTaskIdRef.current) {
            setTaskTokens((prev) => {
              if (!(taskId in prev)) return prev;
              const next = { ...prev };
              delete next[taskId];
              return next;
            });
            setTaskLogs((prev) => {
              if (!(taskId in prev)) return prev;
              const next = { ...prev };
              delete next[taskId];
              return next;
            });
          }
        }
        if (evt.event === "task.completed") {
          void loadM2Data(undefined, { coalesceMs: 150 }).then(() => {
            if (taskId && worktreeTaskId && dispatchedTaskIdsRef.current.has(taskId)) {
              dispatchedTaskIdsRef.current.delete(taskId);
              changeView("diff");
            }
          });
        } else if (evt.event === "task.failed" || evt.event === "task.aborted") {
          if (taskId) dispatchedTaskIdsRef.current.delete(taskId);
          void loadM2Data(undefined, { coalesceMs: 150 });
        }
        return true;
      }
      return false;
    },
    [changeView, loadM2Data, recordSeenTaskEvent],
  );

  // Live SSE Event Stream with atomic Snapshot Handoff
  useEffect(() => {
    if (typeof ReadableStream === "undefined" || !workspace ||
        (!workspace.initialized && workspace.document_available === false)) return;
    const refreshFigures = () => {
      void api.figures().then((res) => {
        if (acceptSnapshot("/api/figures", res.event_cursor)) setFigures(res.figures);
      }).catch(() => {});
    };
    const handleSseEvent = (evt: SseEventMessage) => {
      if (applyTaskSseEvent(evt)) return;
      const data = evt.data;

      if (evt.event === "metrics.drift_detected") {
        const payload = (data.payload ?? {}) as Record<string, unknown>;
        const tableId = typeof payload.table_id === "string" ? payload.table_id : null;
        const affectedCount =
          typeof payload.affected_count === "number" ? payload.affected_count : 0;
        if (tableId && affectedCount > 0) {
          const tableName =
            metricsTablesRef.current.find((t) => t.table_id === tableId)?.name ?? tableId;
          setMetricDrift({ tableId, tableName, affectedCount });
        }
        setMetricsRefreshSeq((seq) => seq + 1);
        return;
      }

      if (evt.event === "worktree.diff_ready" || evt.event === "worktree.comment_added") {
        const taskId = typeof data.task_id === "string" ? data.task_id : null;
        void loadM2Data(undefined, { coalesceMs: 150 }).then(() => {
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
          void loadM2Data(undefined, { coalesceMs: 150 });
        } else {
          if (paths.includes("/api/audit/annotations")) {
            void api.auditAnnotations().then(applyAuditSnapshot).catch(() => {});
          }
          if (paths.includes("/api/annotations")) {
            void api.annotations().then(applyReviewSnapshot).catch(() => {});
          }
        }
        if (paths.some((p) => p.startsWith("/api/metrics"))) {
          setMetricsRefreshSeq((seq) => seq + 1);
          void api
            .metricsTables()
            .then((res) => {
              if (acceptSnapshot("/api/metrics/tables", res.event_cursor)) {
                setMetricsTables(res.tables);
              }
            })
            .catch(() => {});
        }
        if (paths.some((p) => p.startsWith("/api/figures"))) {
          refreshFigures();
        }
        if (paths.includes("/api/document/history")) {
          void loadHistory();
        }
        if (paths.some((p) => p.startsWith("/api/rebuttal"))) {
          setRebuttalRefreshSeq((seq) => seq + 1);
        }
        if (paths.includes("/api/word/proposals")) {
          setWordReviewRefresh((seq) => seq + 1);
          void api.wordProposals().then((data) => setWordProposals(data.proposals)).catch(() => {});
        }
        if (paths.includes("/api/health") && typeof api.health === "function") {
          void api.health().then((h) => {
            if (h?.mode) setHealthMode(h.mode);
          }).catch(() => {});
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
        refreshFigures();
        const cursors = await loadM2Data();
        if (cursors.length === 0) throw new Error("Workspace snapshots unavailable");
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
  }, [
    acceptSnapshot,
    applyAuditSnapshot,
    applyReviewSnapshot,
    applyTaskSseEvent,
    changeView,
    loadHistory,
    loadM2Data,
    workspace?.initialized,
    workspace?.document_available,
  ]);

  // M4 Single-Task SSE Stream (/api/tasks/{id}/events) when inspecting a task in AI Assistant
  useEffect(() => {
    if (
      typeof ReadableStream === "undefined" ||
      rightMode === "collapsed" ||
      rightTab !== "ai" ||
      !selectedTaskId
    ) {
      setTaskSseConnected(false);
      return;
    }
    let active = true;
    const controller = new WorkspaceSseController(api.taskEventsUrl(selectedTaskId), {
      onSyncRequired: async () => {
        if (!active) return;
        setTaskSseConnected(true);
        try {
          const res = await api.task(selectedTaskId);
          if (active) {
            setAgentTasks((prev) => upsertAgentTask(prev, res.task));
          }
        } catch {
          // Task details may not be mocked in isolated unit tests
        }
        controller.completeSnapshotHandoff([]);
      },
      onEvent: (evt) => {
        if (active) {
          applyTaskSseEvent(evt);
        }
      },
      onStreamError: () => {
        if (active) setTaskSseConnected(false);
      },
    });
    controller.start();
    return () => {
      active = false;
      setTaskSseConnected(false);
      controller.stop();
    };
  }, [applyTaskSseEvent, rightMode, rightTab, selectedTaskId]);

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

  const handleBootstrapDemo = useCallback(
    async (force = false) => {
      setDemoBusy(true);
      setLoadError(null);
      try {
        await api.bootstrapDemo(force);
        setHealthMode("demo");
        await loadWorkspace();
      } catch (cause) {
        setLoadError(toApiError(cause));
      } finally {
        setDemoBusy(false);
      }
    },
    [loadWorkspace],
  );

  const handleDraftRebuttalWithAi = useCallback(
    async (item: RebuttalItem, targetSec: DocumentSection | null) => {
      const scope: AgentTaskScope = {
        file_path: targetSec?.file_path ?? null,
        section_id: targetSec?.section_id ?? null,
        rebuttal_item_id: item.item_id,
      };
      openRightInspector("ai");
      await handleCreateTask({
        skill: "rebuttal-draft",
        instruction: `Draft an evidence-grounded point-by-point reply for ${item.reviewer} #${item.order}: ${item.comment}`,
        scope,
        refKeys: references.slice(0, 8).map((r) => r.cite_key),
        metricTableIds: metricsTables.slice(0, 6).map((t) => t.table_id),
      });
    },
    [handleCreateTask, metricsTables, openRightInspector, references],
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
    selectedTaskId !== null
      ? agentTasks.find((task) => task.task_id === selectedTaskId) ?? null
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
        agentTasks={agentTasks}
        selectedTaskId={selectedTaskId}
        taskRunnerFilter={taskRunnerFilter}
        onChangeTaskRunnerFilter={(runner) => void handleChangeTaskRunnerFilter(runner)}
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
              wordProposals={wordProposals ?? []}
              onOpenWordProposal={(id) => {
                changeView("diff");
                setSelectedWordProposal(id);
              }}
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
              healthMode={healthMode}
              demoBusy={demoBusy}
              onBootstrapDemo={handleBootstrapDemo}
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
              {reviewTaskFilter ? (
                <button type="button" className="p-3 text-sm text-accent" onClick={() => setReviewTaskFilter(null)}>
                  查看全部候选修订
                </button>
              ) : null}
              <Review
                onProposalsChanged={loadWorkspace}
                refreshSeq={wordReviewRefresh}
                initialSelection={reviewTaskFilter ?? selectedWordProposal}
                sections={sections}
                docSections={docState?.sections ?? []}
                docSha256={docState?.doc_sha256 ?? null}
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
        taskTokens={taskTokens}
        taskSseConnected={taskSseConnected}
        onCreateTask={handleCreateTask}
        onAbortTask={handleAbortTask}
        onRetryTask={handleRetryTask}
        onNewChatTask={() => selectTask(null)}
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
        metricsTables={metricsTables}
        metricsRefreshSeq={metricsRefreshSeq}
        syncMetricsBusy={syncMetricsBusy}
        onPatchedMetricsTable={handlePatchedMetricsTable}
        onSyncMetricsDiff={handleSyncMetricsDiff}
        figures={figures}
        onUpdateFigure={handleUpdateFigure}
        onInsertFigure={handleInsertFigure}
        agentOptions={agentOptions}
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
        onClose={() => setSettingsOpen(false)}
        onMaterialsChanged={() => void loadMaterials()}
        onAgentChanged={() => {
          void api.agentOptions().then(setAgentOptions).catch(() => {});
        }}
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
