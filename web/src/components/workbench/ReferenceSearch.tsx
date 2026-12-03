import { useState } from "react";
import type { FormEvent } from "react";

import { api, toApiError, type ApiError } from "../../api/client";
import type { SearchResult, SlotRow } from "../../api/types";
import { sectionTitle } from "../../lib/uiText";
import { ErrorBanner } from "../Feedback";
import { Button } from "../ui/button";
import { Input } from "../ui/input";
import { Select } from "../ui/select";

export function ReferenceSearch({
  sections, loading, onOpenResult,
}: {
  sections: SlotRow[];
  loading: boolean;
  onOpenResult: (citeKey: string, page: number) => void;
}) {
  const [sectionId, setSectionId] = useState("");
  const [excluded, setExcluded] = useState<string[]>([]);
  const [query, setQuery] = useState("");
  const [limit, setLimit] = useState(5);
  const [result, setResult] = useState<SearchResult | null>(null);
  const [error, setError] = useState<ApiError | null>(null);
  const [searching, setSearching] = useState(false);
  const section = sections.find((item) => item.slot_id === sectionId) ?? sections[0];

  async function search(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (searching || !section || !query.trim()) return;
    setSearching(true);
    setResult(null);
    setError(null);
    try {
      setResult(await api.search({
        slot_id: section.slot_id,
        query: query.trim(),
        allowed_refs: section.allowed_refs.filter((key) => !excluded.includes(key)),
        top_k: limit,
      }));
    } catch (cause) {
      setError(toApiError(cause));
    } finally {
      setSearching(false);
    }
  }

  if (loading) return <p role="status" className="text-sm text-muted">正在读取检索范围…</p>;
  if (!section) return <p className="text-sm text-muted">请先准备可读取的论文章节，再按章节检索文献。</p>;

  return (
    <div className="space-y-4">
      <form onSubmit={(event) => void search(event)} className="space-y-3">
        <fieldset disabled={searching} className="space-y-3">
          <label className="block space-y-1 text-sm">检索范围
            <Select value={section.slot_id} onChange={(event) => {
              setSectionId(event.target.value);
              setExcluded([]);
              setResult(null);
              setError(null);
            }}>
              {sections.map((item, index) => (
                <option key={item.slot_id} value={item.slot_id}>{sectionTitle(item, index)}</option>
              ))}
            </Select>
          </label>
          <div className="flex flex-wrap gap-2 text-xs text-muted">
            {section.allowed_refs.length === 0 ? "本节暂无可检索文献。" : section.allowed_refs.map((key) => (
              <label key={key} className="flex items-center gap-1">
                <input type="checkbox" checked={!excluded.includes(key)} onChange={(event) => {
                  setExcluded(event.target.checked ? excluded.filter((item) => item !== key) : [...excluded, key]);
                  setResult(null);
                }} />
                {key}
              </label>
            ))}
          </div>
          <label className="block space-y-1 text-sm">搜索文献
            <Input type="search" required value={query} onChange={(event) => setQuery(event.target.value)} />
          </label>
          <label className="inline-flex items-center gap-2 text-xs text-muted">返回条数
            <Input type="number" className="w-20" min={1} max={15} required
              value={limit || ""} onChange={(event) => setLimit(Number(event.target.value))} />
          </label>
          <Button type="submit" className="ml-2" disabled={!section.allowed_refs.some((key) => !excluded.includes(key))}>检索</Button>
        </fieldset>
      </form>
      {searching ? <p role="status" className="text-sm text-muted">正在检索文献…</p> : null}
      {error ? <ErrorBanner title="文献检索失败" code={error.code} message={error.message} hint={error.hint} /> : null}
      {result?.hits.length === 0 ? <p className="text-sm text-muted">没有找到相关文献片段。</p> : null}
      {result?.hits.map((hit) => (
        <article key={hit.chunk_id} className="space-y-1 rounded-md border border-line p-3">
          <Button variant="outline" size="xs" onClick={() => onOpenResult(hit.cite_key, hit.page_num)}>
            {hit.cite_key} · 第 {hit.page_num} 页
          </Button>
          <p className="whitespace-pre-wrap break-words text-xs text-fg-soft">{hit.snippet}</p>
        </article>
      ))}
    </div>
  );
}
