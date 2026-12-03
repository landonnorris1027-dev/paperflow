import { useCallback, useEffect, useRef, useState } from "react";
import type { FormEvent } from "react";
import {
  ArrowUp,
  BookOpen,
  Image as ImageIcon,
  OctagonX,
  PanelRight,
  Paperclip,
  PictureInPicture2,
  Plus,
  Sparkles,
  X,
} from "lucide-react";

import { api, toApiError, type ApiError } from "../../api/client";
import type {
  AgentSkill,
  AgentTask,
  AgentTaskScope,
  DocumentSection,
  DocumentSnapshot,
  ExperimentAsset,
  ManifestInfo,
  ReferencePage,
  ReferenceSummary,
  SlotRow,
} from "../../api/types";
import { sanitizeWriterMessage, sectionTitle } from "../../lib/uiText";
import { cn } from "../../lib/utils";
import { AuditPanel } from "../AuditPanel";
import { ExpandPanel } from "../ExpandPanel";
import { ErrorBanner } from "../Feedback";
import { Button } from "../ui/button";
import { Input } from "../ui/input";
import { StatusDot } from "../ui/status-dot";
import { SegmentedTabs, type TabOption } from "../ui/tabs";
import { Textarea } from "../ui/textarea";
import { Tooltip } from "../ui/tooltip";
import type { EditorSelectionInfo } from "./TiptapDocumentEditor";

export type RightInspectorMode = "collapsed" | "dock" | "float";
export type RightInspectorTab = "ai" | "evidence";

export type EvidenceTarget =
  | { kind: "section" }
  | { kind: "pdf"; citeKey: string; page?: number; excerpt?: string | null; excerptSha256?: string }
  | { kind: "csv"; assetId: string }
  | { kind: "figure" };

const inspectorTabs: TabOption<RightInspectorTab>[] = [
  { id: "ai", label: "AI 助手" },
  { id: "evidence", label: "证据溯源" },
];

function PdfPhysicalPreview({
  reference,
  initialPage,
  excerpt,
  excerptSha256,
  onUsePrompt,
  onOpenSettingsLibrary,
}: {
  reference: ReferenceSummary | null;
  initialPage?: number;
  excerpt?: string | null;
  excerptSha256?: string;
  onUsePrompt: (prompt: string) => void;
  onOpenSettingsLibrary: () => void;
}) {
  const [pageNum, setPageNum] = useState(initialPage ?? 1);
  const [pageInput, setPageInput] = useState(String(initialPage ?? 1));
  const [page, setPage] = useState<ReferencePage | null>(null);
  const [imageUrl, setImageUrl] = useState<string | null>(null);
  const [loading, setLoading] = useState(false);
  const [rendering, setRendering] = useState(false);
  const [error, setError] = useState<ApiError | null>(null);
  const request = useRef(0);
  const showExcerpt = excerpt && pageNum === (initialPage ?? 1);
  const changedPdf = Boolean(page && excerptSha256 && page.pdf_sha256 !== excerptSha256);
  const matchedExcerpt = Boolean(showExcerpt && page && excerptSha256 && !changedPdf);

  const loadPage = useCallback(async (citeKey: string, num: number) => {
    const id = ++request.current;
    setPageNum(num);
    setPageInput(String(num));
    setLoading(true);
    setRendering(false);
    setError(null);
    setPage(null);
    setImageUrl(null);
    try {
      const data = await api.referencePage(citeKey, num);
      if (request.current !== id) return;
      setPage(data);
      setPageNum(data.page_num);
      setPageInput(String(data.page_num));
      if (data.image_cached) {
        setImageUrl(api.pageImage(citeKey, data.page_num));
      }
    } catch (cause) {
      if (request.current === id) setError(toApiError(cause));
    } finally {
      if (request.current === id) setLoading(false);
    }
  }, []);

  useEffect(() => {
    if (reference && reference.page_count > 0) {
      void loadPage(reference.cite_key, initialPage ?? 1);
    } else {
      setPage(null);
      setImageUrl(null);
      setError(null);
    }
    return () => { ++request.current; };
  }, [reference?.cite_key, reference?.page_count, initialPage, loadPage]);

  async function renderImage() {
    if (!reference || !page || rendering) return;
    const id = request.current;
    setRendering(true);
    setError(null);
    try {
      await api.renderPage(reference.cite_key, page.page_num);
      if (request.current === id) setImageUrl(api.pageImage(reference.cite_key, page.page_num));
    } catch (cause) {
      if (request.current === id) setError(toApiError(cause));
    } finally {
      if (request.current === id) setRendering(false);
    }
  }

  if (!reference) {
    return (
      <div className="space-y-3">
        <div className="flex items-center justify-between gap-2">
          <strong className="text-[13px] font-semibold text-fg">文献库 (PDF) · 物理页预览</strong>
          <span className="inline-flex items-center gap-1.5 text-[11px] text-muted">
            <StatusDot kind="neutral" />
            未选中
          </span>
        </div>
        <div className="rounded-md border border-line bg-surface p-3.5">
          <span className="mb-2 inline-block rounded bg-surface-raised px-2 py-0.5 text-[10.5px] font-semibold text-muted">
            150 DPI PDF 物理页原文预览
          </span>
          <p className="text-xs leading-6 text-muted">
            暂无已选文献。可在左栏「资料 → 文献库 (PDF)」点击文献，或从设置导入本地文献库后查看 150 DPI 物理页与原文摘录。
          </p>
          {excerpt ? (
            <blockquote className="my-2 border-l-2 border-accent px-2.5 text-xs leading-relaxed">
              {excerpt}
            </blockquote>
          ) : null}
          <Button variant="outline" size="xs" className="mt-3" onClick={onOpenSettingsLibrary}>
            <BookOpen className="h-3.5 w-3.5" />
            导入文献与索引
          </Button>
        </div>
      </div>
    );
  }

  return (
    <div className="space-y-3">
      <div className="flex items-center justify-between gap-2">
        <strong className="min-w-0 truncate text-[13px] font-semibold text-fg" title={reference.title}>
          {reference.cite_key} · 第 {pageNum} 页
        </strong>
        <span className="inline-flex shrink-0 items-center gap-1.5 text-[11px] text-muted">
          <StatusDot kind={matchedExcerpt ? "verified" : "neutral"} />
          {matchedExcerpt ? "摘录已匹配" : reference.page_count > 0 ? "PDF 物理页" : "仅书目信息"}
        </span>
      </div>

      <p className="text-xs leading-5 text-fg-soft">{reference.title}</p>

      {reference.page_count === 0 ? (
        <div className="rounded-md border border-line bg-surface p-3.5 text-xs leading-5 text-muted">
          <span className="mb-2 inline-block rounded bg-surface-raised px-2 py-0.5 text-[10.5px] font-semibold text-muted">
            150 DPI PDF 物理页原文预览
          </span>
          <p>该条文献暂无关联 PDF 文件，仅包含书目信息。</p>
        </div>
      ) : (
        <div className="space-y-3">
          <div className="flex flex-wrap items-center gap-1.5">
            <Button
              variant="outline"
              size="xs"
              disabled={loading || pageNum <= 1}
              onClick={() => void loadPage(reference.cite_key, pageNum - 1)}
            >
              上一页
            </Button>
            <Input
              type="number"
              aria-label="跳转页码"
              min={1}
              max={reference.page_count}
              value={pageInput}
              onChange={(event) => setPageInput(event.target.value)}
              className="h-7 w-16 text-center font-mono text-xs"
            />
            <Button
              variant="outline"
              size="xs"
              disabled={loading || !Number.isInteger(Number(pageInput)) || Number(pageInput) < 1 || Number(pageInput) > reference.page_count}
              onClick={() => void loadPage(reference.cite_key, Number(pageInput))}
            >
              跳转
            </Button>
            <Button
              variant="outline"
              size="xs"
              disabled={loading || pageNum >= reference.page_count}
              onClick={() => void loadPage(reference.cite_key, pageNum + 1)}
            >
              下一页
            </Button>
            <span className="ml-auto text-[11px] text-muted">/ {reference.page_count} 页</span>
          </div>

          {error ? (
            <ErrorBanner title="无法读取文献物理页" code={error.code} message={error.message} hint={error.hint} />
          ) : null}

          <div className="rounded-md border border-line bg-surface p-3.5">
            <div className="mb-2 flex items-center justify-between gap-2">
              <span className="inline-block rounded bg-surface-raised px-2 py-0.5 text-[10.5px] font-semibold text-muted">
                150 DPI PDF 物理页原文预览
              </span>
              {page ? (
                <Button
                  variant="soft"
                  size="xs"
                  disabled={rendering}
                  onClick={() => void renderImage()}
                >
                  {rendering ? "渲染原图…" : imageUrl ? "重新渲染原图" : "加载 150 DPI 原图"}
                </Button>
              ) : null}
            </div>

            {showExcerpt ? (
              <>
                {changedPdf ? <p className="mb-1 text-xs text-warn">PDF 已更新。以下摘录来自核验时的版本。</p> : null}
                <blockquote className="mb-2.5 rounded border-l-2 border-accent bg-accent-soft px-2.5 py-2 font-paper text-xs leading-relaxed text-fg">
                  {excerpt}
                </blockquote>
              </>
            ) : null}

            {imageUrl ? (
              <img
                src={imageUrl}
                alt={`${reference.cite_key} 第 ${pageNum} 页原图`}
                onError={() => {
                  setImageUrl(null);
                  setError(toApiError(new Error("页图加载失败，可以重新渲染原图。")));
                }}
                className="mb-2.5 w-full rounded border border-line bg-surface"
              />
            ) : null}

            {loading ? (
              <p role="status" className="text-xs text-muted">正在读取物理页文本…</p>
            ) : page?.raw_text ? (
              <div className="max-h-56 overflow-y-auto whitespace-pre-wrap break-words font-paper text-[11.5px] leading-relaxed text-fg-soft">
                {page.raw_text}
              </div>
            ) : page ? (
              <p className="text-xs text-muted">本页未提取到可读文本，可点击上方「加载 150 DPI 原图」查看页面。</p>
            ) : null}
          </div>

          {page ? <div>
            <Button
              variant="outline"
              size="xs"
              className="border-accent-border text-accent hover:bg-accent-soft"
              onClick={() => onUsePrompt(`结合文献 ${reference.cite_key}（第 ${pageNum} 页）核对或补充相关论证`)}
            >
              一键转为修改指令
            </Button>
          </div> : null}
        </div>
      )}
    </div>
  );
}

function CsvAssetPreview({
  assetId,
  assets,
  onUsePrompt,
}: {
  assetId: string;
  assets: ExperimentAsset[];
  onUsePrompt: (prompt: string) => void;
}) {
  const [detail, setDetail] = useState<(ManifestInfo & { asset: ExperimentAsset }) | null>(null);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState<ApiError | null>(null);

  const targetId = assetId || assets[0]?.asset_id;

  useEffect(() => {
    if (!targetId) {
      setDetail(null);
      return;
    }
    let active = true;
    setLoading(true);
    setError(null);
    void api
      .asset(targetId)
      .then((res) => {
        if (active) setDetail(res);
      })
      .catch((cause: unknown) => {
        if (active) setError(toApiError(cause));
      })
      .finally(() => {
        if (active) setLoading(false);
      });
    return () => {
      active = false;
    };
  }, [targetId]);

  const activeAsset = detail && detail.asset.asset_id === targetId ? detail.asset : null;

  if (!activeAsset) {
    return (
      <div className="space-y-3">
        <div className="flex items-center justify-between gap-2">
          <strong className="text-[13px] font-semibold text-fg">实验数据表 (CSV) · 预览</strong>
          <span className="inline-flex items-center gap-1.5 text-[11px] text-muted">
            <StatusDot kind="neutral" />
            {targetId ? "未读取详情" : "暂无数据表"}
          </span>
        </div>
        <div className="rounded-md border border-line bg-surface p-3.5">
          <span className="mb-2 inline-block rounded bg-surface-raised px-2 py-0.5 text-[10.5px] font-semibold text-muted">
            CSV 结构化指标行 · SHA-256 只读校验
          </span>
          {error ? <ErrorBanner title="无法读取实验表详情" code={error.code} message={error.message} hint={error.hint} />
            : targetId ? <p role="status" className="text-xs text-muted">正在读取实验指标行…</p>
            : <p className="text-xs leading-6 text-muted">当前工作区尚未登记实验数据表。</p>}
        </div>
      </div>
    );
  }

  return (
    <div className="space-y-3">
      <div className="flex items-center justify-between gap-2">
        <strong className="min-w-0 truncate text-[13px] font-semibold text-fg" title={activeAsset.source_file}>
          {activeAsset.description || activeAsset.source_file}
        </strong>
        <span className="inline-flex shrink-0 items-center gap-1.5 text-[11px] text-muted">
          <StatusDot kind="metric" />
          已锁定校验
        </span>
      </div>

      {error ? (
        <ErrorBanner title="无法读取实验表详情" code={error.code} message={error.message} hint={error.hint} />
      ) : null}

      <div className="space-y-2 rounded-md border border-line bg-surface p-3">
        <div className="flex flex-wrap items-center justify-between gap-2">
          <span className="inline-block rounded bg-surface-raised px-2 py-0.5 text-[10.5px] font-semibold text-muted">
            CSV 结构化指标行 · SHA-256 只读校验
          </span>
          {detail?.manifest_sha256 ? (
            <span className="font-mono text-[10.5px] text-muted">
              {detail.manifest_sha256.slice(0, 12)}…
            </span>
          ) : null}
        </div>

        <p className="truncate font-mono text-[11px] text-muted">{activeAsset.source_file}</p>

        {loading && !detail ? (
          <p role="status" className="text-xs text-muted">读取实验指标行…</p>
        ) : activeAsset.metrics.length === 0 ? (
          <p className="text-xs text-muted">该数据表暂未提取到结构化指标。</p>
        ) : (
          <div className="overflow-x-auto rounded border border-line">
            <table className="w-full border-collapse text-left text-[11.5px]">
              <thead>
                <tr className="border-b border-line bg-sidebar text-muted">
                  <th className="px-2 py-1.5 font-semibold">指标名</th>
                  <th className="px-2 py-1.5 font-semibold">数值</th>
                  <th className="px-2 py-1.5 font-semibold">单位</th>
                  <th className="px-2 py-1.5 font-semibold">口径</th>
                </tr>
              </thead>
              <tbody>
                {activeAsset.metrics.map((metric) => (
                  <tr key={metric.metric_key} className="border-b border-line last:border-b-0">
                    <td className="px-2 py-1.5 font-mono text-fg">{metric.metric_key}</td>
                    <td className="px-2 py-1.5 font-mono font-semibold text-fg">{metric.value}</td>
                    <td className="px-2 py-1.5 text-muted">{metric.unit || "—"}</td>
                    <td className="px-2 py-1.5 text-muted">{metric.stat_method || "—"}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
      </div>

      <div>
        <Button
          variant="outline"
          size="xs"
          className="border-accent-border text-accent hover:bg-accent-soft"
          onClick={() =>
            onUsePrompt(`基于实验数据表 ${activeAsset.source_file} 补充或核对本节实验数值解读`)
          }
        >
          一键转为修改指令
        </Button>
      </div>
    </div>
  );
}

function FigureEmptyPreview() {
  return (
    <div className="space-y-3">
      <div className="flex items-center justify-between gap-2">
        <strong className="text-[13px] font-semibold text-fg">论文图片库 · 原图预览</strong>
        <span className="inline-flex items-center gap-1.5 text-[11px] text-muted">
          <StatusDot kind="neutral" />
          暂无插图
        </span>
      </div>

      <div className="rounded-md border border-line bg-surface p-3.5 text-center">
        <div className="mb-2 flex justify-start">
          <span className="inline-block rounded bg-surface-raised px-2 py-0.5 text-[10.5px] font-semibold text-muted">
            论文图片原图预览 · 稳定键与动态 Fig. N
          </span>
        </div>
        <div className="flex flex-col items-center justify-center rounded border border-dashed border-line bg-sidebar px-4 py-6">
          <ImageIcon className="mb-2 h-6 w-6 text-muted" />
          <p className="text-xs font-medium text-fg">工作区暂无论文插图</p>
          <p className="mt-1 text-[11px] leading-5 text-muted">
            本地图片上传、分辨率投稿体检、可编辑图题与跨正文 Fig. N 动态自动编号将在后续阶段开放。
          </p>
        </div>
      </div>
    </div>
  );
}

export function RightInspector({
  mode,
  onChangeMode,
  tab,
  onChangeTab,
  evidenceTarget,
  onChangeEvidenceTarget,
  docState,
  activeFilePath,
  selectedDocSection,
  editorSelection,
  activeAgentTask,
  taskLogs,
  onCreateTask,
  onAbortTask,
  onNewChatTask,
  onOpenDiffForTask,
  selectedSection,
  selectedIndex,
  legacySectionId,
  references,
  assets,
  prefillPrompt,
  onUsePrompt,
  onPublished,
  onOpenSettings,
  onOpenLibrarySettings,
}: {
  mode: RightInspectorMode;
  onChangeMode: (next: RightInspectorMode) => void;
  tab: RightInspectorTab;
  onChangeTab: (next: RightInspectorTab) => void;
  evidenceTarget: EvidenceTarget;
  onChangeEvidenceTarget: (next: EvidenceTarget) => void;
  docState: DocumentSnapshot | null;
  activeFilePath: string | null;
  selectedDocSection: DocumentSection | null;
  editorSelection: EditorSelectionInfo | null;
  activeAgentTask: AgentTask | null;
  taskLogs: Record<string, string[]>;
  onCreateTask: (req: {
    skill: AgentSkill;
    instruction: string;
    scope: AgentTaskScope;
    refKeys: string[];
    metricTableIds: string[];
  }) => Promise<void>;
  onAbortTask: (taskId: string) => Promise<void>;
  onNewChatTask: () => void;
  onOpenDiffForTask: (taskId: string) => void;
  selectedSection: SlotRow | null;
  selectedIndex: number;
  legacySectionId: string | null;
  references: ReferenceSummary[];
  assets: ExperimentAsset[];
  prefillPrompt: string;
  onUsePrompt: (prompt: string) => void;
  onPublished: (sectionId: string) => Promise<void>;
  onOpenSettings: () => void;
  onOpenLibrarySettings: () => void;
}) {
  const [composerText, setComposerText] = useState("");
  const [scopeKind, setScopeKind] = useState<"section" | "selection" | "full">("section");
  const [selectedSkill, setSelectedSkill] = useState<"draft-section" | "custom">("draft-section");
  const [skillsMenuOpen, setSkillsMenuOpen] = useState(false);
  const [attachMenuOpen, setAttachMenuOpen] = useState(false);
  const [refChips, setRefChips] = useState<string[]>([]);
  const [metricChips, setMetricChips] = useState<string[]>([]);
  const [submitting, setSubmitting] = useState(false);
  const [submitError, setSubmitError] = useState<ApiError | null>(null);
  const [aborting, setAborting] = useState(false);

  useEffect(() => {
    if (prefillPrompt) {
      setComposerText(prefillPrompt);
    }
  }, [prefillPrompt]);

  useEffect(() => {
    if (editorSelection && editorSelection.text.trim()) {
      setScopeKind("selection");
    } else if (selectedDocSection) {
      setScopeKind((prev) => (prev === "selection" ? "section" : prev));
    }
  }, [editorSelection, selectedDocSection]);

  if (mode === "collapsed") return null;

  const isFloat = mode === "float";
  const activePdfRef =
    evidenceTarget.kind === "pdf"
      ? references.find((ref) => ref.cite_key === evidenceTarget.citeKey) ?? null
      : null;
  const legacySection =
    selectedSection && selectedSection.slot_id === legacySectionId ? selectedSection : null;
  const isV2Doc = docState?.source_mode === "v2_manuscript";
  const activeLogs = activeAgentTask ? taskLogs[activeAgentTask.task_id] ?? [] : [];
  const activeTaskRunning =
    activeAgentTask?.status === "queued" ||
    activeAgentTask?.status === "running" ||
    activeAgentTask?.status === "waiting_permission";

  async function handleSubmitComposer(event?: FormEvent<HTMLFormElement>) {
    event?.preventDefault();
    if (!isV2Doc || submitting) return;
    const raw = composerText.trim();
    let skill: "draft-section" | "custom" = selectedSkill;
    let instruction = raw;
    if (raw.startsWith("/draft-section")) {
      skill = "draft-section";
      instruction = raw.slice("/draft-section".length).trim();
    } else if (raw.startsWith("/custom")) {
      skill = "custom";
      instruction = raw.slice("/custom".length).trim();
    } else if (raw.startsWith("/")) {
      setSubmitError(
        toApiError(new Error("该技能将在后续阶段开放，当前请使用 /draft-section 或 /custom 指令。")),
      );
      return;
    }

    const scope: AgentTaskScope = {};
    if (scopeKind === "selection" && editorSelection) {
      scope.file_path = activeFilePath ?? selectedDocSection?.file_path ?? null;
      scope.section_id = editorSelection.sectionId ?? selectedDocSection?.section_id ?? null;
      scope.selection = { start: editorSelection.start, end: editorSelection.end };
    } else if (scopeKind === "section" && selectedDocSection) {
      scope.file_path = selectedDocSection.file_path;
      scope.section_id = selectedDocSection.section_id;
    } else {
      scope.file_path = null;
      scope.section_id = null;
    }

    setSubmitting(true);
    setSubmitError(null);
    try {
      await onCreateTask({
        skill,
        instruction,
        scope,
        refKeys: refChips,
        metricTableIds: metricChips,
      });
      setComposerText("");
      setSkillsMenuOpen(false);
    } catch (cause) {
      setSubmitError(toApiError(cause));
    } finally {
      setSubmitting(false);
    }
  }

  return (
    <aside
      aria-label="证据溯源与 AI 助手"
      className={
        isFloat
          ? "fixed top-[54px] right-3.5 bottom-3.5 z-35 flex w-[calc(100vw-1.75rem)] max-w-[376px] flex-col overflow-hidden rounded-[10px] border border-line-strong bg-surface shadow-xl sm:w-[376px]"
          : "fixed top-11 right-0 bottom-0 z-35 flex w-[calc(100vw-1.5rem)] max-w-[364px] flex-col overflow-hidden border-l border-line bg-surface shadow-lg lg:static lg:top-auto lg:right-auto lg:bottom-auto lg:z-auto lg:w-[364px] lg:max-w-none lg:shrink-0 lg:shadow-none"
      }
    >
      {/* 44px 右栏顶栏：AI 助手 | 证据溯源 + 新建/浮动/收起 */}
      <header className="flex h-11 shrink-0 items-center justify-between gap-2 border-b border-line bg-surface px-3">
        <SegmentedTabs
          tabs={inspectorTabs}
          value={tab}
          onChange={onChangeTab}
          ariaLabel="右栏功能切换"
          compact
        />
        <div className="flex items-center gap-0.5">
          {tab === "ai" && isV2Doc ? (
            <Tooltip label="新建任务对话">
              <Button
                variant="ghost"
                size="icon"
                aria-label="新建对话"
                onClick={() => {
                  setSubmitError(null);
                  onNewChatTask();
                }}
              >
                <Plus className="h-4 w-4" />
              </Button>
            </Tooltip>
          ) : null}
          <Tooltip label={isFloat ? "停靠到右侧" : "切换为浮动窗口"}>
            <Button
              variant={isFloat ? "soft" : "ghost"}
              size="icon"
              aria-label={isFloat ? "停靠到右侧" : "切换为浮动窗口"}
              onClick={() => onChangeMode(isFloat ? "dock" : "float")}
              className="hidden lg:inline-flex"
            >
              {isFloat ? (
                <PanelRight className="h-4 w-4" />
              ) : (
                <PictureInPicture2 className="h-4 w-4" />
              )}
            </Button>
          </Tooltip>
          <Tooltip label="收起右栏 (Ctrl+J)">
            <Button
              variant="ghost"
              size="icon"
              aria-label="关闭右栏"
              onClick={() => onChangeMode("collapsed")}
            >
              <X className="h-4 w-4" />
            </Button>
          </Tooltip>
        </div>
      </header>

      {/* 内容区 */}
      <div className="min-h-0 flex-1 overflow-y-auto p-4">
        {tab === "evidence" ? (
          <div className="space-y-4">
            <div
              className="flex flex-wrap gap-1 border-b border-line pb-2.5"
              role="group"
              aria-label="证据预览类型"
            >
              <Button
                variant={evidenceTarget.kind === "section" ? "soft" : "ghost"}
                size="xs"
                onClick={() => onChangeEvidenceTarget({ kind: "section" })}
              >
                章节核验
              </Button>
              <Button
                variant={evidenceTarget.kind === "pdf" ? "soft" : "ghost"}
                size="xs"
                onClick={() =>
                  onChangeEvidenceTarget(
                    references[0]
                      ? { kind: "pdf", citeKey: references[0].cite_key, page: 1 }
                      : { kind: "pdf", citeKey: "" },
                  )
                }
              >
                PDF 原页
              </Button>
              <Button
                variant={evidenceTarget.kind === "csv" ? "soft" : "ghost"}
                size="xs"
                onClick={() =>
                  onChangeEvidenceTarget({
                    kind: "csv",
                    assetId: assets[0]?.asset_id ?? "",
                  })
                }
              >
                CSV 实验表
              </Button>
              <Button
                variant={evidenceTarget.kind === "figure" ? "soft" : "ghost"}
                size="xs"
                onClick={() => onChangeEvidenceTarget({ kind: "figure" })}
              >
                论文图片
              </Button>
            </div>

            {evidenceTarget.kind === "pdf" ? (
              <PdfPhysicalPreview
                key={JSON.stringify([evidenceTarget.citeKey, evidenceTarget.page])}
                reference={activePdfRef}
                initialPage={evidenceTarget.page}
                excerpt={evidenceTarget.excerpt}
                excerptSha256={evidenceTarget.excerptSha256}
                onUsePrompt={(prompt) => {
                  onUsePrompt(prompt);
                  onChangeTab("ai");
                }}
                onOpenSettingsLibrary={onOpenLibrarySettings}
              />
            ) : null}

            {evidenceTarget.kind === "csv" ? (
              <CsvAssetPreview
                key={evidenceTarget.assetId || assets[0]?.asset_id}
                assetId={evidenceTarget.assetId}
                assets={assets}
                onUsePrompt={(prompt) => {
                  onUsePrompt(prompt);
                  onChangeTab("ai");
                }}
              />
            ) : null}

            {evidenceTarget.kind === "figure" ? <FigureEmptyPreview /> : null}

            {evidenceTarget.kind === "section" ? (
              selectedSection ? (
                <div className="space-y-3">
                  <div className="rounded-md border border-line bg-sidebar px-3 py-2 text-[11px] text-muted">
                    当前章节：
                    <span className="font-medium text-fg">
                      {selectedIndex + 1}. {sectionTitle(selectedSection, selectedIndex)}
                    </span>
                  </div>
                  <AuditPanel
                    key={selectedSection.slot_id + ":" + (selectedSection.content_hash ?? "")}
                    slotId={selectedSection.slot_id}
                    onUsePrompt={(prompt) => {
                      onUsePrompt(prompt);
                      onChangeTab("ai");
                    }}
                    onOpenPdfPreview={(citeKey, page, excerpt, excerptSha256) =>
                      onChangeEvidenceTarget({
                        kind: "pdf",
                        citeKey,
                        page,
                        excerpt,
                        excerptSha256,
                      })
                    }
                    onOpenAssetPreview={(assetId) =>
                      onChangeEvidenceTarget({ kind: "csv", assetId })
                    }
                  />
                </div>
              ) : (
                <div className="rounded-md border border-dashed border-line bg-sidebar p-4 text-xs leading-6 text-muted">
                  在左侧大纲或论文画布中点击任意章节，或直接点击上方「PDF 原页」「CSV 实验表」「论文图片」预览资料。
                </div>
              )
            ) : null}
          </div>
        ) : (
          <div className="space-y-4">
            {legacySection ? (
              <>
                <p className="text-xs leading-5 text-muted">
                  旧稿兼容操作。生成候选后，请核对内容再决定是否写回旧稿。
                </p>
                <ExpandPanel
                  key={legacySection.slot_id}
                  slotId={legacySection.slot_id}
                  sectionTitleText={sectionTitle(legacySection, selectedIndex)}
                  active
                  onPublished={onPublished}
                  onOpenSettings={onOpenSettings}
                />
              </>
            ) : isV2Doc ? (
              activeAgentTask ? (
                <div className="space-y-3">
                  <div className="rounded-lg border border-line bg-sidebar p-3">
                    <div className="flex items-center justify-between gap-2">
                      <span className="text-xs font-semibold text-fg">
                        /{activeAgentTask.skill}{" "}
                        {activeAgentTask.scope.section_id
                          ? `· ${activeAgentTask.scope.section_id}`
                          : "· 全文"}
                      </span>
                      <span className="inline-flex items-center gap-1.5 text-[11px] text-muted">
                        <StatusDot
                          kind={
                            activeAgentTask.status === "succeeded"
                              ? "verified"
                              : activeAgentTask.status === "failed"
                                ? "mismatch"
                                : activeAgentTask.status === "aborted"
                                  ? "risk"
                                  : "metric"
                          }
                        />
                        {activeAgentTask.status}
                      </span>
                    </div>
                    {activeAgentTask.instruction ? (
                      <p className="mt-1.5 text-xs text-fg-soft">
                        {activeAgentTask.instruction}
                      </p>
                    ) : null}
                    <p className="mt-1 font-mono text-[10.5px] text-muted">
                      {activeAgentTask.runner} · {activeAgentTask.task_id.slice(0, 8)}
                    </p>
                    {activeAgentTask.error ? (
                      <div className="mt-2">
                        <ErrorBanner
                          title="任务未完成"
                          code={activeAgentTask.error.error_code}
                          message={sanitizeWriterMessage(activeAgentTask.error.message)}
                          hint={sanitizeWriterMessage(activeAgentTask.error.hint)}
                        />
                      </div>
                    ) : null}
                    <div className="mt-2.5 flex flex-wrap items-center gap-2">
                      {activeTaskRunning ? (
                        <Button
                          type="button"
                          variant="outline"
                          size="xs"
                          disabled={aborting}
                          className="border-error/30 text-error hover:bg-error-soft"
                          onClick={() => {
                            setAborting(true);
                            void onAbortTask(activeAgentTask.task_id).finally(() =>
                              setAborting(false),
                            );
                          }}
                        >
                          <OctagonX className="h-3.5 w-3.5" />
                          <span>{aborting ? "正在中止…" : "中止任务"}</span>
                        </Button>
                      ) : null}
                      {activeAgentTask.status === "succeeded" &&
                      activeAgentTask.worktree_task_id ? (
                        <Button
                          type="button"
                          variant="primary"
                          size="xs"
                          onClick={() => onOpenDiffForTask(activeAgentTask.task_id)}
                        >
                          查看候选 Diff
                        </Button>
                      ) : null}
                    </div>
                  </div>

                  {activeLogs.length > 0 ? (
                    <div className="rounded-md border border-line bg-surface-subtle p-2.5">
                      <div className="mb-1.5 text-[11px] font-semibold text-muted">
                        执行日志（实时）
                      </div>
                      <pre className="max-h-52 overflow-y-auto whitespace-pre-wrap break-words font-mono text-[11px] leading-relaxed text-fg-soft">
                        {activeLogs.join("\n")}
                      </pre>
                    </div>
                  ) : null}
                </div>
              ) : (
                <div className="flex flex-col items-center justify-center rounded-md border border-dashed border-line bg-sidebar px-4 py-8 text-center">
                  <div className="mb-3 flex h-9 w-9 items-center justify-center rounded-[10px] bg-accent-soft text-accent">
                    <Sparkles className="h-4 w-4" />
                  </div>
                  <div className="text-sm font-semibold text-fg">接下来要起草或修改什么？</div>
                  <p className="mt-1.5 text-xs leading-5 text-muted">
                    选择作用范围（章节 / 选区 / 全文），附加参考资料后发起整章或自定义写作任务。候选将在独立沙箱生成并进入原位 Diff 审阅。
                  </p>
                  <div className="mt-3 flex flex-wrap justify-center gap-1.5">
                    <Button
                      type="button"
                      variant="outline"
                      size="xs"
                      onClick={() => {
                        setSelectedSkill("draft-section");
                        setComposerText("/draft-section 结合关联文献与前文语境连贯起草本节");
                      }}
                    >
                      /draft-section
                    </Button>
                    <Button
                      type="button"
                      variant="outline"
                      size="xs"
                      onClick={() => {
                        setSelectedSkill("custom");
                        setComposerText("/custom 精炼语言表达并强化方法论证逻辑");
                      }}
                    >
                      /custom
                    </Button>
                  </div>
                </div>
              )
            ) : (
              <div className="space-y-3 rounded-md border border-line bg-surface p-3.5">
                <div className="flex items-center gap-2 font-semibold text-fg">
                  <Sparkles className="h-4 w-4 text-accent" />
                  整章起草与改写
                </div>
                <p className="text-xs leading-5 text-muted">
                  当前工作区处于旧稿只读兼容模式。请先在画布顶部点击「升级为可编辑文稿」，即可启用整章起草与内联 Diff。
                </p>
                {selectedSection ? (
                  <a
                    className="inline-block text-xs font-medium text-accent hover:underline"
                    href={"/slots/" + encodeURIComponent(selectedSection.slot_id)}
                  >
                    打开旧稿章节兼容操作
                  </a>
                ) : null}
              </div>
            )}

            {submitError ? (
              <ErrorBanner
                title="无法发起任务"
                code={submitError.code}
                message={sanitizeWriterMessage(submitError.message)}
                hint={sanitizeWriterMessage(submitError.hint)}
              />
            ) : null}

            {!isV2Doc ? (
              <Button variant="outline" size="xs" onClick={onOpenSettings}>
                AI 引擎设置
              </Button>
            ) : null}
          </div>
        )}
      </div>

      {/* M2 Composer（仅在 v2 可编辑文稿 + AI 助手 Tab 显示） */}
      {tab === "ai" && isV2Doc ? (
        <div className="relative shrink-0 border-t border-line bg-surface px-3 pt-2.5 pb-3">
          {skillsMenuOpen ? (
            <div className="absolute right-3 bottom-full left-3 z-30 mb-1 rounded-[9px] border border-line-strong bg-surface p-1.5 shadow-lg">
              <button
                type="button"
                onClick={() => {
                  setSelectedSkill("draft-section");
                  if (!composerText.startsWith("/")) {
                    setComposerText(`/draft-section ${composerText}`.trim());
                  }
                  setSkillsMenuOpen(false);
                }}
                className="flex w-full cursor-pointer items-baseline justify-between gap-2 rounded-[6px] px-2.5 py-1.5 text-left hover:bg-accent-soft"
              >
                <span className="font-mono text-xs font-semibold text-accent">/draft-section</span>
                <span className="text-[11px] text-muted">整章或全文连贯起草</span>
              </button>
              <button
                type="button"
                onClick={() => {
                  setSelectedSkill("custom");
                  if (!composerText.startsWith("/")) {
                    setComposerText(`/custom ${composerText}`.trim());
                  }
                  setSkillsMenuOpen(false);
                }}
                className="flex w-full cursor-pointer items-baseline justify-between gap-2 rounded-[6px] px-2.5 py-1.5 text-left hover:bg-accent-soft"
              >
                <span className="font-mono text-xs font-semibold text-accent">/custom</span>
                <span className="text-[11px] text-muted">自定义改写与修改指令</span>
              </button>
              <div className="mt-1 border-t border-line px-2.5 pt-1 text-[10.5px] text-muted">
                润色 / 事实核验 / 审稿攻击将在后续阶段开放
              </div>
            </div>
          ) : null}

          {attachMenuOpen ? (
            <div className="absolute right-3 bottom-full left-3 z-30 mb-1 max-h-48 overflow-y-auto rounded-[9px] border border-line-strong bg-surface p-2 shadow-lg">
              <div className="mb-1 text-[11px] font-semibold text-muted">附加参考文献或实验表</div>
              {references.length === 0 && assets.length === 0 ? (
                <p className="text-[11px] text-muted">暂无可附加资料，可在左栏导入文献。</p>
              ) : (
                <div className="space-y-1">
                  {references.map((ref) => {
                    const checked = refChips.includes(ref.cite_key);
                    return (
                      <button
                        key={ref.cite_key}
                        type="button"
                        onClick={() =>
                          setRefChips((prev) =>
                            checked
                              ? prev.filter((k) => k !== ref.cite_key)
                              : [...prev, ref.cite_key],
                          )
                        }
                        className={cn(
                          "flex w-full cursor-pointer items-center justify-between rounded px-2 py-1 text-left text-xs",
                          checked ? "bg-accent-soft text-accent" : "hover:bg-hover-subtle",
                        )}
                      >
                        <span className="truncate">@{ref.cite_key}</span>
                        <span className="text-[10.5px]">{checked ? "已附加" : "附加"}</span>
                      </button>
                    );
                  })}
                  {assets.map((asset) => {
                    const checked = metricChips.includes(asset.asset_id);
                    return (
                      <button
                        key={asset.asset_id}
                        type="button"
                        onClick={() =>
                          setMetricChips((prev) =>
                            checked
                              ? prev.filter((k) => k !== asset.asset_id)
                              : [...prev, asset.asset_id],
                          )
                        }
                        className={cn(
                          "flex w-full cursor-pointer items-center justify-between rounded px-2 py-1 text-left text-xs",
                          checked ? "bg-accent-soft text-accent" : "hover:bg-hover-subtle",
                        )}
                      >
                        <span className="truncate">{asset.source_file}</span>
                        <span className="text-[10.5px]">{checked ? "已附加" : "附加"}</span>
                      </button>
                    );
                  })}
                </div>
              )}
            </div>
          ) : null}

          <form
            onSubmit={(event) => void handleSubmitComposer(event)}
            className="rounded-[10px] border border-line-strong bg-surface px-2.5 pt-2 pb-2 focus-within:border-accent"
          >
            {/* 作用范围 + 芯片 */}
            <div className="mb-1.5 flex flex-wrap items-center gap-1">
              <button
                type="button"
                onClick={() => setScopeKind("section")}
                className={cn(
                  "cursor-pointer rounded px-1.5 py-0.5 text-[10.5px] font-medium",
                  scopeKind === "section"
                    ? "bg-accent-soft text-accent"
                    : "bg-surface-raised text-muted hover:text-fg",
                )}
              >
                章节{selectedDocSection ? ` (${selectedDocSection.title.slice(0, 12)})` : ""}
              </button>
              {editorSelection ? (
                <button
                  type="button"
                  onClick={() => setScopeKind("selection")}
                  className={cn(
                    "cursor-pointer rounded px-1.5 py-0.5 text-[10.5px] font-medium",
                    scopeKind === "selection"
                      ? "bg-accent-soft text-accent"
                      : "bg-surface-raised text-muted hover:text-fg",
                  )}
                >
                  选区 ({editorSelection.text.length} 字)
                </button>
              ) : null}
              <button
                type="button"
                onClick={() => setScopeKind("full")}
                className={cn(
                  "cursor-pointer rounded px-1.5 py-0.5 text-[10.5px] font-medium",
                  scopeKind === "full"
                    ? "bg-accent-soft text-accent"
                    : "bg-surface-raised text-muted hover:text-fg",
                )}
              >
                全文
              </button>

              {refChips.map((key) => (
                <span
                  key={key}
                  className="inline-flex items-center gap-1 rounded border border-accent-border bg-accent-soft px-1.5 py-0.5 text-[10.5px] text-accent"
                >
                  <span>@{key}</span>
                  <button
                    type="button"
                    aria-label={`移除 ${key}`}
                    onClick={() => setRefChips((prev) => prev.filter((k) => k !== key))}
                    className="cursor-pointer"
                  >
                    ×
                  </button>
                </span>
              ))}
              {metricChips.map((id) => (
                <span
                  key={id}
                  className="inline-flex items-center gap-1 rounded border border-accent-border bg-accent-soft px-1.5 py-0.5 text-[10.5px] text-accent"
                >
                  <span>{id}</span>
                  <button
                    type="button"
                    aria-label={`移除 ${id}`}
                    onClick={() => setMetricChips((prev) => prev.filter((k) => k !== id))}
                    className="cursor-pointer"
                  >
                    ×
                  </button>
                </span>
              ))}
            </div>

            <Textarea
              aria-label="AI 写作指令输入框"
              rows={2}
              value={composerText}
              onChange={(event) => setComposerText(event.target.value)}
              onKeyDown={(event) => {
                if (event.key === "Enter" && !event.shiftKey) {
                  event.preventDefault();
                  void handleSubmitComposer();
                }
              }}
              placeholder="输入修改要求或 / 调出技能，按 Enter 生成候选…"
              disabled={submitting}
              className="min-h-0 resize-none border-0 p-0 text-xs shadow-none focus-visible:ring-0"
            />

            <div className="mt-1.5 flex items-center justify-between border-t border-line pt-1.5">
              <div className="flex items-center gap-1">
                <Button
                  type="button"
                  variant="ghost"
                  size="icon"
                  aria-label="调出技能菜单"
                  onClick={() => {
                    setAttachMenuOpen(false);
                    setSkillsMenuOpen((prev) => !prev);
                  }}
                  className="h-6 w-6 font-mono text-xs font-bold"
                >
                  /
                </Button>
                <Button
                  type="button"
                  variant="ghost"
                  size="icon"
                  aria-label="附加文献或实验表"
                  onClick={() => {
                    setSkillsMenuOpen(false);
                    setAttachMenuOpen((prev) => !prev);
                  }}
                  className="h-6 w-6"
                >
                  <Paperclip className="h-3.5 w-3.5" />
                </Button>
                <button
                  type="button"
                  onClick={onOpenSettings}
                  className="cursor-pointer rounded px-1.5 py-0.5 text-[11px] font-medium text-muted hover:bg-surface-raised hover:text-fg"
                >
                  本机 AI 引擎
                </button>
              </div>
              <Button
                type="submit"
                size="icon"
                aria-label="发送写作任务"
                disabled={submitting || (selectedSkill === "custom" && !composerText.trim())}
                className="h-[26px] w-[26px] rounded-full"
              >
                <ArrowUp className="h-3.5 w-3.5" />
              </Button>
            </div>
          </form>
        </div>
      ) : null}
    </aside>
  );
}
