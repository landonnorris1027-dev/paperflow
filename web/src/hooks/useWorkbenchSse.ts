import { useCallback, useEffect, useRef } from "react";
import type { MutableRefObject } from "react";

import { api } from "../api/client";
import type {
  AgentRunnerKind,
  AgentTask,
  AgentTaskStatus,
  AuditAnnotation,
  AuditMetricCoverage,
  BlockDiffDocument,
  DocumentSnapshot,
  EventCursor,
  FigureRecord,
  MetricsTableSummary,
  ReviewAnnotation,
  TaskListResponse,
  WordProposal,
  WorkspaceSnapshot,
} from "../api/types";
import type { WorkbenchView } from "../components/workbench/TopBar";
import { WorkspaceSseController, type SnapshotCursor, type SseEventMessage } from "../lib/sse";

const WORKTREE_DIFF_CONCURRENCY = 4;

async function fetchWorktreeDiffs(
  active: Array<{ task_id: string }>,
): Promise<PromiseSettledResult<BlockDiffDocument>[]> {
  const results: PromiseSettledResult<BlockDiffDocument>[] = new Array(active.length);
  let nextIndex = 0;
  const worker = async () => {
    while (nextIndex < active.length) {
      const index = nextIndex++;
      try {
        results[index] = {
          status: "fulfilled",
          value: await api.worktreeDiff(active[index].task_id),
        };
      } catch (reason) {
        results[index] = { status: "rejected", reason };
      }
    }
  };
  const workerCount = Math.min(WORKTREE_DIFF_CONCURRENCY, active.length);
  await Promise.all(Array.from({ length: workerCount }, () => worker()));
  return results;
}

export function useWorkbenchSse({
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
}: {
  sseRef: MutableRefObject<WorkspaceSseController | null>;
  resourceWatermarks: MutableRefObject<Map<string, EventCursor>>;
  acceptSnapshot: (path: string, cursor?: EventCursor) => boolean;
  workspace: WorkspaceSnapshot | null;
  refreshFilePathRef: MutableRefObject<string | null>;
  docSha256Ref: MutableRefObject<string | null>;
  failDocumentLoad: (file: string | null, cause: unknown) => void;
  applyServerDocument: (
    snap: DocumentSnapshot,
    targetFile: string | null,
    forceReplaceEditor: boolean,
  ) => void;
  taskRunnerFilterRef: MutableRefObject<AgentRunnerKind | "all">;
  taskStatusFilterRef?: MutableRefObject<AgentTaskStatus | "all">;
  taskSearchQueryRef?: MutableRefObject<string>;
  syncTasksSnapshot: (tasksOrResponse: AgentTask[] | TaskListResponse, cursor?: EventCursor) => void;
  applyTaskSseEvent: (evt: SseEventMessage) => boolean;
  dispatchedTaskIdsRef: MutableRefObject<Set<string>>;
  setPendingDiffs: (updater: BlockDiffDocument[] | ((prev: BlockDiffDocument[]) => BlockDiffDocument[])) => void;
  setAuditAnnotations: (items: AuditAnnotation[]) => void;
  setAuditMetricCoverage?: (coverage: AuditMetricCoverage | null) => void;
  setReviewAnnotations: (items: ReviewAnnotation[]) => void;
  setMetricsTables: (items: MetricsTableSummary[]) => void;
  metricsTablesRef: MutableRefObject<MetricsTableSummary[]>;
  setMetricDrift: (drift: { tableId: string; tableName: string; affectedCount: number } | null) => void;
  setMetricsRefreshSeq: (updater: (seq: number) => number) => void;
  setFigures: (items: FigureRecord[]) => void;
  setRebuttalRefreshSeq: (updater: (seq: number) => number) => void;
  setWordReviewRefresh: (updater: (seq: number) => number) => void;
  setWordProposals: (items: WordProposal[] | null) => void;
  setHealthMode: (mode: string) => void;
  loadHistory: () => Promise<void>;
  changeView: (view: WorkbenchView) => void;
}) {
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

  const applyAuditSnapshot = useCallback(
    (snapshot: Awaited<ReturnType<typeof api.auditAnnotations>>) => {
      if (!acceptSnapshot("/api/audit/annotations", snapshot.event_cursor)) return;
      setAuditAnnotations(snapshot.annotations);
      setAuditMetricCoverage?.(snapshot.metric_coverage ?? null);
    },
    [acceptSnapshot, setAuditAnnotations, setAuditMetricCoverage],
  );

  const applyReviewSnapshot = useCallback(
    (snapshot: Awaited<ReturnType<typeof api.annotations>>) => {
      if (acceptSnapshot("/api/annotations", snapshot.event_cursor)) {
        setReviewAnnotations(snapshot.annotations);
      }
    },
    [acceptSnapshot, setReviewAnnotations],
  );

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
      const diffs = await fetchWorktreeDiffs(active);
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
    [acceptSnapshot, setPendingDiffs],
  );

  const executeLoadM2Data = useCallback(
    async (
      requestedFilePath?: string | null,
      options?: { forceReplaceEditor?: boolean },
    ): Promise<SnapshotCursor[]> => {
      const cursors: SnapshotCursor[] = [];
      const runnerArg = taskRunnerFilterRef.current === "all" ? undefined : taskRunnerFilterRef.current;
      const statusArg =
        taskStatusFilterRef && taskStatusFilterRef.current !== "all"
          ? taskStatusFilterRef.current
          : undefined;
      const qArg = taskSearchQueryRef?.current.trim() || undefined;
      const requested = requestedFilePath ?? refreshFilePathRef.current;
      const [docRes, wtRes, tasksRes, auditRes, annRes, metricsRes] = await Promise.allSettled([
        api.document(requested ?? undefined),
        api.worktrees(),
        statusArg === undefined && qArg === undefined
          ? api.tasks(0, 50, runnerArg)
          : api.tasks({ offset: 0, limit: 50, runner: runnerArg, status: statusArg, q: qArg }),
        api.auditAnnotations(),
        api.annotations(),
        api.metricsTables(),
      ]);

      if (docRes.status === "fulfilled") {
        let snap = docRes.value;
        let targetFile = requested ?? snap.file_path;
        let failure: unknown;
        if (snap.source_mode === "v2_manuscript" && !requested && snap.files.length > 1) {
          targetFile = snap.files[0];
          try {
            const chapter = await api.document(targetFile);
            if (chapter.event_cursor.workspace_id !== snap.event_cursor.workspace_id ||
                chapter.event_cursor.server_epoch !== snap.event_cursor.server_epoch ||
                chapter.file_path !== targetFile || !chapter.files.includes(targetFile)) {
              throw new Error("章节响应与工作区或文件不一致。");
            }
            snap = chapter;
          } catch (cause) {
            failure = cause;
            snap = {...snap, file_path:null, read_only:true};
          }
        }
        if (snap.event_cursor) cursors.push({ ...snap.event_cursor, resource: "/api/document" });
        if (acceptSnapshot("/api/document", snap.event_cursor)) {
          applyServerDocument(snap, targetFile, Boolean(options?.forceReplaceEditor));
          if (failure) failDocumentLoad(targetFile, failure);
        }
      } else {
        failDocumentLoad(requested, docRes.reason);
      }

      if (wtRes.status === "fulfilled") {
        const cursor = wtRes.value.event_cursor;
        if (cursor) cursors.push({ ...cursor, resource: "/api/worktrees" });
        if (acceptSnapshot("/api/worktrees", cursor)) {
          cursors.push(...(await refreshDiffsForWorktrees(wtRes.value.tasks, cursor)));
        }
      }

      if (
        tasksRes.status === "fulfilled" &&
        (runnerArg ?? "all") === taskRunnerFilterRef.current &&
        (statusArg ?? "all") === (taskStatusFilterRef?.current ?? "all") &&
        (qArg ?? "") === (taskSearchQueryRef?.current.trim() ?? "")
      ) {
        const cursor = tasksRes.value.event_cursor;
        if (cursor) cursors.push({ ...cursor, resource: "/api/tasks" });
        if (acceptSnapshot("/api/tasks", cursor)) {
          syncTasksSnapshot(tasksRes.value, cursor);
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
    [
      acceptSnapshot,
      refreshFilePathRef,
      applyAuditSnapshot,
      applyReviewSnapshot,
      applyServerDocument,
      failDocumentLoad,
      refreshDiffsForWorktrees,
      setMetricsTables,
      syncTasksSnapshot,
      taskRunnerFilterRef,
    ],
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

  useEffect(() => {
    return () => {
      if (m2DebounceRef.current) {
        window.clearTimeout(m2DebounceRef.current.timer);
        const waiters = m2DebounceRef.current.waiters;
        m2DebounceRef.current = null;
        for (const w of waiters) w([]);
      }
    };
  }, []);

  // Live SSE Event Stream with atomic Snapshot Handoff
  useEffect(() => {
    if (
      typeof ReadableStream === "undefined" ||
      !workspace ||
      workspace.document_available === false
    ) {
      return;
    }
    const refreshFigures = () => {
      void api
        .figures()
        .then((res) => {
          if (acceptSnapshot("/api/figures", res.event_cursor)) setFigures(res.figures);
        })
        .catch(() => {});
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
        const refreshWorkspace = paths.some(
          (p) =>
            p.startsWith("/api/document") ||
            p.startsWith("/api/worktrees") ||
            p.startsWith("/api/tasks"),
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
          void api
            .wordProposals()
            .then((data) => setWordProposals(data.proposals))
            .catch(() => {});
        }
        if (paths.includes("/api/health") && typeof api.health === "function") {
          void api
            .health()
            .then((h) => {
              if (h?.mode) setHealthMode(h.mode);
            })
            .catch(() => {});
        }
      }
    };

    const controller = new WorkspaceSseController("/api/events", {
      onControlReset: () => {
        resourceWatermarks.current.clear();
        setAuditAnnotations([]);
        setAuditMetricCoverage?.(null);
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
    dispatchedTaskIdsRef,
    docSha256Ref,
    loadHistory,
    loadM2Data,
    metricsTablesRef,
    setAuditAnnotations,
    setAuditMetricCoverage,
    setFigures,
    setHealthMode,
    setMetricDrift,
    setMetricsRefreshSeq,
    setMetricsTables,
    setRebuttalRefreshSeq,
    setReviewAnnotations,
    setWordProposals,
    setWordReviewRefresh,
    workspace?.initialized,
    workspace?.document_available,
  ]);

  return {
    loadM2Data,
  };
}
