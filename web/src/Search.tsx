import { useCallback, useEffect, useState } from "react";
import type { FormEvent } from "react";

import { api, toApiError, type ApiError } from "./api/client";
import type {
  IndexState, JobView, SearchResult, SearchStatus, SlotRow,
} from "./api/types";
import { Badge, type Tone } from "./components/Badge";
import { ErrorBanner } from "./components/Feedback";

const panel = "min-w-0 rounded-md border border-line bg-surface p-5";
const button = "rounded-sm border border-line-strong px-3 py-2 text-sm font-medium hover:bg-surface-raised disabled:cursor-not-allowed disabled:opacity-50";
const input = "w-full rounded-sm border border-line-strong bg-canvas px-3 py-2 text-sm";

const INDEX_LABELS: Record<IndexState, string> = {
  uninitialized: "工作区未初始化",
  empty: "尚无索引",
  stale: "切片配置已变化",
  incomplete: "向量索引不完整",
  model_mismatch: "模型或维度不匹配",
  ready: "索引可用",
};

function indexTone(state: IndexState): Tone {
  if (state === "ready") return "ok";
  if (state === "empty" || state === "stale") return "warn";
  if (state === "uninitialized") return "muted";
  return "error";
}

function jobTone(status: JobView["status"]): Tone {
  if (status === "succeeded") return "ok";
  if (status === "failed") return "error";
  if (status === "running") return "accent";
  return "warn";
}

function asNumber(value: unknown): number | null {
  return typeof value === "number" ? value : null;
}

function reportRows(result: Record<string, unknown> | null): Array<[string, number]> {
  if (!result) return [];
  const fields: Array<[string, string]> = [
    ["扫描页", "pages_processed"],
    ["切片写入", "chunks_written"],
    ["切片复用", "chunks_reused"],
    ["切片删除", "chunks_deleted"],
    ["向量写入", "vectors_written"],
    ["向量复用", "vectors_reused"],
  ];
  return fields.flatMap(([label, key]) => {
    const value = asNumber(result[key]);
    return value === null ? [] : [[label, value] as [string, number]];
  });
}

type Problem = { code: string; message: string; hint: string };

function SearchError({
  error,
  title,
}: {
  error: Problem | null;
  title: string;
}) {
  return error ? (
    <ErrorBanner title={title} code={error.code} message={error.message} hint={error.hint} />
  ) : null;
}

export default function Search() {
  const [status, setStatus] = useState<SearchStatus | null>(null);
  const [slots, setSlots] = useState<SlotRow[]>([]);
  const [outlineError, setOutlineError] = useState<Problem | null>(null);
  const [loadError, setLoadError] = useState<ApiError | null>(null);
  const [loading, setLoading] = useState(true);

  const [slotId, setSlotId] = useState("");
  const [selectedRefs, setSelectedRefs] = useState<string[]>([]);
  const [query, setQuery] = useState("");
  const [topK, setTopK] = useState("5");
  const [searching, setSearching] = useState(false);
  const [result, setResult] = useState<SearchResult | null>(null);
  const [searchError, setSearchError] = useState<ApiError | null>(null);

  const [job, setJob] = useState<JobView | null>(null);
  const [jobError, setJobError] = useState<ApiError | null>(null);
  const [indexError, setIndexError] = useState<ApiError | null>(null);

  const loadStatus = useCallback(async () => {
    try {
      setStatus(await api.searchStatus());
    } catch (cause) {
      setLoadError(toApiError(cause));
    }
  }, []);

  const load = useCallback(async () => {
    setLoading(true);
    setLoadError(null);
    setOutlineError(null);
    try {
      const [statusPayload, slotsPayload] = await Promise.all([
        api.searchStatus(),
        api.slots(),
      ]);
      setStatus(statusPayload);
      setSlots(slotsPayload.slots);
      const outline = slotsPayload.outline_error;
      setOutlineError(
        outline
          ? { code: outline.error_code, message: outline.message, hint: outline.hint }
          : null,
      );
    } catch (cause) {
      setLoadError(toApiError(cause));
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => {
    void load();
  }, [load]);

  useEffect(() => {
    if (!slotId && slots.length > 0) setSlotId(slots[0].slot_id);
  }, [slotId, slots]);

  useEffect(() => {
    if (!slotId) {
      setSelectedRefs([]);
      return;
    }
    const slot = slots.find((candidate) => candidate.slot_id === slotId);
    setSelectedRefs(slot ? [...slot.allowed_refs] : []);
    setResult(null);
    setSearchError(null);
  }, [slotId, slots]);

  const activeJob = job && (job.status === "queued" || job.status === "running");

  useEffect(() => {
    if (!job || !activeJob) return;
    let cancelled = false;
    let timer = 0;
    const tick = async () => {
      try {
        const payload = await api.job(job.job_id);
        if (cancelled) return;
        setJob(payload.job);
        if (payload.job.status === "succeeded" || payload.job.status === "failed") {
          await loadStatus();
        } else {
          timer = window.setTimeout(() => void tick(), 1000);
        }
      } catch (cause) {
        if (!cancelled) {
          setJobError(toApiError(cause));
          timer = window.setTimeout(() => void tick(), 2000);
        }
      }
    };
    timer = window.setTimeout(() => void tick(), 500);
    return () => {
      cancelled = true;
      window.clearTimeout(timer);
    };
  }, [activeJob, job, loadStatus]);

  async function startIndex() {
    if (activeJob) return;
    setIndexError(null);
    setJobError(null);
    try {
      const payload = await api.startIndex(false);
      setJob(payload.job);
      await loadStatus();
    } catch (cause) {
      setIndexError(toApiError(cause));
    }
  }

  async function submitSearch(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (searching) return;
    if (!slotId) {
      setSearchError(toApiError(new Error("请先选择槽位。")));
      return;
    }
    if (!query.trim()) {
      setSearchError(toApiError(new Error("请输入检索问题。")));
      return;
    }
    const numericTopK = Math.min(15, Math.max(1, Number.parseInt(topK, 10) || 5));
    setTopK(String(numericTopK));
    setSearching(true);
    setSearchError(null);
    setResult(null);
    try {
      setResult(await api.search({
        slot_id: slotId,
        query: query.trim(),
        allowed_refs: selectedRefs,
        top_k: numericTopK,
      }));
    } catch (cause) {
      setSearchError(toApiError(cause));
    } finally {
      setSearching(false);
    }
  }

  function toggleRef(key: string) {
    setSelectedRefs((current) => (
      current.includes(key) ? current.filter((item) => item !== key) : [...current, key]
    ));
  }

  const activeSlot = slots.find((slot) => slot.slot_id === slotId) ?? null;
  const index = status?.index ?? null;
  const report = job?.result ?? null;

  return (
    <div className="min-h-screen">
      <header className="border-b border-line bg-surface">
        <div className="mx-auto flex max-w-7xl flex-wrap items-center justify-between gap-4 px-6 py-6">
          <div>
            <p className="text-[11px] font-semibold tracking-[0.24em] text-accent">
              PAPERFLOW
            </p>
            <h1 className="mt-1 text-2xl font-semibold tracking-tight">索引与混合检索</h1>
            <p className="mt-1 text-xs text-muted">FTS5 + sqlite-vec · 槽位白名单内召回 · 零 Token 本地模型</p>
          </div>
          <nav aria-label="工作台导航" className="flex flex-wrap items-center gap-3">
            <a href="/" className="text-sm font-medium text-accent hover:underline">工作区</a>
            <a href="/library" className="text-sm font-medium text-accent hover:underline">文献库</a>
            <Badge tone={status?.offline ? "warn" : "muted"}>
              {status?.offline ? "离线模式" : "模型可联网"}
            </Badge>
          </nav>
        </div>
      </header>

      <main className="mx-auto max-w-7xl space-y-5 px-6 py-6">
        <SearchError error={loadError} title="检索状态读取失败" />
        {loadError ? (
          <button type="button" className={button} onClick={() => void load()}>重新读取</button>
        ) : null}
        <SearchError error={outlineError} title="outline 或槽位不可用" />

        <section className={panel} aria-labelledby="index-heading">
          <div className="flex flex-wrap items-start justify-between gap-3">
            <div>
              <h2 id="index-heading" className="text-sm font-semibold">索引作业</h2>
              <p className="mt-1 text-xs leading-5 text-muted">
                索引在本机解析页文本、切片并写入 FTS5 与 sqlite-vec。单 worker 串行执行，作业记录仅保留在本进程。
              </p>
            </div>
            <button
              type="button"
              className={button + " text-accent"}
              disabled={loading || Boolean(activeJob)}
              onClick={() => void startIndex()}
            >
              {activeJob ? "索引进行中…" : "启动 / 刷新索引"}
            </button>
          </div>
          <SearchError error={indexError} title="无法启动索引作业" />
          {index ? (
            <dl className="mt-4 grid grid-cols-2 gap-3 text-sm sm:grid-cols-4 lg:grid-cols-7">
              <div>
                <dt className="text-xs text-muted">索引状态</dt>
                <dd className="mt-1"><Badge tone={indexTone(index.state)}>{INDEX_LABELS[index.state]}</Badge></dd>
              </div>
              <div>
                <dt className="text-xs text-muted">模型</dt>
                <dd className="mt-1 break-all font-mono text-xs">{index.model_name ?? "—"}</dd>
              </div>
              <div>
                <dt className="text-xs text-muted">维度</dt>
                <dd className="mt-1 font-mono text-xs">{index.dimension ?? "—"}{index.table_dimension !== null && index.table_dimension !== index.dimension ? " / 表 " + index.table_dimension : ""}</dd>
              </div>
              <div>
                <dt className="text-xs text-muted">切片 / 向量</dt>
                <dd className="mt-1 font-mono text-xs">{index.chunks} / {index.vectors}</dd>
              </div>
              <div>
                <dt className="text-xs text-muted">页 / 文献</dt>
                <dd className="mt-1 font-mono text-xs">{index.pages} / {index.references}</dd>
              </div>
              <div>
                <dt className="text-xs text-muted">模型驻留</dt>
                <dd className="mt-1 text-xs">{status?.model_loaded ? "已加载" : "未加载"} · 空闲 {status?.idle_unload_seconds ?? 300}s 卸载</dd>
              </div>
              <div>
                <dt className="text-xs text-muted">更新时间</dt>
                <dd className="mt-1 break-all font-mono text-xs">{index.updated_at ?? "—"}</dd>
              </div>
            </dl>
          ) : <p className="mt-4 text-xs text-muted">读取中…</p>}
          {index && index.state !== "ready" ? (
            <p className="mt-3 text-xs leading-5 text-warn">
              当前索引尚不可检索。启动索引作业后，状态应变为“索引可用”。若模型或维度不匹配，作业会按当前模型重建向量。
            </p>
          ) : null}

          {job ? (
            <div className="mt-5 rounded-sm border border-line bg-canvas p-4" role="status">
              <div className="flex flex-wrap items-center gap-2">
                <Badge tone={jobTone(job.status)}>{job.status}</Badge>
                <span className="font-mono text-[11px] text-muted">{job.job_id}</span>
                <span className="text-xs text-muted">
                  {job.elapsed_seconds !== null ? job.elapsed_seconds + "s" : "等待中"}
                </span>
              </div>
              <SearchError error={jobError} title="作业状态读取失败" />
              {job.error ? (
                <ErrorBanner
                  title="索引作业失败"
                  code={job.error.error_code}
                  message={job.error.message}
                  hint={job.error.hint}
                />
              ) : null}
              {reportRows(report).length > 0 ? (
                <dl className="mt-3 grid grid-cols-3 gap-3 text-sm sm:grid-cols-6">
                  {reportRows(report).map(([label, value]) => (
                    <div key={label}>
                      <dt className="text-xs text-muted">{label}</dt>
                      <dd className="mt-1 font-mono">{value}</dd>
                    </div>
                  ))}
                </dl>
              ) : null}
              {job.logs.length > 0 ? (
                <details className="mt-3">
                  <summary className="cursor-pointer text-xs font-medium text-muted">作业日志（{job.logs.length}）</summary>
                  <ol className="mt-2 space-y-1 font-mono text-xs leading-5 text-fg/85">
                    {job.logs.map((line, index) => <li key={index}>{line}</li>)}
                  </ol>
                </details>
              ) : null}
            </div>
          ) : null}
        </section>

        <section className={panel} aria-labelledby="query-heading">
          <h2 id="query-heading" className="text-sm font-semibold">槽位白名单内检索</h2>
          <p className="mt-1 text-xs leading-5 text-muted">
            服务端从 outline 读取所选槽位的 allowed_refs。这里的勾选只能缩小范围，不能引入未授权文献。
          </p>
          {outlineError ? null : slots.length === 0 ? (
            <p className="mt-4 text-sm text-muted">outline 中没有可用槽位；请先在 prewrite/outline.yaml 声明槽位。</p>
          ) : (
            <form className="mt-4 space-y-4" onSubmit={(event) => void submitSearch(event)}>
              <div className="grid gap-3 sm:grid-cols-[minmax(0,2fr)_minmax(0,3fr)_8rem]">
                <label className="grid gap-1 text-xs">
                  槽位
                  <select
                    className={input + " font-mono"}
                    value={slotId}
                    disabled={searching || loading}
                    onChange={(event) => setSlotId(event.target.value)}
                  >
                    {slots.map((slot) => (
                      <option key={slot.slot_id} value={slot.slot_id}>
                        {slot.slot_id} · {slot.allowed_refs.length} 篇授权
                      </option>
                    ))}
                  </select>
                </label>
                <label className="grid gap-1 text-xs">
                  检索问题
                  <input
                    type="search"
                    className={input}
                    value={query}
                    disabled={searching || loading}
                    onChange={(event) => setQuery(event.target.value)}
                    placeholder="例如 composite temperature 或短时阵风被均值掩盖"
                    spellCheck={false}
                  />
                </label>
                <label className="grid gap-1 text-xs">
                  top_k（1–15）
                  <input
                    type="number"
                    min={1}
                    max={15}
                    className={input + " font-mono"}
                    value={topK}
                    disabled={searching || loading}
                    onChange={(event) => setTopK(event.target.value)}
                  />
                </label>
              </div>

              <fieldset className="min-w-0">
                <legend className="text-xs font-medium text-muted">缩小到白名单内的文献（可多选）</legend>
                {activeSlot && activeSlot.allowed_refs.length > 0 ? (
                  <div className="mt-2 flex flex-wrap gap-2">
                    {activeSlot.allowed_refs.map((key) => (
                      <label key={key} className="flex items-center gap-2 rounded-sm border border-line bg-canvas px-3 py-2 font-mono text-xs">
                        <input
                          type="checkbox"
                          checked={selectedRefs.includes(key)}
                          disabled={searching || loading}
                          onChange={() => toggleRef(key)}
                        />
                        {key}
                      </label>
                    ))}
                  </div>
                ) : (
                  <p className="mt-2 text-xs text-warn">该槽位白名单为空，检索会返回零条结果。</p>
                )}
              </fieldset>

              <div className="flex flex-wrap items-center gap-3">
                <button type="submit" className={button + " text-accent"} disabled={searching || loading || !slotId}>
                  {searching ? "检索中…" : "运行混合检索"}
                </button>
                <button
                  type="button"
                  className={button}
                  disabled={searching || loading}
                  onClick={() => { setResult(null); setSearchError(null); }}
                >
                  清空结果
                </button>
                {result ? (
                  <span className="text-xs text-muted">
                    向量候选 {result.vector_candidates} · FTS 候选 {result.fts_candidates}
                  </span>
                ) : null}
              </div>
            </form>
          )}
          <SearchError error={searchError} title="检索失败" />
        </section>

        {result ? (
          <section className={panel} aria-labelledby="hits-heading" aria-live="polite">
            <div className="flex flex-wrap items-start justify-between gap-3">
              <div>
                <h2 id="hits-heading" className="text-sm font-semibold">命中 {result.hits.length} 条</h2>
                <p className="mt-1 break-all text-xs text-muted">
                  槽位 {result.slot_id} · 实际应用白名单 {result.applied_whitelist.join(", ") || "（空）"}
                </p>
              </div>
              {result.ignored_allowed_refs.length > 0 ? (
                <Badge tone="warn">已忽略白名单外的键：{result.ignored_allowed_refs.join(", ")}</Badge>
              ) : null}
            </div>
            {result.hits.length === 0 ? (
              <p className="mt-4 text-sm text-muted">
                没有命中。确认索引已建立、查询词存在，或当前白名单允许该文献。
              </p>
            ) : (
              <ol className="mt-4 space-y-3">
                {result.hits.map((hit, index) => (
                  <li key={hit.chunk_id} className="rounded-sm border border-line bg-canvas p-4">
                    <div className="flex flex-wrap items-center gap-2">
                      <span className="font-mono text-xs text-muted">#{index + 1}</span>
                      <span className="font-mono text-sm font-semibold">{hit.cite_key}</span>
                      <Badge tone="accent">物理第 {hit.page_num} 页</Badge>
                      <a
                        href={"/library?cite_key=" + encodeURIComponent(hit.cite_key) + "&page=" + hit.page_num}
                        className="ml-auto rounded-sm border border-line-strong px-3 py-1.5 text-xs font-semibold text-accent hover:bg-surface-raised"
                      >
                        打开原页
                      </a>
                    </div>
                    <p className="mt-3 whitespace-pre-wrap break-words text-sm leading-6 text-fg/90">
                      {hit.snippet}
                    </p>
                    <dl className="mt-3 flex flex-wrap gap-x-5 gap-y-1 text-[11px] text-muted">
                      <div><dt className="inline">RRF </dt><dd className="inline font-mono">{hit.rrf_score.toFixed(4)}</dd></div>
                      <div><dt className="inline">向量排名 </dt><dd className="inline font-mono">{hit.vector_rank ?? "—"}</dd></div>
                      <div><dt className="inline">FTS 排名 </dt><dd className="inline font-mono">{hit.fts_rank ?? "—"}</dd></div>
                      {hit.section_hint ? <div><dt className="inline">章节 </dt><dd className="inline font-mono">{hit.section_hint}</dd></div> : null}
                    </dl>
                  </li>
                ))}
              </ol>
            )}
          </section>
        ) : null}

        <footer className="mt-12 border-t border-line pt-5 text-[11px] leading-5 text-muted">
          PaperFlow · 本地工作台 · 索引与检索不发送论文内容到外部服务
        </footer>
      </main>
    </div>
  );
}
