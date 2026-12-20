import type { AgentRunnerKind } from "../../../api/types";

export interface WritingPinnedModel {
  runner: AgentRunnerKind;
  model: string;
  effort?: string | null;
}

export interface WritingPreferences {
  auto: boolean;
  pinned?: WritingPinnedModel;
}

const PREFIX = "paperflow.writing.v1:";
const CHANGED = "paperflow:writing";
const MAX_PREFERENCES_BYTES = 4 * 1024;
const MAX_MODEL_LENGTH = 512;
const MAX_EFFORT_LENGTH = 64;
const RUNNER_KINDS: readonly AgentRunnerKind[] = [
  "codex",
  "claude_code",
  "cursor",
  "openai_compat",
  "opencode",
  "grok",
  "antigravity",
];

function storage(): Storage | null {
  try {
    return typeof window === "undefined" ? null : window.localStorage;
  } catch {
    return null;
  }
}

function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === "object" && value !== null && !Array.isArray(value);
}

function jsonBytes(value: unknown): number | null {
  try {
    const serialized = JSON.stringify(value);
    if (typeof serialized !== "string") return null;
    return new TextEncoder().encode(serialized).length;
  } catch {
    return null;
  }
}

export function writingPreferencesKey(workspaceKey: string): string {
  // Match pickerMemory so no absolute manuscript path is written to storage keys.
  const id = Array.from(workspaceKey || "local").reduce(
    (hash, c) => BigInt.asUintN(64, (hash ^ BigInt(c.codePointAt(0)!)) * 1099511628211n),
    14695981039346656037n,
  );
  return PREFIX + "workspace:" + id.toString(16);
}

function isRunnerKind(value: unknown): value is AgentRunnerKind {
  return typeof value === "string" && (RUNNER_KINDS as readonly string[]).includes(value);
}

function strictWritingPreferences(input: unknown): WritingPreferences | null {
  const inputBytes = jsonBytes(input);
  if (inputBytes === null || inputBytes > MAX_PREFERENCES_BYTES || !isRecord(input)) {
    return null;
  }
  if (typeof input.auto !== "boolean") return null;

  let pinned: WritingPinnedModel | undefined;
  if (input.pinned !== undefined && input.pinned !== null) {
    if (!isRecord(input.pinned)) return null;
    const raw = input.pinned;
    if (!isRunnerKind(raw.runner)) return null;
    if (typeof raw.model !== "string" || raw.model.length > MAX_MODEL_LENGTH) return null;
    let effort: string | null | undefined;
    if (raw.effort !== undefined) {
      if (raw.effort !== null
          && (typeof raw.effort !== "string" || raw.effort.length > MAX_EFFORT_LENGTH)) {
        return null;
      }
      effort = raw.effort;
    }
    pinned = {
      runner: raw.runner,
      model: raw.model,
      ...(effort !== undefined ? { effort } : {}),
    };
  }

  const result: WritingPreferences = pinned ? { auto: input.auto, pinned } : { auto: input.auto };
  const resultBytes = jsonBytes(result);
  if (resultBytes === null || resultBytes > MAX_PREFERENCES_BYTES) return null;
  return result;
}

export function normalizeWritingPreferences(input: unknown): WritingPreferences {
  if (!isRecord(input) || typeof input.auto !== "boolean") return { auto: false };
  const auto = input.auto;
  const rawPinned = input.pinned;
  if (rawPinned === undefined || rawPinned === null) return { auto };
  if (!isRecord(rawPinned)
      || !isRunnerKind(rawPinned.runner)
      || typeof rawPinned.model !== "string"
      || rawPinned.model.length > MAX_MODEL_LENGTH) {
    return { auto: false };
  }
  let effort: string | null | undefined;
  if (rawPinned.effort !== undefined) {
    if (rawPinned.effort !== null
        && (typeof rawPinned.effort !== "string"
          || rawPinned.effort.length > MAX_EFFORT_LENGTH)) {
      return { auto: false };
    }
    effort = rawPinned.effort;
  }
  return {
    auto,
    pinned: {
      runner: rawPinned.runner,
      model: rawPinned.model,
      ...(effort !== undefined ? { effort } : {}),
    },
  };
}

function desktopBridge(): {
  read: () => unknown;
  write: (preferences: WritingPreferences) => unknown;
} | null {
  if (typeof window === "undefined") return null;
  const desktop = window.paperflowWorkbench;
  if (!desktop || typeof desktop.readWritingPreferences !== "function"
      || typeof desktop.writeWritingPreferences !== "function") {
    return null;
  }
  return {
    read: () => desktop.readWritingPreferences!(),
    write: (preferences) => desktop.writeWritingPreferences!(preferences),
  };
}

function notifyChanged(): void {
  try {
    window.dispatchEvent(new Event(CHANGED));
  } catch {
    /* Storage succeeded even if no listener can be notified. */
  }
}

export function readWritingPreferences(workspaceKey: string): WritingPreferences {
  const bridge = desktopBridge();
  if (bridge) {
    try {
      return normalizeWritingPreferences(bridge.read());
    } catch {
      return { auto: false };
    }
  }
  const store = storage();
  if (!store) return { auto: false };
  try {
    const raw = store.getItem(writingPreferencesKey(workspaceKey));
    if (!raw || raw.length > MAX_PREFERENCES_BYTES
        || new TextEncoder().encode(raw).length > MAX_PREFERENCES_BYTES) {
      return { auto: false };
    }
    return normalizeWritingPreferences(JSON.parse(raw));
  } catch {
    return { auto: false };
  }
}

export function writeWritingPreferences(
  workspaceKey: string,
  preferences: WritingPreferences,
): boolean {
  const normalized = strictWritingPreferences(preferences);
  if (!normalized) return false;
  const serialized = JSON.stringify(normalized);
  if (new TextEncoder().encode(serialized).length > MAX_PREFERENCES_BYTES) return false;

  const bridge = desktopBridge();
  if (bridge) {
    try {
      if (bridge.write(normalized) !== true) return false;
      notifyChanged();
      return true;
    } catch {
      return false;
    }
  }

  const store = storage();
  if (!store) return false;
  try {
    store.setItem(writingPreferencesKey(workspaceKey), serialized);
    notifyChanged();
    return true;
  } catch {
    return false;
  }
}

export function subscribeWritingPreferences(listener: () => void): () => void {
  if (typeof window === "undefined") return () => {};
  window.addEventListener(CHANGED, listener);
  window.addEventListener("storage", listener);
  return () => {
    window.removeEventListener(CHANGED, listener);
    window.removeEventListener("storage", listener);
  };
}
