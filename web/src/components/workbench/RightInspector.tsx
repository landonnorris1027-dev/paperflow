import { useCallback, useEffect, useRef, useState } from "react";
import type { FormEvent } from "react";
import {
  ArrowUp,
  BookOpen,
  Check,
  OctagonX,
  PanelRight,
  Paperclip,
  PictureInPicture2,
  Plus,
  RotateCcw,
  ShieldAlert,
  ShieldCheck,
  Sparkles,
  Trash2,
  X,
} from "lucide-react";

import { api, toApiError, type ApiError } from "../../api/client";
import type {
  AgentOptionsResponse,
  AgentPermissionChoice,
  AgentRunnerKind,
  AgentRunnerOption,
  AgentSkill,
  AgentTask,
  AgentTaskScope,
  AuditAnnotation,
  DocumentSection,
  DocumentSnapshot,
  ExperimentAsset,
  FigureRecord,
  ManifestInfo,
  MetricsTableDetailResponse,
  MetricsTableSummary,
  PdfHighlightBox,
  ReferencePage,
  ReferenceSummary,
  ReviewAnnotation,
  ReviewAnnotationColor,
  SlotRow,
  TaskRetryRequest,
} from "../../api/types";
import {
  ANNOTATION_COLOR_OPTIONS,
  annotationColorMeta,
  auditStatusLabel,
  auditStatusToDotKind,
  REVIEW_ANNOTATION_STATUS_LABEL,
} from "../../lib/auditHelpers";
import { getDynamicFigureNumber } from "../../lib/editorFigures";
import { sanitizeWriterMessage, sectionTitle } from "../../lib/uiText";
import { cn } from "../../lib/utils";
import { AuditPanel } from "../AuditPanel";
import { ExpandPanel } from "../ExpandPanel";
import { ErrorBanner } from "../Feedback";
import { Button } from "../ui/button";
import { Input } from "../ui/input";
import { Select } from "../ui/select";
import { StatusDot } from "../ui/status-dot";
import { SegmentedTabs, type TabOption } from "../ui/tabs";
import { Textarea } from "../ui/textarea";
import { Tooltip } from "../ui/tooltip";
import { FigurePreview, MetricsTablePreview } from "./EvidencePreviews";
import type { EditorSelectionInfo } from "./TiptapDocumentEditor";

export type RightInspectorMode = "collapsed" | "dock" | "float";
export type RightInspectorTab = "ai" | "annotations" | "evidence";

export interface AnnotationDraftTarget {
  file_path: string;
  doc_sha256: string;
  text: string;
  selectedSource?: string;
  start: number;
  end: number;
  sectionId: string | null;
}

export type EvidenceTarget =
  | { kind: "section" }
  | {
      kind: "pdf";
      citeKey: string;
      page?: number;
      excerpt?: string | null;
      excerptSha256?: string;
      auditAnnotationId?: string;
      highlightBoxes?: PdfHighlightBox[];
      autoRender?: boolean;
    }
  | { kind: "csv"; assetId: string }
  | { kind: "metrics"; tableId: string }
  | { kind: "figure"; figKey?: string };

const RUNNER_DISPLAY_LABELS: Record<string, string> = {
  codex: "Codex",
  claude_code: "Claude Code",
  cursor: "Cursor",
  openai_compat: "OpenAI 兼容 API",
  opencode: "OpenCode",
  antigravity: "antigravity-cli",
};

const CORE_SKILL_MENU_ITEMS: ReadonlyArray<{
  command: string;
  skill: AgentSkill;
  desc: string;
  needsFigure?: boolean;
}> = [
  { command: "/draft-section", skill: "draft-section", desc: "整章或全文连贯起草" },
  { command: "/polish", skill: "polish", desc: "学术润色与语言精炼" },
  { command: "/fact-check", skill: "fact-check", desc: "引用、数值与事实核验" },
  { command: "/reviewer-attack", skill: "reviewer-attack", desc: "审稿人质疑与推理漏洞扫描" },
  { command: "/sync-metrics", skill: "sync-metrics", desc: "同步实验数据表最新数值" },
  { command: "/rebuttal-draft", skill: "rebuttal-draft", desc: "起草或优化审稿回复" },
  { command: "/describe-figure", skill: "custom", desc: "结合已挂接图片撰写分析段落", needsFigure: true },
  { command: "/custom", skill: "custom", desc: "自定义改写与修改指令" },
];

function PdfPhysicalPreview({
  reference,
  initialPage,
  excerpt,
  excerptSha256,
  highlightBoxes = [],
  staleAnnotation = false,
  autoRender = false,
  onUsePrompt,
  onOpenSettingsLibrary,
}: {
  reference: ReferenceSummary | null;
  initialPage?: number;
  excerpt?: string | null;
  excerptSha256?: string;
  highlightBoxes?: PdfHighlightBox[];
  staleAnnotation?: boolean;
  autoRender?: boolean;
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
  const renderedRequest = useRef<number | null>(null);
  const showExcerpt = excerpt && pageNum === (initialPage ?? 1);
  const changedPdf = Boolean(page && excerptSha256 && page.pdf_sha256 !== excerptSha256);
  const historicalExcerpt = changedPdf || staleAnnotation;
  const matchedExcerpt = Boolean(showExcerpt && page && excerptSha256 && !historicalExcerpt);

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
      } else if (autoRender || Boolean(excerpt)) {
        renderedRequest.current = id;
        setRendering(true);
        try {
          await api.renderPage(citeKey, data.page_num);
          if (request.current === id) {
            setImageUrl(api.pageImage(citeKey, data.page_num));
          }
        } catch (renderCause) {
          if (request.current === id) setError(toApiError(renderCause));
        } finally {
          if (request.current === id) setRendering(false);
        }
      }
    } catch (cause) {
      if (request.current === id) setError(toApiError(cause));
    } finally {
      if (request.current === id) setLoading(false);
    }
  }, [autoRender, excerpt]);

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
    renderedRequest.current = id;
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
                {historicalExcerpt ? <p className="mb-1 text-xs text-warn">文稿或证据已更新。以下摘录来自上次核验。</p> : null}
                <blockquote className="mb-2.5 rounded border-l-2 border-accent bg-accent-soft px-2.5 py-2 font-paper text-xs leading-relaxed text-fg">
                  {excerpt}
                </blockquote>
              </>
            ) : null}

            {imageUrl ? (
              <div className="relative mb-2.5 overflow-hidden rounded border border-line bg-surface">
                <img
                  src={imageUrl}
                  alt={`${reference.cite_key} 第 ${pageNum} 页原图`}
                  onError={() => {
                    setImageUrl(null);
                    if (renderedRequest.current !== request.current) {
                      void renderImage();
                    } else {
                      setError(toApiError(new Error("页图加载失败，可以重新渲染原图。")));
                    }
                  }}
                  className="block w-full"
                />
                {!historicalExcerpt && highlightBoxes.some((box) => box.page === pageNum) ? (
                  <svg
                    aria-label="PDF 原文高亮区域"
                    className="pointer-events-none absolute inset-0 h-full w-full"
                    viewBox="0 0 1000 1000"
                    preserveAspectRatio="none"
                  >
                    {highlightBoxes
                      .filter((box) => box.page === pageNum)
                      .map((box, idx) => (
                        <rect
                          key={idx}
                          className="pdf-highlight-rect"
                          x={box.x0 * 1000}
                          y={box.y0 * 1000}
                          width={Math.max(2, (box.x1 - box.x0) * 1000)}
                          height={Math.max(2, (box.y1 - box.y0) * 1000)}
                        />
                      ))}
                  </svg>
                ) : null}
              </div>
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
  taskTokens = {},
  taskSseConnected = false,
  onCreateTask,
  onAbortTask,
  onRetryTask,
  onNewChatTask,
  onOpenDiffForTask,
  onReplyPermission,
  auditAnnotations = [],
  reviewAnnotations = [],
  annotationDraftTarget = null,
  focusedAnnotationId = null,
  onCancelAnnotationDraft,
  onCreateAnnotation,
  onFocusAnnotation,
  onRunAudit,
  onDispatchAnnotations,
  onUpdateAnnotation,
  onDeleteAnnotation,
  selectedSection,
  selectedIndex,
  legacySectionId,
  references,
  assets,
  metricsTables = [],
  metricsRefreshSeq = 0,
  syncMetricsBusy = false,
  onPatchedMetricsTable,
  onSyncMetricsDiff,
  figures = [],
  onUpdateFigure,
  onInsertFigure,
  agentOptions = null,
  pendingAttachment = null,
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
  taskTokens?: Record<string, string>;
  taskSseConnected?: boolean;
  onCreateTask: (req: {
    skill: AgentSkill;
    instruction: string;
    scope: AgentTaskScope;
    refKeys: string[];
    metricTableIds: string[];
    figureKeys?: string[];
    runner?: AgentRunnerKind;
    model?: string | null;
  }) => Promise<void>;
  onAbortTask: (taskId: string) => Promise<void>;
  onRetryTask?: (taskId: string, body: TaskRetryRequest) => Promise<void>;
  onNewChatTask: () => void;
  onOpenDiffForTask: (taskId: string) => void;
  onReplyPermission?: (
    taskId: string,
    requestId: string,
    decision: AgentPermissionChoice,
  ) => Promise<void>;
  auditAnnotations?: AuditAnnotation[];
  reviewAnnotations?: ReviewAnnotation[];
  annotationDraftTarget?: AnnotationDraftTarget | null;
  focusedAnnotationId?: string | null;
  onCancelAnnotationDraft?: () => void;
  onCreateAnnotation?: (body: {
    file_path: string;
    doc_sha256: string;
    color: ReviewAnnotationColor;
    char_start: number;
    char_end: number;
    comment: string;
  }, selectedSource?: string) => Promise<void>;
  onFocusAnnotation?: (annotation: ReviewAnnotation) => void;
  onRunAudit?: (mode: "fact_check" | "reviewer_attack", sectionId?: string | null) => Promise<void>;
  onDispatchAnnotations?: (opts: {
    color?: ReviewAnnotationColor;
    annotation_ids?: string[];
  }) => Promise<void>;
  onUpdateAnnotation?: (
    annotationId: string,
    body: { comment?: string; color?: ReviewAnnotationColor },
  ) => Promise<void>;
  onDeleteAnnotation?: (annotationId: string) => Promise<void>;
  selectedSection: SlotRow | null;
  selectedIndex: number;
  legacySectionId: string | null;
  references: ReferenceSummary[];
  assets: ExperimentAsset[];
  metricsTables?: MetricsTableSummary[];
  metricsRefreshSeq?: number;
  syncMetricsBusy?: boolean;
  onPatchedMetricsTable?: (res: MetricsTableDetailResponse) => void;
  onSyncMetricsDiff?: (tableId: string) => Promise<void>;
  figures?: FigureRecord[];
  onUpdateFigure?: (
    figKey: string,
    body: { caption?: string; ai_summary?: string },
  ) => Promise<FigureRecord>;
  onInsertFigure?: (figKey: string) => void;
  agentOptions?: AgentOptionsResponse | null;
  pendingAttachment?: { kind: "figure" | "metric" | "ref"; id: string; seq: number } | null;
  prefillPrompt: string;
  onUsePrompt: (prompt: string) => void;
  onPublished: (sectionId: string) => Promise<void>;
  onOpenSettings: () => void;
  onOpenLibrarySettings: () => void;
}) {
  const [composerText, setComposerText] = useState("");
  const [scopeKind, setScopeKind] = useState<"section" | "selection" | "full">("section");
  const [selectedSkill, setSelectedSkill] = useState<AgentSkill>("draft-section");
  const [skillsMenuOpen, setSkillsMenuOpen] = useState(false);
  const [attachMenuOpen, setAttachMenuOpen] = useState(false);
  const [refChips, setRefChips] = useState<string[]>([]);
  const [metricChips, setMetricChips] = useState<string[]>([]);
  const [figChips, setFigChips] = useState<string[]>([]);
  const [composerRunner, setComposerRunner] = useState<AgentRunnerKind>("codex");
  const [composerModel, setComposerModel] = useState<string>("");
  const [retryRunner, setRetryRunner] = useState<AgentRunnerKind>("claude_code");
  const [retryModel, setRetryModel] = useState<string>("");
  const [retrying, setRetrying] = useState(false);
  const [retryError, setRetryError] = useState<ApiError | null>(null);
  const [submitting, setSubmitting] = useState(false);
  const [submitError, setSubmitError] = useState<ApiError | null>(null);
  const [aborting, setAborting] = useState(false);
  const [permBusy, setPermBusy] = useState(false);
  const [colorFilter, setColorFilter] = useState<ReviewAnnotationColor | "all">("all");
  const [auditScopeAll, setAuditScopeAll] = useState(false);
  const [draftColor, setDraftColor] = useState<ReviewAnnotationColor>("yellow");
  const [draftComment, setDraftComment] = useState("");
  const [draftBusy, setDraftBusy] = useState(false);
  const [draftError, setDraftError] = useState<string | null>(null);
  const [dispatchBusy, setDispatchBusy] = useState(false);
  const [annotationActionError, setAnnotationActionError] = useState<ApiError | null>(null);
  const [editingAnnId, setEditingAnnId] = useState<string | null>(null);
  const [editingAnnText, setEditingAnnText] = useState("");
  const [editingAnnColor, setEditingAnnColor] = useState<ReviewAnnotationColor>("yellow");
  const draftInputRef = useRef<HTMLTextAreaElement | null>(null);
  const lastAttachSeqRef = useRef(0);

  const runnerOptions: AgentRunnerOption[] =
    agentOptions?.runners && agentOptions.runners.length > 0
      ? agentOptions.runners
      : (["codex", "claude_code", "cursor", "openai_compat"] as AgentRunnerKind[]).map((r) => ({
          runner: r,
          label: RUNNER_DISPLAY_LABELS[r] ?? r,
          available: true,
          models: [],
        }));

  useEffect(() => {
    if (!agentOptions) return;
    const defaultRunner =
      agentOptions.default_runner ??
      agentOptions.selection?.runner ??
      (agentOptions.selection?.agent as AgentRunnerKind | undefined);
    if (defaultRunner) {
      setComposerRunner(defaultRunner);
    }
    const defaultModel =
      agentOptions.selection?.model ??
      (defaultRunner ? agentOptions.runner_models?.[defaultRunner] : undefined) ??
      agentOptions.default_model ??
      "";
    if (defaultModel !== undefined) {
      setComposerModel(defaultModel ?? "");
    }
  }, [agentOptions]);

  useEffect(() => {
    if (!activeAgentTask) return;
    const alt =
      runnerOptions.find((opt) => opt.runner !== activeAgentTask.runner && opt.available)?.runner ??
      runnerOptions.find((opt) => opt.runner !== activeAgentTask.runner)?.runner ??
      activeAgentTask.runner;
    setRetryRunner(alt);
    setRetryModel(agentOptions?.runner_models?.[alt] ?? "");
    setRetryError(null);
  }, [activeAgentTask?.task_id]);

  useEffect(() => {
    if (!pendingAttachment || pendingAttachment.seq === lastAttachSeqRef.current) return;
    lastAttachSeqRef.current = pendingAttachment.seq;
    if (pendingAttachment.kind === "figure") {
      setFigChips((prev) =>
        prev.includes(pendingAttachment.id) ? prev : [...prev, pendingAttachment.id],
      );
    } else if (pendingAttachment.kind === "metric") {
      setMetricChips((prev) =>
        prev.includes(pendingAttachment.id) ? prev : [...prev, pendingAttachment.id],
      );
    } else if (pendingAttachment.kind === "ref") {
      setRefChips((prev) =>
        prev.includes(pendingAttachment.id) ? prev : [...prev, pendingAttachment.id],
      );
    }
  }, [pendingAttachment]);

  useEffect(() => {
    if (prefillPrompt) {
      setComposerText(prefillPrompt);
      onUsePrompt("");
    }
  }, [prefillPrompt, onUsePrompt]);

  useEffect(() => {
    if (annotationDraftTarget) {
      setDraftComment("");
      setDraftError(null);
      if (tab === "annotations") {
        draftInputRef.current?.focus();
      }
    }
  }, [annotationDraftTarget, tab]);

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
  const activeStreamText = activeAgentTask ? taskTokens[activeAgentTask.task_id] ?? "" : "";
  const activeTaskRunning =
    activeAgentTask?.status === "queued" ||
    activeAgentTask?.status === "running" ||
    activeAgentTask?.status === "waiting_permission";
  const selectedFigureForDescribe =
    evidenceTarget.kind === "figure"
      ? (evidenceTarget.figKey
          ? figures.find((f) => f.fig_key === evidenceTarget.figKey)
          : figures[0]) ?? null
      : null;
  const hasFigureForDescribe =
    figChips.length > 0 || selectedFigureForDescribe !== null;

  async function handleSubmitComposer(event?: FormEvent<HTMLFormElement>) {
    event?.preventDefault();
    if (!isV2Doc || submitting) return;
    const raw = composerText.trim();
    let skill: AgentSkill = selectedSkill;
    let instruction = raw;
    let resolvedFigKeys = [...figChips];

    const slashMatch = /^(\/[a-z-]+)(?:\s+(.*))?$/is.exec(raw);
    if (slashMatch) {
      const cmd = slashMatch[1].toLowerCase();
      const rest = (slashMatch[2] ?? "").trim();
      if (cmd === "/draft-section") {
        skill = "draft-section";
        instruction = rest;
      } else if (cmd === "/polish") {
        skill = "polish";
        instruction = rest;
      } else if (cmd === "/fact-check") {
        skill = "fact-check";
        instruction = rest;
      } else if (cmd === "/reviewer-attack") {
        skill = "reviewer-attack";
        instruction = rest;
      } else if (cmd === "/sync-metrics") {
        skill = "sync-metrics";
        instruction = rest;
      } else if (cmd === "/rebuttal-draft") {
        skill = "rebuttal-draft";
        instruction = rest;
      } else if (cmd === "/describe-figure") {
        skill = "custom";
        if (resolvedFigKeys.length === 0 && selectedFigureForDescribe) {
          resolvedFigKeys = [selectedFigureForDescribe.fig_key];
        }
        if (resolvedFigKeys.length === 0) {
          setSubmitError(
            toApiError(new Error("请先通过 @ 挂接或选中一张论文插图后再使用 /describe-figure。")),
          );
          return;
        }
        const keysNote = resolvedFigKeys.join(", ");
        instruction = rest.includes("fig:")
          ? `/describe-figure ${rest}`
          : `/describe-figure (${keysNote}) ${rest || "结合插图撰写论文分析段落"}`.trim();
      } else if (cmd === "/custom") {
        skill = "custom";
        instruction = rest;
      } else {
        setSubmitError(
          toApiError(
            new Error(
              "未识别的技能指令，请使用 /draft-section、/polish、/fact-check、/reviewer-attack、/sync-metrics、/rebuttal-draft、/describe-figure 或 /custom。",
            ),
          ),
        );
        return;
      }
    }

    const scope: AgentTaskScope = {};
    if (scopeKind === "selection" && editorSelection) {
      scope.file_path = activeFilePath ?? selectedDocSection?.file_path ?? null;
      scope.section_id = editorSelection.sectionId;
      scope.selection = { start: editorSelection.start, end: editorSelection.end };
    } else if (scopeKind === "section" && selectedDocSection) {
      scope.file_path = selectedDocSection.file_path;
      scope.section_id = selectedDocSection.section_id;
    } else {
      scope.file_path = null;
      scope.section_id = null;
    }
    if (resolvedFigKeys.length > 0) {
      scope.figure_keys = resolvedFigKeys;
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
        figureKeys: resolvedFigKeys,
        runner: composerRunner,
        model: composerModel.trim() || null,
      });
      setComposerText("");
      setSkillsMenuOpen(false);
    } catch (cause) {
      setSubmitError(toApiError(cause));
    } finally {
      setSubmitting(false);
    }
  }

  const dynamicTabs: TabOption<RightInspectorTab>[] = [
    { id: "ai", label: "AI 助手" },
    { id: "annotations", label: "批注", badge: reviewAnnotations.length },
    { id: "evidence", label: "证据溯源" },
  ];

  async function submitNewAnnotation() {
    if (
      !annotationDraftTarget ||
      !onCreateAnnotation ||
      !draftComment.trim() ||
      draftBusy
    ) {
      return;
    }
    setDraftBusy(true);
    setDraftError(null);
    try {
      await onCreateAnnotation({
        file_path: annotationDraftTarget.file_path,
        doc_sha256: annotationDraftTarget.doc_sha256,
        color: draftColor,
        char_start: annotationDraftTarget.start,
        char_end: annotationDraftTarget.end,
        comment: draftComment.trim(),
      }, annotationDraftTarget.selectedSource);
      setDraftComment("");
      setColorFilter((prev) => (prev !== "all" && prev !== draftColor ? "all" : prev));
      onCancelAnnotationDraft?.();
    } catch (cause) {
      setDraftError(sanitizeWriterMessage(toApiError(cause).message));
    } finally {
      setDraftBusy(false);
    }
  }

  async function runDispatch(opts: {
    color?: ReviewAnnotationColor;
    annotation_ids?: string[];
  }) {
    if (!onDispatchAnnotations || dispatchBusy) return;
    setDispatchBusy(true);
    setAnnotationActionError(null);
    try {
      await onDispatchAnnotations(opts);
    } catch (cause) {
      setAnnotationActionError(toApiError(cause));
    } finally {
      setDispatchBusy(false);
    }
  }

  return (
    <aside
      data-paperflow-inspector
      aria-label="证据溯源与 AI 助手"
      className={
        isFloat
          ? "fixed top-[54px] right-3.5 bottom-3.5 z-35 flex w-[376px] flex-col overflow-hidden rounded-[10px] border border-line-strong bg-surface shadow-xl"
          : "fixed top-11 right-0 bottom-0 z-35 flex w-[364px] flex-col overflow-hidden border-l border-line bg-surface shadow-lg lg:static lg:top-auto lg:right-auto lg:bottom-auto lg:z-auto lg:shrink-0 lg:shadow-none"
      }
    >
      {/* 44px 右栏顶栏：AI 助手 | 批注 (N) | 证据溯源 + 新建/浮动/收起 */}
      <header className="flex h-11 shrink-0 items-center justify-between gap-2 border-b border-line bg-surface px-3">
        <SegmentedTabs
          tabs={dynamicTabs}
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
                  setComposerText("");
                  setRefChips([]);
                  setMetricChips([]);
                  setFigChips([]);
                  setSkillsMenuOpen(false);
                  setAttachMenuOpen(false);
                  setSelectedSkill("draft-section");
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
                variant={evidenceTarget.kind === "metrics" || evidenceTarget.kind === "csv" ? "soft" : "ghost"}
                size="xs"
                onClick={() => {
                  if (metricsTables.length > 0 || (isV2Doc && assets.length === 0)) {
                    onChangeEvidenceTarget({
                      kind: "metrics",
                      tableId: metricsTables[0]?.table_id ?? "",
                    });
                  } else {
                    onChangeEvidenceTarget({
                      kind: "csv",
                      assetId: assets[0]?.asset_id ?? "",
                    });
                  }
                }}
              >
                实验数据表
              </Button>
              <Button
                variant={evidenceTarget.kind === "figure" ? "soft" : "ghost"}
                size="xs"
                onClick={() =>
                  onChangeEvidenceTarget({
                    kind: "figure",
                    figKey: figures[0]?.fig_key,
                  })
                }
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
                highlightBoxes={evidenceTarget.highlightBoxes}
                staleAnnotation={Boolean(evidenceTarget.auditAnnotationId &&
                  !auditAnnotations.some((item) => item.annotation_id === evidenceTarget.auditAnnotationId))}
                autoRender={evidenceTarget.autoRender}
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

            {evidenceTarget.kind === "metrics" ? (
              <MetricsTablePreview
                key={evidenceTarget.tableId || metricsTables[0]?.table_id || "empty-metrics"}
                tableId={evidenceTarget.tableId}
                tables={metricsTables}
                refreshSeq={metricsRefreshSeq}
                syncBusy={syncMetricsBusy}
                onSelectTable={(tableId) =>
                  onChangeEvidenceTarget({ kind: "metrics", tableId })
                }
                onPatchedTable={onPatchedMetricsTable}
                onSyncMetricsDiff={onSyncMetricsDiff}
                onUsePrompt={(prompt) => {
                  onUsePrompt(prompt);
                  onChangeTab("ai");
                }}
              />
            ) : null}

            {evidenceTarget.kind === "figure" ? (
              <FigurePreview
                figKey={evidenceTarget.figKey}
                figures={figures}
                onSelectFigure={(figKey) =>
                  onChangeEvidenceTarget({ kind: "figure", figKey })
                }
                onUpdateFigure={
                  onUpdateFigure ??
                  (async (figKey, body) => {
                    const res = await api.updateFigure(figKey, body);
                    return res.figure;
                  })
                }
                onInsertFigure={(figKey) => onInsertFigure?.(figKey)}
                onDescribeFigure={(fig) => {
                  const figNum = getDynamicFigureNumber(figures, fig.fig_key) ?? 1;
                  setFigChips((prev) =>
                    prev.includes(fig.fig_key) ? prev : [...prev, fig.fig_key],
                  );
                  setComposerText(
                    `/describe-figure 结合 Fig. ${figNum} (${fig.fig_key}) 撰写图表分析段落`,
                  );
                  onChangeTab("ai");
                }}
              />
            ) : null}

            {evidenceTarget.kind === "section" ? (
              isV2Doc ? (
                <div className="space-y-4">
                  <div className="flex flex-wrap items-center justify-between gap-2">
                    <div className="flex flex-wrap items-center gap-1.5">
                      {onRunAudit ? (
                        <>
                          <Button
                            type="button"
                            variant="outline"
                            size="xs"
                            onClick={() =>
                              void onRunAudit(
                                "fact_check",
                                auditScopeAll ? null : selectedDocSection?.section_id,
                              )
                            }
                          >
                            <ShieldCheck className="h-3.5 w-3.5" />
                            <span>核验引用</span>
                          </Button>
                          <Button
                            type="button"
                            variant="outline"
                            size="xs"
                            onClick={() =>
                              void onRunAudit(
                                "reviewer_attack",
                                auditScopeAll ? null : selectedDocSection?.section_id,
                              )
                            }
                          >
                            <ShieldAlert className="h-3.5 w-3.5" />
                            <span>审稿风险</span>
                          </Button>
                        </>
                      ) : null}
                    </div>
                    <button
                      type="button"
                      onClick={() => setAuditScopeAll((prev) => !prev)}
                      className="cursor-pointer text-[11px] font-medium text-accent hover:underline"
                    >
                      {auditScopeAll ? "仅看本节" : "查看全篇"}
                    </button>
                  </div>

                  {/* M3 非阻塞事实核验批注 */}
                  <section aria-label="事实核验状态" className="space-y-2">
                    <div className="text-[11px] font-semibold text-muted">
                      非阻塞事实核验
                      {selectedDocSection && !auditScopeAll
                        ? ` · ${selectedDocSection.title}`
                        : " · 全文"}
                    </div>
                    {(() => {
                      const visibleAudits = auditAnnotations.filter(
                        (item) =>
                          auditScopeAll ||
                          !selectedDocSection ||
                          item.section_id === selectedDocSection.section_id,
                      );
                      if (visibleAudits.length === 0) {
                        return (
                          <p className="rounded-md border border-dashed border-line bg-sidebar p-3 text-xs leading-5 text-muted">
                            暂未发现需要提示的引用、数值或审稿风险。保存文稿约 2 秒后将自动在后台更新核验，也可点击上方按钮立即核验。
                          </p>
                        );
                      }
                      return (
                        <div className="space-y-2">
                          {visibleAudits.map((item) => (
                            <div
                              key={item.annotation_id}
                              className="space-y-2 rounded-md border border-line bg-surface p-3 text-xs"
                            >
                              <div className="flex items-start justify-between gap-2">
                                <span className="inline-flex items-center gap-1.5 font-medium text-fg">
                                  <StatusDot kind={auditStatusToDotKind(item.status)} />
                                  <span>{auditStatusLabel(item.status)}</span>
                                </span>
                                <span className="rounded bg-surface-raised px-1.5 py-0.5 text-[10.5px] font-medium text-muted">
                                  {item.kind === "citation"
                                    ? "引用溯源"
                                    : item.kind === "metric"
                                      ? "实验数据"
                                      : "审稿风险"}
                                </span>
                              </div>
                              <p className="leading-5 text-fg-body">{item.summary}</p>
                              <p className="line-clamp-2 rounded bg-sidebar px-2 py-1 font-paper text-[11px] text-fg-soft">
                                {item.target_text}
                              </p>

                              {item.kind === "citation" && item.cite_key ? (
                                <div className="flex flex-wrap items-center gap-2">
                                  <Button
                                    type="button"
                                    variant="soft"
                                    size="xs"
                                    onClick={() =>
                                      onChangeEvidenceTarget({
                                        kind: "pdf",
                                        citeKey: item.cite_key ?? "",
                                        page: item.physical_page ?? 1,
                                        excerpt: item.matched_pdf_excerpt,
                                        excerptSha256: item.pdf_sha256 ?? undefined,
                                        auditAnnotationId: item.annotation_id,
                                        highlightBoxes: item.highlight_boxes,
                                        autoRender: true,
                                      })
                                    }
                                  >
                                    查看第 {item.physical_page ?? 1} 页原图与摘录
                                  </Button>
                                  {item.match_score !== null ? (
                                    <span className="text-[11px] text-muted">
                                      匹配度 {item.match_score.toFixed(0)}%
                                    </span>
                                  ) : null}
                                </div>
                              ) : null}

                              {item.kind === "metric" && item.metric_ref ? (
                                <div className="flex flex-wrap items-center justify-between gap-2 rounded bg-sidebar px-2 py-1.5 text-[11px]">
                                  <span>
                                    正文：{item.metric_ref.claimed_value}{" "}
                                    {item.metric_ref.claimed_unit} · 记录：
                                    {item.metric_ref.table_value ?? "—"}{" "}
                                    {item.metric_ref.table_unit ?? ""}
                                  </span>
                                  <button
                                    type="button"
                                    onClick={() => {
                                      const tid = item.metric_ref?.table_id ?? "";
                                      if (metricsTables.length > 0 || !assets.some((a) => a.asset_id === tid)) {
                                        onChangeEvidenceTarget({ kind: "metrics", tableId: tid });
                                      } else {
                                        onChangeEvidenceTarget({ kind: "csv", assetId: tid });
                                      }
                                    }}
                                    className="cursor-pointer font-medium text-accent hover:underline"
                                  >
                                    查看实验表
                                  </button>
                                </div>
                              ) : null}

                              {item.kind === "synthesis_risk" && item.risk_detail ? (
                                <div className="space-y-1.5 rounded bg-warn-soft p-2.5 text-[11px] leading-5 text-fg-body">
                                  <p>
                                    <strong>审稿质询：</strong>
                                    {item.risk_detail.reviewer_question}
                                  </p>
                                  <p className="text-fg-soft">
                                    <strong>建议修改：</strong>
                                    {item.risk_detail.suggested_fix}
                                  </p>
                                  <Button
                                    type="button"
                                    variant="outline"
                                    size="xs"
                                    className="border-accent-border bg-surface text-accent hover:bg-accent-soft"
                                    onClick={() => {
                                      onUsePrompt(`/custom ${item.risk_detail?.one_click_prompt ?? ""}`);
                                      onChangeTab("ai");
                                    }}
                                  >
                                    一键转为修改指令
                                  </Button>
                                </div>
                              ) : null}
                            </div>
                          ))}
                        </div>
                      );
                    })()}
                  </section>

                </div>
              ) : selectedSection ? (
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
        ) : tab === "annotations" ? (
          <div className="space-y-3">
            {!isV2Doc ? (
              <div className="rounded-md border border-dashed border-line bg-sidebar p-3.5 text-xs leading-6 text-muted">
                当前工作区处于旧稿只读兼容模式。请先在画布顶部点击「升级为可编辑文稿」，即可启用划词批注与颜色分组派发。
              </div>
            ) : (
              <>
                {/* 五色自由分组语义说明 */}
                <div className="rounded-md border border-line bg-sidebar p-2.5 text-[11px] leading-5 text-fg-soft">
                  <div className="font-semibold text-fg">为什么有五种颜色？</div>
                  <p className="mt-0.5 text-muted">
                    黄/蓝/绿/红/紫仅作自由联动修改分组标签，无固定严重等级语义。把分散在不同章节、希望 AI 一起联合改写的文段标成同色，即可一次打包派发并生成同一份连贯 Diff。
                  </p>
                </div>

                {/* 新建批注表单（点「批注修改」自动打开） */}
                {annotationDraftTarget ? (
                  <div className="space-y-2 rounded-lg border border-accent-border bg-accent-soft/45 p-3">
                    <div className="flex items-center justify-between gap-2">
                      <span className="text-xs font-semibold text-fg">新建批注 · 选一个分组色</span>
                      <div className="flex items-center gap-1" role="group" aria-label="批注颜色">
                        {ANNOTATION_COLOR_OPTIONS.map((opt) => (
                          <button
                            key={opt.id}
                            type="button"
                            aria-label={`颜色 ${opt.label}`}
                            aria-pressed={draftColor === opt.id}
                            onClick={() => setDraftColor(opt.id)}
                            className={cn(
                              "inline-flex h-5 w-5 cursor-pointer items-center justify-center rounded-full border",
                              draftColor === opt.id
                                ? "border-fg ring-2 ring-accent/30"
                                : "border-transparent",
                            )}
                          >
                            <span className={cn("h-3 w-3 rounded-full", opt.dotClass)} />
                          </button>
                        ))}
                      </div>
                    </div>
                    <p className="line-clamp-2 rounded border-l-2 border-accent bg-surface px-2 py-1 font-paper text-[11px] text-fg-body">
                      {annotationDraftTarget.text}
                    </p>
                    <Textarea
                      ref={draftInputRef}
                      aria-label="批注修改指令"
                      rows={2}
                      value={draftComment}
                      onChange={(event) => setDraftComment(event.target.value)}
                      placeholder="输入针对这段文字的修改要求（同色将自动合批改写）…"
                      className="bg-surface text-xs"
                    />
                    {draftError ? (
                      <p role="alert" className="text-[11px] text-error">
                        {draftError}
                      </p>
                    ) : null}
                    <div className="flex justify-end gap-1.5">
                      <Button
                        type="button"
                        variant="ghost"
                        size="xs"
                        onClick={() => onCancelAnnotationDraft?.()}
                      >
                        取消
                      </Button>
                      <Button
                        type="button"
                        variant="primary"
                        size="xs"
                        disabled={draftBusy || !draftComment.trim()}
                        onClick={() => void submitNewAnnotation()}
                      >
                        {draftBusy ? "保存中…" : "保存批注"}
                      </Button>
                    </div>
                  </div>
                ) : null}

                {/* 一键派发区（按色组派发 / 派发全部待处理） */}
                {(() => {
                  const openAnnotations = reviewAnnotations.filter((ann) => ann.status === "open");
                  const openByColor = ANNOTATION_COLOR_OPTIONS.map((opt) => ({
                    opt,
                    count: openAnnotations.filter((ann) => ann.color === opt.id).length,
                  })).filter((entry) => entry.count > 0);

                  return (
                    <div className="space-y-2 rounded-lg border border-accent-border bg-accent-soft/35 p-2.5">
                      <div className="flex items-center justify-between gap-2">
                        <strong className="text-xs font-semibold text-fg">
                          派发给 AI 生成联合 Diff
                        </strong>
                        <span className="text-[10.5px] text-muted">按色组或全部派发</span>
                      </div>
                      <p className="text-[11px] leading-4 text-muted">
                        派发后将自动切换到「AI 助手」跟踪进度，完成后进入「Diff 审阅」逐块采纳或拒绝。
                      </p>
                      {openAnnotations.length > 0 && onDispatchAnnotations ? (
                        <div className="flex flex-wrap gap-1.5">
                          <Button
                            type="button"
                            variant="primary"
                            size="xs"
                            disabled={dispatchBusy}
                            onClick={() =>
                              void runDispatch({
                                annotation_ids: openAnnotations.map((a) => a.annotation_id),
                              })
                            }
                          >
                            派发全部待处理 ({openAnnotations.length})
                          </Button>
                          {openByColor.map(({ opt, count }) => (
                            <Button
                              key={opt.id}
                              type="button"
                              variant="outline"
                              size="xs"
                              disabled={dispatchBusy}
                              onClick={() => void runDispatch({ color: opt.id })}
                              className="bg-surface"
                            >
                              <span className={cn("h-2 w-2 rounded-full", opt.dotClass)} />
                              <span>
                                派发{opt.label}色组 ({count})
                              </span>
                            </Button>
                          ))}
                        </div>
                      ) : (
                        <p className="text-[11px] text-muted">
                          {reviewAnnotations.some((ann) => ann.status === "bundled")
                            ? "待处理批注已派发运行，可在「AI 助手」页签查看进度。"
                            : "在正文划选任意片段并点击「批注修改」，即可按颜色分组保存意见。"}
                        </p>
                      )}
                    </div>
                  );
                })()}

                {annotationActionError ? (
                  <ErrorBanner
                    title="批注操作未完成"
                    code={annotationActionError.code}
                    message={sanitizeWriterMessage(annotationActionError.message)}
                    hint={sanitizeWriterMessage(annotationActionError.hint)}
                  />
                ) : null}

                {/* 批注列表与颜色筛选 */}
                <section aria-label="划词批注列表" className="space-y-2 border-t border-line pt-2.5">
                  <div className="flex flex-wrap items-center justify-between gap-1.5">
                    <span className="text-[11px] font-semibold text-muted">
                      当前文档批注（点击定位高亮原文）
                    </span>
                    <div className="flex flex-wrap items-center gap-1">
                      <button
                        type="button"
                        onClick={() => setColorFilter("all")}
                        className={cn(
                          "cursor-pointer rounded px-1.5 py-0.5 text-[10.5px]",
                          colorFilter === "all"
                            ? "bg-accent-soft font-semibold text-accent"
                            : "text-muted hover:bg-surface-raised",
                        )}
                      >
                        全部
                      </button>
                      {ANNOTATION_COLOR_OPTIONS.map((opt) => (
                        <button
                          key={opt.id}
                          type="button"
                          aria-label={`筛选 ${opt.label}色批注`}
                          onClick={() => setColorFilter(opt.id)}
                          className={cn(
                            "inline-flex cursor-pointer items-center gap-1 rounded px-1.5 py-0.5 text-[10.5px]",
                            colorFilter === opt.id
                              ? "bg-accent-soft font-semibold text-accent"
                              : "text-muted hover:bg-surface-raised",
                          )}
                        >
                          <span className={cn("h-2 w-2 rounded-full", opt.dotClass)} />
                          <span>{opt.label}</span>
                        </button>
                      ))}
                    </div>
                  </div>

                  {(() => {
                    const filtered = reviewAnnotations.filter(
                      (ann) => colorFilter === "all" || ann.color === colorFilter,
                    );
                    if (filtered.length === 0) {
                      return (
                        <p className="rounded-md border border-dashed border-line bg-sidebar p-3 text-xs leading-5 text-muted">
                          当前筛选下暂无批注。在正文划选片段后点击「批注修改」即可新增。
                        </p>
                      );
                    }
                    return (
                      <div className="space-y-2">
                        {filtered.map((ann) => {
                          const cmeta = annotationColorMeta(ann.color);
                          const isEditing = editingAnnId === ann.annotation_id;
                          const isFocused = focusedAnnotationId === ann.annotation_id;
                          return (
                            <div
                              key={ann.annotation_id}
                              className={cn(
                                "space-y-1.5 rounded-lg border p-2.5 text-xs transition-colors",
                                isFocused
                                  ? "border-accent bg-accent-soft/35"
                                  : "border-line bg-surface hover:border-accent-border",
                              )}
                            >
                              <div className="flex items-center justify-between gap-2">
                                <span
                                  className={cn(
                                    "inline-flex items-center gap-1 rounded-full border px-2 py-0.5 text-[10.5px] font-medium",
                                    cmeta.badgeClass,
                                  )}
                                >
                                  <span className={cn("h-2 w-2 rounded-full", cmeta.dotClass)} />
                                  <span>
                                    {cmeta.label}色组 · {REVIEW_ANNOTATION_STATUS_LABEL[ann.status]}
                                  </span>
                                </span>
                                {ann.status !== "bundled" ? (
                                  <div className="flex items-center gap-2 text-[11px]">
                                    <button
                                      type="button"
                                      onClick={() => {
                                        setEditingAnnId(ann.annotation_id);
                                        setEditingAnnText(ann.comment);
                                        setEditingAnnColor(ann.color);
                                      }}
                                      className="cursor-pointer text-muted hover:text-accent"
                                    >
                                      编辑
                                    </button>
                                    <button
                                      type="button"
                                      aria-label={`删除批注 ${ann.comment}`}
                                      onClick={() => {
                                        setAnnotationActionError(null);
                                        void onDeleteAnnotation?.(ann.annotation_id).catch(
                                          (cause) => setAnnotationActionError(toApiError(cause)),
                                        );
                                      }}
                                      className="inline-flex cursor-pointer items-center gap-0.5 text-muted hover:text-error"
                                    >
                                      <Trash2 className="h-3 w-3" />
                                      <span>删除</span>
                                    </button>
                                  </div>
                                ) : ann.linked_task_id ? (
                                  <button
                                    type="button"
                                    onClick={() => onChangeTab("ai")}
                                    className="cursor-pointer text-[11px] font-medium text-accent hover:underline"
                                  >
                                    查看任务
                                  </button>
                                ) : null}
                              </div>

                              {isEditing ? (
                                <>
                                  <div className="space-y-2">
                                    <div className="flex items-center gap-1" role="group" aria-label="切换分组颜色">
                                      {ANNOTATION_COLOR_OPTIONS.map((opt) => (
                                        <button
                                          key={opt.id}
                                          type="button"
                                          aria-label={`编辑颜色 ${opt.label}`}
                                          aria-pressed={editingAnnColor === opt.id}
                                          onClick={() => setEditingAnnColor(opt.id)}
                                          className={cn(
                                            "inline-flex h-5 w-5 cursor-pointer items-center justify-center rounded-full border",
                                            editingAnnColor === opt.id
                                              ? "border-fg ring-2 ring-accent/30"
                                              : "border-transparent",
                                          )}
                                        >
                                          <span className={cn("h-3 w-3 rounded-full", opt.dotClass)} />
                                        </button>
                                      ))}
                                    </div>
                                    <Textarea
                                      rows={2}
                                      value={editingAnnText}
                                      onChange={(event) => setEditingAnnText(event.target.value)}
                                      className="text-xs"
                                    />
                                    <div className="flex justify-end gap-1.5">
                                      <Button
                                        type="button"
                                        variant="ghost"
                                        size="xs"
                                        onClick={() => setEditingAnnId(null)}
                                      >
                                        取消
                                      </Button>
                                      <Button
                                        type="button"
                                        variant="primary"
                                        size="xs"
                                        onClick={() => {
                                          if (!editingAnnText.trim()) return;
                                          setAnnotationActionError(null);
                                          void onUpdateAnnotation?.(ann.annotation_id, {
                                            comment: editingAnnText.trim(),
                                            color: editingAnnColor,
                                          })
                                            .then(() => setEditingAnnId(null))
                                            .catch((cause) =>
                                              setAnnotationActionError(toApiError(cause)),
                                            );
                                        }}
                                      >
                                        <Check className="h-3 w-3" />
                                        <span>保存</span>
                                      </Button>
                                    </div>
                                  </div>
                                  <p className="line-clamp-2 rounded bg-sidebar px-2 py-1 font-paper text-[11px] text-fg-soft">
                                    “{ann.selected_text}”
                                  </p>
                                </>
                              ) : (
                                <button
                                  type="button"
                                  aria-pressed={isFocused}
                                  onClick={() => onFocusAnnotation?.(ann)}
                                  className="block w-full cursor-pointer space-y-1.5 rounded text-left focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-accent"
                                >
                                  <p className="font-medium text-fg">{ann.comment}</p>
                                  <p className="line-clamp-2 rounded bg-sidebar px-2 py-1 font-paper text-[11px] text-fg-soft">
                                    “{ann.selected_text}”
                                  </p>
                                </button>
                              )}
                            </div>
                          );
                        })}
                      </div>
                    );
                  })()}
                </section>
              </>
            )}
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
                    <div className="mt-1 flex flex-wrap items-center gap-1.5 font-mono text-[10.5px] text-muted">
                      <span>
                        {activeAgentTask.runner}
                        {activeAgentTask.model ? ` / ${activeAgentTask.model}` : ""} ·{" "}
                        {activeAgentTask.task_id.slice(0, 8)}
                      </span>
                      {activeAgentTask.parent_task_id ? (
                        <span className="rounded bg-surface px-1.5 py-0 text-[10px] text-accent">
                          重试自 {activeAgentTask.parent_task_id.slice(0, 8)}
                        </span>
                      ) : null}
                    </div>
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
                    {activeAgentTask.status === "waiting_permission" &&
                    activeAgentTask.permission_prompt &&
                    onReplyPermission ? (
                      <div className="mt-2.5 space-y-2 rounded-md border border-accent-border bg-accent-soft p-2.5 text-xs">
                        <div className="font-semibold text-fg">
                          权限确认：{activeAgentTask.permission_prompt.title}
                        </div>
                        {activeAgentTask.permission_prompt.read_paths.length > 0 ? (
                          <ul className="space-y-0.5 font-mono text-[11px] text-fg-soft">
                            {activeAgentTask.permission_prompt.read_paths.map((p) => (
                              <li key={p} className="truncate">
                                {p}
                              </li>
                            ))}
                          </ul>
                        ) : null}
                        <div className="flex items-center gap-2">
                          <Button
                            type="button"
                            variant="primary"
                            size="xs"
                            disabled={permBusy}
                            onClick={() => {
                              const reqId = activeAgentTask.permission_prompt?.request_id;
                              if (!reqId) return;
                              setPermBusy(true);
                              void onReplyPermission(
                                activeAgentTask.task_id,
                                reqId,
                                "allow_once",
                              ).finally(() => setPermBusy(false));
                            }}
                          >
                            允许本次读取
                          </Button>
                          <Button
                            type="button"
                            variant="outline"
                            size="xs"
                            disabled={permBusy}
                            onClick={() => {
                              const reqId = activeAgentTask.permission_prompt?.request_id;
                              if (!reqId) return;
                              setPermBusy(true);
                              void onReplyPermission(
                                activeAgentTask.task_id,
                                reqId,
                                "deny",
                              ).finally(() => setPermBusy(false));
                            }}
                          >
                            拒绝
                          </Button>
                        </div>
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
                          进入 Diff 审阅
                        </Button>
                      ) : null}
                    </div>

                    {!activeTaskRunning && onRetryTask ? (
                      <div className="mt-2.5 space-y-1.5 border-t border-line pt-2.5">
                        <div className="flex flex-wrap items-center gap-1.5">
                          <Select
                            aria-label="重试使用的 AI 引擎"
                            value={retryRunner}
                            disabled={retrying}
                            onChange={(event) => {
                              const nextRunner = event.target.value as AgentRunnerKind;
                              setRetryRunner(nextRunner);
                              setRetryModel(agentOptions?.runner_models?.[nextRunner] ?? "");
                            }}
                            className="h-7 flex-1 text-[11px]"
                          >
                            {runnerOptions.map((opt) => (
                              <option key={opt.runner} value={opt.runner}>
                                {opt.label || RUNNER_DISPLAY_LABELS[opt.runner] || opt.runner}
                              </option>
                            ))}
                          </Select>
                          <Button
                            type="button"
                            variant="outline"
                            size="xs"
                            disabled={retrying}
                            onClick={() => {
                              setRetrying(true);
                              setRetryError(null);
                              void onRetryTask(activeAgentTask.task_id, {
                                runner: retryRunner,
                                model: retryModel.trim() || null,
                              })
                                .catch((cause) => setRetryError(toApiError(cause)))
                                .finally(() => setRetrying(false));
                            }}
                          >
                            <RotateCcw className="h-3 w-3" />
                            <span>{retrying ? "重试中…" : "换 Agent 重试"}</span>
                          </Button>
                        </div>
                        {retryError ? (
                          <ErrorBanner
                            title="任务重试失败"
                            code={retryError.code}
                            message={sanitizeWriterMessage(retryError.message)}
                            hint={sanitizeWriterMessage(retryError.hint)}
                          />
                        ) : null}
                      </div>
                    ) : null}
                  </div>

                  {activeStreamText ? (
                    <div className="rounded-md border border-line bg-surface p-2.5">
                      <div className="mb-1 text-[11px] font-semibold text-muted">
                        流式生成预览
                      </div>
                      <pre className="max-h-40 overflow-y-auto whitespace-pre-wrap break-words font-paper text-xs leading-relaxed text-fg-body">
                        {activeStreamText}
                      </pre>
                    </div>
                  ) : null}

                  {activeLogs.length > 0 || taskSseConnected ? (
                    <div className="rounded-md border border-line bg-surface-subtle p-2.5">
                      <div className="mb-1.5 flex items-center justify-between text-[11px] font-semibold text-muted">
                        <span>执行日志（单任务流）</span>
                        {taskSseConnected ? (
                          <span className="inline-flex items-center gap-1 text-[10.5px] font-normal text-ok">
                            <StatusDot kind="verified" />
                            <span>实时流</span>
                          </span>
                        ) : null}
                      </div>
                      {activeLogs.length > 0 ? (
                        <pre className="max-h-52 overflow-y-auto whitespace-pre-wrap break-words font-mono text-[11px] leading-relaxed text-fg-soft">
                          {activeLogs.join("\n")}
                        </pre>
                      ) : (
                        <p className="text-[11px] text-muted">已连接单任务事件流，等待输出…</p>
                      )}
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
            <div
              role="menu"
              aria-label="AI 写作技能菜单"
              className="absolute right-3 bottom-full left-3 z-30 mb-1 max-h-64 overflow-y-auto rounded-[9px] border border-line-strong bg-surface p-1.5 shadow-lg"
            >
              {CORE_SKILL_MENU_ITEMS.filter((item) => {
                if (item.needsFigure && !hasFigureForDescribe && figures.length === 0) {
                  return false;
                }
                if (composerText.startsWith("/") && !composerText.includes(" ")) {
                  return item.command.startsWith(composerText.toLowerCase());
                }
                return true;
              }).map((item) => (
                <button
                  key={item.command}
                  type="button"
                  role="menuitem"
                  onClick={() => {
                    setSelectedSkill(item.skill);
                    if (item.command === "/describe-figure") {
                      const targetFig =
                        figChips[0] ??
                        selectedFigureForDescribe?.fig_key ??
                        figures[0]?.fig_key ??
                        null;
                      if (targetFig && !figChips.includes(targetFig)) {
                        setFigChips((prev) => [...prev, targetFig]);
                      }
                      const figNum = targetFig
                        ? getDynamicFigureNumber(figures, targetFig)
                        : null;
                      setComposerText(
                        targetFig
                          ? `/describe-figure 结合 ${figNum ? `Fig. ${figNum} ` : ""}(${targetFig}) 撰写图表分析段落`
                          : "/describe-figure ",
                      );
                    } else {
                      const existingBody = composerText.replace(/^\/[a-z-]*\s*/i, "").trim();
                      setComposerText(
                        existingBody ? `${item.command} ${existingBody}` : `${item.command} `,
                      );
                    }
                    setSkillsMenuOpen(false);
                  }}
                  className="flex w-full cursor-pointer items-baseline justify-between gap-2 rounded-[6px] px-2.5 py-1.5 text-left hover:bg-accent-soft"
                >
                  <span className="font-mono text-xs font-semibold text-accent">
                    {item.command}
                  </span>
                  <span className="text-[11px] text-muted">{item.desc}</span>
                </button>
              ))}
            </div>
          ) : null}

          {attachMenuOpen ? (
            <div
              role="menu"
              aria-label="附加参考资料菜单"
              className="absolute right-3 bottom-full left-3 z-30 mb-1 max-h-56 overflow-y-auto rounded-[9px] border border-line-strong bg-surface p-2 shadow-lg"
            >
              <div className="mb-1 text-[11px] font-semibold text-muted">
                附加参考文献、论文插图或实验数据表 (@)
              </div>
              {references.length === 0 &&
              figures.length === 0 &&
              metricsTables.length === 0 &&
              assets.length === 0 ? (
                <p className="text-[11px] text-muted">暂无可附加资料，可在左栏导入文献、插图或实验表。</p>
              ) : (
                <div className="space-y-1">
                  {figures.map((fig, idx) => {
                    const checked = figChips.includes(fig.fig_key);
                    const figNum = getDynamicFigureNumber(figures, fig.fig_key) ?? idx + 1;
                    return (
                      <button
                        key={fig.fig_key}
                        type="button"
                        onClick={() =>
                          setFigChips((prev) =>
                            checked
                              ? prev.filter((k) => k !== fig.fig_key)
                              : [...prev, fig.fig_key],
                          )
                        }
                        className={cn(
                          "flex w-full cursor-pointer items-center justify-between gap-2 rounded px-2 py-1 text-left text-xs",
                          checked ? "bg-accent-soft text-accent" : "hover:bg-hover-subtle",
                        )}
                      >
                        <span className="truncate">
                          @{fig.fig_key} · Fig. {figNum}
                          {fig.caption ? ` (${fig.caption})` : ""}
                        </span>
                        <span className="shrink-0 text-[10.5px]">
                          {checked ? "已附加" : "附加"}
                        </span>
                      </button>
                    );
                  })}
                  {metricsTables.map((table) => {
                    const checked = metricChips.includes(table.table_id);
                    return (
                      <button
                        key={table.table_id}
                        type="button"
                        onClick={() =>
                          setMetricChips((prev) =>
                            checked
                              ? prev.filter((k) => k !== table.table_id)
                              : [...prev, table.table_id],
                          )
                        }
                        className={cn(
                          "flex w-full cursor-pointer items-center justify-between gap-2 rounded px-2 py-1 text-left text-xs",
                          checked ? "bg-accent-soft text-accent" : "hover:bg-hover-subtle",
                        )}
                      >
                        <span className="truncate">
                          @{table.table_id} · {table.name}
                        </span>
                        <span className="shrink-0 text-[10.5px]">
                          {checked ? "已附加" : "附加"}
                        </span>
                      </button>
                    );
                  })}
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
                          "flex w-full cursor-pointer items-center justify-between gap-2 rounded px-2 py-1 text-left text-xs",
                          checked ? "bg-accent-soft text-accent" : "hover:bg-hover-subtle",
                        )}
                      >
                        <span className="truncate">@{ref.cite_key}</span>
                        <span className="shrink-0 text-[10.5px]">
                          {checked ? "已附加" : "附加"}
                        </span>
                      </button>
                    );
                  })}
                  {metricsTables.length === 0
                    ? assets.map((asset) => {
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
                              "flex w-full cursor-pointer items-center justify-between gap-2 rounded px-2 py-1 text-left text-xs",
                              checked ? "bg-accent-soft text-accent" : "hover:bg-hover-subtle",
                            )}
                          >
                            <span className="truncate">{asset.source_file}</span>
                            <span className="shrink-0 text-[10.5px]">
                              {checked ? "已附加" : "附加"}
                            </span>
                          </button>
                        );
                      })
                    : null}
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

              {figChips.map((figKey) => {
                const figNum = getDynamicFigureNumber(figures, figKey);
                return (
                  <span
                    key={figKey}
                    className="inline-flex items-center gap-1 rounded border border-accent-border bg-accent-soft px-1.5 py-0.5 text-[10.5px] text-accent"
                  >
                    <span>
                      @{figKey}
                      {figNum ? ` (Fig. ${figNum})` : ""}
                    </span>
                    <button
                      type="button"
                      aria-label={`移除 ${figKey}`}
                      onClick={() => setFigChips((prev) => prev.filter((k) => k !== figKey))}
                      className="cursor-pointer"
                    >
                      ×
                    </button>
                  </span>
                );
              })}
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
                  <span>@{id}</span>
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
              onChange={(event) => {
                const val = event.target.value;
                setComposerText(val);
                if (val.startsWith("/") && !val.includes(" ")) {
                  setAttachMenuOpen(false);
                  setSkillsMenuOpen(true);
                } else if (val.endsWith("@")) {
                  setSkillsMenuOpen(false);
                  setAttachMenuOpen(true);
                } else {
                  setSkillsMenuOpen(false);
                }
              }}
              onKeyDown={(event) => {
                if (event.key === "Enter" && !event.shiftKey) {
                  event.preventDefault();
                  void handleSubmitComposer();
                }
              }}
              placeholder="输入修改要求、/ 调出技能或 @ 挂接文献/图片/数据表…"
              disabled={submitting}
              className="min-h-0 resize-none border-0 p-0 text-xs shadow-none focus-visible:ring-0"
            />

            <div className="mt-1.5 flex items-center justify-between gap-1 border-t border-line pt-1.5">
              <div className="flex min-w-0 flex-1 items-center gap-1">
                <Button
                  type="button"
                  variant="ghost"
                  size="icon"
                  aria-label="调出技能菜单"
                  onClick={() => {
                    setAttachMenuOpen(false);
                    setSkillsMenuOpen((prev) => !prev);
                  }}
                  className="h-6 w-6 shrink-0 font-mono text-xs font-bold"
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
                  className="h-6 w-6 shrink-0"
                >
                  <Paperclip className="h-3.5 w-3.5" />
                </Button>
                <Select
                  aria-label="选择 AI 引擎"
                  value={composerRunner}
                  onChange={(event) => {
                    const nextRunner = event.target.value as AgentRunnerKind;
                    setComposerRunner(nextRunner);
                    const opt = runnerOptions.find((r) => r.runner === nextRunner);
                    setComposerModel(
                      agentOptions?.runner_models?.[nextRunner] ?? opt?.models?.[0] ?? "",
                    );
                  }}
                  className="h-6 w-auto max-w-[130px] border-0 bg-transparent px-1.5 text-[11px] font-medium text-muted hover:bg-surface-raised hover:text-fg"
                >
                  {runnerOptions.map((opt) => (
                    <option key={opt.runner} value={opt.runner}>
                      {opt.label || RUNNER_DISPLAY_LABELS[opt.runner] || opt.runner}
                    </option>
                  ))}
                </Select>
                {(() => {
                  const activeOpt = runnerOptions.find((r) => r.runner === composerRunner);
                  const modelList = activeOpt?.models ?? [];
                  return modelList.length > 0 ? (
                    <Select
                      aria-label="选择 AI 模型"
                      value={composerModel}
                      onChange={(event) => setComposerModel(event.target.value)}
                      className="h-6 w-auto max-w-[110px] border-0 bg-transparent px-1 text-[11px] text-muted hover:bg-surface-raised hover:text-fg"
                    >
                      <option value="">默认模型</option>
                      {modelList.map((m) => (
                        <option key={m} value={m}>
                          {m}
                        </option>
                      ))}
                    </Select>
                  ) : null;
                })()}
                <button
                  type="button"
                  onClick={onOpenSettings}
                  className="shrink-0 cursor-pointer rounded px-1 py-0.5 text-[11px] font-medium text-muted hover:bg-surface-raised hover:text-fg"
                  title="打开 AI 引擎与模型设置"
                >
                  配置
                </button>
              </div>
              <Button
                type="submit"
                size="icon"
                aria-label="发送写作任务"
                disabled={submitting || (selectedSkill === "custom" && !composerText.trim())}
                className="h-[26px] w-[26px] shrink-0 rounded-full"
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
