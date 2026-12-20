import { createHash, randomUUID } from "node:crypto";
import { lstatSync, mkdirSync, readFileSync, realpathSync, renameSync, rmSync, writeFileSync } from "node:fs";
import { basename, join, normalize } from "node:path";

// Only these writer settings are ever kept on disk; manuscripts, credentials
// and renderer-supplied paths are neither accepted nor persisted.
export const WRITING_PREFERENCES_RUNNERS = [
  "codex",
  "claude_code",
  "cursor",
  "openai_compat",
  "opencode",
  "grok",
  "antigravity",
] as const;

export type WritingRunnerKind = (typeof WRITING_PREFERENCES_RUNNERS)[number];

export interface WritingPinnedModel {
  runner: WritingRunnerKind;
  model: string;
  effort?: string | null;
}

export interface WritingPreferences {
  auto: boolean;
  pinned?: WritingPinnedModel;
}

export const MAX_WRITING_PREFERENCES_BYTES = 4 * 1024;
export const MAX_WRITING_MODEL_LENGTH = 512;
export const MAX_WRITING_EFFORT_LENGTH = 64;
export const MAX_WRITING_PREFERENCES_DEPTH = 8;
export const MAX_WRITING_PREFERENCES_KEYS = 32;
export const MAX_WRITING_PREFERENCES_TOTAL_KEYS = 64;

const DEFAULT_PREFERENCES: WritingPreferences = { auto: false };

function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === "object" && value !== null && !Array.isArray(value);
}

function isPlainObject(value: unknown): value is Record<string, unknown> {
  if (typeof value !== "object" || value === null || Array.isArray(value)) return false;
  const prototype = Object.getPrototypeOf(value);
  return prototype === Object.prototype || prototype === null;
}

function isRunnerKind(value: unknown): value is WritingRunnerKind {
  return typeof value === "string"
    && (WRITING_PREFERENCES_RUNNERS as readonly string[]).includes(value);
}

/**
 * Reject oversized, deeply nested, cyclic or non-plain payloads before any
 * JSON serialization happens in the main process. Extra plain fields remain
 * allowed so parseWritingPreferences can project them away as before.
 */
function isSafePreferencePayload(input: unknown): boolean {
  const active = new Set<object>();
  let totalKeys = 0;
  const visit = (value: unknown, depth: number): boolean => {
    if (value === null || value === undefined) return true;
    if (typeof value === "string") return value.length <= MAX_WRITING_PREFERENCES_BYTES;
    if (typeof value === "boolean") return true;
    if (typeof value === "number") return Number.isFinite(value);
    if (typeof value !== "object") return false;
    if (depth > MAX_WRITING_PREFERENCES_DEPTH) return false;
    if (!isPlainObject(value)) return false;
    if (active.has(value)) return false;
    active.add(value);
    let ownKeys = 0;
    for (const key of Object.keys(value)) {
      ownKeys += 1;
      totalKeys += 1;
      if (ownKeys > MAX_WRITING_PREFERENCES_KEYS
          || totalKeys > MAX_WRITING_PREFERENCES_TOTAL_KEYS
          || key.length > MAX_WRITING_PREFERENCES_BYTES) {
        active.delete(value);
        return false;
      }
      const descriptor = Object.getOwnPropertyDescriptor(value, key);
      if (!descriptor
          || typeof descriptor.get === "function"
          || typeof descriptor.set === "function") {
        active.delete(value);
        return false;
      }
      if (!visit(descriptor.value, depth + 1)) {
        active.delete(value);
        return false;
      }
    }
    active.delete(value);
    return true;
  };
  try {
    return visit(input, 0);
  } catch {
    return false;
  }
}

function jsonBytes(value: unknown): number | null {
  try {
    const serialized = JSON.stringify(value);
    if (typeof serialized !== "string") return null;
    return Buffer.byteLength(serialized, "utf8");
  } catch {
    return null;
  }
}

/**
 * Strictly validate an untrusted renderer value and project it onto the
 * allow-listed preference schema. Extra properties are never returned.
 */
export function parseWritingPreferences(input: unknown): WritingPreferences | null {
  if (!isSafePreferencePayload(input)) return null;
  const inputBytes = jsonBytes(input);
  if (inputBytes === null || inputBytes > MAX_WRITING_PREFERENCES_BYTES || !isRecord(input)) {
    return null;
  }
  if (typeof input.auto !== "boolean") return null;

  let pinned: WritingPinnedModel | undefined;
  if (input.pinned !== undefined && input.pinned !== null) {
    if (!isRecord(input.pinned)) return null;
    const raw = input.pinned;
    if (!isRunnerKind(raw.runner)) return null;
    if (typeof raw.model !== "string" || raw.model.length > MAX_WRITING_MODEL_LENGTH) {
      return null;
    }
    let effort: string | null | undefined;
    if (raw.effort !== undefined) {
      if (raw.effort !== null
          && (typeof raw.effort !== "string" || raw.effort.length > MAX_WRITING_EFFORT_LENGTH)) {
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
  if (resultBytes === null || resultBytes > MAX_WRITING_PREFERENCES_BYTES) return null;
  return result;
}

// Match the renderer's canonical workspace key without writing the absolute
// manuscript path into userData.
function workspaceScope(workspace: string): string {
  const key = normalize(workspace);
  const canonical = process.platform === "win32" ? key.toLowerCase() : key;
  return createHash("sha256").update(canonical).digest("hex");
}

// Windows paths are case-insensitive and realpathSync may include a long-path
// prefix. Normalize both sides before comparing real paths.
function comparablePath(value: string): string {
  let normalized = normalize(value);
  if (process.platform === "win32") {
    if (normalized.startsWith("\\\\?\\UNC\\")) {
      normalized = "\\\\" + normalized.slice(8);
    } else if (normalized.startsWith("\\\\?\\")) {
      normalized = normalized.slice(4);
    }
    normalized = normalized.toLowerCase();
  }
  return normalized;
}

export class WritingPreferencesStore {
  private readonly root: string;
  private readonly dir: string;
  private readonly file: string;

  constructor(userData: string, workspace: string) {
    this.root = userData;
    this.dir = join(userData, "writing-preferences");
    this.file = join(this.dir, workspaceScope(workspace) + ".json");
  }

  /**
   * Verify the preference directory is a real directory inside the resolved
   * userData root, rejecting symlinks and directory junctions. When create is
   * true, the expected directory may be created first and re-validated.
   */
  private safeDirectory(create: boolean): string | null {
    let rootReal: string;
    try {
      rootReal = realpathSync(this.root);
    } catch {
      return null;
    }

    let info;
    try {
      info = lstatSync(this.dir);
    } catch (failure) {
      if ((failure as NodeJS.ErrnoException).code !== "ENOENT") return null;
      info = undefined;
    }

    if (info !== undefined) {
      if (info.isSymbolicLink() || !info.isDirectory()) return null;
    } else {
      if (!create) return null;
      if (comparablePath(this.dir) !== comparablePath(join(this.root, "writing-preferences"))) {
        return null;
      }
      try {
        mkdirSync(this.dir, { recursive: true });
        const created = lstatSync(this.dir);
        if (created.isSymbolicLink() || !created.isDirectory()) return null;
      } catch {
        return null;
      }
    }

    try {
      const dirReal = realpathSync(this.dir);
      const expected = join(rootReal, "writing-preferences");
      if (comparablePath(dirReal) !== comparablePath(expected)) return null;
      return dirReal;
    } catch {
      return null;
    }
  }

  /**
   * Reject symlinked or non-regular target files and verify the resolved file
   * stays directly inside the resolved preferences directory.
   */
  private targetFileState(): "missing" | "regular" | "unsafe" {
    let info;
    try {
      info = lstatSync(this.file);
    } catch (failure) {
      return (failure as NodeJS.ErrnoException).code === "ENOENT" ? "missing" : "unsafe";
    }
    if (info.isSymbolicLink() || !info.isFile()) return "unsafe";
    try {
      const dirReal = realpathSync(this.dir);
      const fileReal = realpathSync(this.file);
      if (comparablePath(fileReal) !== comparablePath(join(dirReal, basename(this.file)))) {
        return "unsafe";
      }
    } catch {
      return "unsafe";
    }
    return "regular";
  }

  read(): WritingPreferences {
    try {
      if (this.safeDirectory(false) === null) return { ...DEFAULT_PREFERENCES };
      if (this.targetFileState() !== "regular") return { ...DEFAULT_PREFERENCES };
      const info = lstatSync(this.file);
      if (!info.isFile() || info.size > MAX_WRITING_PREFERENCES_BYTES) {
        return { ...DEFAULT_PREFERENCES };
      }
      const raw = readFileSync(this.file, "utf8");
      if (Buffer.byteLength(raw, "utf8") > MAX_WRITING_PREFERENCES_BYTES) {
        return { ...DEFAULT_PREFERENCES };
      }
      const parsed = parseWritingPreferences(JSON.parse(raw));
      return parsed ?? { ...DEFAULT_PREFERENCES };
    } catch {
      return { ...DEFAULT_PREFERENCES };
    }
  }

  write(input: unknown): boolean {
    const preferences = parseWritingPreferences(input);
    if (!preferences) return false;
    const serialized = JSON.stringify(preferences);
    if (Buffer.byteLength(serialized, "utf8") > MAX_WRITING_PREFERENCES_BYTES) return false;

    const temporary = join(this.dir, randomUUID() + ".tmp");
    try {
      if (this.safeDirectory(true) === null) return false;
      if (this.targetFileState() === "unsafe") return false;
      writeFileSync(temporary, serialized, { encoding: "utf8", flag: "wx", flush: true });
      renameSync(temporary, this.file);
      return true;
    } catch {
      return false;
    } finally {
      try {
        rmSync(temporary, { force: true });
      } catch {
        /* Best-effort cleanup; the canonical file is still the old version. */
      }
    }
  }
}
