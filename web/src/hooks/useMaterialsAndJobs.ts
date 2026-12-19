import type { ConfirmDispatch } from "../components/workbench/TaskPreviewModal";
import { useCallback, useEffect, useRef, useState } from "react";
import type { MutableRefObject } from "react";

import { api, toApiError } from "../api/client";
import type {
  AgentOptionsResponse,
  AgentTask,
  DocumentSourceMode,
  EventCursor,
  ExperimentAsset,
  FigureRecord,
  MetricsTableDetailResponse,
  MetricsTableSummary,
  ReferenceSummary,
  SlotRow,
  WordProposal,
} from "../api/types";
import type { TrackedJobEntry } from "../components/workbench/LeftSidebar";
import type {
  EvidenceTarget,
  RightInspectorTab,
} from "../components/workbench/RightInspector";
import type { WorkbenchView } from "../components/workbench/TopBar";
import type { SnapshotCursor } from "../lib/sse";
import { sanitizeWriterMessage } from "../lib/uiText";
import { jobKindLabel, mergeTrackedJobs, upsertAgentTask } from "../lib/workbenchRouting";

export function useMaterialsAndJobs({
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
}: {
  confirmDispatch: ConfirmDispatch;
  legacySectionId: string | null;
  docSourceModeRef: MutableRefObject<DocumentSourceMode | null>;
  isDirtyRef: MutableRefObject<boolean>;
  activeFilePathRef: MutableRefObject<string | null>;
  acceptSnapshot: (path: string, cursor?: EventCursor) => boolean;
  flushSave: (overrideExpectedSha256?: string) => Promise<boolean>;
  openRightInspector: (tab: RightInspectorTab, target?: EvidenceTarget) => void;
  changeView: (view: WorkbenchView) => void;
  selectTask: (taskId: string | null) => void;
  setAgentTasks: (updater: (prev: AgentTask[]) => AgentTask[]) => void;
  dispatchedTaskIdsRef: MutableRefObject<Set<string>>;
  loadM2DataRef: MutableRefObject<
    (
      requestedFilePath?: string | null,
      options?: { forceReplaceEditor?: boolean; coalesceMs?: number },
    ) => Promise<SnapshotCursor[]>
  >;
}) {
  const [doctorPassed, setDoctorPassed] = useState<boolean | null>(null);
  const [doctorError, setDoctorError] = useState(false);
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
  const [agentOptionsLoading, setAgentOptionsLoading] = useState(false);
  const [agentOptionsError, setAgentOptionsError] = useState<string | null>(null);
  const [materialsLoading, setMaterialsLoading] = useState(true);
  const [referencesError, setReferencesError] = useState<string | null>(null);
  const [assetsError, setAssetsError] = useState<string | null>(null);
  const [trackedJobs, setTrackedJobs] = useState<TrackedJobEntry[]>([]);
  const [activeJobId, setActiveJobId] = useState<string | null>(null);
  const [jobLookupBusy, setJobLookupBusy] = useState(false);
  const [jobLookupError, setJobLookupError] = useState<string | null>(null);
  const [wordProposals, setWordProposals] = useState<WordProposal[] | null>(null);

  const metricsTablesRef = useRef<MetricsTableSummary[]>([]);
  metricsTablesRef.current = metricsTables;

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

  const materialEpoch = useRef(0);
  const agentEpoch = useRef(0);
  const doctorEpoch = useRef(0);

  const refreshAgentOptions = useCallback(async (opts?: { refresh?: boolean }) => {
    const epoch = ++agentEpoch.current;
    setAgentOptionsLoading(true);
    setAgentOptionsError(null);
    try {
      const value = await api.agentOptions(opts?.refresh ? { refresh: true } : undefined);
      if (epoch !== agentEpoch.current) return;
      setAgentOptions(value);
      return true;
    } catch (cause) {
      if (epoch !== agentEpoch.current) return;
      setAgentOptions(null);
      setAgentOptionsError(sanitizeWriterMessage(toApiError(cause).message));
    } finally {
      if (epoch === agentEpoch.current) {
        setAgentOptionsLoading(false);
      }
    }
  }, []);

  const loadMaterials = useCallback(async (
    explicitSourceMode?: DocumentSourceMode | null,
    options?: { skipAgentOptions?: boolean },
  ) => {
    const epoch = ++materialEpoch.current;
    const dEpoch = ++doctorEpoch.current;
    if (!options?.skipAgentOptions) void refreshAgentOptions();
    void api.doctor(false).then((value) => {
      if (dEpoch === doctorEpoch.current) {
        setDoctorPassed(value.passed);
        setDoctorError(false);
      }
    }).catch(() => {
      if (dEpoch === doctorEpoch.current) {
        setDoctorPassed(null);
        setDoctorError(true);
      }
    });
    setMaterialsLoading(true);
    const resolvedMode =
      explicitSourceMode !== undefined ? explicitSourceMode : docSourceModeRef.current;
    const probeLegacyAssets = resolvedMode !== "v2_manuscript";
    const [
      refsRes,
      assetsRes,
      proposalsRes,
      metricsRes,
      figuresRes,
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
      api.metricsTables(),
      api.figures(),
    ]);
    if (epoch !== materialEpoch.current) return;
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
    setWordProposals(proposalsRes.status === "fulfilled" ? proposalsRes.value.proposals : null);
    setMaterialsLoading(false);
  }, [acceptSnapshot, docSourceModeRef, refreshAgentOptions]);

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
        const body = { table_id: tableId };
        const res = await confirmDispatch("/api/metrics/sync-diff", body,
          (options) => api.syncMetricsDiff({ ...body, ...options }), [tableId]);
        if (!res) return;
        dispatchedTaskIdsRef.current.add(res.task.task_id);
        setAgentTasks((prev) => upsertAgentTask(prev, res.task));
        selectTask(res.task.task_id);
        setMetricDrift(null);
        openRightInspector("ai");
        if (res.task.status === "succeeded" && res.task.worktree_task_id) {
          dispatchedTaskIdsRef.current.delete(res.task.task_id);
          await loadM2DataRef.current(activeFilePathRef.current);
          changeView("diff");
        }
      } finally {
        setSyncMetricsBusy(false);
      }
    },
    [
      activeFilePathRef,
      changeView,
      dispatchedTaskIdsRef,
      flushSave,
      isDirtyRef,
      loadM2DataRef,
      openRightInspector,
      selectTask,
      setAgentTasks,
      confirmDispatch,
      syncMetricsBusy,
    ],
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

  return {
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
    setAgentOptions,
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
  };
}
