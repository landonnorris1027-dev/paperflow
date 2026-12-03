import { useCallback, useEffect, useRef, useState } from "react";
import {
  BookOpen,
  Image as ImageIcon,
  PanelRight,
  PictureInPicture2,
  Sparkles,
  X,
} from "lucide-react";

import { api, toApiError, type ApiError } from "../../api/client";
import type {
  ExperimentAsset,
  ManifestInfo,
  ReferencePage,
  ReferenceSummary,
  SlotRow,
} from "../../api/types";
import { sectionTitle } from "../../lib/uiText";
import { AuditPanel } from "../AuditPanel";
import { ExpandPanel } from "../ExpandPanel";
import { ErrorBanner } from "../Feedback";
import { Button } from "../ui/button";
import { Input } from "../ui/input";
import { StatusDot } from "../ui/status-dot";
import { SegmentedTabs, type TabOption } from "../ui/tabs";
import { Textarea } from "../ui/textarea";
import { Tooltip } from "../ui/tooltip";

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
  useEffect(() => setComposerText(prefillPrompt), [prefillPrompt]);

  if (mode === "collapsed") return null;

  const isFloat = mode === "float";
  const activePdfRef = evidenceTarget.kind === "pdf"
    ? references.find((ref) => ref.cite_key === evidenceTarget.citeKey) ?? null
    : null;
  const legacySection = selectedSection && selectedSection.slot_id === legacySectionId
    ? selectedSection
    : null;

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
            {/* 严格区分：章节核验 / PDF 物理页 / CSV 实验表 / 图片预览切换条 */}
            <div className="flex flex-wrap gap-1 border-b border-line pb-2.5" role="group" aria-label="证据预览类型">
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
                      onChangeEvidenceTarget({ kind: "pdf", citeKey, page, excerpt, excerptSha256 })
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
            ) : (
              <div className="space-y-3 rounded-md border border-line bg-surface p-3.5">
                <div className="flex items-center gap-2 font-semibold text-fg">
                  <Sparkles className="h-4 w-4 text-accent" />
                  整章起草与改写
                </div>
                <p className="text-xs leading-5 text-muted">
                  当前可阅读旧稿和查看证据。整章起草、改写与候选审阅将在后续版本开放。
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
            <Button variant="outline" size="xs" onClick={onOpenSettings}>AI 引擎设置</Button>
            {composerText ? (
              <label className="block space-y-1 text-xs text-muted">
                <span>基于资料整理的指令草稿</span>
                <Textarea value={composerText} onChange={(event) => setComposerText(event.target.value)} rows={3} />
              </label>
            ) : null}
          </div>
        )}
      </div>
    </aside>
  );
}
