import type { WritingPreferencesStore } from "./writing-preferences";

export interface WritingPreferencesJournal {
  origin: string;
  preferences: Pick<WritingPreferencesStore, "read" | "write">;
}

interface FrameLike {
  url?: string | null;
}

export type WritingPreferencesIpcDecision =
  | { allowed: true; operation: "read" }
  | { allowed: true; operation: "write"; value: unknown }
  | {
      allowed: false;
      reason: "unregistered_sender" | "not_main_frame" | "origin_mismatch" | "invalid_arguments";
    };

function isBoundOriginUrl(url: unknown, origin: string): boolean {
  if (typeof url !== "string" || typeof origin !== "string" || !origin) return false;
  if (!url.startsWith(origin + "/")) return false;
  try {
    const parsed = new URL(url);
    return parsed.protocol === "http:" && parsed.origin === origin;
  } catch {
    return false;
  }
}

export function authorizeWritingPreferencesIpc(
  journal: WritingPreferencesJournal | undefined,
  senderFrame: FrameLike | null | undefined,
  mainFrame: FrameLike | null | undefined,
  operation: "read" | "write",
  args: readonly unknown[],
): WritingPreferencesIpcDecision {
  if (!journal) return { allowed: false, reason: "unregistered_sender" };
  if (!senderFrame || !mainFrame || senderFrame !== mainFrame) {
    return { allowed: false, reason: "not_main_frame" };
  }
  if (!isBoundOriginUrl(senderFrame.url, journal.origin)) {
    return { allowed: false, reason: "origin_mismatch" };
  }
  if (operation === "read") {
    return args.length === 0
      ? { allowed: true, operation: "read" }
      : { allowed: false, reason: "invalid_arguments" };
  }
  if (operation === "write") {
    return args.length === 1 && args[0] !== undefined
      ? { allowed: true, operation: "write", value: args[0] }
      : { allowed: false, reason: "invalid_arguments" };
  }
  return { allowed: false, reason: "invalid_arguments" };
}

export function handleWritingPreferencesIpc(
  journal: WritingPreferencesJournal | undefined,
  senderFrame: FrameLike | null | undefined,
  mainFrame: FrameLike | null | undefined,
  args: readonly unknown[],
): unknown {
  const operation = args.length === 0 ? "read" : "write";
  const decision = authorizeWritingPreferencesIpc(journal, senderFrame, mainFrame, operation, args);
  if (!decision.allowed) return false;
  try {
    return decision.operation === "read"
      ? journal!.preferences.read()
      : journal!.preferences.write(decision.value);
  } catch {
    return false;
  }
}
