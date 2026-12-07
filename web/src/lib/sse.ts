import type { EventCursor } from "../api/types";

export interface SseBusinessEnvelope {
  workspace_id: string;
  server_epoch: string;
  event_id: number;
  timestamp: string;
  task_id: string | null;
  payload: Record<string, unknown>;
}

export interface SseControlConnected {
  workspace_id: string;
  server_epoch: string;
  latest_event_id: number;
}

export interface SseControlReset {
  reason: "server_restarted" | "buffer_overflow" | "invalid_cursor" | "workspace_changed";
  workspace_id: string;
  server_epoch: string;
  latest_event_id: number;
}

export interface SseEventMessage {
  event: string;
  data: SseBusinessEnvelope;
}

export type SnapshotCursor = EventCursor & { resource?: string };

export interface WorkspaceSseCallbacks {
  onControlReset?: (reset: SseControlReset) => void;
  onSyncRequired: () => Promise<void>;
  onEvent: (msg: SseEventMessage) => void;
  onStreamError?: (status: number) => void;
}

/**
 * Coordinates SSE stream connection, composite cursor tracking, buffering during
 * snapshot handoff, and deterministic post-snapshot replay (`event_id > cursor.event_id`).
 */
export class WorkspaceSseController {
  private workspaceId: string | null = null;
  private serverEpoch: string | null = null;
  private lastCursor: string | null = null;
  private buffering = true;
  private syncPending = false;
  private buffer: SseEventMessage[] = [];
  private closed = false;
  private abortController: AbortController | null = null;
  private reconnectTimer: number | null = null;
  private reconnectAttempt = 0;

  constructor(
    private readonly url: string,
    private readonly callbacks: WorkspaceSseCallbacks,
  ) {}

  start(): void {
    this.closed = false;
    this.reconnectAttempt = 0;
    void this.connectLoop();
  }

  stop(): void {
    this.closed = true;
    this.reconnectAttempt = 0;
    this.syncPending = false;
    if (this.reconnectTimer !== null) {
      window.clearTimeout(this.reconnectTimer);
      this.reconnectTimer = null;
    }
    this.abortController?.abort();
    this.abortController = null;
  }

  getState(): {
    workspaceId: string | null;
    serverEpoch: string | null;
    lastCursor: string | null;
    buffering: boolean;
  } {
    return {
      workspaceId: this.workspaceId,
      serverEpoch: this.serverEpoch,
      lastCursor: this.lastCursor,
      buffering: this.buffering,
    };
  }

  /**
   * Called by the consumer once REST snapshots have been fetched and applied.
   * Returns false if `snapshotCursor` belongs to a different workspace or epoch
   * (meaning the server restarted or switched workspaces during snapshot fetch).
   */
  completeSnapshotHandoff(snapshotCursors: SnapshotCursor[]): boolean {
    if (!this.workspaceId || !this.serverEpoch) return false;
    for (const cur of snapshotCursors) {
      if (cur.workspace_id !== this.workspaceId || cur.server_epoch !== this.serverEpoch) {
        this.buffering = true;
        // Reconnect for the new epoch before requesting snapshots again.
        this.lastCursor = null;
        this.syncPending = false;
        if (this.abortController) {
          this.abortController.abort();
          this.scheduleReconnect();
        } else {
          void this.triggerSync();
        }
        return false;
      }
    }
    const resourceCursors = new Map(snapshotCursors.flatMap((cursor) =>
      cursor.resource ? [[cursor.resource, cursor.event_id] as const] : [],
    ));
    const fallbackCursors = snapshotCursors.filter((cursor) => !cursor.resource);
    const fallbackWaterMark =
      fallbackCursors.length > 0
        ? fallbackCursors.reduce(
            (min, c) => (c.event_id < min ? c.event_id : min),
            Number.MAX_SAFE_INTEGER,
          )
        : null;
    const pending = this.buffer.sort((a, b) => a.data.event_id - b.data.event_id);
    this.buffer = [];
    this.buffering = false;
    this.syncPending = false;
    for (const msg of pending) {
      const eventId = msg.data.event_id;
      if (fallbackWaterMark !== null && eventId <= fallbackWaterMark) continue;
      if (msg.event === "audit.updated") {
        const cursorId = resourceCursors.get("/api/audit/annotations");
        if (cursorId !== undefined && eventId <= cursorId) continue;
      } else if (
        msg.event === "worktree.diff_ready" ||
        msg.event === "worktree.comment_added"
      ) {
        const cursorId = resourceCursors.get("/api/worktrees");
        if (cursorId !== undefined && eventId <= cursorId) continue;
      } else if (msg.event === "metrics.drift_detected") {
        const cursorId = resourceCursors.get("/api/metrics/tables");
        if (cursorId !== undefined && eventId <= cursorId) continue;
      } else if (
        msg.event.startsWith("task.") &&
        msg.event !== "task.log" &&
        msg.event !== "task.token"
      ) {
        const cursorId = resourceCursors.get("/api/tasks");
        if (cursorId !== undefined && eventId <= cursorId) continue;
      }
      if (msg.event === "resource.invalidated" && Array.isArray(msg.data.payload.paths)) {
        const paths = msg.data.payload.paths.filter((path) => {
          if (typeof path !== "string") return false;
          const cursorId = resourceCursors.get(path);
          return cursorId === undefined || eventId > cursorId;
        });
        if (paths.length > 0) {
          this.callbacks.onEvent({
            ...msg, data: { ...msg.data, payload: { ...msg.data.payload, paths } },
          });
        }
      } else {
        this.callbacks.onEvent(msg);
      }
    }
    return true;
  }

  private async triggerSync(): Promise<void> {
    this.syncPending = true;
    try {
      await this.callbacks.onSyncRequired();
    } catch {
      // Reset syncPending in finally so subsequent reconnects or control frames can retry
    } finally {
      this.syncPending = false;
    }
  }

  private async connectLoop(): Promise<void> {
    if (this.closed) return;
    const controller = new AbortController();
    this.abortController = controller;
    const headers: Record<string, string> = { Accept: "text/event-stream" };
    if (this.lastCursor) {
      headers["Last-Event-ID"] = this.lastCursor;
    }

    try {
      const res = await fetch(this.url, {
        headers,
        cache: "no-store",
        signal: controller.signal,
      });
      if (!res.ok || !res.body) {
        if (res.status >= 400 && res.status < 500) {
          this.closed = true;
          this.callbacks.onStreamError?.(res.status);
          return;
        }
        this.scheduleReconnect();
        return;
      }
      await this.readStream(res.body);
    } catch {
      // Network interruption or abort handled below
    }
    if (!this.closed) {
      this.scheduleReconnect();
    }
  }

  private scheduleReconnect(): void {
    if (this.closed || this.reconnectTimer !== null) return;
    const baseDelay = Math.min(30_000, 1000 * 2 ** this.reconnectAttempt);
    const jitter = Math.floor(Math.random() * 400);
    this.reconnectAttempt = Math.min(this.reconnectAttempt + 1, 6);
    this.reconnectTimer = window.setTimeout(() => {
      this.reconnectTimer = null;
      void this.connectLoop();
    }, baseDelay + jitter);
  }

  private async readStream(stream: ReadableStream<Uint8Array>): Promise<void> {
    const reader = stream.getReader();
    const decoder = new TextDecoder("utf-8");
    let textBuffer = "";
    try {
      while (!this.closed) {
        const { done, value } = await reader.read();
        if (done) break;
        textBuffer += decoder.decode(value, { stream: true }).replace(/\r\n/g, "\n");
        let boundary = textBuffer.indexOf("\n\n");
        while (boundary !== -1) {
          const rawBlock = textBuffer.slice(0, boundary);
          textBuffer = textBuffer.slice(boundary + 2);
          this.handleBlock(rawBlock);
          boundary = textBuffer.indexOf("\n\n");
        }
      }
    } finally {
      reader.releaseLock();
    }
  }

  /** Public for unit tests simulating raw SSE frames. */
  handleBlock(rawBlock: string): void {
    const lines = rawBlock.split("\n");
    let eventName = "message";
    let eventId: string | null = null;
    const dataLines: string[] = [];
    for (const line of lines) {
      if (!line || line.startsWith(":")) continue;
      if (line.startsWith("event:")) {
        eventName = line.slice(6).trim();
      } else if (line.startsWith("id:")) {
        eventId = line.slice(3).trim();
      } else if (line.startsWith("data:")) {
        dataLines.push(line.slice(5).trimStart());
      }
    }
    if (dataLines.length === 0) return;
    let parsed: unknown;
    try {
      parsed = JSON.parse(dataLines.join("\n"));
    } catch {
      return;
    }

    if (eventName === "stream.reset") {
      const reset = parsed as SseControlReset;
      this.reconnectAttempt = 0;
      this.workspaceId = reset.workspace_id;
      this.serverEpoch = reset.server_epoch;
      this.lastCursor = `${reset.workspace_id}:${reset.server_epoch}:${reset.latest_event_id}`;
      this.buffering = true;
      this.buffer = [];
      this.callbacks.onControlReset?.(reset);
      void this.triggerSync();
      return;
    }

    if (eventName === "stream.connected") {
      const conn = parsed as SseControlConnected;
      this.reconnectAttempt = 0;
      const changed =
        this.workspaceId !== conn.workspace_id || this.serverEpoch !== conn.server_epoch;
      if (changed) this.buffer = [];
      this.workspaceId = conn.workspace_id;
      this.serverEpoch = conn.server_epoch;
      this.lastCursor = `${conn.workspace_id}:${conn.server_epoch}:${conn.latest_event_id}`;
      if (changed || (this.buffering && !this.syncPending)) {
        this.buffering = true;
        void this.triggerSync();
      }
      return;
    }

    const envelope = parsed as SseBusinessEnvelope;
    if (
      (this.workspaceId && envelope.workspace_id !== this.workspaceId) ||
      (this.serverEpoch && envelope.server_epoch !== this.serverEpoch)
    ) {
      // Cross-workspace guard: ignore stale event from another workspace
      return;
    }
    this.lastCursor =
      eventId ?? `${envelope.workspace_id}:${envelope.server_epoch}:${envelope.event_id}`;
    const msg: SseEventMessage = { event: eventName, data: envelope };
    if (this.buffering) {
      this.buffer.push(msg);
    } else {
      this.callbacks.onEvent(msg);
    }
  }
}
