import { useCallback, useEffect, useRef, useState } from "react";
import { BookOpen } from "lucide-react";

import { api, toApiError, type ApiError } from "../../../api/client";
import type { PdfHighlightBox, ReferencePage, ReferenceSummary } from "../../../api/types";
import { ErrorBanner } from "../../Feedback";
import { Button } from "../../ui/button";
import { Input } from "../../ui/input";
import { StatusDot } from "../../ui/status-dot";

export function PdfPhysicalPreview({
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
