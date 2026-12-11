import type { AgentTask, AuditRound } from "../api/types";
import type { LeftSidebarTab, TrackedJobEntry } from "../components/workbench/LeftSidebar";
import type {
  EvidenceTarget,
  RightInspectorMode,
  RightInspectorTab,
} from "../components/workbench/RightInspector";
import type { SettingsTab } from "../components/workbench/SettingsModal";
import type { WorkbenchView } from "../components/workbench/TopBar";

export const MAX_SEEN_TASK_EVENTS = 2000;
export const MAX_TASK_TOKEN_CHARS = 120_000;
export const MAX_CACHED_TASK_STREAMS = 8;

export function slotPath(pathname: string): string | null {
  const match = /^\/slots\/([^/]+)$/.exec(pathname);
  return match ? decodeURIComponent(match[1]) : null;
}

export interface WorkbenchInitialState {
  view?: WorkbenchView;
  leftOpen?: boolean;
  leftTab?: LeftSidebarTab;
  rightMode?: RightInspectorMode;
  rightTab?: RightInspectorTab;
  evidenceTarget?: EvidenceTarget;
  settingsOpen?: boolean;
  settingsTab?: SettingsTab;
  latexModalOpen?: boolean;
  selectedSectionId?: string | null;
}

export function resolveInitialState(pathname: string, search = ""): WorkbenchInitialState {
  const normalized = pathname.replace(/\/+$/, "") || "/";
  const routeSlot = slotPath(pathname);
  if (normalized === "/review") {
    return { view: "diff" };
  }
  if (normalized === "/rebuttal") {
    return { view: "rebuttal" };
  }
  if (normalized === "/submission") {
    return { view: "write", latexModalOpen: true };
  }
  if (normalized === "/search") {
    return { view: "write", settingsOpen: true, settingsTab: "search" };
  }
  if (normalized === "/library") {
    const params = new URLSearchParams(search);
    const citeKey = params.get("cite_key") ?? params.get("ref");
    if (citeKey) {
      const page = Math.max(1, Number.parseInt(params.get("page") ?? "1", 10) || 1);
      return {
        view: "write",
        leftTab: "sources",
        rightMode: "dock",
        rightTab: "evidence",
        evidenceTarget: { kind: "pdf", citeKey, page },
      };
    }
    return { view: "write", leftOpen: true, leftTab: "sources" };
  }
  if (normalized === "/assets") {
    return {
      view: "write",
      leftTab: "sources",
      rightMode: "dock",
      rightTab: "evidence",
      evidenceTarget: { kind: "csv", assetId: "" },
    };
  }
  if (routeSlot) {
    return { view: "write", selectedSectionId: routeSlot, rightMode: "dock", rightTab: "ai" };
  }
  return { view: "write" };
}

export function jobKindLabel(kind: string): string {
  if (kind.includes("expand")) return "AI 章节起草";
  if (kind.includes("index")) return "文献索引构建";
  if (kind.includes("migration")) return "期刊 LaTeX 导出";
  if (kind.includes("rebuttal")) return "审稿回复对比/定位";
  return `后台任务 (${kind})`;
}

export function mergeTrackedJobs(
  existing: TrackedJobEntry[],
  incoming: TrackedJobEntry[],
): TrackedJobEntry[] {
  const byId = new Map<string, TrackedJobEntry>();
  for (const item of existing) {
    byId.set(item.job.job_id, item);
  }
  for (const item of incoming) {
    byId.set(item.job.job_id, item);
  }
  return Array.from(byId.values()).sort((a, b) =>
    b.job.created_at.localeCompare(a.job.created_at),
  );
}

export function isCurrentAudit(audit: AuditRound, contentHash: string | null): boolean {
  return Boolean(contentHash && audit.content_hash === contentHash && audit.stale === false);
}

export function upsertAgentTask(list: AgentTask[], incoming: AgentTask): AgentTask[] {
  const idx = list.findIndex((item) => item.task_id === incoming.task_id);
  if (idx === -1) {
    return [incoming, ...list];
  }
  const next = [...list];
  next[idx] = incoming;
  return next;
}
