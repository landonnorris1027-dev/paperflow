import { useSyncExternalStore } from "react";
import type { AgentRunnerKind } from "../../../api/types";

export type LastChoice = { runner: AgentRunnerKind; model: string; effort: string | null };
interface Preferences {
  favorites: string[];
  recent: string[];
  last: LastChoice[];
  strengths: Record<string, string | null>;
}
const prefix = "paperflow.picker.v1:";
const changed = "paperflow:picker";
const hiddenKey = prefix + "hidden";

function read(key: string): string {
  try { return localStorage.getItem(key) ?? ""; } catch { return ""; }
}
function store(key: string, value: unknown) {
  try {
    localStorage.setItem(key, JSON.stringify(value));
    window.dispatchEvent(new Event(changed));
  } catch { /* Preferences are optional in storage-restricted browsers. */ }
}
function listen(refresh: () => void) {
  window.addEventListener(changed, refresh);
  window.addEventListener("storage", refresh);
  return () => {
    window.removeEventListener(changed, refresh);
    window.removeEventListener("storage", refresh);
  };
}
function strings(input: unknown): string[] {
  return Array.isArray(input) ? input.filter((v) => typeof v === "string") : [];
}
export function useHiddenRunners() {
  const data = useSyncExternalStore(listen, () => read(hiddenKey));
  let hidden: string[] = [];
  try { hidden = strings(JSON.parse(data || "[]")); } catch { /* Ignore corrupt settings. */ }
  return {
    hidden,
    toggle: (id: string) => store(hiddenKey, hidden.includes(id)
      ? hidden.filter((x) => x !== id) : [...hidden, id]),
  };
}
export const modelKey = (runner: string, model: string) => JSON.stringify([runner, model]);

function parse(data: string): Preferences {
  const empty: Preferences = { favorites: [], recent: [], last: [], strengths: {} };
  try {
    const value = JSON.parse(data);
    const last = Array.isArray(value.last) ? value.last.filter((v: LastChoice) =>
      typeof v?.runner === "string" && typeof v.model === "string" &&
      (typeof v.effort === "string" || v.effort === null)) : [];
    return {
      favorites: strings(value.favorites), recent: strings(value.recent), last,
      strengths: typeof value.strengths === "object" && value.strengths ? value.strengths : {},
    };
  } catch { return empty; }
}

export function usePickerMemory(workspaceKey?: string) {
  // Keep the absolute manuscript path out of browser storage keys.
  const id = Array.from(workspaceKey || "local").reduce(
    (hash, c) => BigInt.asUintN(64, (hash ^ BigInt(c.codePointAt(0)!)) * 1099511628211n),
    14695981039346656037n,
  );
  const key = prefix + "workspace:" + id.toString(16);
  const data = useSyncExternalStore(listen, () => read(key));
  const prefs = parse(data);
  return {
    ...prefs,
    star(id: string) {
      const { favorites } = prefs;
      store(key, { ...prefs, favorites: favorites.includes(id)
        ? favorites.filter((v) => v !== id) : [...favorites, id] });
    },
    choose(id: string, choice: LastChoice) {
      const recent = id ? [id, ...prefs.recent.filter((v) => v !== id)].slice(0, 30) : prefs.recent;
      const strengths = id ? { ...prefs.strengths, [id]: choice.effort } : prefs.strengths;
      store(key, { ...prefs, recent, strengths,
        last: [choice, ...prefs.last.filter((v) => v.runner !== choice.runner)] });
    },
  };
}
