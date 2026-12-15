import { useCallback, useEffect, useRef, useState } from "react";
import type { MutableRefObject } from "react";

import { api, toApiError, type ApiError } from "../api/client";
import type {
  ActiveInstanceInfo,
  AgentPermissionChoice,
  AgentRunnerKind,
  AgentTask,
  AgentTaskStatus,
  EventCursor,
  TaskDetailResponse,
  TaskListResponse,
} from "../api/types";
import type {
  RightInspectorMode,
  RightInspectorTab,
} from "../components/workbench/RightInspector";
import type { WorkbenchView } from "../components/workbench/TopBar";
import { WorkspaceSseController, type SnapshotCursor, type SseEventMessage } from "../lib/sse";
import {
  MAX_CACHED_TASK_STREAMS,
  MAX_SEEN_TASK_EVENTS,
  MAX_TASK_TOKEN_CHARS,
  upsertAgentTask,
} from "../lib/workbenchRouting";

const TASK_PAGE_SIZE = 50;

function mergeTopTasksWithLoadedTail(
  freshTop: AgentTask[],
  prevList: AgentTask[],
  activeRunner: AgentRunnerKind | "all",
  activeStatus: AgentTaskStatus | "all",
): AgentTask[] {
  if (prevList.length <= TASK_PAGE_SIZE && !freshTop.length) {
    return [];
  }
  const freshMap = new Map(freshTop.map((t) => [t.task_id, t]));
  const tail = prevList.filter((item) => {
    if (freshMap.has(item.task_id)) return false;
    if (activeRunner !== "all" && item.runner !== activeRunner) return false;
    if (activeStatus !== "all" && item.status !== activeStatus) return false;
    // Keep server matches from older pages, including result-only and scope matches.
    return true;
  });
  return [...freshTop, ...tail];
}

export function useTaskStream({
  rightMode,
  rightTab,
  activeFilePathRef,
  loadM2DataRef,
  acceptSnapshot,
  changeView,
  setDiffError,
}: {
  rightMode: RightInspectorMode;
  rightTab: RightInspectorTab;
  activeFilePathRef: MutableRefObject<string | null>;
  loadM2DataRef: MutableRefObject<
    (
      requestedFilePath?: string | null,
      options?: { forceReplaceEditor?: boolean; coalesceMs?: number },
    ) => Promise<SnapshotCursor[]>
  >;
  acceptSnapshot: (path: string, cursor?: EventCursor) => boolean;
  changeView: (view: WorkbenchView) => void;
  setDiffError: (err: ApiError | null) => void;
}) {
  const [agentTasks, setAgentTasks] = useState<AgentTask[]>([]);
  const [tasksTotal, setTasksTotal] = useState<number>(0);
  const [tasksHasMore, setTasksHasMore] = useState<boolean>(false);
  const [tasksNextCursor, setTasksNextCursor] = useState<{
    before_created_at: string;
    before_task_id: string;
  } | null>(null);
  const [tasksLoading, setTasksLoading] = useState<boolean>(false);
  const [tasksLoadingMore, setTasksLoadingMore] = useState<boolean>(false);
  const [tasksError, setTasksError] = useState<string | null>(null);
  const [activeInstances, setActiveInstances] = useState<ActiveInstanceInfo[]>([]);
  const [currentInstanceId, setCurrentInstanceId] = useState<string | null>(null);

  const [taskRunnerFilter, setTaskRunnerFilter] = useState<AgentRunnerKind | "all">("all");
  const [taskStatusFilter, setTaskStatusFilter] = useState<AgentTaskStatus | "all">("all");
  const [taskSearchQuery, setTaskSearchQuery] = useState<string>("");
  const [selectedTaskId, setSelectedTaskId] = useState<string | null>(null);
  const [taskDetailsById, setTaskDetailsById] = useState<Record<string, TaskDetailResponse>>({});
  const [taskLogs, setTaskLogs] = useState<Record<string, string[]>>({});
  const [taskTokens, setTaskTokens] = useState<Record<string, string>>({});
  const [taskSseConnected, setTaskSseConnected] = useState(false);

  const dispatchedTaskIdsRef = useRef<Set<string>>(new Set());
  const seenTaskEventsRef = useRef<Set<string>>(new Set());
  const selectedTaskIdRef = useRef<string | null>(null);
  selectedTaskIdRef.current = selectedTaskId;
  const userClearedTaskSelectionRef = useRef(false);
  const taskWorkspaceIdRef = useRef<string | null>(null);

  const taskRunnerFilterRef = useRef<AgentRunnerKind | "all">("all");
  const taskStatusFilterRef = useRef<AgentTaskStatus | "all">("all");
  const taskSearchQueryRef = useRef<string>("");
  const extraPagesLoadedRef = useRef<boolean>(false);
  const nextCursorRef = useRef<{ before_created_at: string; before_task_id: string } | null>(null);
  const fetchSeqRef = useRef<number>(0);
  const fetchAbortRef = useRef<AbortController | null>(null);

  const applyTaskDetail = useCallback((res: TaskDetailResponse, newTaskEvent = false) => {
    setAgentTasks((prev) => {
      const filtered = taskRunnerFilterRef.current !== "all" ||
        taskStatusFilterRef.current !== "all" || Boolean(taskSearchQueryRef.current.trim());
      const existing = prev.find((item) => item.task_id === res.task.task_id);
      // A delayed inspector response can belong to a different page or a cleared
      // search. Keep its details below, without changing server page membership.
      if (!existing && (filtered || !newTaskEvent || res.task.finished_at)) return prev;
      if (existing?.finished_at && !res.task.finished_at) return prev;
      if (taskStatusFilterRef.current !== "all" && res.task.status !== taskStatusFilterRef.current) {
        return prev.filter((item) => item.task_id !== res.task.task_id);
      }
      return upsertAgentTask(prev, res.task);
    });
    setTaskDetailsById((prev) => ({
      ...prev,
      [res.task.task_id]: res,
    }));
    if (Array.isArray(res.logs) && res.logs.length > 0) {
      const lines = res.logs
        .map((entry) => (typeof entry.line === "string" ? entry.line : ""))
        .filter(Boolean);
      if (lines.length > 0) {
        setTaskLogs((prev) => {
          const existing = prev[res.task.task_id] ?? [];
          if (existing.length >= lines.length) return prev;
          return { ...prev, [res.task.task_id]: lines.slice(-120) };
        });
      }
    }
  }, []);

  const hydrateTaskDetail = useCallback(
    async (taskId: string) => {
      try {
        const res = await api.task(taskId);
        applyTaskDetail(res);
        return res;
      } catch {
        return null;
      }
    },
    [applyTaskDetail],
  );

  const selectTask = useCallback(
    (taskId: string | null) => {
      userClearedTaskSelectionRef.current = taskId === null;
      if (taskWorkspaceIdRef.current) {
        const key = `paperflow.empty-chat.${taskWorkspaceIdRef.current}`;
        if (taskId === null) window.sessionStorage.setItem(key, "true");
        else window.sessionStorage.removeItem(key);
      }
      setSelectedTaskId(taskId);
      if (taskId) {
        void hydrateTaskDetail(taskId);
      }
    },
    [hydrateTaskDetail],
  );

  const syncTasksSnapshot = useCallback(
    (tasksOrResponse: AgentTask[] | TaskListResponse, cursor?: EventCursor) => {
      const responseObj = Array.isArray(tasksOrResponse) ? null : tasksOrResponse;
      const tasks = Array.isArray(tasksOrResponse) ? tasksOrResponse : tasksOrResponse.tasks;
      const effectiveCursor = cursor ?? responseObj?.event_cursor;

      if (effectiveCursor && effectiveCursor.workspace_id !== taskWorkspaceIdRef.current) {
        const previousWorkspace = taskWorkspaceIdRef.current;
        taskWorkspaceIdRef.current = effectiveCursor.workspace_id;
        const key = `paperflow.empty-chat.${effectiveCursor.workspace_id}`;
        if (previousWorkspace) {
          setSelectedTaskId(null);
          userClearedTaskSelectionRef.current = false;
          extraPagesLoadedRef.current = false;
          nextCursorRef.current = null;
          setTasksNextCursor(null);
          setTaskDetailsById({});
        }
        if (userClearedTaskSelectionRef.current) window.sessionStorage.setItem(key, "true");
        else userClearedTaskSelectionRef.current = window.sessionStorage.getItem(key) === "true";
      }

      if (responseObj) {
        setTasksTotal(responseObj.total);
        if (responseObj.active_instances) {
          setActiveInstances(responseObj.active_instances);
        }
        if (responseObj.instance_id) {
          setCurrentInstanceId(responseObj.instance_id);
        }
      } else {
        setTasksTotal((prev) => Math.max(prev, tasks.length));
      }

      if (extraPagesLoadedRef.current) {
        setAgentTasks((prev) =>
          mergeTopTasksWithLoadedTail(
            tasks,
            prev,
            taskRunnerFilterRef.current,
            taskStatusFilterRef.current,
          ),
        );
      } else {
        setAgentTasks(tasks);
        const nextCur = responseObj?.next_cursor ?? null;
        nextCursorRef.current = nextCur;
        setTasksNextCursor(nextCur);
        setTasksHasMore(
          typeof responseObj?.has_more === "boolean"
            ? responseObj.has_more
            : (responseObj?.total ?? tasks.length) > tasks.length,
        );
      }

      setSelectedTaskId((current) => {
        if (current !== null) return current;
        if (userClearedTaskSelectionRef.current) return null;
        return tasks[0]?.task_id ?? null;
      });
    },
    [],
  );

  const fetchFilteredTasks = useCallback(
    async (opts?: {
      runner?: AgentRunnerKind | "all";
      status?: AgentTaskStatus | "all";
      q?: string;
      append?: boolean;
    }) => {
      const append = Boolean(opts?.append);
      const runnerVal = opts?.runner ?? taskRunnerFilterRef.current;
      const statusVal = opts?.status ?? taskStatusFilterRef.current;
      const queryVal = opts?.q ?? taskSearchQueryRef.current;

      if (!append) {
        extraPagesLoadedRef.current = false;
        nextCursorRef.current = null;
        setTasksNextCursor(null);
        setTasksLoading(true);
      } else {
        setTasksLoadingMore(true);
      }
      setTasksError(null);

      fetchAbortRef.current?.abort();
      const abortCtrl = new AbortController();
      fetchAbortRef.current = abortCtrl;
      const seq = ++fetchSeqRef.current;

      try {
        const cursor = append ? nextCursorRef.current : null;
        const usePositional =
          !append && statusVal === "all" && !queryVal.trim() && !cursor;
        const res = usePositional
          ? await api.tasks(0, TASK_PAGE_SIZE, runnerVal === "all" ? undefined : runnerVal)
          : await api.tasks({
              offset: 0,
              limit: TASK_PAGE_SIZE,
              runner: runnerVal === "all" ? undefined : runnerVal,
              status: statusVal === "all" ? undefined : statusVal,
              q: queryVal.trim() || undefined,
              before_created_at: cursor?.before_created_at,
              before_task_id: cursor?.before_task_id,
              signal: abortCtrl.signal,
            });
        if (seq !== fetchSeqRef.current) return;

        acceptSnapshot("/api/tasks", res.event_cursor);
        setTasksTotal(res.total);
        if (res.active_instances) setActiveInstances(res.active_instances);
        if (res.instance_id) setCurrentInstanceId(res.instance_id);

        if (append) {
          extraPagesLoadedRef.current = true;
          setAgentTasks((prev) => {
            const seen = new Set(prev.map((item) => item.task_id));
            const appended = res.tasks.filter((item) => !seen.has(item.task_id));
            return [...prev, ...appended];
          });
        } else {
          setAgentTasks(res.tasks);
        }

        const nextCur = res.next_cursor ?? null;
        nextCursorRef.current = nextCur;
        setTasksNextCursor(nextCur);
        setTasksHasMore(
          typeof res.has_more === "boolean" ? res.has_more : res.total > res.tasks.length,
        );
      } catch (cause) {
        if (abortCtrl.signal.aborted || seq !== fetchSeqRef.current) return;
        setTasksError(toApiError(cause).message || "加载任务列表失败");
      } finally {
        if (seq === fetchSeqRef.current) {
          setTasksLoading(false);
          setTasksLoadingMore(false);
        }
      }
    },
    [acceptSnapshot],
  );

  const handleChangeTaskFilters = useCallback(
    async (updates: {
      runner?: AgentRunnerKind | "all";
      status?: AgentTaskStatus | "all";
      q?: string;
    }) => {
      if (updates.runner !== undefined) {
        taskRunnerFilterRef.current = updates.runner;
        setTaskRunnerFilter(updates.runner);
      }
      if (updates.status !== undefined) {
        taskStatusFilterRef.current = updates.status;
        setTaskStatusFilter(updates.status);
      }
      if (updates.q !== undefined) {
        taskSearchQueryRef.current = updates.q;
        setTaskSearchQuery(updates.q);
      }
      await fetchFilteredTasks({
        runner: updates.runner ?? taskRunnerFilterRef.current,
        status: updates.status ?? taskStatusFilterRef.current,
        q: updates.q ?? taskSearchQueryRef.current,
        append: false,
      });
    },
    [fetchFilteredTasks],
  );

  const handleClearTaskFilters = useCallback(async () => {
    await handleChangeTaskFilters({ runner: "all", status: "all", q: "" });
  }, [handleChangeTaskFilters]);

  const handleLoadMoreTasks = useCallback(async () => {
    if (!nextCursorRef.current && agentTasks.length >= tasksTotal) return;
    if (!nextCursorRef.current && agentTasks.length > 0) {
      const tail = agentTasks[agentTasks.length - 1];
      nextCursorRef.current = {
        before_created_at: tail.created_at,
        before_task_id: tail.task_id,
      };
    }
    await fetchFilteredTasks({ append: true });
  }, [agentTasks, fetchFilteredTasks, tasksTotal]);

  const handleChangeTaskRunnerFilter = useCallback(
    async (runner: AgentRunnerKind | "all") => {
      await handleChangeTaskFilters({ runner });
    },
    [handleChangeTaskFilters],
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
              applyTaskDetail(res, evt.event === "task.queued" || evt.event === "task.started");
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
          void loadM2DataRef.current(undefined, { coalesceMs: 150 }).then(() => {
            if (taskId && worktreeTaskId && dispatchedTaskIdsRef.current.has(taskId)) {
              dispatchedTaskIdsRef.current.delete(taskId);
              changeView("diff");
            }
          });
        } else if (evt.event === "task.failed" || evt.event === "task.aborted") {
          if (taskId) dispatchedTaskIdsRef.current.delete(taskId);
          void loadM2DataRef.current(undefined, { coalesceMs: 150 });
        }
        return true;
      }
      return false;
    },
    [applyTaskDetail, changeView, loadM2DataRef, recordSeenTaskEvent],
  );

  // Hydrate persisted details/logs whenever selectedTaskId changes (survives task switching & restart)
  useEffect(() => {
    if (!selectedTaskId) return;
    void hydrateTaskDetail(selectedTaskId);
  }, [hydrateTaskDetail, selectedTaskId]);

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
            applyTaskDetail(res);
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
  }, [applyTaskDetail, applyTaskSseEvent, rightMode, rightTab, selectedTaskId]);

  const registerTask = useCallback(
    (task: AgentTask) => {
      setAgentTasks((prev) => upsertAgentTask(prev, task));
      setTasksTotal((prev) => prev + 1);
      selectTask(task.task_id);
    },
    [selectTask],
  );

  const handleAbortTask = useCallback(
    async (taskId: string) => {
      try {
        const res = await api.abortTask(taskId);
        setAgentTasks((prev) => upsertAgentTask(prev, res.task));
        await loadM2DataRef.current(activeFilePathRef.current);
      } catch (cause) {
        setDiffError(toApiError(cause));
      }
    },
    [activeFilePathRef, loadM2DataRef, setDiffError],
  );

  const handleReplyPermission = useCallback(
    async (taskId: string, requestId: string, decision: AgentPermissionChoice) => {
      const res = await api.replyTaskPermission(taskId, { request_id: requestId, decision });
      setAgentTasks((prev) => upsertAgentTask(prev, res.task));
    },
    [],
  );

  useEffect(() => {
    return () => {
      fetchAbortRef.current?.abort();
    };
  }, []);

  return {
    agentTasks,
    setAgentTasks,
    tasksTotal,
    tasksHasMore,
    tasksNextCursor,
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
    hydrateTaskDetail,
  };
}
