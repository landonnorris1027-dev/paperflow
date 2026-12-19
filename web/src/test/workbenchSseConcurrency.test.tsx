import { act, renderHook, waitFor } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { useRef } from "react";

import { api } from "../api/client";
import type { BlockDiffDocument, EventCursor } from "../api/types";
import { useWorkbenchSse } from "../hooks/useWorkbenchSse";

function cursor(eventId = 10): EventCursor {
  return { workspace_id: "0123456789abcdef", server_epoch: "epoch-stage-c", event_id: eventId };
}

function makeDiff(taskId: string, marker = "candidate"): BlockDiffDocument {
  return {
    ok: true,
    task_id: taskId,
    base_commit: "b".repeat(40),
    current_head_commit: "b".repeat(40),
    current_doc_sha256: "a".repeat(64),
    has_concurrent_user_edits: false,
    hunks: [
      {
        hunk_id: `${taskId}-hunk`,
        file_path: "manuscript/paper.md",
        section_id: "intro",
        op: "replace",
        before_start_line: 1,
        before_end_line: 1,
        after_start_line: 1,
        after_end_line: 1,
        before_markdown: "Before",
        after_markdown: `After ${marker}`,
        unified_patch: "@@ -1,1 +1,1 @@",
        status: "pending",
        comments: [],
      },
    ],
    event_cursor: cursor(),
  };
}

function makeWorktreeTask(taskId: string, status: "diff_ready" | "partial" | "failed" = "diff_ready") {
  return {
    task_id: taskId,
    branch_name: `pf/wt/${taskId}`,
    worktree_path: `.paperflow/worktrees/${taskId}`,
    base_commit: "b".repeat(40),
    head_commit: status === "failed" ? null : "c".repeat(40),
    status,
    target_files: ["manuscript/paper.md"],
    created_at: "2026-12-19T00:00:00Z",
    cleaned_at: null,
  };
}

function mockSnapshotApis(tasks: ReturnType<typeof makeWorktreeTask>[]) {
  vi.spyOn(api, "document").mockResolvedValue({
    ok: true,
    source_mode: "v2_manuscript",
    read_only: false,
    migration_available: false,
    file_path: "manuscript/paper.md",
    files: ["manuscript/paper.md"],
    content: "<!-- pf:sec=intro -->\n## 1. Intro\n\nBefore\n",
    doc_sha256: "a".repeat(64),
    head_commit: "b".repeat(40),
    pending_diff_count: tasks.length,
    sections: [
      {
        section_id: "intro",
        title: "1. Intro",
        file_path: "manuscript/paper.md",
        level: 2,
        start_line: 1,
        end_line: 4,
      },
    ],
    event_cursor: cursor(),
  });
  vi.spyOn(api, "worktrees").mockResolvedValue({
    ok: true,
    tasks,
    pending_counts: Object.fromEntries(tasks.map((t) => [t.task_id, 1])),
    event_cursor: cursor(),
  });
  vi.spyOn(api, "tasks").mockResolvedValue({
    ok: true,
    tasks: [],
    total: 0,
    event_cursor: cursor(),
  });
  vi.spyOn(api, "auditAnnotations").mockResolvedValue({
    ok: true,
    annotations: [],
    counts: { verified: 0, warning: 0, mismatch: 0, risk: 0 },
    event_cursor: cursor(),
  });
  vi.spyOn(api, "annotations").mockResolvedValue({
    ok: true,
    annotations: [],
    event_cursor: cursor(),
  });
  vi.spyOn(api, "metricsTables").mockResolvedValue({
    ok: true,
    tables: [],
    manifest_sha256: null,
    event_cursor: cursor(),
  });
}

function renderSse(
  acceptSnapshot: (path: string, eventCursor?: EventCursor) => boolean,
  setPendingDiffs: (updater: BlockDiffDocument[] | ((prev: BlockDiffDocument[]) => BlockDiffDocument[])) => void,
) {
  return renderHook(() => {
    const sseRef = useRef(null);
    const resourceWatermarks = useRef(new Map());
    const refreshFilePathRef = useRef<string | null>(null);
    const docSha256Ref = useRef<string | null>(null);
    const taskRunnerFilterRef = useRef<"all">("all");
    const taskStatusFilterRef = useRef<"all">("all");
    const taskSearchQueryRef = useRef("");
    const dispatchedTaskIdsRef = useRef(new Set<string>());
    const metricsTablesRef = useRef([]);
    return useWorkbenchSse({
      sseRef,
      resourceWatermarks,
      acceptSnapshot,
      workspace: null,
      refreshFilePathRef,
      docSha256Ref,
      failDocumentLoad: vi.fn(),
      applyServerDocument: vi.fn(),
      taskRunnerFilterRef,
      taskStatusFilterRef,
      taskSearchQueryRef,
      syncTasksSnapshot: vi.fn(),
      applyTaskSseEvent: vi.fn(() => false),
      dispatchedTaskIdsRef,
      setPendingDiffs,
      setAuditAnnotations: vi.fn(),
      setAuditMetricCoverage: vi.fn(),
      setReviewAnnotations: vi.fn(),
      setMetricsTables: vi.fn(),
      metricsTablesRef,
      setMetricDrift: vi.fn(),
      setMetricsRefreshSeq: vi.fn(),
      setFigures: vi.fn(),
      setRebuttalRefreshSeq: vi.fn(),
      setWordReviewRefresh: vi.fn(),
      setWordProposals: vi.fn(),
      setHealthMode: vi.fn(),
      loadHistory: vi.fn(async () => {}),
      changeView: vi.fn(),
    });
  });
}

describe("workbench snapshot diff loading", () => {
  beforeEach(() => {
    vi.restoreAllMocks();
  });

  it("bounds concurrent worktree diff fetches and still loads every candidate", async () => {
    const taskIds = Array.from({ length: 12 }, (_, i) => `task-${String(i + 1).padStart(2, "0")}`);
    const tasks = taskIds.map((id) => makeWorktreeTask(id));
    tasks.push(makeWorktreeTask("task-failed", "failed"));
    mockSnapshotApis(tasks);

    let inFlight = 0;
    let maxInFlight = 0;
    const started: string[] = [];
    const pending = new Map<
      string,
      { resolve: (value: BlockDiffDocument) => void; reject: (reason: unknown) => void }
    >();
    vi.spyOn(api, "worktreeDiff").mockImplementation(
      (taskId) =>
        new Promise<BlockDiffDocument>((resolve, reject) => {
          inFlight += 1;
          maxInFlight = Math.max(maxInFlight, inFlight);
          started.push(taskId);
          pending.set(taskId, {
            resolve: (value) => {
              inFlight -= 1;
              resolve(value);
            },
            reject: (reason) => {
              inFlight -= 1;
              reject(reason);
            },
          });
        }),
    );

    let pendingState: BlockDiffDocument[] = [];
    const setPendingDiffs = vi.fn(
      (updater: BlockDiffDocument[] | ((prev: BlockDiffDocument[]) => BlockDiffDocument[])) => {
        pendingState = typeof updater === "function" ? updater(pendingState) : updater;
      },
    );
    const { result } = renderSse(() => true, setPendingDiffs);

    let loadPromise!: Promise<unknown>;
    act(() => {
      loadPromise = result.current.loadM2Data("manuscript/paper.md");
    });

    await waitFor(() => expect(started).toHaveLength(4));
    expect(maxInFlight).toBe(4);

    for (let guard = 0; guard < taskIds.length * 3; guard += 1) {
      await Promise.resolve();
      const next = pending.entries().next();
      if (next.done) break;
      const [taskId, control] = next.value;
      pending.delete(taskId);
      await act(async () => {
        control.resolve(makeDiff(taskId));
        await Promise.resolve();
      });
    }

    await act(async () => {
      await loadPromise;
    });

    expect(started).toHaveLength(taskIds.length);
    expect(maxInFlight).toBeLessThanOrEqual(4);
    expect(pendingState.map((item) => item.task_id)).toEqual(taskIds);
    expect(pendingState[11].hunks[0].after_markdown).toBe("After candidate");
  });

  it("keeps previous candidates when a refresh fails or a diff cursor is rejected, and refreshes on file switch", async () => {
    const tasks = ["task-a", "task-b", "task-c"].map((id) => makeWorktreeTask(id));
    mockSnapshotApis(tasks);

    let phase: "initial" | "refresh" | "recovered" = "initial";
    const stalePath = "/api/worktrees/task-c/diff";
    let acceptSnapshot = (_path: string) => true;
    const worktreeDiff = vi.spyOn(api, "worktreeDiff").mockImplementation(async (taskId) => {
      if (phase === "refresh" && taskId === "task-b") throw new Error("diff endpoint unavailable");
      return makeDiff(taskId, phase === "initial" ? "old" : "fresh");
    });

    let pendingState: BlockDiffDocument[] = [];
    const setPendingDiffs = vi.fn(
      (updater: BlockDiffDocument[] | ((prev: BlockDiffDocument[]) => BlockDiffDocument[])) => {
        pendingState = typeof updater === "function" ? updater(pendingState) : updater;
      },
    );
    const { result } = renderSse((path) => acceptSnapshot(path), setPendingDiffs);

    await act(async () => {
      await result.current.loadM2Data("manuscript/paper.md");
    });
    expect(pendingState.map((item) => item.hunks[0].after_markdown)).toEqual([
      "After old",
      "After old",
      "After old",
    ]);

    phase = "refresh";
    acceptSnapshot = (path) => path !== stalePath;
    await act(async () => {
      await result.current.loadM2Data("manuscript/02_method.md");
    });
    expect(api.document).toHaveBeenLastCalledWith("manuscript/02_method.md");
    expect(pendingState.map((item) => item.task_id)).toEqual(["task-a", "task-b", "task-c"]);
    expect(pendingState.map((item) => item.hunks[0].after_markdown)).toEqual([
      "After fresh",
      "After old",
      "After old",
    ]);
    expect(worktreeDiff).toHaveBeenCalledTimes(6);

    // Recovery: after the failed endpoint and stale cursor recover, all candidates refresh.
    phase = "recovered";
    acceptSnapshot = () => true;
    await act(async () => {
      await result.current.loadM2Data("manuscript/03_result.md");
    });
    expect(api.document).toHaveBeenLastCalledWith("manuscript/03_result.md");
    expect(pendingState.map((item) => item.hunks[0].after_markdown)).toEqual([
      "After fresh",
      "After fresh",
      "After fresh",
    ]);
  });
});
