import { useState } from "react";
import { ShieldAlert, ShieldCheck } from "lucide-react";

import type {
  AuditAnnotation,
  DocumentSection,
  ExperimentAsset,
  MetricsTableSummary,
  SlotRow,
} from "../../../api/types";
import { auditStatusLabel, auditStatusToDotKind } from "../../../lib/auditHelpers";
import { sectionTitle } from "../../../lib/uiText";
import { AuditPanel } from "../../AuditPanel";
import { Button } from "../../ui/button";
import { StatusDot } from "../../ui/status-dot";
import type { EvidenceTarget, RightInspectorTab } from "./types";

export function SectionAuditEvidence({
  isV2Doc,
  selectedDocSection,
  auditAnnotations,
  metricsTables,
  assets,
  selectedSection,
  selectedIndex,
  onRunAudit,
  onChangeEvidenceTarget,
  onUsePrompt,
  onChangeTab,
}: {
  isV2Doc: boolean;
  selectedDocSection: DocumentSection | null;
  auditAnnotations: AuditAnnotation[];
  metricsTables: MetricsTableSummary[];
  assets: ExperimentAsset[];
  selectedSection: SlotRow | null;
  selectedIndex: number;
  onRunAudit?: (mode: "fact_check" | "reviewer_attack", sectionId?: string | null) => Promise<void>;
  onChangeEvidenceTarget: (next: EvidenceTarget) => void;
  onUsePrompt: (prompt: string) => void;
  onChangeTab: (next: RightInspectorTab) => void;
}) {
  const [auditScopeAll, setAuditScopeAll] = useState(false);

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
          {visibleAudits.length === 0 ? (
            <p className="rounded-md border border-dashed border-line bg-sidebar p-3 text-xs leading-5 text-muted">
              暂未发现需要提示的引用、数值或审稿风险。保存文稿约 2 秒后将自动在后台更新核验，也可点击上方按钮立即核验。
            </p>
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
                    <div className="flex flex-wrap items-center justify-between gap-2 rounded bg-sidebar px-2 py-1.5 text-[11px]">
                      <span>
                        正文：{item.metric_ref.claimed_value}{" "}
                        {item.metric_ref.claimed_unit} · 记录：
                        {item.metric_ref.table_value ?? "—"}{" "}
                        {item.metric_ref.table_unit ?? ""}
                      </span>
                      <button
                        type="button"
                        onClick={() => {
                          const tid = item.metric_ref?.table_id ?? "";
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
