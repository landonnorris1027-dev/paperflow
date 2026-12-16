import { useCallback, useEffect, useRef, useState } from "react";
import type { FormEvent } from "react";
import { AlertCircle, BookOpen, RefreshCw, Search } from "lucide-react";

import { api, toApiError, type ApiError } from "../../api/client";
import type {
  DocumentSection,
  IndexState,
  JobView,
  ReferenceSummary,
  SearchHit,
  SearchResult,
  SearchStatus,
  SlotRow,
} from "../../api/types";
import { sectionTitle } from "../../lib/uiText";
import { Badge, type Tone } from "../Badge";
import { ErrorBanner } from "../Feedback";
import { Button } from "../ui/button";
import { Input } from "../ui/input";
import { Select } from "../ui/select";

export type ReferenceSearchScope = "workspace" | "section" | "selected";

const INDEX_LABELS: Record<IndexState, string> = {
  uninitialized: "资料库未初始化",
  empty: "尚未建立索引",
  stale: "索引已过期",
  incomplete: "索引不完整",
  model_mismatch: "本地模型变更",
  ready: "索引就绪",
};

function indexBadgeTone(state: IndexState): Tone {
  if (state === "ready") return "ok";
  if (state === "empty" || state === "stale") return "warn";
  if (state === "uninitialized") return "muted";
  return "error";
}

function indexErrorNeedsBuild(code?: string): boolean {
  return (
    code === "ERR_INDEX_NOT_BUILT" ||
    code === "ERR_INDEX_INCOMPLETE" ||
    code === "ERR_INDEX_MODEL_MISMATCH"
  );
}

export function ReferenceSearch({
  sections = [],
  docSections = [],
  selectedDocSectionId = null,
  references = [],
  isV1Legacy = false,
  loading = false,
  workspaceKey = null,
  compact = false,
  onMaterialsChanged,
  onOpenResult,
}: {
  sections?: SlotRow[];
  docSections?: DocumentSection[];
  selectedDocSectionId?: string | null;
  references?: ReferenceSummary[];
  isV1Legacy?: boolean;
  loading?: boolean;
  workspaceKey?: string | null;
  compact?: boolean;
  onMaterialsChanged?: () => void;
  onOpenResult: (citeKey: string, page: number, excerpt?: string, pdfSha256?: string) => void;
}) {
  const legacyMode = Boolean(isV1Legacy && sections.length > 0);
  const [slotId, setSlotId] = useState("");
  const [scope, setScope] = useState<ReferenceSearchScope>("workspace");
  const [docSectionId, setDocSectionId] = useState(selectedDocSectionId ?? "");
  const [selectedRefs, setSelectedRefs] = useState<string[]>([]);
  const [excluded, setExcluded] = useState<string[]>([]);
  const [query, setQuery] = useState("");
  const [limit, setLimit] = useState(5);
  const [result, setResult] = useState<SearchResult | null>(null);
  const [error, setError] = useState<ApiError | null>(null);
  const [searching, setSearching] = useState(false);

  const [searchStatus, setSearchStatus] = useState<SearchStatus | null>(null);
  const [statusError, setStatusError] = useState<string | null>(null);
  const [indexJob, setIndexJob] = useState<JobView | null>(null);
  const [indexBusy, setIndexBusy] = useState(false);

  const workspaceGeneration = useRef(0);
  const searchSeqRef = useRef(0);
  const statusSeqRef = useRef(0);
  const mountedRef = useRef(true);
  const lastSubmittedRef = useRef<(() => Promise<void>) | null>(null);
  const indexPollTimerRef = useRef<number | null>(null);

  useEffect(() => {
    mountedRef.current = true;
    return () => {
      mountedRef.current = false;
      if (indexPollTimerRef.current !== null) {
        window.clearTimeout(indexPollTimerRef.current);
      }
    };
  }, []);

  const refreshStatus = useCallback(async () => {
    const seq = ++statusSeqRef.current;
    try {
      const next = await api.searchStatus();
      if (!mountedRef.current || seq !== statusSeqRef.current) return;
      setSearchStatus(next);
      setStatusError(null);
      if (next.last_job) {
        setIndexJob(next.last_job);
      }
    } catch (cause) {
      if (!mountedRef.current || seq !== statusSeqRef.current) return;
      setStatusError(toApiError(cause).message);
    }
  }, []);

  // Reset transient search state cleanly when active workspace changes
  useEffect(() => {
    ++workspaceGeneration.current;
    ++searchSeqRef.current;
    setQuery("");
    setLimit(5);
    setSearchStatus(null);
    setStatusError(null);
    setSlotId("");
    setDocSectionId("");
    if (indexPollTimerRef.current !== null) {
      window.clearTimeout(indexPollTimerRef.current);
      indexPollTimerRef.current = null;
    }
    setResult(null);
    setError(null);
    setSearching(false);
    setIndexJob(null);
    setIndexBusy(false);
    setSelectedRefs([]);
    setExcluded([]);
    setScope("workspace");
    lastSubmittedRef.current = null;
    void refreshStatus();
  }, [workspaceKey, refreshStatus]);

  // Keep selected refs trimmed if library references are deleted/re-imported
  useEffect(() => {
    const knownKeys = new Set(references.map((item) => item.cite_key));
    setSelectedRefs((prev) => prev.filter((key) => knownKeys.has(key)));
  }, [references]);

  // Sync default section id when editor active section updates
  useEffect(() => {
    if (selectedDocSectionId && docSections.some((item) => item.section_id === selectedDocSectionId)) {
      setDocSectionId((prev) => prev || selectedDocSectionId);
    }
  }, [selectedDocSectionId, docSections, workspaceKey]);

  const activeSlot = sections.find((item) => item.slot_id === slotId) ?? sections[0];
  const activeDocSection =
    docSections.find((item) => item.section_id === docSectionId) ??
    docSections.find((item) => item.section_id === selectedDocSectionId) ??
    docSections[0] ??
    null;

  const executeSearch = useCallback(
    async (overrideScope?: ReferenceSearchScope) => {
      const trimmed = query.trim();
      if (!trimmed) return;
      if (legacyMode && !activeSlot) return;

      const effectiveScope = overrideScope ?? scope;
      if (!legacyMode && effectiveScope === "section" && !activeDocSection) {
        setError(
          toApiError({
            code: "ERR_DOC_SECTION_NOT_FOUND",
            message: "当前文稿尚未识别到章节，请切换为「全部文献」检索。",
            hint: "在文稿中添加章节标题或切换检索范围。",
          }),
        );
        return;
      }

      const seq = ++searchSeqRef.current;
      setSearching(true);
      setResult(null);
      setError(null);

      try {
        const clampedTopK = Math.max(1, Math.min(15, Number.isFinite(limit) ? limit : 5));
        let payload: SearchResult;
        if (legacyMode && activeSlot) {
          payload = await api.search({
            slot_id: activeSlot.slot_id,
            scope: "slot",
            query: trimmed,
            allowed_refs: activeSlot.allowed_refs.filter((key) => !excluded.includes(key)),
            top_k: clampedTopK,
          });
        } else if (effectiveScope === "section" && activeDocSection) {
          payload = await api.search({
            scope: "section",
            section_id: activeDocSection.section_id,
            query: trimmed,
            top_k: clampedTopK,
          });
        } else if (effectiveScope === "selected") {
          payload = await api.search({
            scope: "selected",
            section_id: activeDocSection?.section_id,
            allowed_refs: selectedRefs,
            query: trimmed,
            top_k: clampedTopK,
          });
        } else {
          payload = await api.search({
            scope: "workspace",
            section_id: activeDocSection?.section_id,
            query: trimmed,
            top_k: clampedTopK,
          });
        }
        if (!mountedRef.current || seq !== searchSeqRef.current) return;
        setResult(payload);
        setError(null);
      } catch (cause) {
        if (!mountedRef.current || seq !== searchSeqRef.current) return;
        setError(toApiError(cause));
      } finally {
        if (mountedRef.current && seq === searchSeqRef.current) {
          setSearching(false);
        }
      }
    },
    [
      query,
      legacyMode,
      activeSlot,
      scope,
      activeDocSection,
      limit,
      excluded,
      selectedRefs,
    ],
  );

  function resetScope() {
    ++searchSeqRef.current;
    setSearching(false);
    setResult(null);
    setError(null);
    lastSubmittedRef.current = null;
  }

  async function handleSubmit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    lastSubmittedRef.current = () => executeSearch();
    await executeSearch();
  }

  async function handleBuildIndex(forceRebuild = false) {
    if (indexBusy) return;
    const generation = workspaceGeneration.current;
    const current = () => mountedRef.current && generation === workspaceGeneration.current;
    const seqAtStart = searchSeqRef.current;
    setIndexBusy(true);
    setError(null);
    try {
      const started = await api.startIndex(forceRebuild);
      if (!current()) return;
      setIndexJob(started.job);

      const poll = async (jobId: string): Promise<void> => {
        const res = await api.job(jobId);
        if (!current()) return;
        setIndexJob(res.job);
        if (res.job.status === "queued" || res.job.status === "running") {
          await new Promise<void>((resolve) => {
            indexPollTimerRef.current = window.setTimeout(resolve, 250);
          });
          if (!current()) return;
          return poll(jobId);
        }
        setIndexBusy(false);
        await refreshStatus();
        if (!current()) return;
        onMaterialsChanged?.();
        if (
          res.job.status === "succeeded" &&
          lastSubmittedRef.current &&
          seqAtStart === searchSeqRef.current &&
          query.trim()
        ) {
          await lastSubmittedRef.current();
        }
      };

      await poll(started.job.job_id);
    } catch (cause) {
      if (!current()) return;
      setIndexBusy(false);
      setError(toApiError(cause));
    }
  }

  if (loading && !legacyMode && references.length === 0 && docSections.length === 0) {
    return <p role="status" className="text-sm text-muted">正在读取文献检索范围…</p>;
  }

  if (legacyMode && !activeSlot) {
    return <p className="text-sm text-muted">请先准备可读取的论文章节，再按章节检索文献。</p>;
  }

  const indexSnapshot = searchStatus?.index ?? null;
  const refTotal = references.length > 0 ? references.length : indexSnapshot?.references ?? 0;
  const pdfCount = references.length > 0
    ? references.filter((ref) => ref.page_count > 0).length
    : indexSnapshot?.references_with_pdf ?? 0;
  const noReferences = refTotal === 0;
  const noValidPdfs = refTotal > 0 && pdfCount === 0;
  const indexNeedsAction = Boolean(
    indexSnapshot &&
    indexSnapshot.state !== "ready" &&
    indexSnapshot.state !== "uninitialized" &&
    pdfCount > 0,
  );
  const canSubmit = legacyMode
    ? Boolean(query.trim() && activeSlot?.allowed_refs.some((key) => !excluded.includes(key)))
    : Boolean(query.trim() && (scope !== "selected" || selectedRefs.length > 0));

  function openHit(hit: SearchHit) {
    onOpenResult(hit.cite_key, hit.page_num, hit.snippet, hit.pdf_sha256);
  }

  return (
    <div className={compact ? "space-y-2.5" : "space-y-4"}>
      {/* 索引与文献库就绪状态条 */}
      {indexSnapshot ? (
        <div className="flex flex-wrap items-center justify-between gap-2 rounded-md border border-line bg-surface-raised px-3 py-2 text-xs">
          <div className="flex flex-wrap items-center gap-2">
            <Badge tone={indexBadgeTone(indexSnapshot.state)}>
              {INDEX_LABELS[indexSnapshot.state]}
            </Badge>
            <span className="text-muted">
              文献 {refTotal} · 有 PDF {pdfCount} · 已建切片 {indexSnapshot.chunks}
            </span>
          </div>
          {pdfCount > 0 ? (
            <Button
              type="button"
              variant={indexNeedsAction ? "primary" : "outline"}
              size="xs"
              disabled={indexBusy}
              onClick={() => void handleBuildIndex(indexSnapshot.state !== "empty")}
            >
              <RefreshCw className={indexBusy ? "h-3 w-3 animate-spin" : "h-3 w-3"} />
              {indexBusy
                ? "索引处理中…"
                : indexSnapshot.state === "ready"
                  ? "重建索引"
                  : indexSnapshot.state === "stale"
                    ? "同步更新索引"
                    : "立即建立索引"}
            </Button>
          ) : null}
        </div>
      ) : statusError ? (
        <p className="text-xs text-warn">索引状态读取失败：{statusError}</p>
      ) : null}

      {indexSnapshot?.status_reason && indexSnapshot.state !== "ready" ? (
        <p className="text-xs text-muted">{indexSnapshot.status_reason}</p>
      ) : null}

      {indexJob?.status === "failed" && indexJob.error ? (
        <ErrorBanner
          title="索引构建失败"
          code={indexJob.error.error_code}
          message={indexJob.error.message}
          hint={indexJob.error.hint}
        />
      ) : null}

      {indexJob?.status === "running" || indexJob?.status === "queued" ? (
        <p role="status" className="text-xs text-accent">
          正在建立本地文献索引，请稍候…
        </p>
      ) : null}

      {noReferences ? (
        <div className="rounded-md border border-dashed border-line bg-surface px-3 py-3 text-xs text-muted">
          资料库暂无已导入文献，请先导入参考文献与本地 PDF 后再进行全文检索。
        </div>
      ) : noValidPdfs ? (
        <div className="rounded-md border border-dashed border-warn-border bg-warn-soft px-3 py-3 text-xs text-warn">
          已导入 {refTotal} 条题录，但尚未关联有效本地 PDF，无法执行正文物理页检索。
        </div>
      ) : null}

      <form onSubmit={(event) => void handleSubmit(event)} className="space-y-3">
        <fieldset disabled={indexBusy} className="space-y-2.5">
          {legacyMode && activeSlot ? (
            <>
              <label className="block space-y-1 text-xs font-medium text-fg-soft">
                <span>限定章节点位</span>
                <Select
                  value={activeSlot.slot_id}
                  onChange={(event) => {
                    setSlotId(event.target.value);
                    setExcluded([]);
                    resetScope();
                    setError(null);
                  }}
                >
                  {sections.map((item, index) => (
                    <option key={item.slot_id} value={item.slot_id}>
                      {sectionTitle(item, index)}
                    </option>
                  ))}
                </Select>
              </label>
              <div className="flex flex-wrap gap-2 text-xs text-muted">
                {activeSlot.allowed_refs.length === 0
                  ? "当前点位暂无授权文献。"
                  : activeSlot.allowed_refs.map((key) => (
                      <label key={key} className="flex items-center gap-1">
                        <input
                          type="checkbox"
                          checked={!excluded.includes(key)}
                          onChange={(event) => {
                            setExcluded(
                              event.target.checked
                                ? excluded.filter((item) => item !== key)
                                : [...excluded, key],
                            );
                            resetScope();
                          }}
                        />
                        {key}
                      </label>
                    ))}
              </div>
            </>
          ) : (
            <>
              <div className="space-y-1.5">
                <span className="block text-xs font-medium text-fg-soft">检索范围</span>
                <div className="flex flex-wrap gap-1.5" role="group" aria-label="文献检索范围">
                  {(
                    [
                      { id: "workspace", label: `全部文献 (${refTotal})` },
                      { id: "section", label: "按章节上下文" },
                      { id: "selected", label: `指定文献 (${selectedRefs.length})` },
                    ] as const
                  ).map((item) => (
                    <Button
                      key={item.id}
                      type="button"
                      variant={scope === item.id ? "primary" : "outline"}
                      size="xs"
                      onClick={() => {
                        setScope(item.id);
                        resetScope();
                        setError(null);
                      }}
                    >
                      {item.label}
                    </Button>
                  ))}
                </div>
              </div>

              {scope === "section" ? (
                <label className="block space-y-1 text-xs font-medium text-fg-soft">
                  <span>选择目标章节（检索本节引用文献）</span>
                  {docSections.length > 0 ? (
                    <Select
                      value={activeDocSection?.section_id ?? ""}
                      onChange={(event) => {
                        setDocSectionId(event.target.value);
                        resetScope();
                        setError(null);
                      }}
                    >
                      {docSections.map((sec) => (
                        <option key={sec.section_id} value={sec.section_id}>
                          {sec.title}
                        </option>
                      ))}
                    </Select>
                  ) : (
                    <p className="text-xs text-muted">
                      当前文稿尚无已识别章节，可点击上方「全部文献」直接检索。
                    </p>
                  )}
                </label>
              ) : null}

              {scope === "selected" ? (
                <div className="max-h-32 space-y-1 overflow-y-auto rounded-md border border-line bg-surface p-2 text-xs">
                  {references.length === 0 ? (
                    <p className="text-muted">暂无可勾选的已导入文献。</p>
                  ) : (
                    references.map((ref) => {
                      const checked = selectedRefs.includes(ref.cite_key);
                      const hasPdf = ref.page_count > 0;
                      return (
                        <label
                          key={ref.cite_key}
                          className="flex cursor-pointer items-center justify-between gap-2 rounded px-1.5 py-1 hover:bg-surface-raised"
                        >
                          <span className="flex min-w-0 items-center gap-1.5">
                            <input
                              type="checkbox"
                              checked={checked}
                              onChange={(event) => {
                                setSelectedRefs((prev) =>
                                  event.target.checked
                                    ? [...prev, ref.cite_key]
                                    : prev.filter((item) => item !== ref.cite_key),
                                );
                                resetScope();
                              }}
                            />
                            <span className="truncate font-mono text-[11px] text-fg">
                              {ref.cite_key}
                            </span>
                            {ref.title ? (
                              <span className="truncate text-muted">{ref.title}</span>
                            ) : null}
                          </span>
                          <span className={hasPdf ? "shrink-0 text-[10px] text-muted" : "shrink-0 text-[10px] text-warn"}>
                            {hasPdf ? `${ref.page_count} 页` : "缺 PDF"}
                          </span>
                        </label>
                      );
                    })
                  )}
                </div>
              ) : null}
            </>
          )}

          <div className="flex flex-wrap items-end gap-2">
            <label
              className={
                compact
                  ? "w-full space-y-1 text-xs font-medium text-fg-soft"
                  : "min-w-[160px] flex-1 space-y-1 text-xs font-medium text-fg-soft"
              }
            >
              <span>检索关键词或论断语义</span>
              <Input
                type="search"
                required
                placeholder="输入关键词、指标或方法描述…"
                value={query}
                onChange={(event) => setQuery(event.target.value)}
              />
            </label>
            <label className="space-y-1 text-xs text-muted">
              <span className="block">条数</span>
              <Input
                type="number"
                className="w-16"
                min={1}
                max={15}
                required
                value={limit || ""}
                onChange={(event) => setLimit(Number(event.target.value))}
              />
            </label>
            <Button type="submit" size="sm" disabled={!canSubmit}>
              <Search className="h-3.5 w-3.5" />
              检索
            </Button>
          </div>
        </fieldset>
      </form>

      {searching ? (
        <p role="status" className="text-xs text-muted">
          正在执行全文与语义混合检索…
        </p>
      ) : null}

      {error ? (
        <div className="space-y-2">
          <ErrorBanner
            title="文献检索失败"
            code={error.code}
            message={error.message}
            hint={error.hint}
          />
          {indexErrorNeedsBuild(error.code) && pdfCount > 0 ? (
            <Button
              type="button"
              variant="primary"
              size="xs"
              disabled={indexBusy}
              onClick={() => void handleBuildIndex(error.code !== "ERR_INDEX_NOT_BUILT")}
            >
              立即建立/修复索引并重试
            </Button>
          ) : null}
        </div>
      ) : null}

      {result ? (
        <div className="space-y-2">
          {result.status_reason === "no_section_refs" ? (
            <div className="flex flex-wrap items-center justify-between gap-2 rounded-md border border-line bg-surface-raised px-3 py-2 text-xs text-muted">
              <span>当前所选章节尚未引用已导入文献，无法限定到本节范围。</span>
              <Button
                type="button"
                variant="outline"
                size="xs"
                onClick={() => {
                  setScope("workspace");
                  lastSubmittedRef.current = () => executeSearch("workspace");
                  void executeSearch("workspace");
                }}
              >
                切换为全部文献检索
              </Button>
            </div>
          ) : result.status_reason === "no_valid_pdf" ? (
            <p className="rounded-md border border-warn-border bg-warn-soft px-3 py-2 text-xs text-warn">
              当前范围内文献缺少可用本地 PDF（{result.missing_pdf_refs?.join(", ") || "未关联"}），请先关联 PDF 后重建索引。
            </p>
          ) : result.status_reason === "no_references" ? (
            <p className="text-xs text-muted">当前工作区暂无可检索文献。</p>
          ) : result.status_reason === "missing_selected_refs" ||
            result.status_reason === "no_selected_refs" ? (
            <p className="text-xs text-muted">当前选择的文献均不可用或已从资料库移除，请重新勾选。</p>
          ) : null}

          {result.status_reason === "index_stale" ? (
            <div className="flex flex-wrap items-center justify-between gap-2 rounded-md border border-warn-border bg-warn-soft px-3 py-2 text-xs text-warn">
              <span className="inline-flex items-center gap-1.5">
                <AlertCircle className="h-3.5 w-3.5" />
                部分新增、更新或已移除文献尚未同步索引，结果可能不完整。
              </span>
              <Button
                type="button"
                variant="outline"
                size="xs"
                disabled={indexBusy}
                onClick={() => void handleBuildIndex(true)}
              >
                同步更新索引
              </Button>
            </div>
          ) : null}

          {result.missing_pdf_refs &&
          result.missing_pdf_refs.length > 0 &&
          result.status_reason !== "no_valid_pdf" ? (
            <p className="text-[11px] text-muted">
              已跳过缺少 PDF 的文献：{result.missing_pdf_refs.join("、")}
            </p>
          ) : null}

          {result.hits.length === 0 &&
          result.status_reason !== "no_section_refs" &&
          result.status_reason !== "no_valid_pdf" &&
          result.status_reason !== "no_references" &&
          result.status_reason !== "no_selected_refs" &&
          result.status_reason !== "missing_selected_refs" ? (
            <p className="text-xs text-muted">没有找到与“{result.query}”匹配的文献片段。</p>
          ) : null}

          {result.hits.map((hit) => (
            <article
              key={hit.chunk_id}
              className="space-y-1.5 rounded-md border border-line bg-surface p-2.5"
            >
              <div className="flex flex-wrap items-center justify-between gap-1.5">
                <Button
                  type="button"
                  variant="outline"
                  size="xs"
                  onClick={() => openHit(hit)}
                >
                  <BookOpen className="h-3 w-3" />
                  {hit.cite_key} · 第 {hit.page_num} 页
                </Button>
                <div className="flex flex-wrap items-center gap-1 text-[10.5px] text-muted">
                  {hit.cited_in_section ? (
                    <Badge tone="accent">本节已引</Badge>
                  ) : null}
                  {hit.match_reason ? <span>{hit.match_reason}</span> : null}
                </div>
              </div>
              {hit.title ? (
                <p className="truncate text-[11px] font-medium text-fg-soft">
                  {hit.title}
                  {hit.year ? ` (${hit.year})` : ""}
                </p>
              ) : null}
              {hit.pdf_available === false ? (
                <p className="text-[11px] text-warn">
                  原 PDF 文件不可用，当前仅展示已缓存索引文本片段。
                </p>
              ) : null}
              <p className="whitespace-pre-wrap break-words text-xs leading-5 text-fg-soft">
                {hit.snippet}
              </p>
            </article>
          ))}
        </div>
      ) : null}
    </div>
  );
}
