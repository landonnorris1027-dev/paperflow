import { useCallback, useRef } from "react";

import type { EventCursor } from "../api/types";
import type { WorkspaceSseController } from "../lib/sse";

export function useWatermarkGuard() {
  const sseRef = useRef<WorkspaceSseController | null>(null);
  const resourceWatermarks = useRef(new Map<string, EventCursor>());

  const acceptSnapshot = useCallback((path: string, cursor?: EventCursor) => {
    if (!cursor) return true;
    const stream = sseRef.current?.getState();
    if (
      stream?.serverEpoch &&
      (stream.workspaceId !== cursor.workspace_id || stream.serverEpoch !== cursor.server_epoch)
    ) {
      return false;
    }
    const previous = resourceWatermarks.current.get(path);
    if (
      previous?.workspace_id === cursor.workspace_id &&
      previous.server_epoch === cursor.server_epoch &&
      previous.event_id > cursor.event_id
    ) {
      return false;
    }
    resourceWatermarks.current.set(path, cursor);
    return true;
  }, []);

  return {
    sseRef,
    resourceWatermarks,
    acceptSnapshot,
  };
}
