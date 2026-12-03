import { useCallback, useEffect, useId, useState } from "react";
import type { ReactNode } from "react";
import { FileSpreadsheet, FileText, Sparkles } from "lucide-react";

import { api, toApiError, type ApiError } from "../api/client";
import type { AuditCards, AuditList, EvidenceCard } from "../api/types";
import { sanitizeWriterMessage } from "../lib/uiText";
import { Badge } from "./Badge";
import { ErrorBanner } from "./Feedback";
import { Button } from "./ui/button";
import { Select } from "./ui/select";
import { StatusDot, type StatusDotKind } from "./ui/status-dot";

const roundLabels = { in_progress: "核验中", passed: "已完成", failed: "需关注" } as const;
const statusMeta: Record<
  EvidenceCard["status"],
  { label: string; dot: StatusDotKind }
> = {
  green: { label: "已核验", dot: "verified" },
  yellow: { label: "待复核", dot: "risk" },
  red: { label: "不一致", dot: "mismatch" },
  orange: { label: "审稿风险", dot: "risk" },
};
const basisLabels: Record<EvidenceCard["basis_type"], string> = {
  literature: "引用溯源",
  artifact: "实验数据",
  synthesis: "审稿风险",
};

function Field({ label, children }: { label: string; children: ReactNode }) {
  return (
    <div className="space-y-1">
      <dt className="text-[11px] font-medium text-muted">{label}</dt>
      <dd className="whitespace-pre-wrap break-words text-xs leading-5 text-fg-soft">{children}</dd>
    </div>
  );
}

function PdfPagePreview({
  citeKey,
  page,
  onOpenPdfPreview,
}: {
  citeKey: string;
  page: number;
  onOpenPdfPreview?: (citeKey: string, page: number) => void;
}) {
  const [open, setOpen] = useState(false);
  const [busy, setBusy] = useState(false);
  const [imageUrl, setImageUrl] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);

  async function loadImage() {
    if (busy) return;
    setOpen(true);
    setBusy(true);
    setError(null);
    try {
      await api.renderPage(citeKey, page);
      setImageUrl(api.pageImage(citeKey, page));
    } catch (cause) {
      setError(toApiError(cause).message);
    } finally {
      setBusy(false);
    }
  }

  return (
    <div className="space-y-2 pt-1">
      <div className="flex flex-wrap items-center gap-1.5">
        <Button
          variant="soft"
          size="xs"
          disabled={busy}
          onClick={() => (open && imageUrl ? setOpen(false) : void loadImage())}
        >
          <FileText className="h-3.5 w-3.5" />
          {busy ? "正在加载原页…" : open && imageUrl ? "收起 PDF 原页" : `查看第 ${page} 页原图`}
        </Button>
        {onOpenPdfPreview ? (
          <Button
            variant="outline"
            size="xs"
            onClick={() => onOpenPdfPreview(citeKey, page)}
          >
            在 PDF 预览中打开
          </Button>
        ) : null}
      </div>
      {error ? <p className="text-xs text-error">{error}</p> : null}
      {open && imageUrl ? (
        <img
          src={imageUrl}
          alt={`${citeKey} 第 ${page} 页原图`}
          onError={() => setError("页面截图加载失败，请重试。")}
          className="w-full rounded-md border border-line bg-surface"
        />
      ) : null}
    </div>
  );
}

function EvidenceDetail({
  card,
  onUsePrompt,
  onOpenPdfPreview,
  onOpenAssetPreview,
}: {
  card: EvidenceCard;
  onUsePrompt?: (prompt: string) => void;
  onOpenPdfPreview?: (citeKey: string, page: number, excerpt: string, pdfSha256: string) => void;
  onOpenAssetPreview?: (assetId: string) => void;
}) {
  const quote = card.quote_match;
  const asset = card.artifact_ref;
  const synthesis = card.synthesis_target;
  const meta = statusMeta[card.status];

  return (
    <article className="space-y-3 rounded-md border border-line bg-surface p-3.5">
      <div className="flex items-center justify-between gap-2">
        <div className="flex items-center gap-2">
          <StatusDot kind={meta.dot} label={meta.label} />
          <h4 className="text-xs font-semibold text-fg">
            {basisLabels[card.basis_type]} · {meta.label}
          </h4>
        </div>
      </div>

      <dl className="space-y-2.5">
        <Field label="正文论断">{card.claim_text}</Field>
        <Field label={card.claim_judgment.supports_claim ? "核验结论 · 支持" : "核验结论 · 存疑"}>
          {sanitizeWriterMessage(card.claim_judgment.reasoning)}
        </Field>

        {quote ? (
          <>
            <Field label="文献与物理页">
              <span className="font-mono text-fg">{quote.cite_key}</span> · 第 {quote.physical_page} 页
              <PdfPagePreview
                citeKey={quote.cite_key}
                page={quote.physical_page}
                onOpenPdfPreview={(key, pg) =>
                  onOpenPdfPreview?.(key, pg, quote.matched_pdf_excerpt, quote.pdf_sha256)
                }
              />
            </Field>
            <Field label="原文摘录">
              <blockquote className="rounded-md border-l-2 border-accent/50 bg-surface-subtle px-3 py-2 font-paper text-xs leading-relaxed text-fg">
                {quote.matched_pdf_excerpt}
              </blockquote>
            </Field>
            <Field label="摘录与数值核对">
              {quote.verified ? "文本已命中" : "未命中"} · 相似度 {quote.match_score}
              {" · 数值 "}
              {quote.numeric_tokens_verified.join(", ") || "无"}
              {quote.soft_warnings.length ? (
                <span className="mt-1 block text-warn">{quote.soft_warnings.join("\n")}</span>
              ) : null}
            </Field>
          </>
        ) : null}

        {asset ? (
          <>
            <Field label="数据来源">
              <div className="flex flex-wrap items-center justify-between gap-2">
                <span>{asset.source_file} · {asset.metric_key}</span>
                {onOpenAssetPreview ? (
                  <Button
                    variant="outline"
                    size="xs"
                    onClick={() => onOpenAssetPreview(asset.asset_id)}
                  >
                    <FileSpreadsheet className="h-3.5 w-3.5 text-metric" />
                    查看 CSV 数据表
                  </Button>
                ) : null}
              </div>
            </Field>
            <Field label="正文声明值">{asset.claimed_value} {asset.claimed_unit}（{asset.claimed_stat_method}）</Field>
            <Field label="实验数据表值">{asset.manifest_value} {asset.manifest_unit}（{asset.manifest_stat_method}）</Field>
          </>
        ) : null}

        {synthesis ? (
          <>
            <Field label="论证风险">{synthesis.target_reasoning_step}</Field>
            <Field label="模拟审稿人质疑">{synthesis.reviewer_question}</Field>
            {synthesis.suggested_fix ? <Field label="修订建议">{synthesis.suggested_fix}</Field> : null}
            {onUsePrompt ? (
              <div className="pt-1">
                <Button
                  variant="soft"
                  size="xs"
                  onClick={() =>
                    onUsePrompt(
                      `针对审稿质疑「${synthesis.reviewer_question}」，建议修订：${synthesis.suggested_fix || synthesis.target_reasoning_step}`,
                    )
                  }
                >
                  <Sparkles className="h-3.5 w-3.5" />
                  一键转为修改指令
                </Button>
              </div>
            ) : null}
          </>
        ) : null}
      </dl>
    </article>
  );
}

function RoundDetails({
  sectionId,
  auditId,
  onRead,
  onUsePrompt,
  onOpenPdfPreview,
  onOpenAssetPreview,
}: {
  sectionId: string;
  auditId: string;
  onRead: (value: AuditCards) => void;
  onUsePrompt?: (prompt: string) => void;
  onOpenPdfPreview?: (citeKey: string, page: number, excerpt: string, pdfSha256: string) => void;
  onOpenAssetPreview?: (assetId: string) => void;
}) {
  const [result, setResult] = useState<AuditCards | null>(null);
  const [error, setError] = useState<ApiError | null>(null);
  const [selectedCardId, setSelectedCardId] = useState<string | null>(null);
  const [handoffStatus, setHandoffStatus] = useState("");
  const [handoffBusy, setHandoffBusy] = useState(false);

  useEffect(() => {
    let active = true;
    void api
      .auditCards(sectionId, auditId)
      .then((value) => {
        if (!active) return;
        onRead(value);
        setResult(value);
      })
      .catch((cause: unknown) => {
        if (active) setError(toApiError(cause));
      });
    return () => {
      active = false;
    };
  }, [sectionId, auditId, onRead]);

  if (error) return <ErrorBanner title="无法读取事实核验详情" code={error.code} message={error.message} />;
  if (!result) return <p role="status" className="text-xs text-muted">正在读取核验记录…</p>;

  const { audit, cards } = result;
  const selectedCard = cards.find((card) => card.card_id === selectedCardId) ?? cards[0];

  async function saveForPapilot(cardId: string) {
    setHandoffBusy(true);
    setHandoffStatus("");
    try {
      await api.savePapilotEvidence(sectionId, auditId, cardId);
      setHandoffStatus("已加入 Papilot 交接摘要。");
    } catch (cause) {
      setHandoffStatus(toApiError(cause).message);
    } finally {
      setHandoffBusy(false);
    }
  }

  return (
    <div className="space-y-3">
      <div className="rounded-md border border-line bg-surface p-3 text-xs">
        <div className="flex flex-wrap items-center gap-2">
          <Badge tone={audit.status === "passed" ? "ok" : audit.status === "failed" ? "error" : "muted"} showDot>
            {roundLabels[audit.status]}
          </Badge>
          {audit.stale ? <Badge tone="warn">正文已更新</Badge> : null}
          <span className="ml-auto text-muted">共 {audit.total_cards} 条</span>
        </div>

        <div className="mt-2.5 flex flex-wrap items-center gap-3 text-[11px] text-muted">
          <span className="inline-flex items-center gap-1.5">
            <StatusDot kind="verified" /> 已核验 {audit.green_count}
          </span>
          <span className="inline-flex items-center gap-1.5">
            <StatusDot kind="risk" /> 待复核/风险 {audit.yellow_count + audit.orange_count}
          </span>
          <span className="inline-flex items-center gap-1.5">
            <StatusDot kind="mismatch" /> 不一致 {audit.red_count}
          </span>
        </div>

        {audit.missing_citations?.length ? (
          <p className="mt-2 text-xs text-warn">待补充溯源：{audit.missing_citations.join("、")}</p>
        ) : null}
        {audit.failure_reasons?.length ? (
          <p className="mt-1 text-xs text-muted">
            {audit.failure_reasons.map(sanitizeWriterMessage).join("；")}
          </p>
        ) : null}
      </div>

      {selectedCard ? (
        <div className="space-y-2.5">
          <ul className="space-y-1.5">
            {cards.map((card) => {
              const meta = statusMeta[card.status];
              const active = selectedCard.card_id === card.card_id;
              return (
                <li key={card.card_id}>
                  <button
                    type="button"
                    aria-pressed={active}
                    onClick={() => {
                      setSelectedCardId(card.card_id);
                      setHandoffStatus("");
                    }}
                    className={`flex w-full cursor-pointer items-start gap-2 rounded-md border px-2.5 py-2 text-left transition-colors ${
                      active
                        ? "border-accent/40 bg-accent-soft text-fg"
                        : "border-line bg-surface text-fg-soft hover:bg-surface-subtle"
                    }`}
                  >
                    <StatusDot kind={meta.dot} className="mt-1.5" />
                    <div className="min-w-0 flex-1">
                      <div className="flex items-center justify-between gap-2 text-[11px]">
                        <span className="font-medium text-fg">{basisLabels[card.basis_type]}</span>
                        <span className="text-muted">{meta.label}</span>
                      </div>
                      <p className="mt-0.5 line-clamp-2 text-xs text-muted">{card.claim_text}</p>
                    </div>
                  </button>
                </li>
              );
            })}
          </ul>

          <EvidenceDetail
            key={selectedCard.card_id}
            card={selectedCard}
            onUsePrompt={onUsePrompt}
            onOpenPdfPreview={onOpenPdfPreview}
            onOpenAssetPreview={onOpenAssetPreview}
          />

          {window.paperflowWorkbench && selectedCard.quote_match?.verified ? (
            <div className="space-y-1">
              <Button
                variant="outline"
                size="xs"
                disabled={handoffBusy}
                onClick={() => void saveForPapilot(selectedCard.card_id)}
              >
                加入 Papilot 交接摘要
              </Button>
              {handoffStatus ? <p role="status" className="text-xs text-muted">{handoffStatus}</p> : null}
            </div>
          ) : null}
        </div>
      ) : (
        <p className="text-xs text-muted">本轮事实核验暂无批注条目。</p>
      )}
    </div>
  );
}

export function AuditPanel({
  slotId,
  onUsePrompt,
  onOpenPdfPreview,
  onOpenAssetPreview,
}: {
  slotId: string;
  onUsePrompt?: (prompt: string) => void;
  onOpenPdfPreview?: (citeKey: string, page: number, excerpt: string, pdfSha256: string) => void;
  onOpenAssetPreview?: (assetId: string) => void;
}) {
  const selectId = useId();
  const [refresh, setRefresh] = useState(0);
  const [history, setHistory] = useState<AuditList | null>(null);
  const [selected, setSelected] = useState<string | null>(null);
  const [error, setError] = useState<ApiError | null>(null);

  const syncRound = useCallback(({ audit, current_content_hash, body_error }: AuditCards) => {
    setHistory((previous) =>
      previous && {
        ...previous,
        current_content_hash,
        body_error,
        audits: previous.audits.map((round) =>
          round.audit_id === audit.audit_id
            ? audit
            : {
                ...round,
                stale: current_content_hash === null ? null : round.content_hash !== current_content_hash,
              },
        ),
      },
    );
  }, []);

  useEffect(() => {
    let active = true;
    void api
      .audits(slotId)
      .then((value) => {
        if (!active) return;
        setHistory(value);
        setSelected(
          (id) =>
            value.audits.find((round) => round.audit_id === id)?.audit_id ??
            value.audits.find((round) => round.stale === false)?.audit_id ??
            value.audits[0]?.audit_id ??
            null,
        );
      })
      .catch((cause: unknown) => {
        if (active) setError(toApiError(cause));
      });
    return () => {
      active = false;
    };
  }, [slotId, refresh]);

  return (
    <div className="space-y-3">
      <div className="flex items-center justify-between gap-2">
        <span className="text-xs font-semibold text-fg">当前章节核验记录</span>
        <Button
          variant="ghost"
          size="xs"
          onClick={() => {
            setHistory(null);
            setError(null);
            setRefresh((r) => r + 1);
          }}
        >
          刷新
        </Button>
      </div>

      {error ? <ErrorBanner title="无法读取核验记录" code={error.code} message={error.message} /> : null}
      {!history && !error ? <p role="status" className="text-xs text-muted">读取核验记录…</p> : null}
      {history?.audits.length === 0 ? (
        <p className="rounded-md border border-line bg-surface p-3 text-xs leading-5 text-muted">
          {history.body_error ? sanitizeWriterMessage(history.body_error) : "当前章节尚无事实核验记录。"}
        </p>
      ) : null}

      {history && selected ? (
        <>
          {history.audits.length > 1 ? (
            <label htmlFor={selectId} className="block space-y-1 text-xs">
              <span className="text-muted">核验记录版本</span>
              <Select
                id={selectId}
                value={selected}
                onChange={(event) => setSelected(event.target.value)}
                className="h-8 text-xs"
              >
                {history.audits.map((round, index) => (
                  <option key={round.audit_id} value={round.audit_id}>
                    第 {history.audits.length - index} 次 ·{" "}
                    {round.stale === false ? "当前正文" : round.stale === true ? "历史正文" : "待比对"} ·{" "}
                    {roundLabels[round.status]}
                  </option>
                ))}
              </Select>
            </label>
          ) : null}
          <RoundDetails
            key={selected}
            sectionId={slotId}
            auditId={selected}
            onRead={syncRound}
            onUsePrompt={onUsePrompt}
            onOpenPdfPreview={onOpenPdfPreview}
            onOpenAssetPreview={onOpenAssetPreview}
          />
        </>
      ) : null}
    </div>
  );
}
