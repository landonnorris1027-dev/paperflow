import { useEffect, useState } from "react";

import { api, toApiError, type ApiError } from "../../api/client";
import type { PapilotEvidenceItem } from "../../api/types";
import { ErrorBanner } from "../Feedback";
import { Button } from "../ui/button";
import { Textarea } from "../ui/textarea";

export function PapilotEvidence() {
  const [items, setItems] = useState<PapilotEvidenceItem[] | null>(null);
  const [error, setError] = useState<ApiError | null>(null);
  const [removing, setRemoving] = useState<string | null>(null);
  const [copyStatus, setCopyStatus] = useState("");

  useEffect(() => {
    let active = true;
    void api.papilotEvidence().then(({ items: selected }) => {
      if (active) setItems(selected);
    }).catch((cause: unknown) => {
      if (active) setError(toApiError(cause));
    });
    return () => { active = false; };
  }, []);

  async function remove(cardId: string) {
    setRemoving(cardId);
    setError(null);
    setCopyStatus("");
    try {
      await api.removePapilotEvidence(cardId);
      setItems((selected) => selected?.filter((item) => item.card_id !== cardId) ?? null);
    } catch (cause) {
      setError(toApiError(cause));
    } finally {
      setRemoving(null);
    }
  }

  const summary = items?.map((item) => [
    `[@${item.citation}] · 物理第 ${item.page} 页 · PDF SHA-256 ${item.pdf_sha256}`,
    `核验时正文版本 ${item.content_hash}`,
    `核对摘录：${item.excerpt}`,
    `草稿论断：${item.claim}`,
    `核验判断（${item.judgment.supports_claim ? "支持" : "不支持"}）：${item.judgment.reasoning}`,
  ].join("\n")).join("\n\n") ?? "";

  return (
    <section aria-label="Papilot 交接证据" className="space-y-2 border-t border-line pt-3 text-xs">
      <h3 className="font-semibold">Papilot 交接证据</h3>
      {error ? <ErrorBanner title="无法更新交接证据" code={error.code} message={error.message} hint={error.hint} /> : null}
      {items === null && !error ? <p role="status">正在读取交接证据…</p> : null}
      {items?.length === 0 ? <p className="text-muted">可从章节的证据溯源中选取要交接的摘录。</p> : null}
      {items?.length ? (
        <>
          <ul className="space-y-1">
            {items.map((item) => (
              <li key={item.card_id} className="flex items-center justify-between gap-2">
                <span className="break-all">{item.citation} · 第 {item.page} 页</span>
                <Button size="xs" disabled={removing !== null} onClick={() => void remove(item.card_id)}>移除</Button>
              </li>
            ))}
          </ul>
          <label className="block space-y-1">可粘贴到 Papilot 的摘要
            <Textarea rows={5} readOnly value={summary} />
          </label>
          <Button size="xs" onClick={async () => {
            try {
              await navigator.clipboard.writeText(summary);
              setCopyStatus("已复制");
            } catch {
              setCopyStatus("请选择上方摘要并复制。");
            }
          }}>复制摘要</Button>
          <span role="status" className="ml-2 text-muted">{copyStatus}</span>
        </>
      ) : null}
    </section>
  );
}
