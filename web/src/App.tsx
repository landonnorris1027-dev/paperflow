import { useCallback, useEffect, useState } from "react";

import type { ApiError } from "./api/client";
import { api, toApiError } from "./api/client";
import type {
  ExperimentAsset,
  ReferenceSummary,
  SlotRow,
  WorkspaceSnapshot,
} from "./api/types";
import { DocumentCanvas } from "./components/workbench/DocumentCanvas";
import { LatexExportModal } from "./components/workbench/LatexExportModal";
import {
  LeftSidebar,
  type LeftSidebarTab,
  type TrackedJobEntry,
} from "./components/workbench/LeftSidebar";
import {
  RightInspector,
  type EvidenceTarget,
  type RightInspectorMode,
  type RightInspectorTab,
} from "./components/workbench/RightInspector";
import { SettingsModal, type SettingsTab } from "./components/workbench/SettingsModal";
import { TopBar, type WorkbenchView } from "./components/workbench/TopBar";
import { WordExportModal } from "./components/workbench/WordExportModal";
import Rebuttal from "./Rebuttal";
import Review from "./Review";

export function slotPath(path: string): string | null {
  const match = /^\/slots\/([^/]+)\/?$/.exec(path);
  if (!match) return null;
  try {
    return decodeURIComponent(match[1]);
  } catch {
    return match[1];
  }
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

export function resolveInitialState(pathname: string): WorkbenchInitialState {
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
    return { view: "write", settingsOpen: true, settingsTab: "library" };
  }
  if (normalized === "/library") {
    return { view: "write", leftOpen: true, leftTab: "sources" };
  }
  if (normalized === "/assets") {
    return {
      view: "write",
      leftOpen: true,
      leftTab: "sources",
      rightMode: "dock",
      rightTab: "evidence",
      evidenceTarget: { kind: "csv", assetId: "" },
    };
  }
  if (routeSlot) {
    return { view: "write", selectedSectionId: routeSlot, rightMode: "dock" };
  }
  return { view: "write" };
}

function isDesktopViewport(): boolean {
  return typeof window !== "undefined" && window.matchMedia("(min-width: 1024px)").matches;
}

function jobKindLabel(kind: string): string {
  if (kind.includes("expand")) return "AI 章节起草";
  if (kind.includes("index")) return "文献索引构建";
  if (kind.includes("migration")) return "期刊 LaTeX 导出";
  if (kind.includes("rebuttal")) return "审稿回复对比/定位";
  return `后台任务 (${kind})`;
}

function mergeTrackedJobs(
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

function App({ initialOverride }: { initialOverride?: WorkbenchInitialState } = {}) {
  const routeDefaults =
    typeof window !== "undefined" ? resolveInitialState(window.location.pathname) : { view: "write" as const };
  const init = { ...routeDefaults, ...initialOverride };

  const [workspace, setWorkspace] = useState<WorkspaceSnapshot | null>(null);
  const [doctorPassed, setDoctorPassed] = useState<boolean>(false);
  const [sections, setSections] = useState<SlotRow[]>([]);
  const [references, setReferences] = useState<ReferenceSummary[]>([]);
  const [assets, setAssets] = useState<ExperimentAsset[]>([]);
  const [trackedJobs, setTrackedJobs] = useState<TrackedJobEntry[]>([]);
  const [activeJobId, setActiveJobId] = useState<string | null>(null);
  const [jobLookupBusy, setJobLookupBusy] = useState(false);
  const [jobLookupError, setJobLookupError] = useState<string | null>(null);
  const [pendingDiffCount, setPendingDiffCount] = useState(0);
  const [busy, setBusy] = useState(true);
  const [loadError, setLoadError] = useState<ApiError | null>(null);

  const [activeView, setActiveView] = useState<WorkbenchView>(init.view ?? "write");
  const [leftOpen, setLeftOpen] = useState<boolean>(
    init.leftOpen ?? isDesktopViewport(),
  );
  const [leftTab, setLeftTab] = useState<LeftSidebarTab>(init.leftTab ?? "outline");
  const [rightMode, setRightMode] = useState<RightInspectorMode>(init.rightMode ?? "collapsed");
  const [lastOpenRightMode, setLastOpenRightMode] = useState<"dock" | "float">("dock");
  const [rightTab, setRightTab] = useState<RightInspectorTab>(init.rightTab ?? "evidence");
  const [evidenceTarget, setEvidenceTarget] = useState<EvidenceTarget>(
    init.evidenceTarget ?? { kind: "section" },
  );
  const [selectedSectionId, setSelectedSectionId] = useState<string | null>(
    init.selectedSectionId ?? null,
  );
  const [prefillPrompt, setPrefillPrompt] = useState("");

  const [settingsOpen, setSettingsOpen] = useState(Boolean(init.settingsOpen));
  const [settingsTab, setSettingsTab] = useState<SettingsTab>(init.settingsTab ?? "typography");
  const [wordModalOpen, setWordModalOpen] = useState(false);
  const [latexModalOpen, setLatexModalOpen] = useState(Boolean(init.latexModalOpen));

  const loadKnownJobs = useCallback(async (loadedSections: SlotRow[]) => {
    const probes: Promise<TrackedJobEntry | null>[] = [
      api.searchStatus().then((res) =>
        res.last_job ? { job: res.last_job, label: "文献检索索引构建" } : null,
      ),
      api.migrationOptions().then((res) =>
        res.last_job ? { job: res.last_job, label: "期刊 LaTeX 导出" } : null,
      ),
      api.rebuttalOptions().then((res) =>
        res.last_diff_job
          ? { job: res.last_diff_job, label: "审稿回复双版本对比" }
          : res.last_refresh_job
            ? { job: res.last_refresh_job, label: "审稿回复定位刷新" }
            : null,
      ),
      ...loadedSections.slice(0, 8).map((sec, idx) =>
        api.latestExpansion(sec.slot_id).then((res) =>
          res.job
            ? {
                job: res.job,
                label: `AI 起草 · 第 ${idx + 1} 节`,
                sectionId: sec.slot_id,
              }
            : null,
        ),
      ),
    ];

    const results = await Promise.allSettled(probes);
    const found: TrackedJobEntry[] = [];
    for (const item of results) {
      if (item.status === "fulfilled" && item.value) {
        found.push(item.value);
      }
    }
    if (found.length > 0) {
      setTrackedJobs((prev) => mergeTrackedJobs(prev, found));
    }
  }, []);

  const loadMaterials = useCallback(async () => {
    const [refsRes, assetsRes, proposalsRes, doctorRes] = await Promise.allSettled([
      api.references(),
      api.assets(),
      api.wordProposals(),
      api.doctor(false),
    ]);
    if (refsRes.status === "fulfilled") {
      setReferences(refsRes.value.references);
    }
    if (assetsRes.status === "fulfilled") {
      setAssets(assetsRes.value.assets);
    }
    if (proposalsRes.status === "fulfilled") {
      setPendingDiffCount(
        proposalsRes.value.proposals.filter((item) => item.status === "pending").length,
      );
    }
    if (doctorRes.status === "fulfilled") {
      setDoctorPassed(doctorRes.value.passed);
    }
  }, []);

  const loadWorkspace = useCallback(async () => {
    setBusy(true);
    setLoadError(null);
    try {
      const [workspacePayload, slotsPayload] = await Promise.all([
        api.workspace(),
        api.slots(),
      ]);
      setWorkspace(workspacePayload);
      setSections(slotsPayload.slots);
      setSelectedSectionId((current) => {
        if (current && slotsPayload.slots.some((item) => item.slot_id === current)) {
          return current;
        }
        return slotsPayload.slots[0]?.slot_id ?? null;
      });
      void loadKnownJobs(slotsPayload.slots);
    } catch (cause) {
      setLoadError(toApiError(cause));
    } finally {
      setBusy(false);
    }
    void loadMaterials();
  }, [loadKnownJobs, loadMaterials]);

  useEffect(() => {
    void loadWorkspace();
  }, [loadWorkspace]);

  // 全局快捷键：Cmd/Ctrl + \ 收放左栏，Cmd/Ctrl + J 呼出/收起右栏
  useEffect(() => {
    const onKeyDown = (event: KeyboardEvent) => {
      if (!(event.ctrlKey || event.metaKey) || event.altKey) return;
      if (event.key === "\\") {
        event.preventDefault();
        setLeftOpen((prev) => !prev);
      } else if (event.key.toLowerCase() === "j") {
        event.preventDefault();
        setRightMode((prev) => (prev === "collapsed" ? lastOpenRightMode : "collapsed"));
      }
    };
    window.addEventListener("keydown", onKeyDown);
    return () => window.removeEventListener("keydown", onKeyDown);
  }, [lastOpenRightMode]);

  const handleRightModeChange = useCallback((next: RightInspectorMode) => {
    if (next !== "collapsed") {
      setLastOpenRightMode(next);
    }
    setRightMode(next);
  }, []);

  const handleToggleRight = useCallback(() => {
    setRightMode((prev) => (prev === "collapsed" ? lastOpenRightMode : "collapsed"));
  }, [lastOpenRightMode]);

  const openRightInspector = useCallback(
    (tab: RightInspectorTab, target?: EvidenceTarget) => {
      setRightTab(tab);
      if (target) {
        setEvidenceTarget(target);
      }
      setRightMode((prev) => (prev === "collapsed" ? lastOpenRightMode : prev));
    },
    [lastOpenRightMode],
  );

  const handleSelectSection = useCallback((sectionId: string) => {
    setSelectedSectionId(sectionId);
    const target = document.getElementById(`paper-section-${sectionId}`);
    target?.scrollIntoView({ behavior: "smooth", block: "nearest" });
  }, []);

  const handleInspectSection = useCallback(
    (sectionId: string, tab: RightInspectorTab) => {
      setSelectedSectionId(sectionId);
      openRightInspector(tab, tab === "evidence" ? { kind: "section" } : undefined);
    },
    [openRightInspector],
  );

  const handleLookupJob = useCallback(async (jobId: string) => {
    setJobLookupBusy(true);
    setJobLookupError(null);
    try {
      const res = await api.job(jobId);
      const entry: TrackedJobEntry = {
        job: res.job,
        label: jobKindLabel(res.job.kind),
      };
      setTrackedJobs((prev) => mergeTrackedJobs(prev, [entry]));
      setActiveJobId(res.job.job_id);
    } catch (cause) {
      setJobLookupError(toApiError(cause).message);
    } finally {
      setJobLookupBusy(false);
    }
  }, []);

  const selectedIndex = sections.findIndex((item) => item.slot_id === selectedSectionId);
  const selectedSection = selectedIndex >= 0 ? sections[selectedIndex] : null;

  return (
    <div className="flex h-dvh w-screen overflow-hidden bg-desk text-fg">
      <a
        href="#workbench-main"
        className="sr-only focus:not-sr-only focus:fixed focus:top-2 focus:left-2 focus:z-50 focus:rounded-md focus:border focus:border-accent focus:bg-surface focus:px-3 focus:py-1.5 focus:text-xs"
      >
        跳到工作区正文
      </a>

      {/* 1. 左栏：260px 独立全高侧边栏 */}
      <LeftSidebar
        open={leftOpen}
        onCloseMobile={() => setLeftOpen(false)}
        onCollapseDesktop={() => setLeftOpen(false)}
        tab={leftTab}
        onChangeTab={setLeftTab}
        workspace={workspace}
        engineReady={doctorPassed}
        sections={sections}
        selectedSectionId={selectedSectionId}
        onSelectSection={(sectionId) => {
          setActiveView("write");
          handleSelectSection(sectionId);
        }}
        onInspectSection={(sectionId, tab) => {
          setActiveView("write");
          handleInspectSection(sectionId, tab);
        }}
        references={references}
        assets={assets}
        trackedJobs={trackedJobs}
        activeJobId={activeJobId}
        onOpenReference={(citeKey) => {
          openRightInspector("evidence", { kind: "pdf", citeKey, page: 1 });
        }}
        onOpenAsset={(assetId) => {
          openRightInspector("evidence", { kind: "csv", assetId });
        }}
        onOpenFigureEmpty={() => {
          openRightInspector("evidence", { kind: "figure" });
        }}
        onOpenJob={(entry) => {
          setActiveJobId(entry.job.job_id);
          if (entry.sectionId) {
            setSelectedSectionId(entry.sectionId);
          }
          openRightInspector("ai");
        }}
        onLookupJob={handleLookupJob}
        jobLookupError={jobLookupError}
        jobLookupBusy={jobLookupBusy}
        onOpenSettings={() => {
          setSettingsTab("typography");
          setSettingsOpen(true);
        }}
        onOpenLibrarySettings={() => {
          setSettingsTab("library");
          setSettingsOpen(true);
        }}
      />

      {/* 2. 中栏：44px 顶栏 + 连续白纸画布 / 次级视图 */}
      <div className="flex min-w-0 flex-1 flex-col overflow-hidden">
        <TopBar
          paperTitle={workspace?.name ?? "未命名论文"}
          activeView={activeView}
          onChangeView={setActiveView}
          pendingDiffCount={pendingDiffCount}
          leftOpen={leftOpen}
          onToggleLeft={() => setLeftOpen((prev) => !prev)}
          rightOpen={rightMode !== "collapsed"}
          onToggleRight={handleToggleRight}
          onOpenWordModal={() => setWordModalOpen(true)}
          onOpenLatexModal={() => setLatexModalOpen(true)}
        />

        <main id="workbench-main" className="flex min-h-0 flex-1 flex-col overflow-hidden">
          {activeView === "write" ? (
            <DocumentCanvas
              workspace={workspace}
              sections={sections}
              references={references}
              selectedSectionId={selectedSectionId}
              loading={busy}
              loadError={loadError}
              onSelectSection={handleSelectSection}
              onInspectSection={handleInspectSection}
              onClickCitation={(citeKey, sectionId) => {
                setSelectedSectionId(sectionId);
                openRightInspector("evidence", { kind: "pdf", citeKey, page: 1 });
              }}
              onRefresh={() => void loadWorkspace()}
              onOpenSettings={() => {
                setSettingsTab("typography");
                setSettingsOpen(true);
              }}
            />
          ) : null}

          {activeView === "diff" ? (
            <div className="min-h-0 flex-1 overflow-y-auto bg-desk">
              <Review onProposalsChanged={loadMaterials} />
            </div>
          ) : null}

          {activeView === "rebuttal" ? (
            <div className="min-h-0 flex-1 overflow-y-auto bg-desk">
              <Rebuttal />
            </div>
          ) : null}
        </main>
      </div>

      {/* 3. 右栏：364px 停靠 / 376px 浮动 双 Tab 检查器 */}
      <RightInspector
        mode={rightMode}
        onChangeMode={handleRightModeChange}
        tab={rightTab}
        onChangeTab={setRightTab}
        evidenceTarget={evidenceTarget}
        onChangeEvidenceTarget={setEvidenceTarget}
        selectedSection={selectedSection}
        selectedIndex={selectedIndex}
        references={references}
        assets={assets}
        prefillPrompt={prefillPrompt}
        onUsePrompt={setPrefillPrompt}
        onPublished={async () => {
          await loadWorkspace();
        }}
        onOpenSettings={() => {
          setSettingsTab("agent");
          setSettingsOpen(true);
        }}
        onOpenLibrarySettings={() => {
          setSettingsTab("library");
          setSettingsOpen(true);
        }}
      />

      <SettingsModal
        open={settingsOpen}
        initialTab={settingsTab}
        onClose={() => setSettingsOpen(false)}
        onMaterialsChanged={() => void loadMaterials()}
      />

      <WordExportModal
        open={wordModalOpen}
        onClose={() => setWordModalOpen(false)}
        onImportedToDiff={async () => {
          await loadMaterials();
          setWordModalOpen(false);
          setActiveView("diff");
        }}
      />

      <LatexExportModal
        open={latexModalOpen}
        onClose={() => setLatexModalOpen(false)}
      />
    </div>
  );
}

export default App;
