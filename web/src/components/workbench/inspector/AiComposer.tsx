import type { Dispatch, FormEvent, SetStateAction } from "react";
import { ArrowUp, Paperclip } from "lucide-react";

import type {
  AgentOptionsResponse,
  AgentRunnerKind,
  AgentRunnerOption,
  AgentSkill,
  DocumentSection,
  ExperimentAsset,
  FigureRecord,
  MetricsTableSummary,
  RebuttalItem,
  RebuttalRound,
  ReferenceSummary,
} from "../../../api/types";
import { isRunnerAvailable, runnerAvailabilityTag } from "../../../lib/agentConfig";
import { getDynamicFigureNumber } from "../../../lib/editorFigures";
import { cn } from "../../../lib/utils";
import { Button } from "../../ui/button";
import { Select } from "../../ui/select";
import { Textarea } from "../../ui/textarea";
import type { EditorSelectionInfo } from "../TiptapDocumentEditor";
import { CORE_SKILL_MENU_ITEMS, RUNNER_DISPLAY_LABELS } from "./types";

export function AiComposer({
  composerText,
  setComposerText,
  scopeKind,
  setScopeKind,
  selectedSkill,
  setSelectedSkill,
  skillsMenuOpen,
  setSkillsMenuOpen,
  attachMenuOpen,
  setAttachMenuOpen,
  refChips,
  setRefChips,
  metricChips,
  setMetricChips,
  figChips,
  setFigChips,
  composerRunner,
  setComposerRunner,
  composerModel,
  setComposerModel,
  rebuttalRounds = [],
  rebuttalItems = [],
  rebuttalMode = "item",
  setRebuttalMode,
  rebuttalRoundId = "",
  setRebuttalRoundId,
  rebuttalItemId = "",
  setRebuttalItemId,
  rebuttalLoading = false,
  submitting,
  readOnly = false,
  runnerOptions,
  agentOptions,
  hasFigureForDescribe,
  selectedFigureForDescribe,
  selectedDocSection,
  editorSelection,
  figures,
  metricsTables,
  references,
  assets,
  onSubmit,
  onOpenSettings,
}: {
  composerText: string;
  setComposerText: (text: string) => void;
  scopeKind: "section" | "selection" | "full";
  setScopeKind: (next: "section" | "selection" | "full") => void;
  selectedSkill: AgentSkill;
  setSelectedSkill: (skill: AgentSkill) => void;
  skillsMenuOpen: boolean;
  setSkillsMenuOpen: Dispatch<SetStateAction<boolean>>;
  attachMenuOpen: boolean;
  setAttachMenuOpen: Dispatch<SetStateAction<boolean>>;
  refChips: string[];
  setRefChips: Dispatch<SetStateAction<string[]>>;
  metricChips: string[];
  setMetricChips: Dispatch<SetStateAction<string[]>>;
  figChips: string[];
  setFigChips: Dispatch<SetStateAction<string[]>>;
  composerRunner: AgentRunnerKind;
  setComposerRunner: (runner: AgentRunnerKind) => void;
  composerModel: string;
  setComposerModel: (model: string) => void;
  rebuttalRounds?: RebuttalRound[];
  rebuttalItems?: RebuttalItem[];
  rebuttalMode?: "item" | "standalone";
  setRebuttalMode?: (mode: "item" | "standalone") => void;
  rebuttalRoundId?: string;
  setRebuttalRoundId?: (roundId: string) => void;
  rebuttalItemId?: string;
  setRebuttalItemId?: (itemId: string) => void;
  rebuttalLoading?: boolean;
  submitting: boolean;
  readOnly?: boolean;
  runnerOptions: AgentRunnerOption[];
  agentOptions: AgentOptionsResponse | null;
  hasFigureForDescribe: boolean;
  selectedFigureForDescribe: FigureRecord | null;
  selectedDocSection: DocumentSection | null;
  editorSelection: EditorSelectionInfo | null;
  figures: FigureRecord[];
  metricsTables: MetricsTableSummary[];
  references: ReferenceSummary[];
  assets: ExperimentAsset[];
  onSubmit: (event?: FormEvent<HTMLFormElement>) => Promise<void>;
  onOpenSettings: () => void;
}) {
  const activeRunnerOpt = runnerOptions.find((r) => r.runner === composerRunner) ?? null;
  const runnerUnavailable = Boolean(activeRunnerOpt && !isRunnerAvailable(activeRunnerOpt));
  const activeImageStatus = activeRunnerOpt?.capabilities?.image ?? "metadata_only";
  const imageCapableRunners = runnerOptions.filter(
    (r) =>
      r.available !== false &&
      (r.capabilities?.image === "supported_input" ||
        r.capabilities?.image === "supported_readonly_tool"),
  );
  const effectiveRebuttalSkill =
    selectedSkill === "rebuttal-draft" ||
    composerText.trimStart().toLowerCase().startsWith("/rebuttal-draft");
  const missingRebuttalItem =
    effectiveRebuttalSkill &&
    rebuttalMode === "item" &&
    (!rebuttalRoundId || !rebuttalItemId);
  const submitDisabled =
    readOnly ||
    runnerUnavailable ||
    submitting ||
    missingRebuttalItem ||
    (selectedSkill === "custom" && !composerText.trim());

  return (
    <div className="relative shrink-0 border-t border-line bg-surface px-3 pt-2.5 pb-3">
      {skillsMenuOpen ? (
        <div
          role="menu"
          aria-label="AI 写作技能菜单"
          className="absolute right-3 bottom-full left-3 z-30 mb-1 max-h-64 overflow-y-auto rounded-[9px] border border-line-strong bg-surface p-1.5 shadow-lg"
        >
          {CORE_SKILL_MENU_ITEMS.filter((item) => {
            if (item.needsFigure && !hasFigureForDescribe && figures.length === 0) {
              return false;
            }
            if (composerText.startsWith("/") && !composerText.includes(" ")) {
              return item.command.startsWith(composerText.toLowerCase());
            }
            return true;
          }).map((item) => (
            <button
              key={item.command}
              type="button"
              role="menuitem"
              onClick={() => {
                setSelectedSkill(item.skill);
                if (item.command === "/describe-figure") {
                  const targetFig =
                    figChips[0] ??
                    selectedFigureForDescribe?.fig_key ??
                    figures[0]?.fig_key ??
                    null;
                  if (targetFig && !figChips.includes(targetFig)) {
                    setFigChips((prev) => [...prev, targetFig]);
                  }
                  const figNum = targetFig
                    ? getDynamicFigureNumber(figures, targetFig)
                    : null;
                  setComposerText(
                    targetFig
                      ? `/describe-figure 结合 ${figNum ? `Fig. ${figNum} ` : ""}(${targetFig}) 撰写图表分析段落`
                      : "/describe-figure ",
                  );
                } else {
                  const existingBody = composerText.replace(/^\/[a-z-]*\s*/i, "").trim();
                  setComposerText(
                    existingBody ? `${item.command} ${existingBody}` : `${item.command} `,
                  );
                }
                setSkillsMenuOpen(false);
              }}
              className="flex w-full cursor-pointer items-baseline justify-between gap-2 rounded-[6px] px-2.5 py-1.5 text-left hover:bg-accent-soft"
            >
              <span className="font-mono text-xs font-semibold text-accent">
                {item.command}
              </span>
              <span className="text-[11px] text-muted">{item.desc}</span>
            </button>
          ))}
        </div>
      ) : null}

      {attachMenuOpen ? (
        <div
          role="menu"
          aria-label="附加参考资料菜单"
          className="absolute right-3 bottom-full left-3 z-30 mb-1 max-h-56 overflow-y-auto rounded-[9px] border border-line-strong bg-surface p-2 shadow-lg"
        >
          <div className="mb-1 text-[11px] font-semibold text-muted">
            附加参考文献、论文插图或实验数据表 (@)
          </div>
          {references.length === 0 &&
          figures.length === 0 &&
          metricsTables.length === 0 &&
          assets.length === 0 ? (
            <p className="text-[11px] text-muted">暂无可附加资料，可在左栏导入文献、插图或实验表。</p>
          ) : (
            <div className="space-y-1">
              {figures.map((fig, idx) => {
                const checked = figChips.includes(fig.fig_key);
                const figNum = getDynamicFigureNumber(figures, fig.fig_key) ?? idx + 1;
                return (
                  <button
                    key={fig.fig_key}
                    type="button"
                    onClick={() =>
                      setFigChips((prev) =>
                        checked
                          ? prev.filter((k) => k !== fig.fig_key)
                          : [...prev, fig.fig_key],
                      )
                    }
                    className={cn(
                      "flex w-full cursor-pointer items-center justify-between gap-2 rounded px-2 py-1 text-left text-xs",
                      checked ? "bg-accent-soft text-accent" : "hover:bg-hover-subtle",
                    )}
                  >
                    <span className="truncate">
                      @{fig.fig_key} · Fig. {figNum}
                      {fig.caption ? ` (${fig.caption})` : ""}
                    </span>
                    <span className="shrink-0 text-[10.5px]">
                      {checked ? "已附加" : "附加"}
                    </span>
                  </button>
                );
              })}
              {metricsTables.map((table) => {
                const checked = metricChips.includes(table.table_id);
                return (
                  <button
                    key={table.table_id}
                    type="button"
                    onClick={() =>
                      setMetricChips((prev) =>
                        checked
                          ? prev.filter((k) => k !== table.table_id)
                          : [...prev, table.table_id],
                      )
                    }
                    className={cn(
                      "flex w-full cursor-pointer items-center justify-between gap-2 rounded px-2 py-1 text-left text-xs",
                      checked ? "bg-accent-soft text-accent" : "hover:bg-hover-subtle",
                    )}
                  >
                    <span className="truncate">
                      @{table.table_id} · {table.name}
                    </span>
                    <span className="shrink-0 text-[10.5px]">
                      {checked ? "已附加" : "附加"}
                    </span>
                  </button>
                );
              })}
              {references.map((ref) => {
                const checked = refChips.includes(ref.cite_key);
                return (
                  <button
                    key={ref.cite_key}
                    type="button"
                    onClick={() =>
                      setRefChips((prev) =>
                        checked
                          ? prev.filter((k) => k !== ref.cite_key)
                          : [...prev, ref.cite_key],
                      )
                    }
                    className={cn(
                      "flex w-full cursor-pointer items-center justify-between gap-2 rounded px-2 py-1 text-left text-xs",
                      checked ? "bg-accent-soft text-accent" : "hover:bg-hover-subtle",
                    )}
                  >
                    <span className="truncate">@{ref.cite_key}</span>
                    <span className="shrink-0 text-[10.5px]">
                      {checked ? "已附加" : "附加"}
                    </span>
                  </button>
                );
              })}
              {metricsTables.length === 0
                ? assets.map((asset) => {
                    const checked = metricChips.includes(asset.asset_id);
                    return (
                      <button
                        key={asset.asset_id}
                        type="button"
                        onClick={() =>
                          setMetricChips((prev) =>
                            checked
                              ? prev.filter((k) => k !== asset.asset_id)
                              : [...prev, asset.asset_id],
                          )
                        }
                        className={cn(
                          "flex w-full cursor-pointer items-center justify-between gap-2 rounded px-2 py-1 text-left text-xs",
                          checked ? "bg-accent-soft text-accent" : "hover:bg-hover-subtle",
                        )}
                      >
                        <span className="truncate">{asset.source_file}</span>
                        <span className="shrink-0 text-[10.5px]">
                          {checked ? "已附加" : "附加"}
                        </span>
                      </button>
                    );
                  })
                : null}
            </div>
          )}
        </div>
      ) : null}

      <form
        onSubmit={(event) => void onSubmit(event)}
        className="rounded-[10px] border border-line-strong bg-surface px-2.5 pt-2 pb-2 focus-within:border-accent"
      >
        {/* 作用范围 + 芯片 */}
        <div className="mb-1.5 flex flex-wrap items-center gap-1">
          <button
            type="button"
            onClick={() => setScopeKind("section")}
            className={cn(
              "cursor-pointer rounded px-1.5 py-0.5 text-[10.5px] font-medium",
              scopeKind === "section"
                ? "bg-accent-soft text-accent"
                : "bg-surface-raised text-muted hover:text-fg",
            )}
          >
            章节{selectedDocSection ? ` (${selectedDocSection.title.slice(0, 12)})` : ""}
          </button>
          {editorSelection ? (
            <button
              type="button"
              onClick={() => setScopeKind("selection")}
              className={cn(
                "cursor-pointer rounded px-1.5 py-0.5 text-[10.5px] font-medium",
                scopeKind === "selection"
                  ? "bg-accent-soft text-accent"
                  : "bg-surface-raised text-muted hover:text-fg",
              )}
            >
              选区 ({editorSelection.text.length} 字)
            </button>
          ) : null}
          <button
            type="button"
            onClick={() => setScopeKind("full")}
            className={cn(
              "cursor-pointer rounded px-1.5 py-0.5 text-[10.5px] font-medium",
              scopeKind === "full"
                ? "bg-accent-soft text-accent"
                : "bg-surface-raised text-muted hover:text-fg",
            )}
          >
            全文
          </button>

          {figChips.map((figKey) => {
            const figNum = getDynamicFigureNumber(figures, figKey);
            return (
              <span
                key={figKey}
                className="inline-flex items-center gap-1 rounded border border-accent-border bg-accent-soft px-1.5 py-0.5 text-[10.5px] text-accent"
              >
                <span>
                  @{figKey}
                  {figNum ? ` (Fig. ${figNum})` : ""}
                </span>
                <button
                  type="button"
                  aria-label={`移除 ${figKey}`}
                  onClick={() => setFigChips((prev) => prev.filter((k) => k !== figKey))}
                  className="cursor-pointer"
                >
                  ×
                </button>
              </span>
            );
          })}
          {refChips.map((key) => (
            <span
              key={key}
              className="inline-flex items-center gap-1 rounded border border-accent-border bg-accent-soft px-1.5 py-0.5 text-[10.5px] text-accent"
            >
              <span>@{key}</span>
              <button
                type="button"
                aria-label={`移除 ${key}`}
                onClick={() => setRefChips((prev) => prev.filter((k) => k !== key))}
                className="cursor-pointer"
              >
                ×
              </button>
            </span>
          ))}
          {metricChips.map((id) => (
            <span
              key={id}
              className="inline-flex items-center gap-1 rounded border border-accent-border bg-accent-soft px-1.5 py-0.5 text-[10.5px] text-accent"
            >
              <span>@{id}</span>
              <button
                type="button"
                aria-label={`移除 ${id}`}
                onClick={() => setMetricChips((prev) => prev.filter((k) => k !== id))}
                className="cursor-pointer"
              >
                ×
              </button>
            </span>
          ))}
        </div>

        <Textarea
          aria-label="AI 写作指令输入框"
          rows={2}
          value={composerText}
          onChange={(event) => {
            const val = event.target.value;
            setComposerText(val);
            if (val.startsWith("/") && !val.includes(" ")) {
              setAttachMenuOpen(false);
              setSkillsMenuOpen(true);
            } else if (val.endsWith("@")) {
              setSkillsMenuOpen(false);
              setAttachMenuOpen(true);
            } else {
              setSkillsMenuOpen(false);
            }
          }}
          onKeyDown={(event) => {
            if (event.key === "Enter" && !event.shiftKey) {
              event.preventDefault();
              if (!submitDisabled) void onSubmit();
            }
          }}
          placeholder="输入修改要求、/ 调出技能或 @ 挂接文献/图片/数据表…"
          disabled={submitting || readOnly}
          className="min-h-0 resize-none border-0 p-0 text-xs shadow-none focus-visible:ring-0"
        />

        {effectiveRebuttalSkill ? (
          <div
            role="region"
            aria-label="审稿回复目标选择"
            className="mt-1.5 space-y-1.5 rounded border border-accent-border/60 bg-surface-subtle p-2 text-[11px]"
          >
            <div className="flex flex-wrap items-center justify-between gap-1.5">
              <span className="font-semibold text-fg">审稿回复写回目标</span>
              <div className="flex items-center gap-1">
                <button
                  type="button"
                  onClick={() => setRebuttalMode?.("item")}
                  className={cn(
                    "cursor-pointer rounded px-1.5 py-0.5 text-[10.5px] font-medium",
                    rebuttalMode === "item"
                      ? "bg-accent text-white"
                      : "bg-surface text-muted hover:text-fg",
                  )}
                >
                  写回审稿条目
                </button>
                <button
                  type="button"
                  onClick={() => setRebuttalMode?.("standalone")}
                  className={cn(
                    "cursor-pointer rounded px-1.5 py-0.5 text-[10.5px] font-medium",
                    rebuttalMode === "standalone"
                      ? "bg-accent text-white"
                      : "bg-surface text-muted hover:text-fg",
                  )}
                >
                  独立回复草稿
                </button>
              </div>
            </div>

            <div className="grid gap-1.5 sm:grid-cols-2">
              <Select
                aria-label="选择审稿轮次"
                value={rebuttalRoundId}
                disabled={submitting || rebuttalLoading}
                onChange={(event) => setRebuttalRoundId?.(event.target.value)}
                className="h-7 text-[11px]"
              >
                <option value="">
                  {rebuttalMode === "standalone" ? "不限定轮次（独立草稿）" : "请选择审稿轮次"}
                </option>
                {rebuttalRounds.map((rnd) => (
                  <option key={rnd.round_id} value={rnd.round_id}>
                    {rnd.display_name}
                  </option>
                ))}
              </Select>

              {rebuttalMode === "item" ? (
                <Select
                  aria-label="选择目标审稿条目"
                  value={rebuttalItemId}
                  disabled={submitting || rebuttalLoading || !rebuttalRoundId}
                  onChange={(event) => setRebuttalItemId?.(event.target.value)}
                  className="h-7 text-[11px]"
                >
                  <option value="">请选择目标审稿条目</option>
                  {rebuttalItems.map((it) => (
                    <option key={it.item_id} value={it.item_id}>
                      {it.reviewer} #{it.order} (v{it.version})
                    </option>
                  ))}
                </Select>
              ) : (
                <div className="flex items-center text-[10.5px] text-muted">
                  生成后保存为独立草稿，可稍后关联至任意审稿条目。
                </div>
              )}
            </div>

            {missingRebuttalItem ? (
              <p className="text-[10.5px] text-warn">
                {rebuttalRounds.length === 0
                  ? "当前工作区尚未创建审稿轮次或条目，请切换到「独立回复草稿」或前往「审稿回复」添加意见。"
                  : "请选择要写回的具体审稿条目，或切换为「独立回复草稿」。"}
              </p>
            ) : null}
          </div>
        ) : null}

        {readOnly ? (
          <p role="status" className="mt-1.5 rounded border border-line bg-surface-subtle px-2 py-1 text-[11px] text-muted">
            当前处于只读保护或全文预览模式，请先选择或重新加载可写章节后再发起 AI 写作任务。
          </p>
        ) : runnerUnavailable ? (
          <div
            role="status"
            aria-label="当前引擎不可用说明"
            className="mt-1.5 space-y-1 rounded border border-warn/35 bg-warn-soft px-2 py-1.5 text-[11px] text-fg-soft"
          >
            <div className="flex items-center justify-between gap-2 font-medium text-warn">
              <span>{activeRunnerOpt?.label || RUNNER_DISPLAY_LABELS[composerRunner] || composerRunner} 当前不可用，已禁止派发</span>
              <button
                type="button"
                onClick={onOpenSettings}
                className="shrink-0 cursor-pointer font-medium text-accent hover:underline"
              >
                打开设置检查
              </button>
            </div>
            {activeRunnerOpt?.detail ? (
              <p className="whitespace-pre-wrap break-all font-mono text-[10.5px] leading-4 text-muted">
                {activeRunnerOpt.detail}
              </p>
            ) : null}
          </div>
        ) : null}

        {figChips.length > 0 && !runnerUnavailable ? (
          activeImageStatus === "supported_input" || activeImageStatus === "supported_readonly_tool" ? (
            <p className="mt-1.5 rounded border border-ok/30 bg-ok-soft px-2 py-1 text-[10.5px] text-ok">
              {activeImageStatus === "supported_input"
                ? `已附加 ${figChips.length} 张论文插图：当前引擎将直传 PNG/JPEG/WEBP 原图像素给所选模型。`
                : `已附加 ${figChips.length} 张论文插图：当前引擎已授予任务作用域内受控只读读图工具。`}
            </p>
          ) : (
            <div
              role="status"
              className="mt-1.5 space-y-1 rounded border border-warn/35 bg-warn-soft px-2 py-1.5 text-[10.5px] text-fg-soft"
            >
              <div className="font-medium text-warn">
                当前引擎仅支持发送图题与文字元信息，无法读取图片画面内容
              </div>
              {imageCapableRunners.length > 0 ? (
                <div className="flex flex-wrap items-center gap-1">
                  <span>可一键切换支持读图的引擎：</span>
                  {imageCapableRunners.map((opt) => (
                    <button
                      key={opt.runner}
                      type="button"
                      onClick={() => {
                        setComposerRunner(opt.runner);
                        setComposerModel(
                          agentOptions?.runner_models?.[opt.runner] ?? opt.models?.[0] ?? "",
                        );
                      }}
                      className="cursor-pointer rounded border border-accent-border bg-surface px-1.5 py-0.5 text-[10px] font-medium text-accent hover:bg-accent-soft"
                    >
                      {opt.label || RUNNER_DISPLAY_LABELS[opt.runner] || opt.runner}
                    </button>
                  ))}
                </div>
              ) : (
                <p>若需模型实际审看图片像素，请在设置中启用视觉兼容服务或 Codex。</p>
              )}
            </div>
          )
        ) : null}

        <div className="mt-1.5 flex items-center justify-between gap-1 border-t border-line pt-1.5">
          <div className="flex min-w-0 flex-1 items-center gap-1">
            <Button
              type="button"
              variant="ghost"
              size="icon"
              aria-label="调出技能菜单"
              onClick={() => {
                setAttachMenuOpen(false);
                setSkillsMenuOpen((prev) => !prev);
              }}
              className="h-6 w-6 shrink-0 font-mono text-xs font-bold"
            >
              /
            </Button>
            <Button
              type="button"
              variant="ghost"
              size="icon"
              aria-label="附加文献或实验表"
              onClick={() => {
                setSkillsMenuOpen(false);
                setAttachMenuOpen((prev) => !prev);
              }}
              className="h-6 w-6 shrink-0"
            >
              <Paperclip className="h-3.5 w-3.5" />
            </Button>
            <Select
              aria-label="选择 AI 引擎"
              value={composerRunner}
              onChange={(event) => {
                const nextRunner = event.target.value as AgentRunnerKind;
                setComposerRunner(nextRunner);
                const opt = runnerOptions.find((r) => r.runner === nextRunner);
                setComposerModel(
                  agentOptions?.runner_models?.[nextRunner] ?? opt?.models?.[0] ?? "",
                );
              }}
              className="h-6 w-auto max-w-[130px] border-0 bg-transparent px-1.5 text-[11px] font-medium text-muted hover:bg-surface-raised hover:text-fg"
            >
              {runnerOptions.map((opt) => (
                <option key={opt.runner} value={opt.runner}>
                  {opt.label || RUNNER_DISPLAY_LABELS[opt.runner] || opt.runner}
                  {runnerAvailabilityTag(opt)}
                </option>
              ))}
            </Select>
            {(() => {
              const activeOpt = runnerOptions.find((r) => r.runner === composerRunner);
              const modelList = activeOpt?.models ?? [];
              return modelList.length > 0 ? (
                <Select
                  aria-label="选择 AI 模型"
                  value={composerModel}
                  onChange={(event) => setComposerModel(event.target.value)}
                  className="h-6 w-auto max-w-[110px] border-0 bg-transparent px-1 text-[11px] text-muted hover:bg-surface-raised hover:text-fg"
                >
                  <option value="">默认模型</option>
                  {modelList.map((m) => (
                    <option key={m} value={m}>
                      {m}
                    </option>
                  ))}
                </Select>
              ) : null;
            })()}
            <button
              type="button"
              onClick={onOpenSettings}
              className="shrink-0 cursor-pointer rounded px-1 py-0.5 text-[11px] font-medium text-muted hover:bg-surface-raised hover:text-fg"
              title="打开 AI 引擎与模型设置"
            >
              配置
            </button>
          </div>
          <Button
            type="submit"
            size="icon"
            aria-label="发送写作任务"
            disabled={submitDisabled}
            className="h-[26px] w-[26px] shrink-0 rounded-full"
          >
            <ArrowUp className="h-3.5 w-3.5" />
          </Button>
        </div>
      </form>
    </div>
  );
}
