import { useCallback, useEffect, useRef, useState } from "react";
import type { FormEvent } from "react";

import { api, toApiError, type ApiError } from "./api/client";
import type { ImportReport, LibraryImport, ReferencePage, ReferenceSummary } from "./api/types";
import { ErrorBanner } from "./components/Feedback";

const panel = "min-w-0 rounded-md border border-line bg-surface p-5";
const button = "rounded-sm border border-line-strong px-3 py-2 text-sm font-medium hover:bg-surface-raised disabled:opacity-50";
const input = "w-full rounded-sm border border-line-strong bg-canvas px-3 py-2 text-sm";

function LibraryError({ error, title }: { error: ApiError | null; title: string }) {
  return error ? (
    <ErrorBanner title={title} code={error.code} message={error.message} hint={error.hint} />
  ) : null;
}

function ImportPanel({ onImported }: { onImported: () => Promise<void> }) {
  const [source, setSource] = useState<LibraryImport["source"]>("bbt");
  const [busy, setBusy] = useState(false);
  const [report, setReport] = useState<ImportReport | null>(null);
  const [error, setError] = useState<ApiError | null>(null);

  async function importSources(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (busy) return;
    const data = new FormData(event.currentTarget);
    const path = (name: string) => (data.get(name) as string | null)?.trim() || undefined;
    setBusy(true);
    setReport(null);
    setError(null);
    try {
      const result = await api.importReferences({
        source,
        library_path: path("library_path"),
        bib_path: path("bib_path"),
        pdf_dir: path("pdf_dir"),
      });
      setReport(result.report);
      await onImported();
    } catch (cause) {
      setError(toApiError(cause));
    } finally {
      setBusy(false);
    }
  }

  const counts = report ? [
    ["源条目", report.entries_seen], ["新增", report.imported], ["更新", report.updated],
    ["复用", report.reused], ["仅书目", report.metadata_only], ["缺 PDF", report.missing_pdf],
    ["解析页", report.parsed_pages], ["写入页", report.pages_written],
  ] as const : [];

  return (
    <details className={panel}>
      <summary className="cursor-pointer text-sm font-semibold">导入文献</summary>
      <p id="import-source-help" className="mt-3 text-xs leading-5 text-muted">
        路径相对于当前工作区，也可填写本机绝对路径。留空使用字段中显示的默认路径。
      </p>
      <form className="mt-4" onSubmit={(event) => void importSources(event)} aria-describedby="import-source-help">
        <fieldset disabled={busy} className="flex flex-wrap gap-4">
          <legend className="mb-2 text-xs font-medium text-muted">导入方式</legend>
          <label className="flex items-center gap-2 text-sm">
            <input type="radio" name="source" checked={source === "bbt"} onChange={() => setSource("bbt")} />
            Better BibTeX
          </label>
          <label className="flex items-center gap-2 text-sm">
            <input type="radio" name="source" checked={source === "dir"} onChange={() => setSource("dir")} />
            PDF 目录
          </label>
        </fieldset>
        <div className="mt-4 grid gap-3 sm:grid-cols-2">
          {source === "bbt" ? (
            <label key="bbt" className="grid gap-1 text-sm">
              BBT JSON 路径
              <input name="library_path" placeholder="refs/library.json" className={input} disabled={busy} spellCheck={false} />
            </label>
          ) : (
            <label key="dir" className="grid gap-1 text-sm">
              PDF 目录路径
              <input name="pdf_dir" placeholder="refs/pdfs" className={input} disabled={busy} spellCheck={false} />
            </label>
          )}
          <label className="grid gap-1 text-sm">
            BibTeX 路径
            <input name="bib_path" placeholder="refs/references.bib" className={input} disabled={busy} spellCheck={false} />
          </label>
        </div>
        <button type="submit" className={button + " mt-4 text-accent"} disabled={busy}>
          {busy ? "导入中…" : "开始导入"}
        </button>
      </form>
      <LibraryError error={error} title="文献导入失败" />
      <div role="status">
        {report ? (
          <section className="mt-4 rounded-sm border border-line bg-canvas p-4" aria-labelledby="import-report">
            <h2 id="import-report" className="text-sm font-semibold">导入报告</h2>
            <p className="mt-1 break-all font-mono text-xs text-muted">{report.source} · {report.source_path}</p>
            <dl className="mt-3 grid grid-cols-2 gap-3 text-sm sm:grid-cols-4 lg:grid-cols-8">
              {counts.map(([label, count]) => (
                <div key={label}>
                  <dt className="text-xs text-muted">{label}</dt>
                  <dd className="mt-1 font-mono">{count}</dd>
                </div>
              ))}
            </dl>
            {report.warnings.length > 0 ? (
              <ul className="mt-3 list-disc space-y-1 pl-5 text-xs text-warn">
                {report.warnings.map((warning, index) => <li key={index}>{warning}</li>)}
              </ul>
            ) : null}
          </section>
        ) : null}
      </div>
    </details>
  );
}

function PageReader({
  reference,
  initialPage,
}: {
  reference: ReferenceSummary;
  initialPage: number;
}) {
  const { cite_key: citeKey, page_count: count } = reference;
  const firstPage = Math.min(Math.max(1, initialPage), Math.max(1, count));
  const [number, setNumber] = useState(String(firstPage));
  const [page, setPage] = useState<ReferencePage | null>(null);
  const [reading, setReading] = useState(true);
  const [rendering, setRendering] = useState(false);
  const [image, setImage] = useState<string | null>(null);
  const [imageFailed, setImageFailed] = useState(false);
  const [error, setError] = useState<ApiError | null>(null);
  const readVersion = useRef(0);

  const read = useCallback(async (physicalPage: number) => {
    const version = ++readVersion.current;
    setNumber(String(physicalPage));
    setReading(true);
    setPage(null);
    setImage(null);
    setImageFailed(false);
    setError(null);
    try {
      const result = await api.referencePage(citeKey, physicalPage);
      if (version === readVersion.current) setPage(result);
    } catch (cause) {
      if (version === readVersion.current) setError(toApiError(cause));
    } finally {
      if (version === readVersion.current) setReading(false);
    }
  }, [citeKey]);

  useEffect(() => { void read(firstPage); }, [firstPage, read]);

  async function render() {
    if (!page || rendering) return;
    setRendering(true);
    setImage(null);
    setImageFailed(false);
    setError(null);
    try {
      await api.renderPage(citeKey, page.page_num);
      setImage(api.pageImage(citeKey, page.page_num));
    } catch (cause) {
      setError(toApiError(cause));
    } finally {
      setRendering(false);
    }
  }

  const busy = reading || rendering;
  return (
    <section className={panel} aria-labelledby="reader-heading">
      <h2 id="reader-heading" className="break-words text-lg font-semibold">{reference.title}</h2>
      <p className="mt-1 break-all font-mono text-xs text-muted">{citeKey}</p>
      <form onSubmit={(event) => { event.preventDefault(); void read(Number(number)); }} className="mt-4 flex flex-wrap items-end gap-2">
        <label className="grid gap-1 text-xs">
          物理页码（1–{count}）
          <input type="number" min={1} max={count} required value={number} disabled={busy} onChange={(event) => setNumber(event.target.value)} className={input + " max-w-28 font-mono"} />
        </label>
        <button type="submit" className={button} disabled={busy}>读取此页</button>
        <button type="button" className={button} disabled={busy || !page || page.page_num <= 1} onClick={() => { if (page) void read(page.page_num - 1); }}>上一页</button>
        <button type="button" className={button} disabled={busy || !page || page.page_num >= count} onClick={() => { if (page) void read(page.page_num + 1); }}>下一页</button>
      </form>
      <LibraryError error={error} title="文献页操作失败" />
      <p role="status" className="mt-3 text-xs text-muted">
        {reading ? "读取中…" : page ? "物理第 " + page.page_num + " 页 / 共 " + page.total_pages + " 页" : ""}
      </p>
      {page ? (
        <>
          <h3 className="mt-4 text-sm font-semibold">原页提取文本</h3>
          {page.raw_text ? (
            <pre className="mt-2 max-h-[26rem] overflow-auto whitespace-pre-wrap break-words rounded-sm bg-canvas p-4 font-mono text-xs leading-relaxed" tabIndex={0}>
              {page.raw_text}
            </pre>
          ) : <p className="mt-2 text-sm text-muted">此页没有提取到文本，可渲染页图查看。</p>}
          <button type="button" className={button + " mt-4 text-accent"} disabled={busy} onClick={() => void render()}>
            {rendering ? "渲染中…" : "渲染页图"}
          </button>
          {imageFailed ? <p role="alert" className="mt-3 text-sm text-error">页图加载失败，请重新渲染。</p> : null}
          {image && !imageFailed ? (
            <img src={image} onError={() => setImageFailed(true)} alt={citeKey + " 物理第 " + page.page_num + " 页原图"} className="mt-4 max-w-full rounded-sm border border-line" />
          ) : null}
        </>
      ) : null}
    </section>
  );
}

const initialParams = new URLSearchParams(window.location.search);
const initialCiteKey = initialParams.get("cite_key") ?? initialParams.get("ref");
const initialPage = Math.max(1, Number.parseInt(initialParams.get("page") ?? "1", 10) || 1);

export default function Library() {
  const [references, setReferences] = useState<ReferenceSummary[] | null>(null);
  const [filter, setFilter] = useState("");
  const [selected, setSelected] = useState<string | null>(initialCiteKey);
  const [error, setError] = useState<ApiError | null>(null);

  const load = useCallback(async () => {
    setError(null);
    try {
      const result = await api.references();
      setReferences(result.references);
    } catch (cause) {
      setError(toApiError(cause));
    }
  }, []);
  useEffect(() => { void load(); }, [load]);

  const visible = references?.filter((ref) => ref.cite_key.toLowerCase().includes(filter.trim().toLowerCase()));
  const active = visible?.find((ref) => ref.cite_key === selected && ref.page_count > 0);

  return (
    <div className="min-h-screen">
      <header className="border-b border-line bg-surface">
        <div className="mx-auto flex max-w-7xl flex-wrap items-center justify-between gap-4 px-6 py-6">
          <h1 className="text-2xl font-semibold tracking-tight">文献库</h1>
          <nav aria-label="工作台导航" className="flex flex-wrap gap-4">
            <a href="/" className="text-sm font-medium text-accent hover:underline">工作区</a>
            <a href="/search" className="text-sm font-medium text-accent hover:underline">检索</a>
          </nav>
        </div>
      </header>
      <main className="mx-auto max-w-7xl space-y-5 px-6 py-6">
        <ImportPanel onImported={async () => { setSelected(null); await load(); }} />
        <div className="grid items-start gap-5 lg:grid-cols-[minmax(0,2fr)_minmax(0,3fr)]">
          <section className={panel} aria-labelledby="reference-list">
            <h2 id="reference-list" className="text-sm font-semibold">已导入文献</h2>
            <search className="mt-3">
              <label className="grid gap-1 text-xs">
                按 cite_key 筛选
                <input type="search" className={input + " font-mono"} autoCapitalize="none" spellCheck={false} value={filter} onChange={(event) => setFilter(event.target.value)} />
              </label>
            </search>
            <LibraryError error={error} title="文献列表读取失败" />
            {error ? <button type="button" className={button + " mt-3"} onClick={() => void load()}>重新读取文献</button> : null}
            <p role="status" className="mt-3 text-xs text-muted">
              {visible ? visible.length + " 篇文献" : error ? "" : "读取中…"}
            </p>
            {visible?.length === 0 ? (
              <p className="mt-3 text-sm text-muted">{references?.length ? "没有匹配的文献键。" : "文献库为空，可从上方导入。"}</p>
            ) : null}
            <ul className="mt-3 space-y-2">
              {visible?.map((ref) => (
                <li key={ref.cite_key} className="rounded-sm border border-line bg-canvas p-3">
                  <p className="break-words text-sm font-medium">{ref.title}</p>
                  <p className="mt-1 break-all font-mono text-xs text-muted">
                    {ref.cite_key}{ref.year !== null ? " · " + ref.year : ""} · {ref.page_count ? ref.page_count + " 页" : "仅书目"}
                  </p>
                  {ref.page_count > 0 ? (
                    <button type="button" aria-label={"阅读 " + ref.cite_key} aria-pressed={ref.cite_key === active?.cite_key} className={button + " mt-3 text-accent"} onClick={() => setSelected(ref.cite_key)}>阅读原页</button>
                  ) : null}
                </li>
              ))}
            </ul>
          </section>
          {active ? (
            <PageReader reference={active} initialPage={initialPage} key={active.cite_key} />
          ) : (
            <p className={panel + " text-sm text-muted"}>
              {initialCiteKey && references
                ? "未找到可阅读的文献键 " + initialCiteKey + "，请从左侧选择一篇有 PDF 原页的文献。"
                : "选择一篇有 PDF 原页的文献开始阅读。"}
            </p>
          )}
        </div>
      </main>
    </div>
  );
}
