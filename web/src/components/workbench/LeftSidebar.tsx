import { useMemo, useState } from "react";
import type { FormEvent } from "react";
import {
  FileSpreadsheet,
  Image as ImageIcon,
  OctagonX,
  PanelLeftClose,
  Search,
  Settings,
  Sparkles,
} from "lucide-react";

import type {
  AgentTask,
  AuditAnnotation,
  DocumentSection,
  ExperimentAsset,
  JobView,
  ReferenceSummary,
  SlotRow,
  WorkspaceSnapshot,
} from "../../api/types";
import { auditStatusLabel, auditStatusToDotKind, worstAuditStatus } from "../../lib/auditHelpers";
import { sanitizeWriterMessage, sectionTitle } from "../../lib/uiText";
import { cn } from "../../lib/utils";
import { Button } from "../ui/button";
import { Input } from "../ui/input";
import { StatusDot, type StatusDotKind } from "../ui/status-dot";
import { SegmentedTabs, type TabOption } from "../ui/tabs";
import { Tooltip } from "../ui/tooltip";

export type LeftSidebarTab = "outline" | "sources" | "tasks";

export function isSidebarDocked(): boolean {
  return typeof window !== "undefined" && window.matchMedia("(min-width: 1024px)").matches;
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
  succeeded: "待审阅候选",
  failed: "未完成",
  aborted: "已中止",
};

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
  tab,
  onChangeTab,
  docSections,
  auditAnnotations = [],
  sections,
  selectedSectionId,
  onSelectSection,
  onInspectSection,
  references,
  signedCitationKeys,
  assets,
  materialsLoading,
  referencesError,
  assetsError,
  onRetryMaterials,
  onOpenSearch,
  agentTasks,
  selectedTaskId,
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
  onOpenLibrarySettings,
  onCloseSidebar,
}: {
  workspace: WorkspaceSnapshot | null;
  runtimeReady: boolean | null;
  doctorError: boolean;
  tab: LeftSidebarTab;
  onChangeTab: (next: LeftSidebarTab) => void;
  docSections: DocumentSection[];
  auditAnnotations?: AuditAnnotation[];
  sections: SlotRow[];
  selectedSectionId: string | null;
  onSelectSection: (sectionId: string, filePath?: string) => void;
  onInspectSection: (sectionId: string, tab: "evidence" | "ai") => void;
  references: ReferenceSummary[];
  signedCitationKeys: string[];
  assets: ExperimentAsset[];
  materialsLoading: boolean;
  referencesError: string | null;
  assetsError: string | null;
  onRetryMaterials: () => void;
  onOpenSearch: () => void;
  agentTasks: AgentTask[];
  selectedTaskId: string | null;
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
  onOpenLibrarySettings: () => void;
  onCloseSidebar: () => void;
}) {
  const [taskQuery, setTaskQuery] = useState("");
  const [lookupId, setLookupId] = useState("");
  const [abortingId, setAbortingId] = useState<string | null>(null);

  const envOk = Boolean(workspace?.initialized && workspace.database.status === "ok");
  const envDot: StatusDotKind = !workspace
    ? "neutral"
    : envOk && runtimeReady
      ? "verified"
      : workspace.database.status === "error"
        ? "mismatch"
        : "risk";
  const envLabel = doctorError
    ? "环境诊断读取失败"
    : !workspace || runtimeReady === null
      ? "检测中"
      : envOk && runtimeReady
        ? "本地引擎就绪"
        : envOk
          ? "引擎待配置"
          : workspace.initialized
            ? "待配置"
            : "未初始化";

  const filteredTasks = useMemo(() => {
    const q = taskQuery.trim().toLowerCase();
    if (!q) return agentTasks;
    return agentTasks.filter(
      (task) =>
        task.skill.toLowerCase().includes(q) ||
        task.instruction.toLowerCase().includes(q) ||
        task.task_id.toLowerCase().includes(q),
    );
  }, [agentTasks, taskQuery]);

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
          <span className="inline-flex h-[18px] w-[18px] shrink-0 items-center justify-center rounded-[5px] bg-accent text-[11px] font-bold text-white">
            P
          </span>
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
                const active = selectedSectionId === section.section_id;
                const secAudits = auditAnnotations.filter(
                  (item) => item.section_id === section.section_id,
                );
                const worst = worstAuditStatus(secAudits);
                const dotKind: StatusDotKind = worst
                  ? auditStatusToDotKind(worst)
                  : active
                    ? "metric"
                    : "neutral";
                const dotLabel = worst ? auditStatusLabel(worst) : undefined;
                return (
                  <div
                    key={section.section_id}
                    className={cn(
                      "group flex items-center gap-2 rounded-[6px] px-[9px] py-[7px] transition-colors",
                      active
                        ? "bg-accent-soft font-medium text-accent"
                        : "text-fg-body hover:bg-hover-subtle hover:text-fg",
                    )}
                  >
                    <StatusDot kind={dotKind} label={dotLabel} />
                    <button
                      type="button"
                      onClick={() => onSelectSection(section.section_id, section.file_path)}
                      className="min-w-0 flex-1 cursor-pointer truncate text-left text-[12.5px]"
                      title={section.title}
                    >
                      {index + 1}. {section.title}
                    </button>
                    <button
                      type="button"
                      aria-label={`使用 AI 起草或查看 ${section.title}`}
                      onClick={() => onInspectSection(section.section_id, "ai")}
                      className="hidden shrink-0 cursor-pointer rounded p-0.5 text-muted hover:bg-surface hover:text-accent group-hover:inline-flex"
                    >
                      <Sparkles className="h-3.5 w-3.5" />
                    </button>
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
                      title={`${index + 1}. ${sectionTitle(section, index)}`}
                    >
                      {index + 1}. {sectionTitle(section, index)}
                    </button>
                    <button
                      type="button"
                      aria-label={`使用 AI 起草或查看第 ${index + 1} 节`}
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
                    onClick={onOpenSearch}
                    className="cursor-pointer rounded px-1.5 py-0.5 text-[11px] font-medium text-accent hover:bg-accent-soft"
                  >
                    检索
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

            {/* 2. 实验数据表 (CSV) */}
            <section aria-label="实验数据表 (CSV)" className="space-y-1.5">
              <div className="flex items-center justify-between px-1.5 pt-1">
                <span className="inline-flex items-center gap-1.5 text-[11px] font-semibold text-muted">
                  <FileSpreadsheet className="h-3.5 w-3.5 text-metric" />
                  实验数据表 (CSV)
                </span>
              </div>
              {materialsLoading ? (
                <p role="status" className="px-2 text-xs text-muted">
                  正在读取实验数据表…
                </p>
              ) : assetsError ? (
                <div role="alert" className="space-y-1 px-2 text-xs text-error">
                  <p>{sanitizeWriterMessage(assetsError)}</p>
                  <Button variant="outline" size="xs" onClick={onRetryMaterials}>
                    重新读取
                  </Button>
                </div>
              ) : assets.length === 0 ? (
                <p className="rounded-[7px] border border-dashed border-line bg-surface px-3 py-2.5 text-[11px] leading-5 text-muted">
                  暂无登记的实验数据表。锁定实验数据表后可在此查看指标与 SHA-256 校验状态。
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

            {/* 3. 论文图片库 (M4 接入上传与动态 Fig. N) */}
            <section aria-label="论文图片库" className="space-y-1.5">
              <div className="flex items-center justify-between px-1.5 pt-1">
                <span className="inline-flex items-center gap-1.5 text-[11px] font-semibold text-muted">
                  <ImageIcon className="h-3.5 w-3.5" />
                  论文图片库 (0)
                </span>
                <button
                  type="button"
                  onClick={onOpenFigureEmpty}
                  className="cursor-pointer rounded px-1.5 py-0.5 text-[11px] font-medium text-accent hover:bg-accent-soft"
                >
                  预览说明
                </button>
              </div>
              <button
                type="button"
                onClick={onOpenFigureEmpty}
                className="w-full cursor-pointer rounded-[7px] border border-dashed border-line bg-surface px-3 py-2.5 text-left text-[11px] leading-5 text-muted transition-colors hover:border-accent"
              >
                当前工作区暂无论文插图。本地图片上传、稳定键与自动编号（Fig. N）将在后续版本启用。
              </button>
            </section>
          </div>
        ) : null}

        {tab === "tasks" ? (
          <div className="space-y-2.5">
            <div className="relative">
              <Search className="pointer-events-none absolute top-2 left-2.5 h-3.5 w-3.5 text-muted" />
              <Input
                type="search"
                aria-label="筛选写作任务"
                placeholder="筛选 AI 写作与构建任务…"
                value={taskQuery}
                onChange={(event) => setTaskQuery(event.target.value)}
                className="h-[30px] pl-7 text-xs"
              />
            </div>

            {/* M2 持久化写作任务 */}
            {filteredTasks.length > 0 ? (
              <div className="space-y-1.5">
                {filteredTasks.map((task) => {
                  const active = selectedTaskId === task.task_id;
                  const canAbort =
                    task.status === "queued" ||
                    task.status === "running" ||
                    task.status === "waiting_permission";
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
                          {task.scope.section_id ? `· ${task.scope.section_id}` : "· 全文"}
                        </div>
                        <div className="mt-1 flex items-center gap-1.5 text-[11px] text-muted">
                          <StatusDot kind={taskDotKind(task.status)} />
                          <span>{TASK_STATUS_TEXT[task.status]}</span>
                          <span className="truncate font-mono">· {task.task_id.slice(0, 8)}</span>
                        </div>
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
                        {task.status === "succeeded" && task.worktree_task_id ? (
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

      {/* 40px 底部：真实引擎状态 + 设置按钮 */}
      <footer className="flex h-10 shrink-0 items-center justify-between border-t border-line bg-surface px-3 text-[11.5px] text-muted">
        <div className="inline-flex items-center gap-1.5">
          <StatusDot kind={envDot} label={envLabel} />
          <span>{envLabel}</span>
        </div>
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
  docSections,
  auditAnnotations = [],
  sections,
  selectedSectionId,
  onSelectSection,
  onInspectSection,
  references,
  signedCitationKeys,
  assets,
  materialsLoading,
  referencesError,
  assetsError,
  onRetryMaterials,
  onOpenSearch,
  agentTasks,
  selectedTaskId,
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
  onOpenLibrarySettings,
}: {
  open: boolean;
  onClose: () => void;
  tab: LeftSidebarTab;
  onChangeTab: (next: LeftSidebarTab) => void;
  workspace: WorkspaceSnapshot | null;
  engineReady: boolean | null;
  doctorError: boolean;
  docSections: DocumentSection[];
  auditAnnotations?: AuditAnnotation[];
  sections: SlotRow[];
  selectedSectionId: string | null;
  onSelectSection: (sectionId: string, filePath?: string) => void;
  onInspectSection: (sectionId: string, tab: "evidence" | "ai") => void;
  references: ReferenceSummary[];
  signedCitationKeys: string[];
  assets: ExperimentAsset[];
  materialsLoading: boolean;
  referencesError: string | null;
  assetsError: string | null;
  onRetryMaterials: () => void;
  onOpenSearch: () => void;
  agentTasks: AgentTask[];
  selectedTaskId: string | null;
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
          tab={tab}
          onChangeTab={onChangeTab}
          docSections={docSections}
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
          materialsLoading={materialsLoading}
          referencesError={referencesError}
          assetsError={assetsError}
          onRetryMaterials={onRetryMaterials}
          onOpenSearch={onOpenSearch}
          agentTasks={agentTasks}
          selectedTaskId={selectedTaskId}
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
