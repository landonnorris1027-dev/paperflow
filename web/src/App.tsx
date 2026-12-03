import { useCallback, useEffect, useState } from "react";

import type { ApiError } from "./api/client";
import { api, toApiError } from "./api/client";
import type {
  ExperimentAsset,
  AuditRound,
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
import { sanitizeWriterMessage } from "./lib/uiText";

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
        view: "write", leftTab: "sources", rightMode: "dock", rightTab: "evidence",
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

function isCurrentAudit(audit: AuditRound, contentHash: string | null): boolean {
  return Boolean(contentHash && audit.content_hash === contentHash && audit.stale === false);
}

function App({ initialOverride }: { initialOverride?: WorkbenchInitialState } = {}) {
  const routeDefaults =
    typeof window !== "undefined"
      ? resolveInitialState(window.location.pathname, window.location.search)
      : { view: "write" as const };
  const init = { ...routeDefaults, ...initialOverride };
  const legacySectionId = slotPath(window.location.pathname);

  const [workspace, setWorkspace] = useState<WorkspaceSnapshot | null>(null);
  const [doctorPassed, setDoctorPassed] = useState<boolean | null>(null);
  const [doctorError, setDoctorError] = useState(false);
  const [sections, setSections] = useState<SlotRow[]>([]);
  const [auditsBySection, setAuditsBySection] = useState<Record<string, AuditRound[]> | null>(null);
  const [signedCitations, setSignedCitations] = useState<{ auditId: string; keys: string[] } | null>(null);
  const [references, setReferences] = useState<ReferenceSummary[]>([]);
  const [assets, setAssets] = useState<ExperimentAsset[]>([]);
  const [materialsLoading, setMaterialsLoading] = useState(true);
  const [referencesError, setReferencesError] = useState<string | null>(null);
  const [assetsError, setAssetsError] = useState<string | null>(null);
  const [trackedJobs, setTrackedJobs] = useState<TrackedJobEntry[]>([]);
  const [activeJobId, setActiveJobId] = useState<string | null>(null);
  const [jobLookupBusy, setJobLookupBusy] = useState(false);
  const [jobLookupError, setJobLookupError] = useState<string | null>(null);
  const [pendingDiffCount, setPendingDiffCount] = useState<number | null>(null);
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
  const [scrollSectionId, setScrollSectionId] = useState<string | null>(legacySectionId);
  const [prefillPrompt, setPrefillPrompt] = useState("");

  const [settingsOpen, setSettingsOpen] = useState(Boolean(init.settingsOpen));
  const [settingsTab, setSettingsTab] = useState<SettingsTab>(init.settingsTab ?? "typography");
  const [wordModalOpen, setWordModalOpen] = useState(false);
  const [latexModalOpen, setLatexModalOpen] = useState(Boolean(init.latexModalOpen));

  const loadKnownJobs = useCallback(async (loadedSections: SlotRow[]) => {
    const rebuttalOptions = api.rebuttalOptions();
    const probes: Promise<TrackedJobEntry | null>[] = [
      api.searchStatus().then((res) =>
        res.last_job ? { job: res.last_job, label: "文献检索索引构建" } : null,
      ),
      api.migrationOptions().then((res) =>
        res.last_job ? { job: res.last_job, label: "期刊 LaTeX 导出" } : null,
      ),
      ...(["last_diff_job", "last_refresh_job"] as const).map((key) =>
        rebuttalOptions.then((res) => res[key]
          ? { job: res[key], label: jobKindLabel(res[key].kind) }
          : null)),
      ...loadedSections.filter((sec) => sec.slot_id === legacySectionId).map((sec) =>
        api.latestExpansion(sec.slot_id).then((res) =>
          res.job
            ? {
                job: res.job,
                label: "旧稿章节起草",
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
  }, [legacySectionId]);

  const loadMaterials = useCallback(async () => {
    setMaterialsLoading(true);
    const [refsRes, assetsRes, proposalsRes, doctorRes] = await Promise.allSettled([
      api.references(),
      api.assets(),
      api.wordProposals(),
      api.doctor(false),
    ]);
    setReferences(refsRes.status === "fulfilled" ? refsRes.value.references : []);
    setReferencesError(refsRes.status === "rejected" ? toApiError(refsRes.reason).message : null);
    const assetsFailure = assetsRes.status === "rejected" ? toApiError(assetsRes.reason) : null;
    setAssets(assetsRes.status === "fulfilled" ? assetsRes.value.assets : []);
    setAssetsError(assetsFailure && !["ERR_MANIFEST_NOT_LOCKED", "ERR_MANIFEST_NOT_FOUND", "ERR_WORKSPACE_NOT_INITIALIZED"].includes(assetsFailure.code)
      ? assetsFailure.message : null);
    setPendingDiffCount(proposalsRes.status === "fulfilled"
      ? proposalsRes.value.proposals.filter((item) => item.status === "pending").length : null);
    setDoctorPassed(doctorRes.status === "fulfilled" ? doctorRes.value.passed : null);
    setDoctorError(doctorRes.status === "rejected");
    setMaterialsLoading(false);
  }, []);

  const loadWorkspace = useCallback(async () => {
    setBusy(true);
    setLoadError(null);
    setAuditsBySection(null);
    void loadMaterials();
    try {
      const [workspacePayload, slotsPayload] = await Promise.all([
        api.workspace(),
        api.slots(),
      ]);
      const loadedSections = slotsPayload.slots;
      if (legacySectionId) {
        const detailIndex = loadedSections.findIndex((section) => section.slot_id === legacySectionId);
        if (detailIndex !== -1) {
          const detail = await api.slot(legacySectionId);
          loadedSections[detailIndex] = detail.slot;
        }
      }
      setWorkspace(workspacePayload);
      setSections(loadedSections);
      setSelectedSectionId((current) => {
        if (current && slotsPayload.slots.some((item) => item.slot_id === current)) {
          return current;
        }
        return legacySectionId ?? slotsPayload.slots[0]?.slot_id ?? null;
      });
      void loadKnownJobs(loadedSections);
      const snapshots = await Promise.allSettled(loadedSections.map(async (section) => {
        const result = await api.audits(section.slot_id);
        return [section.slot_id, result.audits.filter((round) => isCurrentAudit(round, section.content_hash))] as const;
      }));
      if (snapshots.every((snapshot) => snapshot.status === "fulfilled")) {
        setAuditsBySection(Object.fromEntries(snapshots.flatMap((snapshot) =>
          snapshot.status === "fulfilled" ? [snapshot.value] : [])));
      }
    } catch (cause) {
      setLoadError(toApiError(cause));
    } finally {
      setBusy(false);
    }
  }, [legacySectionId, loadKnownJobs, loadMaterials]);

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
      if (!isDesktopViewport()) setLeftOpen(false);
    },
    [lastOpenRightMode],
  );

  const handleSelectSection = useCallback((sectionId: string) => {
    setSelectedSectionId(sectionId);
    setScrollSectionId(sectionId);
  }, []);

  useEffect(() => {
    if (activeView !== "write" || !scrollSectionId) return;
    const target = document.getElementById(`paper-section-${scrollSectionId}`);
    if (!target) return;
    target.scrollIntoView?.({ block: "nearest" });
    setScrollSectionId(null);
  }, [activeView, scrollSectionId, sections]);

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
      setJobLookupError(sanitizeWriterMessage(toApiError(cause).message));
    } finally {
      setJobLookupBusy(false);
    }
  }, []);

  const activeJob = trackedJobs.find((entry) => entry.job.job_id === activeJobId)?.job ?? null;
  const activeJobRunning = activeJob?.status === "running" || activeJob?.status === "queued";
  useEffect(() => {
    if (!activeJobId || !activeJobRunning) return;
    let cancelled = false;
    let timer: number;
    async function refreshJob(jobId: string) {
      try {
        const { job } = await api.job(jobId);
        if (cancelled) return;
        setTrackedJobs((jobs) => jobs.map((entry) => entry.job.job_id === jobId ? { ...entry, job } : entry));
        setJobLookupError(null);
      } catch (cause) {
        if (!cancelled) setJobLookupError(sanitizeWriterMessage(toApiError(cause).message));
      } finally {
        if (!cancelled) timer = window.setTimeout(() => void refreshJob(jobId), 1200);
      }
    }
    timer = window.setTimeout(() => void refreshJob(activeJobId), 800);
    return () => {
      cancelled = true;
      window.clearTimeout(timer);
    };
  }, [activeJobId, activeJobRunning]);

  const selectedIndex = sections.findIndex((item) => item.slot_id === selectedSectionId);
  const selectedSection = selectedIndex >= 0 ? sections[selectedIndex] : null;
  const selectedAudit = selectedSectionId
    ? auditsBySection?.[selectedSectionId]?.find((round) => round.total_cards > 0)
    : null;
  useEffect(() => {
    if (!selectedSectionId || !selectedAudit) return;
    let active = true;
    void api.auditCards(selectedSectionId, selectedAudit.audit_id).then((result) => {
      if (!active || !isCurrentAudit(result.audit, result.current_content_hash)) return;
      setSignedCitations({
        auditId: selectedAudit.audit_id,
        keys: result.cards.flatMap((card) => card.quote_match?.verified ? [card.quote_match.cite_key] : []),
      });
    }).catch(() => {
      if (active) setSignedCitations(null);
    });
    return () => { active = false; };
  }, [selectedAudit, selectedSectionId]);

  const verifiedSections = auditsBySection
    ? Object.values(auditsBySection).filter((rounds) => rounds.some((round) => round.status === "passed")).length
    : null;

  const openCitation = useCallback(async (citeKey: string, sectionId: string) => {
    setSelectedSectionId(sectionId);
    const section = sections.find((row) => row.slot_id === sectionId);
    const target = { kind: "pdf", citeKey, page: 1 } as const;
    openRightInspector("evidence", target);
    const round = auditsBySection?.[sectionId]?.find((candidate) => candidate.total_cards > 0);
    if (!round || !section) return;
    try {
      const result = await api.auditCards(sectionId, round.audit_id);
      if (result.current_content_hash !== section.content_hash || !isCurrentAudit(result.audit, section.content_hash)) return;
      const quotes = result.cards.flatMap((card) =>
        card.quote_match?.verified && card.quote_match.cite_key === citeKey ? [card.quote_match] : []);
      if (quotes.length !== 1) return;
      const [quote] = quotes;
      setEvidenceTarget((current) =>
        current === target
          ? { ...target, page: quote.physical_page, excerpt: quote.matched_pdf_excerpt, excerptSha256: quote.pdf_sha256 }
          : current);
    } catch {
      // The general PDF browser remains available when evidence could not be read.
    }
  }, [auditsBySection, openRightInspector, sections]);

  function changeView(view: WorkbenchView) {
    if (view !== activeView) {
      const path = view === "diff" ? "/review" : view === "rebuttal" ? "/rebuttal" : "/";
      if (!legacySectionId) window.history.replaceState(null, "", path);
    }
    setActiveView(view);
  }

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
        doctorError={doctorError}
        sections={sections}
        selectedSectionId={selectedSectionId}
        onSelectSection={(sectionId) => {
          changeView("write");
          handleSelectSection(sectionId);
        }}
        onInspectSection={(sectionId, tab) => {
          changeView("write");
          handleInspectSection(sectionId, tab);
        }}
        references={references}
        signedCitationKeys={signedCitations?.auditId === selectedAudit?.audit_id ? signedCitations?.keys ?? [] : []}
        assets={assets}
        materialsLoading={materialsLoading}
        referencesError={referencesError}
        assetsError={assetsError}
        onRetryMaterials={() => void loadMaterials()}
        onOpenSearch={() => {
          if (!isDesktopViewport()) setLeftOpen(false);
          setSettingsTab("search");
          setSettingsOpen(true);
        }}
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
          onChangeView={changeView}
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
              verifiedSections={verifiedSections}
              selectedSectionId={selectedSectionId}
              loading={busy}
              loadError={loadError}
              onSelectSection={handleSelectSection}
              onInspectSection={handleInspectSection}
              onClickCitation={(citeKey, sectionId) => void openCitation(citeKey, sectionId)}
              onRefresh={() => void loadWorkspace()}
              onOpenSettings={() => {
                setSettingsTab("typography");
                setSettingsOpen(true);
              }}
            />
          ) : null}

          {activeView === "diff" ? (
            <div className="min-h-0 flex-1 overflow-y-auto bg-desk">
              <Review onProposalsChanged={loadWorkspace} sections={sections} />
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
        legacySectionId={legacySectionId}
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
        sections={sections}
        sectionsLoading={busy}
        onSearchResult={(citeKey, page) => {
          setSettingsOpen(false);
          openRightInspector("evidence", { kind: "pdf", citeKey, page });
        }}
      />

      <WordExportModal
        open={wordModalOpen}
        onClose={() => setWordModalOpen(false)}
        onImportedToDiff={async () => {
          await loadMaterials();
          setWordModalOpen(false);
          changeView("diff");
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
