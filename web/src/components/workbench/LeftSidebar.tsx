import { useEffect, useMemo, useRef, useState } from "react";
import type { DragEvent, FormEvent } from "react";
import {
  ArrowDown,
  ArrowUp,
  AtSign,
  FilePlus2,
  FileSpreadsheet,
  FileText,
  Image as ImageIcon,
  OctagonX,
  PanelLeftClose,
  Search,
  Settings,
  Sparkles,
  Trash2,
  Upload,
} from "lucide-react";

import { api, toApiError } from "../../api/client";
import type {
  ActiveInstanceInfo,
  AgentOptionsResponse,
  AgentRunnerKind,
  AgentTask,
  AgentTaskStatus,
  AuditAnnotation,
  DocumentSection,
  ExperimentAsset,
  FigureRecord,
  JobView,
  MetricsTableSummary,
  ReferenceSummary,
  SlotRow,
  WorkspaceSnapshot,
} from "../../api/types";
import { APPROVED_RUNNERS, RUNNER_LABELS } from "../../lib/agentConfig";
import { auditStatusLabel, auditStatusToDotKind, worstAuditStatus } from "../../lib/auditHelpers";
import { getDynamicFigureNumber } from "../../lib/editorFigures";
import { formatOutlineLabel, sanitizeWriterMessage, sectionTitle } from "../../lib/uiText";
import { cn } from "../../lib/utils";
import { Button } from "../ui/button";
import { Input } from "../ui/input";
import { Select } from "../ui/select";
import { StatusDot, type StatusDotKind } from "../ui/status-dot";
import { ReferenceSearch } from "./ReferenceSearch";
import { SegmentedTabs, type TabOption } from "../ui/tabs";
import { Tooltip } from "../ui/tooltip";

export type LeftSidebarTab = "outline" | "sources" | "tasks";

export function isSidebarDocked(): boolean {
  if (typeof window === "undefined") return false;
  if (typeof window.matchMedia !== "function") {
    return window.innerWidth >= 1024;
  }
  return window.matchMedia("(min-width: 1024px)").matches;
}

export interface TrackedJobEntry {
  job: JobView;
  label: string;
  sectionId?: string | null;
}

const leftTabs: TabOption<LeftSidebarTab>[] = [
  { id: "outline", label: "大纲" },
  { id: "sources", label: "资料" },
  { id: "tasks", label: "任务" },
];

const JOB_STATUS_TEXT: Record<JobView["status"], string> = {
  queued: "排队中",
  running: "运行中",
  succeeded: "已完成",
  failed: "未完成",
};

const TASK_STATUS_TEXT: Record<AgentTask["status"], string> = {
  queued: "排队中",
  running: "运行中",
  waiting_permission: "待确认权限",
  succeeded: "已完成",
  failed: "未完成",
  aborted: "已中止",
};

function taskStatusText(task: AgentTask): string {
  if (task.status === "succeeded" && task.worktree_task_id) {
    switch (task.worktree_status) {
      case "diff_ready": return "待审阅候选";
      case "partial": return "部分已处理";
      case "merged": return "已采纳";
      case "rejected": return "已拒绝";
      case "cleaned": return "候选已清理";
    }
  }
  return TASK_STATUS_TEXT[task.status];
}

function jobDotKind(status: JobView["status"]): StatusDotKind {
  if (status === "succeeded") return "verified";
  if (status === "failed") return "mismatch";
  if (status === "running") return "metric";
  return "neutral";
}

function taskDotKind(status: AgentTask["status"]): StatusDotKind {
  if (status === "succeeded") return "verified";
  if (status === "failed") return "mismatch";
  if (status === "running" || status === "waiting_permission") return "metric";
  if (status === "aborted") return "risk";
  return "neutral";
}

function sectionDotKind(section: SlotRow): StatusDotKind {
  if (section.error || !section.fence_ok) return "mismatch";
  if (section.citations_outside_allowed_refs.length > 0) return "risk";
  return "neutral";
}

function refDotKind(citeKey: string, sections: SlotRow[]): StatusDotKind {
  const unauthorized = sections.some((sec) => sec.citations_outside_allowed_refs.includes(citeKey));
  if (unauthorized) return "risk";
  return "neutral";
}

function SidebarContent({
  workspace,
  runtimeReady,
  doctorError,
  agentOptions = null,
  agentOptionsLoading = false,
  agentOptionsError = null,
  tab,
  onChangeTab,
  docSections,
  activeFilePath = null,
  loadFailureFile = null,
  auditAnnotations = [],
  sections,
  selectedSectionId,
  onSelectSection,
  onInspectSection,
  references,
  signedCitationKeys,
  assets,
  metricsTables = [],
  metricsError = null,
  onOpenMetricsTable,
  onImportMetrics,
  onAttachMetricTable,
  figures = [],
  figuresError = null,
  onOpenFigure,
  onUploadFigures,
  onReorderFigures,
  onDeleteFigure,
  onAttachFigure,
  onInsertFigure,
  materialsLoading,
  referencesError,
  assetsError,
  onRetryMaterials,
  onOpenSearch,
  onOpenSearchResult,
  isV1Legacy = false,
  agentTasks,
  tasksTotal,
  tasksHasMore = false,
  tasksLoading = false,
  tasksLoadingMore = false,
  tasksError = null,
  activeInstances = [],
  currentInstanceId = null,
  selectedTaskId,
  taskRunnerFilter = "all",
  taskStatusFilter = "all",
  taskSearchQuery,
  onChangeTaskRunnerFilter,
  onChangeTaskStatusFilter,
  onChangeTaskSearchQuery,
  onClearTaskFilters,
  onLoadMoreTasks,
  onRetryLoadTasks,
  onSelectAgentTask,
  onAbortAgentTask,
  onOpenDiffForTask,
  trackedJobs,
  activeJobId,
  onOpenReference,
  onOpenAsset,
  onOpenFigureEmpty,
  onOpenJob,
  onLookupJob,
  jobLookupError,
  jobLookupBusy,
  onOpenSettings,
  onOpenAgentSettings,
  onOpenLibrarySettings,
  onCloseSidebar,
}: {
  workspace: WorkspaceSnapshot | null;
  runtimeReady: boolean | null;
  doctorError: boolean;
  agentOptions?: AgentOptionsResponse | null;
  agentOptionsLoading?: boolean;
  agentOptionsError?: string | null;
  tab: LeftSidebarTab;
  onChangeTab: (next: LeftSidebarTab) => void;
  docSections: DocumentSection[];
  activeFilePath?: string | null;
  loadFailureFile?: string | null;
  auditAnnotations?: AuditAnnotation[];
  sections: SlotRow[];
  selectedSectionId: string | null;
  onSelectSection: (sectionId: string, filePath?: string) => void;
  onInspectSection: (sectionId: string, tab: "evidence" | "ai") => void;
  references: ReferenceSummary[];
  signedCitationKeys: string[];
  assets: ExperimentAsset[];
  metricsTables?: MetricsTableSummary[];
  metricsError?: string | null;
  onOpenMetricsTable?: (tableId: string) => void;
  onImportMetrics?: (file: File) => Promise<void>;
  onAttachMetricTable?: (tableId: string) => void;
  figures?: FigureRecord[];
  figuresError?: string | null;
  onOpenFigure?: (figKey: string) => void;
  onUploadFigures?: (files: File[]) => Promise<void>;
  onReorderFigures?: (figKeys: string[]) => Promise<void>;
  onDeleteFigure?: (figKey: string) => Promise<void>;
  onAttachFigure?: (figKey: string) => void;
  onInsertFigure?: (figKey: string) => void;
  materialsLoading: boolean;
  referencesError: string | null;
  assetsError: string | null;
  onRetryMaterials: () => void;
  onOpenSearch: () => void;
  onOpenSearchResult?: (citeKey: string, page: number, excerpt?: string, pdfSha256?: string) => void;
  isV1Legacy?: boolean;
  agentTasks: AgentTask[];
  tasksTotal?: number;
  tasksHasMore?: boolean;
  tasksLoading?: boolean;
  tasksLoadingMore?: boolean;
  tasksError?: string | null;
  activeInstances?: ActiveInstanceInfo[];
  currentInstanceId?: string | null;
  selectedTaskId: string | null;
  taskRunnerFilter?: AgentRunnerKind | "all";
  taskStatusFilter?: AgentTaskStatus | "all";
  taskSearchQuery?: string;
  onChangeTaskRunnerFilter?: (runner: AgentRunnerKind | "all") => void;
  onChangeTaskStatusFilter?: (status: AgentTaskStatus | "all") => void;
  onChangeTaskSearchQuery?: (q: string) => void;
  onClearTaskFilters?: () => void;
  onLoadMoreTasks?: () => void;
  onRetryLoadTasks?: () => void;
  onSelectAgentTask: (taskId: string) => void;
  onAbortAgentTask: (taskId: string) => Promise<void>;
  onOpenDiffForTask: (taskId: string) => void;
  trackedJobs: TrackedJobEntry[];
  activeJobId: string | null;
  onOpenReference: (citeKey: string) => void;
  onOpenAsset: (assetId: string) => void;
  onOpenFigureEmpty: () => void;
  onOpenJob: (entry: TrackedJobEntry) => void;
  onLookupJob: (jobId: string) => Promise<void>;
  jobLookupError: string | null;
  jobLookupBusy: boolean;
  onOpenSettings: () => void;
  onOpenAgentSettings?: () => void;
  onOpenLibrarySettings: () => void;
  onCloseSidebar: () => void;
}) {
  const [taskQuery, setTaskQuery] = useState("");
  const [lookupId, setLookupId] = useState("");
  const [abortingId, setAbortingId] = useState<string | null>(null);
  const [metricsUploading, setMetricsUploading] = useState(false);
  const [metricsUploadError, setMetricsUploadError] = useState<string | null>(null);
  const [figureUploading, setFigureUploading] = useState(false);
  const [figureUploadError, setFigureUploadError] = useState<string | null>(null);
  const [figureDragOver, setFigureDragOver] = useState(false);
  const [figureBusyKey, setFigureBusyKey] = useState<string | null>(null);
  const [inlineSearchOpen, setInlineSearchOpen] = useState(false);
  const [sidebarDocked, setSidebarDocked] = useState(() => isSidebarDocked());
  const metricsInputRef = useRef<HTMLInputElement | null>(null);
  const figureInputRef = useRef<HTMLInputElement | null>(null);

  useEffect(() => {
    if (typeof window === "undefined" || typeof window.matchMedia !== "function") return;
    const mediaQuery = window.matchMedia("(min-width: 1024px)");
    const syncDocked = () => setSidebarDocked(isSidebarDocked());
    syncDocked();
    const handleChange = () => syncDocked();
    if (typeof mediaQuery.addEventListener === "function") {
      mediaQuery.addEventListener("change", handleChange);
    } else if (typeof mediaQuery.addListener === "function") {
      mediaQuery.addListener(handleChange);
    }
    window.addEventListener("resize", handleChange);
    return () => {
      if (typeof mediaQuery.removeEventListener === "function") {
        mediaQuery.removeEventListener("change", handleChange);
      } else if (typeof mediaQuery.removeListener === "function") {
        mediaQuery.removeListener(handleChange);
      }
      window.removeEventListener("resize", handleChange);
    };
  }, []);

  useEffect(() => {
    if (!sidebarDocked) {
      setInlineSearchOpen(false);
    }
  }, [sidebarDocked]);

  const envOk = Boolean(workspace?.initialized && workspace.database.status === "ok");
  const activeRunnerId = agentOptions?.default_runner ?? agentOptions?.selection?.runner ?? null;
  const activeRunnerOpt = activeRunnerId
    ? agentOptions?.runners?.find((r) => r.runner === activeRunnerId) ?? null
    : null;
  const hasAnyAvailableRunner = Boolean(
    agentOptions?.runners?.some((r) => r.available),
  );
  const hasConfigIssues = Boolean(agentOptions?.config?.issues?.length);

  const { envDot, envLabel }: { envDot: StatusDotKind; envLabel: string } = (() => {
    if (agentOptionsLoading && !agentOptions) {
      return { envDot: "metric", envLabel: "引擎发现中…" };
    }
    if (agentOptionsError) {
      return { envDot: "mismatch", envLabel: "引擎状态异常" };
    }
    if (hasConfigIssues) {
      return { envDot: "mismatch", envLabel: "引擎配置异常" };
    }
    if (agentOptions?.runners && agentOptions.runners.length > 0) {
      if (!hasAnyAvailableRunner) {
        return { envDot: "risk", envLabel: "未发现可用引擎" };
      }
      if (activeRunnerOpt && !activeRunnerOpt.available) {
        return { envDot: "risk", envLabel: "默认引擎不可用" };
      }
      if (
        activeRunnerOpt &&
        (activeRunnerOpt.login === "logged_out" || activeRunnerOpt.authorization === "required")
      ) {
        return { envDot: "risk", envLabel: "引擎待登录授权" };
      }
      if (activeRunnerOpt?.capabilities?.text === "confirmed") {
        return { envDot: "verified", envLabel: "引擎与工作区就绪" };
      }
      if (envOk) {
        return { envDot: "metric", envLabel: "引擎已发现（待验证）" };
      }
    }
    if (doctorError) return { envDot: "risk", envLabel: "环境诊断读取失败" };
    if (!workspace || runtimeReady === null) return { envDot: "neutral", envLabel: "检测中" };
    if (envOk && runtimeReady) return { envDot: "verified", envLabel: "核心环境就绪" };
    if (envOk) return { envDot: "risk", envLabel: "引擎待配置" };
    return { envDot: "risk", envLabel: workspace.initialized ? "待配置" : "未初始化" };
  })();

  const effectiveSearchQuery = taskSearchQuery !== undefined ? taskSearchQuery : taskQuery;
  const filteredTasks = useMemo(() => {
    if (onChangeTaskSearchQuery !== undefined) {
      return agentTasks;
    }
    const q = effectiveSearchQuery.trim().toLowerCase();
    return agentTasks.filter((task) => {
      if (taskRunnerFilter !== "all" && task.runner !== taskRunnerFilter) return false;
      if (taskStatusFilter !== "all" && task.status !== taskStatusFilter) return false;
      if (!q) return true;
      return (
        task.skill.toLowerCase().includes(q) ||
        task.instruction.toLowerCase().includes(q) ||
        task.task_id.toLowerCase().includes(q) ||
        task.runner.toLowerCase().includes(q) ||
        (task.summary ?? "").toLowerCase().includes(q)
      );
    });
  }, [agentTasks, effectiveSearchQuery, onChangeTaskSearchQuery, taskRunnerFilter, taskStatusFilter]);

  const effectiveTotal = tasksTotal ?? filteredTasks.length;
  const hasActiveFilter =
    taskRunnerFilter !== "all" ||
    taskStatusFilter !== "all" ||
    effectiveSearchQuery.trim().length > 0;
  const otherInstancesCount = activeInstances.filter(
    (inst) => inst.instance_id !== currentInstanceId && !inst.is_current,
  ).length;

  async function handleMetricsFileSelect(file: File | undefined) {
    if (!file || !onImportMetrics || metricsUploading) return;
    setMetricsUploading(true);
    setMetricsUploadError(null);
    try {
      await onImportMetrics(file);
    } catch (cause) {
      setMetricsUploadError(sanitizeWriterMessage(toApiError(cause).message));
    } finally {
      setMetricsUploading(false);
    }
  }

  async function handleFiguresUpload(files: File[]) {
    if (files.length === 0 || !onUploadFigures || figureUploading) return;
    setFigureUploading(true);
    setFigureUploadError(null);
    try {
      await onUploadFigures(files);
    } catch (cause) {
      setFigureUploadError(sanitizeWriterMessage(toApiError(cause).message));
    } finally {
      setFigureUploading(false);
    }
  }

  function handleFigureDrop(event: DragEvent<HTMLElement>) {
    event.preventDefault();
    setFigureDragOver(false);
    const files = Array.from(event.dataTransfer?.files ?? []);
    if (files.length > 0) {
      void handleFiguresUpload(files);
    }
  }

  async function moveFigure(index: number, delta: number) {
    if (!onReorderFigures || figureBusyKey) return;
    const target = index + delta;
    if (target < 0 || target >= figures.length) return;
    const nextOrder = figures.map((item) => item.fig_key);
    const [moved] = nextOrder.splice(index, 1);
    nextOrder.splice(target, 0, moved);
    setFigureBusyKey(moved);
    setFigureUploadError(null);
    try {
      await onReorderFigures(nextOrder);
    } catch (cause) {
      setFigureUploadError(sanitizeWriterMessage(toApiError(cause).message));
    } finally {
      setFigureBusyKey(null);
    }
  }

  async function removeFigure(figKey: string) {
    if (!onDeleteFigure || figureBusyKey) return;
    setFigureBusyKey(figKey);
    setFigureUploadError(null);
    try {
      await onDeleteFigure(figKey);
    } catch (cause) {
      setFigureUploadError(sanitizeWriterMessage(toApiError(cause).message));
    } finally {
      setFigureBusyKey(null);
    }
  }

  const filteredJobs = useMemo(() => {
    const q = taskQuery.trim().toLowerCase();
    if (!q) return trackedJobs;
    return trackedJobs.filter(
      (entry) =>
        entry.label.toLowerCase().includes(q) ||
        entry.job.job_id.toLowerCase().includes(q) ||
        entry.job.kind.toLowerCase().includes(q),
    );
  }, [trackedJobs, taskQuery]);

  async function handleLookup(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const id = lookupId.trim();
    if (!id || jobLookupBusy) return;
    await onLookupJob(id);
    setLookupId("");
  }

  const outlineCount = docSections.length > 0 ? docSections.length : sections.length;

  return (
    <div className="flex h-full flex-col bg-sidebar">
      {/* 44px 左栏顶部：工作区标题 + 收起按钮 */}
      <div className="flex h-11 shrink-0 items-center justify-between border-b border-line bg-surface px-3">
        <div className="flex min-w-0 items-center gap-2">
          <img src="/paperflow.png" alt="" width="18" height="18" className="shrink-0" />
          <span
            className="truncate text-[12.5px] font-semibold text-fg"
            title={workspace?.name ?? "PaperFlow"}
          >
            {workspace?.name ?? "PaperFlow"}
          </span>
        </div>
        <Tooltip label="收起左栏 (Ctrl+\)">
          <Button
            variant="ghost"
            size="icon"
            aria-label="收起左栏"
            onClick={onCloseSidebar}
          >
            <PanelLeftClose className="h-4 w-4" />
          </Button>
        </Tooltip>
      </div>

      {/* 单层三切：大纲 | 资料 | 任务 */}
      <div className="shrink-0 border-b border-line bg-sidebar px-2.5 py-2">
        <SegmentedTabs
          tabs={leftTabs}
          value={tab}
          onChange={onChangeTab}
          ariaLabel="左栏视图切换"
          compact
          className="w-full justify-between [&>button]:flex-1 [&>button]:justify-center"
        />
      </div>

      {/* 唯一滚动容器 */}
      <div className="min-h-0 flex-1 overflow-y-auto p-2.5">
        {tab === "outline" ? (
          <div className="space-y-0.5">
            <div className="flex items-center justify-between px-1.5 pt-1 pb-1.5 text-[11px] font-semibold text-muted">
              <span>论文章节</span>
              <span>{outlineCount} 节</span>
            </div>
            {docSections.length > 0 ? (
              docSections.map((section, index) => {
                const active =
                  selectedSectionId === section.section_id &&
                  (activeFilePath
                    ? section.file_path === activeFilePath
                    : !loadFailureFile);
                const isFailedFile = Boolean(loadFailureFile && section.file_path === loadFailureFile);
                const isDifferentEditableFile = Boolean(
                  activeFilePath && section.file_path !== activeFilePath,
                );
                const secAudits = auditAnnotations.filter(
                  (item) => item.section_id === section.section_id,
                );
                const worst = worstAuditStatus(secAudits);
                const dotKind: StatusDotKind = isFailedFile
                  ? "mismatch"
                  : worst
                    ? auditStatusToDotKind(worst)
                    : active
                      ? "metric"
                      : "neutral";
                const dotLabel = isFailedFile
                  ? `章节 ${section.file_path} 读取失败`
                  : worst
                    ? auditStatusLabel(worst)
                    : undefined;
                const outlineLabel = formatOutlineLabel(section.title, index);
                return (
                  <div
                    key={section.section_id}
                    className={cn(
                      "group flex items-center gap-2 rounded-[6px] px-[9px] py-[7px] transition-colors",
                      active
                        ? "bg-accent-soft font-medium text-accent"
                        : isFailedFile
                          ? "bg-error-soft/60 text-error hover:bg-error-soft"
                          : isDifferentEditableFile
                            ? "text-muted hover:bg-hover-subtle hover:text-fg"
                            : "text-fg-body hover:bg-hover-subtle hover:text-fg",
                    )}
                  >
                    <StatusDot kind={dotKind} label={dotLabel} />
                    <button
                      type="button"
                      onClick={() => onSelectSection(section.section_id, section.file_path)}
                      className="min-w-0 flex-1 cursor-pointer truncate text-left text-[12.5px]"
                      title={`${outlineLabel} (${section.file_path})`}
                    >
                      {outlineLabel}
                    </button>
                    {!isFailedFile && (!activeFilePath || section.file_path === activeFilePath) ? (
                      <button
                        type="button"
                        aria-label={`使用 AI 起草或查看 ${outlineLabel}`}
                        onClick={() => onInspectSection(section.section_id, "ai")}
                        className="hidden shrink-0 cursor-pointer rounded p-0.5 text-muted hover:bg-surface hover:text-accent group-hover:inline-flex"
                      >
                        <Sparkles className="h-3.5 w-3.5" />
                      </button>
                    ) : null}
                  </div>
                );
              })
            ) : sections.length === 0 ? (
              <p className="rounded-[7px] border border-dashed border-line bg-surface px-3 py-3 text-xs leading-5 text-muted">
                当前工作区暂无章节大纲。请先准备论文章节结构后重新读取。
              </p>
            ) : (
              sections.map((section, index) => {
                const active = selectedSectionId === section.slot_id;
                const outlineLabel = formatOutlineLabel(sectionTitle(section, index), index);
                return (
                  <div
                    key={section.slot_id}
                    className={cn(
                      "group flex items-center gap-2 rounded-[6px] px-[9px] py-[7px] transition-colors",
                      active
                        ? "bg-accent-soft font-medium text-accent"
                        : "text-fg-body hover:bg-hover-subtle hover:text-fg",
                    )}
                  >
                    <StatusDot kind={sectionDotKind(section)} />
                    <button
                      type="button"
                      onClick={() => onSelectSection(section.slot_id)}
                      className="min-w-0 flex-1 cursor-pointer truncate text-left text-[12.5px]"
                      title={outlineLabel}
                    >
                      {outlineLabel}
                    </button>
                    <button
                      type="button"
                      aria-label={`使用 AI 起草或查看 ${outlineLabel}`}
                      onClick={() => onInspectSection(section.slot_id, "ai")}
                      className="hidden shrink-0 cursor-pointer rounded p-0.5 text-muted hover:bg-surface hover:text-accent group-hover:inline-flex"
                    >
                      <Sparkles className="h-3.5 w-3.5" />
                    </button>
                  </div>
                );
              })
            )}
          </div>
        ) : null}

        {tab === "sources" ? (
          <div className="space-y-3">
            {/* 1. 文献库 (PDF) */}
            <section aria-label="文献库 (PDF)" className="space-y-1.5">
              <div className="flex items-center justify-between px-1.5 pt-1">
                <span className="text-[11px] font-semibold text-muted">文献库 (PDF)</span>
                <div className="flex gap-1">
                  <button
                    type="button"
                    aria-expanded={sidebarDocked ? inlineSearchOpen : undefined}
                    title={sidebarDocked && inlineSearchOpen ? "收起本地文献检索" : "检索本地文献"}
                    onClick={() => {
                      if (sidebarDocked) {
                        setInlineSearchOpen((prev) => !prev);
                      } else {
                        onOpenSearch();
                      }
                    }}
                    className="cursor-pointer rounded px-1.5 py-0.5 text-[11px] font-medium text-accent hover:bg-accent-soft"
                  >
                    {sidebarDocked && inlineSearchOpen ? "收起" : "检索"}
                  </button>
                  <button
                    type="button"
                    onClick={onOpenLibrarySettings}
                    className="cursor-pointer rounded px-1.5 py-0.5 text-[11px] font-medium text-muted hover:bg-surface-raised hover:text-fg"
                  >
                    导入
                  </button>
                </div>
              </div>
              {sidebarDocked && inlineSearchOpen ? (
                <div className="rounded-[7px] border border-line bg-surface p-2.5">
                  <ReferenceSearch
                    compact
                    sections={sections}
                    docSections={docSections}
                    selectedDocSectionId={selectedSectionId}
                    references={references}
                    isV1Legacy={isV1Legacy}
                    loading={materialsLoading}
                    workspaceKey={workspace?.path ?? null}
                    onMaterialsChanged={onRetryMaterials}
                    onOpenResult={(citeKey, page, excerpt, pdfSha256) => {
                      if (onOpenSearchResult) {
                        onOpenSearchResult(citeKey, page, excerpt, pdfSha256);
                      } else {
                        onOpenReference(citeKey);
                      }
                    }}
                  />
                </div>
              ) : null}
              {materialsLoading ? (
                <p role="status" className="px-2 text-xs text-muted">
                  正在读取文献库…
                </p>
              ) : referencesError ? (
                <div role="alert" className="space-y-1 px-2 text-xs text-error">
                  <p>{sanitizeWriterMessage(referencesError)}</p>
                  <Button variant="outline" size="xs" onClick={onRetryMaterials}>
                    重新读取
                  </Button>
                </div>
              ) : references.length === 0 ? (
                <p className="rounded-[7px] border border-dashed border-line bg-surface px-3 py-2.5 text-[11px] leading-5 text-muted">
                  暂无已导入文献，可点击右上角「导入」从本地文献库导入。
                </p>
              ) : (
                <div className="space-y-1.5">
                  {references.map((ref) => {
                    const refAudits = auditAnnotations.filter(
                      (item) => item.cite_key === ref.cite_key,
                    );
                    const refWorst = worstAuditStatus(refAudits);
                    return (
                      <button
                        key={ref.cite_key}
                        type="button"
                        onClick={() => onOpenReference(ref.cite_key)}
                        className="w-full cursor-pointer rounded-[7px] border border-line bg-surface px-2.5 py-2 text-left transition-colors hover:border-accent"
                      >
                        <div className="flex items-center justify-between gap-1.5 text-xs font-semibold text-fg">
                          <span className="truncate">{ref.title}</span>
                          {refWorst ? (
                            <StatusDot
                              kind={auditStatusToDotKind(refWorst)}
                              label={auditStatusLabel(refWorst)}
                            />
                          ) : signedCitationKeys.includes(ref.cite_key) ? (
                            <StatusDot kind="metric" label="当前章节有已签发摘录" />
                          ) : (
                            <StatusDot kind={refDotKind(ref.cite_key, sections)} />
                          )}
                        </div>
                        <div className="mt-0.5 truncate font-mono text-[11px] text-muted">
                          {ref.cite_key}
                          {ref.year ? ` · ${ref.year}` : ""}
                          {ref.page_count ? ` · ${ref.page_count} 页` : " · 无 PDF"}
                        </div>
                      </button>
                    );
                  })}
                </div>
              )}
            </section>

            {/* 2. 实验数据表 (CSV / XLSX / JSON) */}
            <section aria-label="实验数据表" className="space-y-1.5">
              <div className="flex items-center justify-between px-1.5 pt-1">
                <span className="inline-flex items-center gap-1.5 text-[11px] font-semibold text-muted">
                  <FileSpreadsheet className="h-3.5 w-3.5 text-metric" />
                  实验数据表 ({metricsTables.length > 0 ? metricsTables.length : assets.length})
                </span>
                {onImportMetrics ? (
                  <>
                    <button
                      type="button"
                      disabled={metricsUploading}
                      onClick={() => metricsInputRef.current?.click()}
                      className="inline-flex cursor-pointer items-center gap-1 rounded px-1.5 py-0.5 text-[11px] font-medium text-accent hover:bg-accent-soft disabled:opacity-50"
                    >
                      <Upload className="h-3 w-3" />
                      <span>{metricsUploading ? "导入中…" : "导入表格"}</span>
                    </button>
                    <input
                      ref={metricsInputRef}
                      type="file"
                      aria-label="上传实验数据表文件"
                      accept=".csv,.xlsx,.json,text/csv,application/json,application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
                      className="hidden"
                      onChange={(event) => {
                        const file = event.target.files?.[0];
                        event.target.value = "";
                        void handleMetricsFileSelect(file);
                      }}
                    />
                  </>
                ) : null}
              </div>
              {metricsUploadError ? (
                <p role="alert" className="rounded border border-error/30 bg-error-soft px-2 py-1 text-[11px] text-error">
                  {metricsUploadError}
                </p>
              ) : null}
              {materialsLoading ? (
                <p role="status" className="px-2 text-xs text-muted">
                  正在读取实验数据表…
                </p>
              ) : metricsError && metricsTables.length === 0 && assets.length === 0 ? (
                <div role="alert" className="space-y-1 px-2 text-xs text-error">
                  <p>{sanitizeWriterMessage(metricsError)}</p>
                  <Button variant="outline" size="xs" onClick={onRetryMaterials}>
                    重新读取
                  </Button>
                </div>
              ) : metricsTables.length > 0 ? (
                <div className="space-y-1.5">
                  {metricsTables.map((table) => (
                    <div
                      key={table.table_id}
                      className="rounded-[7px] border border-line bg-surface px-2.5 py-2 transition-colors hover:border-accent"
                    >
                      <button
                        type="button"
                        onClick={() => onOpenMetricsTable?.(table.table_id)}
                        className="w-full cursor-pointer text-left"
                      >
                        <div className="flex items-center justify-between gap-1.5 text-xs font-semibold text-fg">
                          <span className="truncate">{table.name}</span>
                          <StatusDot
                            kind={
                              table.readiness_status === "not_ready" ||
                              table.readiness_status === "partial"
                                ? "risk"
                                : "metric"
                            }
                          />
                        </div>
                        <div className="mt-0.5 flex items-center justify-between gap-2 font-mono text-[11px] text-muted">
                          <span className="truncate">
                            {table.source_filename || table.table_id}
                          </span>
                          <span className="shrink-0">{table.row_count} 行</span>
                        </div>
                        {table.total_metric_columns !== undefined ? (
                          <div className="mt-0.5 text-[10.5px] text-muted">
                            {table.readiness_status === "not_ready"
                              ? `0/${table.total_metric_columns} 列就绪（需补全单位/口径）`
                              : table.readiness_status === "partial"
                                ? `${table.verifiable_metric_columns ?? 0}/${table.total_metric_columns} 列可核验`
                                : `${table.verifiable_metric_columns ?? table.total_metric_columns}/${table.total_metric_columns} 列可核验`}
                          </div>
                        ) : null}
                      </button>
                      {onAttachMetricTable ? (
                        <div className="mt-1.5 flex justify-end border-t border-line pt-1">
                          <button
                            type="button"
                            aria-label={`引用实验表 ${table.table_id}`}
                            onClick={() => onAttachMetricTable(table.table_id)}
                            className="inline-flex cursor-pointer items-center gap-1 rounded border border-line bg-surface px-1.5 py-0.5 text-[10.5px] font-medium text-muted hover:border-accent hover:bg-accent-soft hover:text-accent"
                          >
                            <AtSign className="h-3 w-3" />
                            <span>引用给 AI</span>
                          </button>
                        </div>
                      ) : null}
                    </div>
                  ))}
                </div>
              ) : assetsError ? (
                <div role="alert" className="space-y-1 px-2 text-xs text-error">
                  <p>{sanitizeWriterMessage(assetsError)}</p>
                  <Button variant="outline" size="xs" onClick={onRetryMaterials}>
                    重新读取
                  </Button>
                </div>
              ) : assets.length === 0 ? (
                <p className="rounded-[7px] border border-dashed border-line bg-surface px-3 py-2.5 text-[11px] leading-5 text-muted">
                  暂无实验数据表。可点击右上角「导入表格」上传 CSV、Excel (.xlsx) 或 JSON 文件。
                </p>
              ) : (
                <div className="space-y-1.5">
                  {assets.map((table) => {
                    const previewMetric = table.metrics[0];
                    return (
                      <button
                        key={table.asset_id}
                        type="button"
                        onClick={() => onOpenAsset(table.asset_id)}
                        className="w-full cursor-pointer rounded-[7px] border border-line bg-surface px-2.5 py-2 text-left transition-colors hover:border-accent"
                      >
                        <div className="flex items-center justify-between gap-1.5 text-xs font-semibold text-fg">
                          <span className="truncate">
                            {table.description || table.source_file}
                          </span>
                          <StatusDot kind="metric" />
                        </div>
                        <div className="mt-0.5 truncate font-mono text-[11px] text-muted">
                          {previewMetric
                            ? `${previewMetric.metric_key}: ${previewMetric.value}${previewMetric.unit ? ` ${previewMetric.unit}` : ""}`
                            : table.source_file}
                          {` · ${table.metrics.length} 项指标`}
                        </div>
                      </button>
                    );
                  })}
                </div>
              )}
            </section>

            {/* 3. 论文图片库 (M4 真实上传、动态 Fig. N、调序与引用) */}
            <section
              aria-label="论文图片库"
              onDragOver={(event) => {
                event.preventDefault();
                setFigureDragOver(true);
              }}
              onDragLeave={() => setFigureDragOver(false)}
              onDrop={handleFigureDrop}
              className={cn(
                "space-y-1.5 rounded-[8px] transition-colors",
                figureDragOver && "bg-accent-soft/50 ring-1 ring-accent",
              )}
            >
              <div className="flex items-center justify-between px-1.5 pt-1">
                <span className="inline-flex items-center gap-1.5 text-[11px] font-semibold text-muted">
                  <ImageIcon className="h-3.5 w-3.5" />
                  论文图片库 ({figures.length})
                </span>
                {onUploadFigures ? (
                  <>
                    <button
                      type="button"
                      disabled={figureUploading}
                      onClick={() => figureInputRef.current?.click()}
                      className="inline-flex cursor-pointer items-center gap-1 rounded px-1.5 py-0.5 text-[11px] font-medium text-accent hover:bg-accent-soft disabled:opacity-50"
                    >
                      <Upload className="h-3 w-3" />
                      <span>{figureUploading ? "上传中…" : "上传图片"}</span>
                    </button>
                    <input
                      ref={figureInputRef}
                      type="file"
                      multiple
                      aria-label="上传论文插图文件"
                      accept=".png,.jpg,.jpeg,.svg,.pdf,image/png,image/jpeg,image/svg+xml,application/pdf"
                      className="hidden"
                      onChange={(event) => {
                        const files = Array.from(event.target.files ?? []);
                        event.target.value = "";
                        void handleFiguresUpload(files);
                      }}
                    />
                  </>
                ) : (
                  <button
                    type="button"
                    onClick={onOpenFigureEmpty}
                    className="cursor-pointer rounded px-1.5 py-0.5 text-[11px] font-medium text-accent hover:bg-accent-soft"
                  >
                    预览说明
                  </button>
                )}
              </div>
              {figureUploadError ? (
                <p role="alert" className="rounded border border-error/30 bg-error-soft px-2 py-1 text-[11px] text-error">
                  {figureUploadError}
                </p>
              ) : null}
              {figuresError && figures.length === 0 ? (
                <div role="alert" className="space-y-1 px-2 text-xs text-error">
                  <p>{sanitizeWriterMessage(figuresError)}</p>
                </div>
              ) : figures.length === 0 ? (
                <button
                  type="button"
                  onClick={onOpenFigureEmpty}
                  className="w-full cursor-pointer rounded-[7px] border border-dashed border-line bg-surface px-3 py-2.5 text-left text-[11px] leading-5 text-muted transition-colors hover:border-accent"
                >
                  当前工作区暂无论文插图。支持拖拽或点击「上传图片」添加 PNG、JPG、SVG、PDF，自动生成 Fig. N 编号。
                </button>
              ) : (
                <div className="space-y-1.5">
                  {figures.map((fig, idx) => {
                    const figNum = getDynamicFigureNumber(figures, fig.fig_key) ?? idx + 1;
                    const isPdf = fig.mime_type === "application/pdf";
                    const busy = figureBusyKey === fig.fig_key;
                    return (
                      <div
                        key={fig.fig_key}
                        className="rounded-[7px] border border-line bg-surface p-2 transition-colors hover:border-accent"
                      >
                        <button
                          type="button"
                          onClick={() => onOpenFigure?.(fig.fig_key)}
                          className="flex w-full cursor-pointer items-start gap-2 text-left"
                        >
                          <div className="flex h-10 w-[52px] shrink-0 items-center justify-center overflow-hidden rounded border border-line bg-surface-subtle">
                            {isPdf ? (
                              <FileText className="h-4 w-4 text-accent" />
                            ) : (
                              <img
                                src={api.figureFileUrl(fig.fig_key, fig.updated_at)}
                                alt={fig.caption || fig.fig_key}
                                className="h-full w-full object-cover"
                              />
                            )}
                          </div>
                          <div className="min-w-0 flex-1">
                            <div className="flex items-center gap-1">
                              <span className="shrink-0 rounded border border-accent-border bg-accent-soft px-1.5 py-0 text-[10.5px] font-semibold text-accent">
                                Fig. {figNum}
                              </span>
                              <span
                                className="min-w-0 flex-1 truncate text-[11.5px] font-medium text-fg"
                                title={fig.caption || fig.original_filename}
                              >
                                {fig.caption || fig.original_filename}
                              </span>
                            </div>
                            <div
                              className="mt-0.5 truncate font-mono text-[10px] text-muted"
                              title={`稳定引用键 ${fig.fig_key}`}
                            >
                              {fig.fig_key}
                            </div>
                          </div>
                        </button>
                        <div className="mt-1.5 flex flex-wrap items-center justify-between gap-1 border-t border-line pt-1.5">
                          <div className="flex items-center gap-1">
                            <button
                              type="button"
                              aria-label={`上移 ${fig.fig_key}`}
                              disabled={idx === 0 || busy}
                              onClick={() => void moveFigure(idx, -1)}
                              className="inline-flex h-5 w-5 cursor-pointer items-center justify-center rounded border border-line bg-surface text-muted hover:border-accent hover:bg-accent-soft hover:text-accent disabled:cursor-not-allowed disabled:opacity-40"
                            >
                              <ArrowUp className="h-3 w-3" />
                            </button>
                            <button
                              type="button"
                              aria-label={`下移 ${fig.fig_key}`}
                              disabled={idx === figures.length - 1 || busy}
                              onClick={() => void moveFigure(idx, 1)}
                              className="inline-flex h-5 w-5 cursor-pointer items-center justify-center rounded border border-line bg-surface text-muted hover:border-accent hover:bg-accent-soft hover:text-accent disabled:cursor-not-allowed disabled:opacity-40"
                            >
                              <ArrowDown className="h-3 w-3" />
                            </button>
                            <button
                              type="button"
                              aria-label={`删除 ${fig.fig_key}`}
                              disabled={busy}
                              onClick={() => void removeFigure(fig.fig_key)}
                              className="inline-flex h-5 w-5 cursor-pointer items-center justify-center rounded border border-line bg-surface text-muted hover:border-error/40 hover:bg-error-soft hover:text-error disabled:cursor-not-allowed disabled:opacity-40"
                            >
                              <Trash2 className="h-3 w-3" />
                            </button>
                          </div>
                          <div className="flex items-center gap-1">
                            {onInsertFigure ? (
                              <button
                                type="button"
                                aria-label={`插入正文 ${fig.fig_key}`}
                                onClick={() => onInsertFigure(fig.fig_key)}
                                className="inline-flex h-5 cursor-pointer items-center gap-0.5 rounded border border-line bg-surface px-1.5 text-[10.5px] font-medium text-muted hover:border-accent hover:bg-accent-soft hover:text-accent"
                              >
                                <FilePlus2 className="h-3 w-3" />
                                <span>插入</span>
                              </button>
                            ) : null}
                            {onAttachFigure ? (
                              <button
                                type="button"
                                aria-label={`引用给 AI ${fig.fig_key}`}
                                onClick={() => onAttachFigure(fig.fig_key)}
                                className="inline-flex h-5 cursor-pointer items-center gap-0.5 rounded border border-line bg-surface px-1.5 text-[10.5px] font-medium text-muted hover:border-accent hover:bg-accent-soft hover:text-accent"
                              >
                                <AtSign className="h-3 w-3" />
                                <span>引用</span>
                              </button>
                            ) : null}
                          </div>
                        </div>
                      </div>
                    );
                  })}
                </div>
              )}
            </section>
          </div>
        ) : null}

        {tab === "tasks" ? (
          <div className="space-y-2.5">
            {otherInstancesCount > 0 ? (
              <div className="rounded-md border border-accent-border bg-accent-soft px-2.5 py-1.5 text-[11px] text-fg-soft">
                另有 {otherInstancesCount} 个应用实例正在访问同一论文工作区，活动任务互不中断。
              </div>
            ) : null}
            <div className="space-y-1.5">
              <div className="relative">
                <Search className="pointer-events-none absolute top-2 left-2.5 h-3.5 w-3.5 text-muted" />
                <Input
                  type="search"
                  aria-label="筛选写作任务"
                  placeholder="搜索全部历史任务、摘要或指令…"
                  value={effectiveSearchQuery}
                  onChange={(event) => {
                    const val = event.target.value;
                    setTaskQuery(val);
                    onChangeTaskSearchQuery?.(val);
                  }}
                  className="h-[30px] pl-7 text-xs"
                />
              </div>
              <div className="grid grid-cols-2 gap-1.5">
                {onChangeTaskRunnerFilter ? (
                  <Select
                    aria-label="按 AI 引擎筛选任务"
                    value={taskRunnerFilter}
                    onChange={(event) =>
                      onChangeTaskRunnerFilter(event.target.value as AgentRunnerKind | "all")
                    }
                    className="h-7 text-[11px]"
                  >
                    <option value="all">全部引擎</option>
                    {APPROVED_RUNNERS.map((runnerKey) => (
                      <option key={runnerKey} value={runnerKey}>
                        {RUNNER_LABELS[runnerKey] ?? runnerKey}
                      </option>
                    ))}
                  </Select>
                ) : null}
                {onChangeTaskStatusFilter ? (
                  <Select
                    aria-label="按任务状态筛选"
                    value={taskStatusFilter}
                    onChange={(event) =>
                      onChangeTaskStatusFilter(event.target.value as AgentTaskStatus | "all")
                    }
                    className="h-7 text-[11px]"
                  >
                    <option value="all">全部状态</option>
                    <option value="queued">排队中</option>
                    <option value="running">运行中</option>
                    <option value="waiting_permission">待确认权限</option>
                    <option value="succeeded">已完成</option>
                    <option value="failed">失败</option>
                    <option value="aborted">已中止</option>
                  </Select>
                ) : null}
              </div>
              <div className="flex items-center justify-between text-[10.5px] text-muted">
                <span>
                  {tasksLoading
                    ? "正在检索任务…"
                    : `共 ${effectiveTotal} 条（当前展示 ${filteredTasks.length} 条）`}
                </span>
                {hasActiveFilter ? (
                  <button
                    type="button"
                    onClick={() => {
                      setTaskQuery("");
                      if (onClearTaskFilters) {
                        onClearTaskFilters();
                      } else {
                        onChangeTaskRunnerFilter?.("all");
                        onChangeTaskStatusFilter?.("all");
                        onChangeTaskSearchQuery?.("");
                      }
                    }}
                    className="cursor-pointer text-accent hover:underline"
                  >
                    清除筛选
                  </button>
                ) : null}
              </div>
            </div>

            {tasksError ? (
              <div
                role="alert"
                className="flex items-center justify-between gap-2 rounded-md border border-error/30 bg-error-soft px-2.5 py-2 text-[11px] text-error"
              >
                <span className="min-w-0 flex-1 break-words">{tasksError}</span>
                {onRetryLoadTasks ? (
                  <button
                    type="button"
                    onClick={onRetryLoadTasks}
                    className="shrink-0 cursor-pointer font-medium underline"
                  >
                    重试
                  </button>
                ) : null}
              </div>
            ) : null}

            {/* M2 持久化写作任务 */}
            {filteredTasks.length > 0 ? (
              <div className="space-y-1.5">
                {filteredTasks.map((task) => {
                  const active = selectedTaskId === task.task_id;
                  const canAbort =
                    task.status === "queued" ||
                    task.status === "running" ||
                    task.status === "waiting_permission";
                  const ownedRemotely =
                    canAbort &&
                    Boolean(task.owner_instance_id) &&
                    Boolean(currentInstanceId) &&
                    task.owner_instance_id !== currentInstanceId;
                  return (
                    <div
                      key={task.task_id}
                      className={cn(
                        "rounded-[7px] border px-2.5 py-2 transition-colors",
                        active
                          ? "border-accent-border bg-accent-soft"
                          : "border-line bg-surface hover:border-line-strong",
                      )}
                    >
                      <button
                        type="button"
                        onClick={() => onSelectAgentTask(task.task_id)}
                        className="w-full cursor-pointer text-left"
                      >
                        <div className="truncate text-xs font-medium text-fg">
                          /{task.skill}{" "}
                          {task.scope.section_id
                            ? `· ${task.scope.section_id}`
                            : task.scope.selection
                              ? "· 选区"
                              : "· 全文"}
                        </div>
                        <div className="mt-1 flex flex-wrap items-center gap-1.5 text-[11px] text-muted">
                          <StatusDot kind={taskDotKind(task.status)} />
                          <span>{taskStatusText(task)}</span>
                          <span className="truncate font-mono">
                            · {RUNNER_LABELS[task.runner] ?? task.runner} · {task.task_id.slice(0, 8)}
                          </span>
                          {ownedRemotely ? (
                            <span className="rounded bg-accent-soft px-1 text-[10px] text-accent">
                              其他实例运行中
                            </span>
                          ) : null}
                          {task.recovery_state === "recovered" ? (
                            <span className="rounded bg-warn-soft px-1 text-[10px] text-warn">
                              已安全恢复
                            </span>
                          ) : null}
                          {task.warnings && task.warnings.length > 0 ? (
                            <span className="rounded bg-warn-soft px-1 text-[10px] text-warn">
                              {task.warnings.length} 条提醒
                            </span>
                          ) : null}
                        </div>
                        {task.summary ? (
                          <div className="mt-1 truncate text-[10.5px] text-fg-soft">
                            {task.summary}
                          </div>
                        ) : null}
                      </button>
                      <div className="mt-1.5 flex items-center gap-1.5">
                        {canAbort ? (
                          <Button
                            type="button"
                            variant="outline"
                            size="xs"
                            disabled={abortingId === task.task_id}
                            onClick={() => {
                              setAbortingId(task.task_id);
                              void onAbortAgentTask(task.task_id).finally(() =>
                                setAbortingId(null),
                              );
                            }}
                            className="h-6 border-error/30 text-[11px] text-error hover:bg-error-soft"
                          >
                            <OctagonX className="h-3 w-3" />
                            <span>{abortingId === task.task_id ? "中止中…" : "中止"}</span>
                          </Button>
                        ) : null}
                        {task.status === "succeeded" &&
                        task.worktree_task_id &&
                        (task.worktree_status === "diff_ready" || task.worktree_status === "partial") ? (
                          <Button
                            type="button"
                            variant="soft"
                            size="xs"
                            onClick={() => onOpenDiffForTask(task.task_id)}
                            className="h-6 text-[11px]"
                          >
                            查看 Diff
                          </Button>
                        ) : null}
                      </div>
                    </div>
                  );
                })}
                {tasksHasMore && onLoadMoreTasks ? (
                  <Button
                    type="button"
                    variant="outline"
                    size="xs"
                    disabled={tasksLoadingMore}
                    onClick={onLoadMoreTasks}
                    className="w-full text-[11px]"
                  >
                    {tasksLoadingMore ? "加载中…" : "加载更多历史任务"}
                  </Button>
                ) : null}
              </div>
            ) : null}

            <form
              onSubmit={(event) => void handleLookup(event)}
              className="flex items-center gap-1.5"
            >
              <Input
                aria-label="按作业 ID 查询后台任务"
                placeholder="输入已知后台作业 ID 查询"
                value={lookupId}
                onChange={(event) => setLookupId(event.target.value)}
                disabled={jobLookupBusy}
                className="h-[28px] font-mono text-[11px]"
              />
              <Button
                type="submit"
                variant="outline"
                size="xs"
                disabled={jobLookupBusy || !lookupId.trim()}
              >
                {jobLookupBusy ? "查询中" : "查询"}
              </Button>
            </form>

            {jobLookupError ? (
              <p
                role="alert"
                className="rounded-md border border-error/30 bg-error-soft px-2.5 py-1.5 text-[11px] text-error"
              >
                {jobLookupError}
              </p>
            ) : null}

            {filteredTasks.length === 0 && filteredJobs.length === 0 ? (
              <div className="rounded-[7px] border border-dashed border-line bg-surface px-3 py-3 text-[11px] leading-5 text-muted">
                {agentTasks.length === 0 && trackedJobs.length === 0
                  ? "暂无后台任务。在右栏 AI 助手发起整章起草、构建文献索引或导出分支后，将在此展示真实任务记录。"
                  : "没有匹配的任务记录。"}
              </div>
            ) : filteredJobs.length > 0 ? (
              <div className="space-y-1">
                {filteredJobs.map((entry) => {
                  const active = activeJobId === entry.job.job_id;
                  return (
                    <div key={entry.job.job_id}>
                      <button
                        type="button"
                        aria-expanded={active}
                        onClick={() => onOpenJob(entry)}
                        className={cn(
                          "w-full cursor-pointer rounded-[7px] border px-2.5 py-2 text-left transition-colors",
                          active
                            ? "border-accent-border bg-accent-soft"
                            : "border-transparent bg-transparent hover:bg-hover-subtle",
                        )}
                      >
                        <div className="truncate text-xs font-medium text-fg">{entry.label}</div>
                        <div className="mt-1 flex items-center gap-1.5 text-[11px] text-muted">
                          <StatusDot kind={jobDotKind(entry.job.status)} />
                          <span>{JOB_STATUS_TEXT[entry.job.status]}</span>
                          <span className="truncate font-mono">
                            · {entry.job.job_id.slice(0, 8)}
                          </span>
                        </div>
                      </button>
                      {active ? (
                        <div
                          className="space-y-1 px-2.5 py-1 text-[11px] text-muted"
                          aria-live="polite"
                        >
                          <p className="break-all font-mono">{entry.job.job_id}</p>
                          {entry.job.error ? (
                            <p className="text-error">
                              {sanitizeWriterMessage(entry.job.error.message)}
                            </p>
                          ) : null}
                        </div>
                      ) : null}
                    </div>
                  );
                })}
              </div>
            ) : null}
          </div>
        ) : null}
      </div>

      {/* 40px 底部：真实引擎分区状态 + 设置按钮 */}
      <footer className="flex h-10 shrink-0 items-center justify-between border-t border-line bg-surface px-3 text-[11.5px] text-muted">
        <button
          type="button"
          onClick={onOpenAgentSettings ?? onOpenSettings}
          className="inline-flex min-w-0 cursor-pointer items-center gap-1.5 rounded px-1 py-0.5 text-left hover:bg-hover-subtle hover:text-fg"
          title="查看 AI 引擎与能力状态"
        >
          <StatusDot kind={envDot} label={envLabel} />
          <span className="truncate">{envLabel}</span>
        </button>
        <Button variant="ghost" size="xs" onClick={onOpenSettings} aria-label="打开设置">
          <Settings className="h-3.5 w-3.5" />
          <span>设置</span>
        </Button>
      </footer>
    </div>
  );
}

export function LeftSidebar({
  open,
  onClose,
  tab,
  onChangeTab,
  workspace,
  engineReady,
  doctorError,
  agentOptions = null,
  agentOptionsLoading = false,
  agentOptionsError = null,
  docSections,
  activeFilePath = null,
  loadFailureFile = null,
  auditAnnotations = [],
  sections,
  selectedSectionId,
  onSelectSection,
  onInspectSection,
  references,
  signedCitationKeys,
  assets,
  metricsTables = [],
  metricsError = null,
  onOpenMetricsTable,
  onImportMetrics,
  onAttachMetricTable,
  figures = [],
  figuresError = null,
  onOpenFigure,
  onUploadFigures,
  onReorderFigures,
  onDeleteFigure,
  onAttachFigure,
  onInsertFigure,
  materialsLoading,
  referencesError,
  assetsError,
  onRetryMaterials,
  onOpenSearch,
  onOpenSearchResult,
  isV1Legacy = false,
  agentTasks,
  tasksTotal,
  tasksHasMore,
  tasksLoading,
  tasksLoadingMore,
  tasksError,
  activeInstances,
  currentInstanceId,
  selectedTaskId,
  taskRunnerFilter = "all",
  taskStatusFilter = "all",
  taskSearchQuery,
  onChangeTaskRunnerFilter,
  onChangeTaskStatusFilter,
  onChangeTaskSearchQuery,
  onClearTaskFilters,
  onLoadMoreTasks,
  onRetryLoadTasks,
  onSelectAgentTask,
  onAbortAgentTask,
  onOpenDiffForTask,
  trackedJobs,
  activeJobId,
  onOpenReference,
  onOpenAsset,
  onOpenFigureEmpty,
  onOpenJob,
  onLookupJob,
  jobLookupError,
  jobLookupBusy,
  onOpenSettings,
  onOpenAgentSettings,
  onOpenLibrarySettings,
}: {
  open: boolean;
  onClose: () => void;
  tab: LeftSidebarTab;
  onChangeTab: (next: LeftSidebarTab) => void;
  workspace: WorkspaceSnapshot | null;
  engineReady: boolean | null;
  doctorError: boolean;
  agentOptions?: AgentOptionsResponse | null;
  agentOptionsLoading?: boolean;
  agentOptionsError?: string | null;
  docSections: DocumentSection[];
  activeFilePath?: string | null;
  loadFailureFile?: string | null;
  auditAnnotations?: AuditAnnotation[];
  sections: SlotRow[];
  selectedSectionId: string | null;
  onSelectSection: (sectionId: string, filePath?: string) => void;
  onInspectSection: (sectionId: string, tab: "evidence" | "ai") => void;
  references: ReferenceSummary[];
  signedCitationKeys: string[];
  assets: ExperimentAsset[];
  metricsTables?: MetricsTableSummary[];
  metricsError?: string | null;
  onOpenMetricsTable?: (tableId: string) => void;
  onImportMetrics?: (file: File) => Promise<void>;
  onAttachMetricTable?: (tableId: string) => void;
  figures?: FigureRecord[];
  figuresError?: string | null;
  onOpenFigure?: (figKey: string) => void;
  onUploadFigures?: (files: File[]) => Promise<void>;
  onReorderFigures?: (figKeys: string[]) => Promise<void>;
  onDeleteFigure?: (figKey: string) => Promise<void>;
  onAttachFigure?: (figKey: string) => void;
  onInsertFigure?: (figKey: string) => void;
  materialsLoading: boolean;
  referencesError: string | null;
  assetsError: string | null;
  onRetryMaterials: () => void;
  onOpenSearch: () => void;
  onOpenSearchResult?: (citeKey: string, page: number, excerpt?: string, pdfSha256?: string) => void;
  isV1Legacy?: boolean;
  agentTasks: AgentTask[];
  tasksTotal?: number;
  tasksHasMore?: boolean;
  tasksLoading?: boolean;
  tasksLoadingMore?: boolean;
  tasksError?: string | null;
  activeInstances?: ActiveInstanceInfo[];
  currentInstanceId?: string | null;
  selectedTaskId: string | null;
  taskRunnerFilter?: AgentRunnerKind | "all";
  taskStatusFilter?: AgentTaskStatus | "all";
  taskSearchQuery?: string;
  onChangeTaskRunnerFilter?: (runner: AgentRunnerKind | "all") => void;
  onChangeTaskStatusFilter?: (status: AgentTaskStatus | "all") => void;
  onChangeTaskSearchQuery?: (q: string) => void;
  onClearTaskFilters?: () => void;
  onLoadMoreTasks?: () => void;
  onRetryLoadTasks?: () => void;
  onSelectAgentTask: (taskId: string) => void;
  onAbortAgentTask: (taskId: string) => Promise<void>;
  onOpenDiffForTask: (taskId: string) => void;
  trackedJobs: TrackedJobEntry[];
  activeJobId: string | null;
  onOpenReference: (citeKey: string) => void;
  onOpenAsset: (assetId: string) => void;
  onOpenFigureEmpty: () => void;
  onOpenJob: (entry: TrackedJobEntry) => void;
  onLookupJob: (jobId: string) => Promise<void>;
  jobLookupError: string | null;
  jobLookupBusy: boolean;
  onOpenSettings: () => void;
  onOpenAgentSettings?: () => void;
  onOpenLibrarySettings: () => void;
}) {
  if (!open) return null;

  function closeDrawer() {
    if (!isSidebarDocked()) onClose();
  }

  return (
    <>
      <button
        type="button"
        aria-label="关闭导航抽屉"
        onClick={onClose}
        className="fixed inset-0 z-30 bg-fg/20 lg:hidden"
      />
      <aside
        aria-label="大纲与资料侧边栏"
        className="fixed inset-y-0 left-0 z-40 w-72 border-r border-line bg-sidebar shadow-lg lg:static lg:z-auto lg:w-[260px] lg:shrink-0 lg:shadow-none"
      >
        <SidebarContent
          workspace={workspace}
          runtimeReady={engineReady}
          doctorError={doctorError}
          agentOptions={agentOptions}
          agentOptionsLoading={agentOptionsLoading}
          agentOptionsError={agentOptionsError}
          tab={tab}
          onChangeTab={onChangeTab}
          docSections={docSections}
          activeFilePath={activeFilePath}
          loadFailureFile={loadFailureFile}
          auditAnnotations={auditAnnotations}
          sections={sections}
          selectedSectionId={selectedSectionId}
          onSelectSection={(id, filePath) => {
            onSelectSection(id, filePath);
            closeDrawer();
          }}
          onInspectSection={(id, nextTab) => {
            onInspectSection(id, nextTab);
            closeDrawer();
          }}
          references={references}
          signedCitationKeys={signedCitationKeys}
          assets={assets}
          metricsTables={metricsTables}
          metricsError={metricsError}
          onOpenMetricsTable={(tid) => {
            onOpenMetricsTable?.(tid);
            closeDrawer();
          }}
          onImportMetrics={onImportMetrics}
          onAttachMetricTable={(tid) => {
            onAttachMetricTable?.(tid);
            closeDrawer();
          }}
          figures={figures}
          figuresError={figuresError}
          onOpenFigure={(figKey) => {
            onOpenFigure?.(figKey);
            closeDrawer();
          }}
          onUploadFigures={onUploadFigures}
          onReorderFigures={onReorderFigures}
          onDeleteFigure={onDeleteFigure}
          onAttachFigure={(figKey) => {
            onAttachFigure?.(figKey);
            closeDrawer();
          }}
          onInsertFigure={(figKey) => {
            onInsertFigure?.(figKey);
            closeDrawer();
          }}
          materialsLoading={materialsLoading}
          referencesError={referencesError}
          assetsError={assetsError}
          onRetryMaterials={onRetryMaterials}
          onOpenSearch={onOpenSearch}
          onOpenSearchResult={(citeKey, page, excerpt, pdfSha256) => {
            onOpenSearchResult?.(citeKey, page, excerpt, pdfSha256);
            closeDrawer();
          }}
          isV1Legacy={isV1Legacy}
          agentTasks={agentTasks}
          tasksTotal={tasksTotal}
          tasksHasMore={tasksHasMore}
          tasksLoading={tasksLoading}
          tasksLoadingMore={tasksLoadingMore}
          tasksError={tasksError}
          activeInstances={activeInstances}
          currentInstanceId={currentInstanceId}
          selectedTaskId={selectedTaskId}
          taskRunnerFilter={taskRunnerFilter}
          taskStatusFilter={taskStatusFilter}
          taskSearchQuery={taskSearchQuery}
          onChangeTaskRunnerFilter={onChangeTaskRunnerFilter}
          onChangeTaskStatusFilter={onChangeTaskStatusFilter}
          onChangeTaskSearchQuery={onChangeTaskSearchQuery}
          onClearTaskFilters={onClearTaskFilters}
          onLoadMoreTasks={onLoadMoreTasks}
          onRetryLoadTasks={onRetryLoadTasks}
          onSelectAgentTask={(tid) => {
            onSelectAgentTask(tid);
            closeDrawer();
          }}
          onAbortAgentTask={onAbortAgentTask}
          onOpenDiffForTask={(tid) => {
            onOpenDiffForTask(tid);
            closeDrawer();
          }}
          trackedJobs={trackedJobs}
          activeJobId={activeJobId}
          onOpenReference={(key) => {
            onOpenReference(key);
            closeDrawer();
          }}
          onOpenAsset={(assetId) => {
            onOpenAsset(assetId);
            closeDrawer();
          }}
          onOpenFigureEmpty={() => {
            onOpenFigureEmpty();
            closeDrawer();
          }}
          onOpenJob={(entry) => {
            onOpenJob(entry);
          }}
          onLookupJob={onLookupJob}
          jobLookupError={jobLookupError}
          jobLookupBusy={jobLookupBusy}
          onOpenSettings={() => {
            closeDrawer();
            onOpenSettings();
          }}
          onOpenAgentSettings={() => {
            closeDrawer();
            (onOpenAgentSettings ?? onOpenSettings)();
          }}
          onOpenLibrarySettings={() => {
            closeDrawer();
            onOpenLibrarySettings();
          }}
          onCloseSidebar={onClose}
        />
      </aside>
    </>
  );
}
