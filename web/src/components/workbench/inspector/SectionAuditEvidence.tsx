import { useEffect, useState } from "react";
import { ShieldAlert, ShieldCheck } from "lucide-react";

import type {
  AuditAnnotation,
  AuditMetricCoverage,
  DocumentSection,
  ExperimentAsset,
  MetricVerificationDetail,
  MetricsTableSummary,
  SlotRow,
} from "../../../api/types";
import { auditStatusLabel, auditStatusToDotKind } from "../../../lib/auditHelpers";
import { sectionTitle } from "../../../lib/uiText";
import { AuditPanel } from "../../AuditPanel";
import { Button } from "../../ui/button";
import { StatusDot } from "../../ui/status-dot";
import type { EvidenceTarget, RightInspectorTab } from "./types";

function formatMetricNumber(value: number | null | undefined): string {
  if (value === null || value === undefined || Number.isNaN(value)) {
    return "未确定";
  }
  return String(value);
}

function MetricEvidenceDetailCard({
  metricRef,
  metricsTables,
  assets,
  onChangeEvidenceTarget,
}: {
  metricRef: MetricVerificationDetail;
  metricsTables: MetricsTableSummary[];
  assets: ExperimentAsset[];
  onChangeEvidenceTarget: (next: EvidenceTarget) => void;
}) {
  const bindingStatus =
    metricRef.binding_status ??
    (!metricRef.table_id || metricRef.table_id === "?" ? "ambiguous" : "legacy");
  const isAmbiguous =
    bindingStatus === "ambiguous" ||
    !metricRef.table_id ||
    metricRef.table_id === "?" ||
    metricRef.row_id === "?";

  const claimedUnit = metricRef.claimed_unit ?? "";
  const claimedMethod = metricRef.claimed_stat_method ?? "";
  const tableUnit = metricRef.table_unit ?? null;
  const tableMethod = metricRef.table_stat_method ?? null;
  const hasTableValue = metricRef.table_value !== null && metricRef.table_value !== undefined;

  const matchedTable = metricsTables.find((t) => t.table_id === metricRef.table_id);
  const matchedAsset = assets.find((a) => a.asset_id === metricRef.table_id);
  const friendlyTableName = matchedTable
    ? matchedTable.name !== metricRef.table_id
      ? `${matchedTable.name} (${metricRef.table_id})`
      : matchedTable.name
    : matchedAsset
      ? matchedAsset.description || matchedAsset.source_file
      : metricRef.table_id;

  const unitDiff = !isAmbiguous && tableUnit !== null && claimedUnit !== tableUnit;
  const methodDiff = !isAmbiguous && tableMethod !== null && claimedMethod !== tableMethod;

  if (isAmbiguous) {
    const candidateCount = metricRef.candidate_count ?? 0;
    return (
      <div className="space-y-1.5 rounded border border-accent-border bg-accent-soft/60 px-2.5 py-2 text-[11px] text-fg-body">
        <div className="flex flex-wrap items-center justify-between gap-1 font-medium text-accent">
          <span>
            需人工复核 · 无法唯一定位实验对象
            {candidateCount > 0 ? `（共 ${candidateCount} 个候选）` : ""}
          </span>
        </div>
        <div className="grid gap-1 text-[11px] text-fg-soft">
          <div>
            实验对象：<span className="font-medium text-fg">未确定</span> · 来源表/行：
            <span className="font-medium text-fg">未唯一定位</span>
          </div>
          <div>
            指标列：<span className="font-mono text-fg">{metricRef.metric_key}</span>
          </div>
          <div>
            正文声明：
            <span className="font-mono font-medium text-fg">
              {formatMetricNumber(metricRef.claimed_value)}
              {claimedUnit ? ` ${claimedUnit}` : ""}
            </span>
            {claimedMethod ? ` · 口径 ${claimedMethod}` : ""}
          </div>
          <div className="text-muted">已确认来源值：未确定（请补充实验对象或来源表名后再核对）</div>
        </div>
      </div>
    );
  }

  return (
    <div className="space-y-1.5 rounded bg-sidebar px-2.5 py-2 text-[11px] text-fg-body">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <span className="font-medium text-fg">
          实验对象：{metricRef.experiment || metricRef.row_id || "未命名"}
        </span>
        <span className="rounded bg-surface px-1.5 py-0.5 text-[10px] text-muted">
          {bindingStatus === "legacy" ? "历史记录（兼容）" : "已定位来源"}
        </span>
      </div>

      <div className="space-y-0.5 text-fg-soft">
        <div className="break-words">
          来源表：<span className="font-mono text-fg">{friendlyTableName}</span> · 列：
          <span className="font-mono text-fg">{metricRef.metric_key}</span>
        </div>
        <div className="break-all font-mono text-[10.5px] text-muted">
          行标识：{metricRef.row_id}
        </div>
      </div>

      <div className="grid gap-1 rounded border border-line bg-surface px-2 py-1.5 text-[11px]">
        <div>
          <span className="text-muted">正文声明：</span>
          <span className="font-mono font-medium text-fg">
            {formatMetricNumber(metricRef.claimed_value)}
            {claimedUnit ? ` ${claimedUnit}` : ""}
          </span>
          <span className="text-muted">
            {" "}
            · 口径 {claimedMethod || "未声明"}
          </span>
        </div>
        <div>
          <span className="text-muted">来源记录：</span>
          <span className="font-mono font-medium text-fg">
            {hasTableValue ? formatMetricNumber(metricRef.table_value) : "未确定"}
            {hasTableValue && tableUnit ? ` ${tableUnit}` : ""}
          </span>
          <span className="text-muted">
            {" "}
            · 口径 {tableMethod || "未声明"}
          </span>
        </div>
      </div>

      {unitDiff || methodDiff ? (
        <div className="flex flex-wrap gap-1.5 text-[10.5px] text-warn">
          {unitDiff ? (
            <span className="rounded border border-warn/30 bg-warn-soft px-1.5 py-0.5">
              单位差异：正文「{claimedUnit || "无"}」 vs 来源「{tableUnit || "无"}」
            </span>
          ) : null}
          {methodDiff ? (
            <span className="rounded border border-warn/30 bg-warn-soft px-1.5 py-0.5">
              统计口径差异：正文「{claimedMethod || "未声明"}」 vs 来源「{tableMethod || "未声明"}」
            </span>
          ) : null}
        </div>
      ) : null}

      <div className="flex justify-end">
        <button
          type="button"
          onClick={() => {
            const tid = metricRef.table_id;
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
    </div>
  );
}

export function SectionAuditEvidence({
  isV2Doc,
  selectedDocSection,
  auditAnnotations,
  auditMetricCoverage = null,
  metricsTables,
  assets,
  selectedSection,
  selectedIndex,
  onRunAudit,
  onChangeEvidenceTarget,
  onUsePrompt,
  onChangeTab,
  initialScopeAll = false,
  scopeSeq,
}: {
  isV2Doc: boolean;
  selectedDocSection: DocumentSection | null;
  auditAnnotations: AuditAnnotation[];
  auditMetricCoverage?: AuditMetricCoverage | null;
  metricsTables: MetricsTableSummary[];
  assets: ExperimentAsset[];
  selectedSection: SlotRow | null;
  selectedIndex: number;
  onRunAudit?: (mode: "fact_check" | "reviewer_attack", sectionId?: string | null) => Promise<void>;
  onChangeEvidenceTarget: (next: EvidenceTarget) => void;
  onUsePrompt: (prompt: string) => void;
  onChangeTab: (next: RightInspectorTab) => void;
  initialScopeAll?: boolean;
  scopeSeq?: number;
}) {
  const [auditScopeAll, setAuditScopeAll] = useState(initialScopeAll);

  useEffect(() => {
    if (scopeSeq === undefined) return;
    setAuditScopeAll(initialScopeAll);
  }, [scopeSeq, initialScopeAll]);

  if (isV2Doc) {
    const visibleAudits = auditAnnotations.filter(
      (item) =>
        auditScopeAll ||
        !selectedDocSection ||
        item.section_id === selectedDocSection.section_id,
    );

    return (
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

          {auditMetricCoverage && auditMetricCoverage.status !== "no_tables" ? (
            <div
              aria-label="实验数据核验覆盖情况"
              className={
                auditMetricCoverage.status === "zero_coverage"
                  ? "space-y-1.5 rounded-md border border-warn/40 bg-warn-soft p-2.5 text-xs text-warn"
                  : auditMetricCoverage.status === "partial"
                    ? "space-y-1.5 rounded-md border border-warn/30 bg-surface-raised p-2.5 text-xs text-fg"
                    : "space-y-1.5 rounded-md border border-line bg-surface-raised p-2.5 text-xs text-fg"
              }
            >
              <div className="flex flex-wrap items-center justify-between gap-2 font-medium">
                <span>
                  实验数据核验覆盖：
                  {auditMetricCoverage.numerator_compared}/{auditMetricCoverage.denominator_claims}
                  {" "}({Math.round(auditMetricCoverage.coverage_ratio * 100)}%)
                </span>
                <span className="text-[11px] text-muted">
                  已比对通过率：
                  {auditMetricCoverage.pass_rate === null
                    ? "暂无有效比对"
                    : `${Math.round(auditMetricCoverage.pass_rate * 100)}%`}
                </span>
              </div>
              <p className="text-[11px] leading-5 text-fg-soft">
                {auditMetricCoverage.summary_message}
              </p>
              {auditMetricCoverage.skipped_items.length > 0 ? (
                <ul className="space-y-1 border-t border-line/60 pt-1.5 text-[11px]">
                  {auditMetricCoverage.skipped_items.slice(0, 5).map((skip, idx) => (
                    <li
                      key={`${skip.table_id}:${skip.metric_key}:${idx}`}
                      className="flex flex-wrap items-center justify-between gap-1 text-fg-soft"
                    >
                      <span className="min-w-0 truncate">{skip.detail}</span>
                      <button
                        type="button"
                        onClick={() =>
                          onChangeEvidenceTarget({ kind: "metrics", tableId: skip.table_id })
                        }
                        className="shrink-0 cursor-pointer font-medium text-accent hover:underline"
                      >
                        补全元数据
                      </button>
                    </li>
                  ))}
                </ul>
              ) : null}
            </div>
          ) : null}

          {visibleAudits.length === 0 ? (
            auditMetricCoverage &&
            (auditMetricCoverage.status === "zero_coverage" ||
              auditMetricCoverage.skipped_missing_metadata_count > 0 ||
              auditMetricCoverage.skipped_invalid_value_count > 0 ||
              (auditMetricCoverage.tables_total > 0 && auditMetricCoverage.verifiable_cells === 0)) ? (
              <div className="space-y-2 rounded-md border border-dashed border-warn/40 bg-warn-soft p-3 text-xs leading-5 text-warn">
                <p>
                  {auditMetricCoverage.summary_message ||
                    "实验表尚缺单位或统计口径，当前尚未完成任何实验数值核验（0 覆盖）。"}
                </p>
                {metricsTables[0] ? (
                  <Button
                    type="button"
                    variant="outline"
                    size="xs"
                    onClick={() =>
                      onChangeEvidenceTarget({
                        kind: "metrics",
                        tableId: metricsTables[0].table_id,
                      })
                    }
                  >
                    前往实验数据表补全单位与口径
                  </Button>
                ) : null}
              </div>
            ) : (
              <p className="rounded-md border border-dashed border-line bg-sidebar p-3 text-xs leading-5 text-muted">
                暂未发现需要提示的引用、数值或审稿风险。保存文稿约 2 秒后将自动在后台更新核验，也可点击上方按钮立即核验。
              </p>
            )
          ) : (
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
                    <MetricEvidenceDetailCard
                      metricRef={item.metric_ref}
                      metricsTables={metricsTables}
                      assets={assets}
                      onChangeEvidenceTarget={onChangeEvidenceTarget}
                    />
                  ) : item.kind === "metric" ? (
                    <p className="rounded bg-sidebar px-2.5 py-1.5 text-[11px] text-muted">
                      实验数据详情暂缺（历史兼容记录），请以对应实验表核对。
                    </p>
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
          )}
        </section>
      </div>
    );
  }

  if (selectedSection) {
    return (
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
    );
  }

  return (
    <div className="rounded-md border border-dashed border-line bg-sidebar p-4 text-xs leading-6 text-muted">
      在左侧大纲或论文画布中点击任意章节，或直接点击上方「PDF 原页」「CSV 实验表」「论文图片」预览资料。
    </div>
  );
}
