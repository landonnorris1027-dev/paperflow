import { afterEach, describe, expect, it, vi } from "vitest";
import {
  normalizeWritingPreferences,
  readWritingPreferences, writeWritingPreferences, writingPreferencesKey,
  type WritingPreferences,
} from "../components/workbench/inspector/writingPreferences";

const BRIDGE_BASE = {
  openPapilot: vi.fn(async () => ({ main: "main.tex", version: "1.0" })),
};

describe("workspace writing defaults", () => {
  afterEach(() => {
    delete window.paperflowWorkbench;
    vi.restoreAllMocks();
    localStorage.clear();
  });
  it("isolates a full channel ID and strength without storing the manuscript path", () => {
    const path = "D:/论文/示例";
    const prefs = { auto: true, pinned: { runner: "opencode", model: "relay/a/test", effort: "none" } } as const;
    expect(writeWritingPreferences(path, prefs)).toBe(true);
    expect(readWritingPreferences(path)).toEqual(prefs);
    expect(JSON.stringify(localStorage)).not.toContain(path);
    expect(readWritingPreferences(path + "2")).toEqual({ auto: false });
    expect(writeWritingPreferences(path, { auto: false })).toBe(true);
    expect(readWritingPreferences(path)).toEqual({ auto: false });
  });
  it("defaults to no extra context when preferences are invalid or unavailable", () => {
    const key = writingPreferencesKey("broken");
    localStorage.setItem(key, "not json");
    expect(readWritingPreferences("broken")).toEqual({ auto: false });
    localStorage.setItem(key, JSON.stringify({ auto: "true", pinned: { runner: "unknown", model: "m" } }));
    expect(readWritingPreferences("broken")).toEqual({ auto: false });
    localStorage.setItem(key, JSON.stringify({ auto: true, content: "x".repeat(5000) }));
    expect(readWritingPreferences("broken")).toEqual({ auto: false });
    vi.spyOn(Storage.prototype, "setItem").mockImplementation(() => { throw new Error("quota"); });
    expect(writeWritingPreferences("broken", { auto: true })).toBe(false);
    expect(readWritingPreferences("broken")).toEqual({ auto: false });
  });
  it("validates shape and size before writing browser preferences", () => {
    const path = "D:/论文/验证";
    const withExtra: WritingPreferences & { content: string; token: string } = {
      auto: true,
      pinned: { runner: "codex", model: "gpt-5", effort: "high" },
      content: "稿件正文",
      token: "secret",
    };
    expect(writeWritingPreferences(path, withExtra)).toBe(true);
    expect(readWritingPreferences(path)).toEqual({ auto: true, pinned: withExtra.pinned });
    expect(JSON.stringify(localStorage)).not.toContain("secret");
    expect(JSON.stringify(localStorage)).not.toContain("稿件正文");

    const invalid: unknown[] = [
      null,
      {},
      { auto: "true" },
      { auto: true, pinned: { runner: "unknown", model: "m" } },
      { auto: true, pinned: { runner: "codex", model: 3 } },
      { auto: true, pinned: { runner: "codex", model: "m".repeat(513) } },
      { auto: true, pinned: { runner: "codex", model: "m", effort: "e".repeat(65) } },
      { auto: true, content: "x".repeat(5000) },
    ];
    for (const value of invalid) {
      expect(writeWritingPreferences(path + "2", value as WritingPreferences)).toBe(false);
    }
    expect(readWritingPreferences(path + "2")).toEqual({ auto: false });
    expect(normalizeWritingPreferences({ auto: true, pinned: { runner: "codex", model: "m", effort: "e".repeat(65) } }))
      .toEqual({ auto: false });
    expect(normalizeWritingPreferences({ auto: true, pinned: [] })).toEqual({ auto: false });
    expect(normalizeWritingPreferences({ auto: true, pinned: { runner: "codex", model: "m", effort: 3 } }))
      .toEqual({ auto: false });
    expect(normalizeWritingPreferences({ auto: true, pinned: { runner: "codex", model: "m", effort: null } }))
      .toEqual({ auto: true, pinned: { runner: "codex", model: "m", effort: null } });
    expect(normalizeWritingPreferences({ auto: true, pinned: null })).toEqual({ auto: true });
  });
  it("prefers the desktop bridge, validates its values and never falls back on failure", () => {
    const path = "D:/论文/桌面";
    const prefs: WritingPreferences = { auto: true, pinned: { runner: "opencode", model: "relay/a/test", effort: "none" } };
    let stored: unknown = prefs;
    const write = vi.fn((value: WritingPreferences) => {
      stored = value;
      return true;
    });
    const read = vi.fn(() => stored);
    window.paperflowWorkbench = {
      ...BRIDGE_BASE,
      readWritingPreferences: read,
      writeWritingPreferences: write,
    };

    expect(readWritingPreferences(path)).toEqual(prefs);
    const withExtra: WritingPreferences & { content: string; token: string } = {
      ...prefs, content: "manuscript", token: "secret",
    };
    expect(writeWritingPreferences(path, withExtra)).toBe(true);
    expect(write).toHaveBeenCalledWith(prefs);
    expect(JSON.stringify(write.mock.calls[0][0])).not.toContain("secret");
    expect(localStorage.length).toBe(0);
    expect(readWritingPreferences(path)).toEqual(prefs);

    write.mockReturnValueOnce(false);
    expect(writeWritingPreferences(path, { auto: false })).toBe(false);
    expect(localStorage.length).toBe(0);
    expect(readWritingPreferences(path)).toEqual(prefs);

    write.mockImplementationOnce(() => { throw new Error("disk"); });
    expect(writeWritingPreferences(path, { auto: true })).toBe(false);

    stored = { auto: "true", pinned: { runner: "unknown", model: "m" } };
    expect(readWritingPreferences(path)).toEqual({ auto: false });
    read.mockImplementationOnce(() => { throw new Error("ipc"); });
    expect(readWritingPreferences(path)).toEqual({ auto: false });
    expect(writeWritingPreferences(path, { auto: true, pinned: { runner: "codex", model: "m".repeat(513) } }))
      .toBe(false);
  });
});
