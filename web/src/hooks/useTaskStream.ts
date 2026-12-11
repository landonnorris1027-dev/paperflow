import { useCallback, useEffect, useRef, useState } from "react";
import type { MutableRefObject } from "react";

import { api, toApiError, type ApiError } from "../api/client";
import type {
  AgentPermissionChoice,
  AgentRunnerKind,
  AgentSkill,
  AgentTask,
  AgentTaskScope,
  EventCursor,
  TaskRetryRequest,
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

export function useTaskStream({
  rightMode,
  rightTab,
  isDirtyRef,
  activeFilePathRef,
  flushSave,
  loadM2DataRef,
  acceptSnapshot,
  changeView,
  setDiffError,
}: {
  rightMode: RightInspectorMode;
  rightTab: RightInspectorTab;
  isDirtyRef: MutableRefObject<boolean>;
  activeFilePathRef: MutableRefObject<string | null>;
  flushSave: (overrideExpectedSha256?: string) => Promise<boolean>;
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
  const [taskRunnerFilter, setTaskRunnerFilter] = useState<AgentRunnerKind | "all">("all");
  const [selectedTaskId, setSelectedTaskId] = useState<string | null>(null);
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

  const selectTask = useCallback((taskId: string | null) => {
    userClearedTaskSelectionRef.current = taskId === null;
    if (taskWorkspaceIdRef.current) {
      const key = `paperflow.empty-chat.${taskWorkspaceIdRef.current}`;
      if (taskId === null) window.sessionStorage.setItem(key, "true");
      else window.sessionStorage.removeItem(key);
    }
    setSelectedTaskId(taskId);
  }, []);

  const syncTasksSnapshot = useCallback((tasks: AgentTask[], cursor?: EventCursor) => {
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
    setAgentTasks(tasks);
    setSelectedTaskId((current) => {
      if (current !== null) return current;
      if (userClearedTaskSelectionRef.current) return null;
      return tasks[0]?.task_id ?? null;
    });
  }, []);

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
    [changeView, loadM2DataRef, recordSeenTaskEvent],
  );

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
    [flushSave, isDirtyRef, selectTask],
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

  return {
    agentTasks,
    setAgentTasks,
    taskRunnerFilter,
    selectedTaskId,
    taskLogs,
    taskTokens,
    taskSseConnected,
    dispatchedTaskIdsRef,
    taskRunnerFilterRef,
    selectTask,
    syncTasksSnapshot,
    applyTaskSseEvent,
    handleCreateTask,
    handleRetryTask,
    handleChangeTaskRunnerFilter,
    handleAbortTask,
    handleReplyPermission,
  };
}
