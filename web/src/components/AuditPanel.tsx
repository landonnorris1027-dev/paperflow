import { useCallback, useEffect, useId, useState } from "react";
import type { ReactNode } from "react";

import { api, toApiError, type ApiError } from "../api/client";
import type { AuditCards, AuditList, EvidenceCard } from "../api/types";
import { Badge } from "./Badge";
import { ErrorBanner } from "./Feedback";

const roundLabels = { in_progress: "进行中", passed: "已通过", failed: "未通过" };
const colors = [
  ["green", "绿", "ok"], ["yellow", "黄", "warn"],
  ["red", "红", "error"], ["orange", "橙", "orange"],
] as const;
const basisLabels = { literature: "文献", artifact: "资产", synthesis: "综合研判" };

function Field({ label, children }: { label: string; children: ReactNode }) {
  return (
    <div className="space-y-1">
      <dt className="text-xs text-muted">{label}</dt>
      <dd className="whitespace-pre-wrap break-words text-sm">{children}</dd>
    </div>
  );
}

function Evidence({ card }: { card: EvidenceCard }) {
  const quote = card.quote_match;
  const asset = card.artifact_ref;
  const synthesis = card.synthesis_target;
  return (
    <article className="rounded-md border border-line bg-surface p-4">
      <h4 className="text-sm font-semibold">选中证据 · {basisLabels[card.basis_type]}</h4>
      <dl className="mt-3 space-y-3">
        <Field label="申报论断">{card.claim_text}</Field>
        <Field label={card.claim_judgment.supports_claim ? "Agent 判断 · 支持" : "Agent 判断 · 不支持"}>
          {card.claim_judgment.reasoning}
        </Field>
        {quote ? (
          <>
            <Field label="PDF 定位">
              {quote.cite_key} · 物理第 {quote.physical_page} 页
              <a className="mt-1 block text-accent underline"
                href={"/library?" + new URLSearchParams({ cite_key: quote.cite_key, page: String(quote.physical_page) })}
                target="_blank" rel="noopener">在文献库查看当前页（新标签页）</a>
            </Field>
            <Field label="签发时的 PDF 命中原文">
              <blockquote className="rounded-r-md border-s-3 border-line-strong bg-sidebar p-3 font-paper text-base">{quote.matched_pdf_excerpt}</blockquote>
            </Field>
            <Field label="摘录校验">
              {quote.verified ? "已核对" : "未核对"} · 匹配分 {quote.match_score}
              {" · 数字 "}{quote.numeric_tokens_verified.join(", ") || "无"}
              {quote.soft_warnings.length ? <span className="block text-warn">{quote.soft_warnings.join("\n")}</span> : null}
            </Field>
          </>
        ) : null}
        {asset ? (
          <>
            <Field label="资产依据">{asset.asset_id} · {asset.metric_key}{"\n"}{asset.source_file}</Field>
            <Field label="申报指标">{asset.claimed_value} {asset.claimed_unit} · {asset.claimed_stat_method}</Field>
            <Field label="签发时的资产值">{asset.manifest_value} {asset.manifest_unit} · {asset.manifest_stat_method}</Field>
          </>
        ) : null}
        {synthesis ? (
          <>
            <Field label="综合研判风险">{synthesis.risk_type}</Field>
            <Field label="推理步骤">{synthesis.target_reasoning_step}</Field>
            <Field label="审阅问题">{synthesis.reviewer_question}</Field>
            {synthesis.suggested_fix ? <Field label="修订建议">{synthesis.suggested_fix}</Field> : null}
          </>
        ) : null}
      </dl>
      <details className="mt-4 border-t border-line pt-3">
        <summary className="cursor-pointer text-xs font-semibold text-accent">签发记录定位</summary>
        <dl className="mt-3 space-y-2">
          <Field label="卡片 ID"><code className="break-all text-xs">{card.card_id}</code></Field>
          {quote ? <Field label="签发时 PDF 指纹与命中偏移"><code className="break-all text-xs">{quote.pdf_sha256}</code>
            {"\n"}[{quote.raw_start}, {quote.raw_end})
          </Field> : null}
        </dl>
      </details>
    </article>
  );
}

function RoundDetails({ slotId, auditId, onRead }: {
  slotId: string; auditId: string; onRead: (value: AuditCards) => void;
}) {
  const [result, setResult] = useState<AuditCards | null>(null);
  const [error, setError] = useState<ApiError | null>(null);
  const [selectedCardId, setSelectedCardId] = useState<string | null>(null);
  const [handoffStatus, setHandoffStatus] = useState("");
  const [handoffBusy, setHandoffBusy] = useState(false);
  useEffect(() => {
    let active = true;
    void api.auditCards(slotId, auditId)
      .then((value) => {
        if (!active) return;
        onRead(value);
        setResult(value);
      })
      .catch((cause: unknown) => { if (active) setError(toApiError(cause)); });
    return () => { active = false; };
  }, [slotId, auditId, onRead]);
  if (error) return <ErrorBanner title="无法读取证据卡" code={error.code} message={error.message} />;
  if (!result) return <p role="status" className="text-sm text-muted">读取证据卡…</p>;
  const { audit, cards } = result;
  const selectedCard = cards.find((card) => card.card_id === selectedCardId) ?? cards[0];
  async function saveForPapilot(cardId: string) {
    setHandoffBusy(true); setHandoffStatus("");
    try {
      await api.savePapilotEvidence(slotId, auditId, cardId);
      setHandoffStatus("已加入 Papilot 交接摘要。");
    } catch (cause) { setHandoffStatus(toApiError(cause).message); }
    finally { setHandoffBusy(false); }
  }
  return (
    <>
      <section aria-label="核验轮次" className="space-y-3 rounded-sm border border-line p-3">
        <div className="flex flex-wrap gap-2">
          <Badge tone={audit.status === "passed" ? "ok" : audit.status === "failed" ? "error" : "muted"}>
            {roundLabels[audit.status]}
          </Badge>
          <Badge tone={audit.stale === false ? "accent" : "warn"}>
            {audit.stale === null ? "版本无法判定" : audit.stale ? "旧正文版本" : "当前正文版本"}
          </Badge>
          {colors.map(([status, label, tone]) => (
            <Badge key={status} tone={tone}>{label} {audit[`${status}_count`]}</Badge>
          ))}
          <Badge tone="muted">合计 {audit.total_cards}</Badge>
        </div>
        {audit.stale ? <p className="rounded-md border-s-3 border-caution bg-caution/10 p-3 text-sm text-caution">
          这轮核验对应旧正文，结论仅适用于该轮正文。
        </p> : null}
        <dl className="space-y-2 wrap-anywhere">
          {result.body_error ? <Field label="正文读取错误">{result.body_error}</Field> : null}
          {audit.missing_citations?.length ? <Field label="缺失引用">{audit.missing_citations.join(", ")}</Field> : null}
          {audit.unauthorized_citations?.length ? <Field label="越权引用">{audit.unauthorized_citations.join(", ")}</Field> : null}
          {audit.failure_reasons?.length ? <Field label="失败原因">{audit.failure_reasons.join("\n")}</Field> : null}
        </dl>
      </section>
      <section aria-label="证据卡" className="space-y-2">
        <h3 className="text-sm font-semibold">证据卡</h3>
        {selectedCard ? (
          <>
            <ul className="grid grid-cols-2 gap-2">
              {cards.map((card) => {
                const [, label, tone] = colors.find(([status]) => status === card.status) ?? colors[0];
                return <li key={card.card_id} className="min-w-0">
                  <button type="button" aria-pressed={selectedCard.card_id === card.card_id}
                    className="block w-full rounded-md border border-line bg-surface p-2 text-left text-sm wrap-anywhere hover:bg-surface-raised aria-pressed:border-s-3 aria-pressed:border-line-strong aria-pressed:bg-surface-raised"
                    onClick={() => { setSelectedCardId(card.card_id); setHandoffStatus(""); }}>
                    <Badge tone={tone}>{label}</Badge> {basisLabels[card.basis_type]}{card.error_category === "none" ? "" : " · " + card.error_category}
                    <span className="mt-1 block truncate text-xs text-muted">{card.claim_text}</span>
                  </button>
                </li>;
              })}
            </ul>
            <Evidence key={selectedCard.card_id} card={selectedCard} />
            {window.paperflowWorkbench && selectedCard.quote_match?.verified && (
              <>
                <button type="button" className="rounded-sm border border-line px-3 py-1.5 text-xs"
                  disabled={handoffBusy} onClick={() => void saveForPapilot(selectedCard.card_id)}>
                  加入 Papilot 交接摘要
                </button>
                <p role="status" className="text-xs text-muted">{handoffStatus}</p>
              </>
            )}
          </>
        ) : <p className="text-sm text-muted">本轮次暂无证据卡。</p>}
      </section>
      <details className="border-t border-line pt-3">
        <summary className="cursor-pointer text-sm text-accent">轮次正文版本</summary>
        <dl className="mt-3 space-y-2">
          <Field label="当前正文 SHA-256"><code className="break-all text-xs">{result.current_content_hash ?? "不可用"}</code></Field>
          <Field label="该轮次正文 SHA-256"><code className="break-all text-xs">{audit.content_hash}</code></Field>
        </dl>
      </details>
    </>
  );
}

export function AuditPanel({ slotId }: { slotId: string }) {
  const selectId = useId();
  const [refresh, setRefresh] = useState(0);
  const [history, setHistory] = useState<AuditList | null>(null);
  const [selected, setSelected] = useState<string | null>(null);
  const [error, setError] = useState<ApiError | null>(null);
  const syncRound = useCallback(({ audit, current_content_hash, body_error }: AuditCards) => {
    setHistory((previous) => previous && {
      ...previous,
      current_content_hash,
      body_error,
      audits: previous.audits.map((round) => round.audit_id === audit.audit_id ? audit : {
        ...round,
        stale: current_content_hash === null ? null : round.content_hash !== current_content_hash,
      }),
    });
  }, []);
  useEffect(() => {
    let active = true;
    void api.audits(slotId).then((value) => {
      if (!active) return;
      setHistory(value);
      setSelected((id) => value.audits.find((round) => round.audit_id === id)?.audit_id
        ?? value.audits.find((round) => round.stale === false)?.audit_id
        ?? value.audits[0]?.audit_id ?? null);
    }).catch((cause: unknown) => { if (active) setError(toApiError(cause)); });
    return () => { active = false; };
  }, [slotId, refresh]);
  return (
    <div className="space-y-4 px-5 py-6">
      <h3 className="border-b border-line pb-3 text-lg font-semibold">证据核验</h3>
      <div className="flex flex-wrap items-end justify-between gap-2">
        <label htmlFor={selectId} className="text-sm font-semibold">核验轮次</label>
        <button type="button" className="rounded-sm border border-line px-3 py-1.5 text-xs"
          onClick={() => { setHistory(null); setError(null); setRefresh(refresh + 1); }}>
          重新读取核验记录
        </button>
      </div>
      {error ? <ErrorBanner title="无法读取核验记录" code={error.code} message={error.message} /> : null}
      {!history && !error ? <p role="status" className="text-sm text-muted">读取核验记录…</p> : null}
      {history?.audits.length === 0 ? (
        <p className="text-sm text-muted">{history.body_error ?? "这个槽位暂无核验记录。"}</p>
      ) : null}
      {history && selected ? (
        <>
          <select id={selectId} value={selected} onChange={(event) => setSelected(event.target.value)}
            className="w-full rounded-sm border border-line bg-surface px-2 py-2 font-mono text-xs">
            {history.audits.map((round) => (
              <option key={round.audit_id} value={round.audit_id}>
                {round.stale === true ? "旧版本" : round.stale === false ? "当前版本" : "版本未知"}
                {" · "}{roundLabels[round.status]}{" · "}{round.content_hash.slice(0, 12)}
              </option>
            ))}
          </select>
          <RoundDetails key={selected} slotId={slotId} auditId={selected} onRead={syncRound} />
        </>
      ) : null}
    </div>
  );
}
