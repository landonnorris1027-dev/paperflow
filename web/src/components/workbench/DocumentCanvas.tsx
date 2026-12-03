import type { ReactNode } from "react";
import { RefreshCw, ShieldCheck, Sparkles } from "lucide-react";

import type { ApiError } from "../../api/client";
import type { SlotRow, WorkspaceSnapshot } from "../../api/types";
import { useTypography } from "../../lib/typography";
import {
  composeSectionParagraphs,
  sanitizeWriterMessage,
  sectionTitle,
} from "../../lib/uiText";
import { cn } from "../../lib/utils";
import { EmptyState, ErrorBanner, Warnings } from "../Feedback";
import { Button } from "../ui/button";
import { StatusDot } from "../ui/status-dot";

const CITE_KEY = /(?<![\p{L}\p{N}_\\])@(?:\{([^{}\s]+)\}|([\p{L}\p{N}_](?:[\p{L}\p{N}_:.#$%&+?<>~/!-]*[\p{L}\p{N}_])?))/gu;

function renderParagraphWithCitations(
  text: string,
  section: SlotRow,
  onClickCitation: (citeKey: string) => void,
): ReactNode {
  const parts: ReactNode[] = [];
  let cursor = 0;
  for (const match of text.matchAll(CITE_KEY)) {
    const citeKey = match[1] ?? match[2];
    if (!section.citations.includes(citeKey)) continue;
    parts.push(text.slice(cursor, match.index));
    cursor = match.index + match[0].length;
    const hasRisk = section.citations_outside_allowed_refs.includes(citeKey);
    parts.push(
      <button
        key={match.index}
        type="button"
        onClick={(event) => {
          event.stopPropagation();
          onClickCitation(citeKey);
        }}
        title={`查看引用 ${citeKey}`}
        className={cn(
          "mx-0.5 inline-flex cursor-pointer items-center gap-1 rounded px-1.5 py-0.5 align-baseline font-sans text-[12.5px] font-medium transition-colors",
          hasRisk
            ? "bg-warn-soft text-warn hover:bg-warn/15"
            : "bg-accent-soft text-accent hover:bg-accent/15",
        )}
      >
        {hasRisk ? <StatusDot kind="risk" label="引用超出旧稿允许范围" /> : null}
        <span>{match[0]}</span>
      </button>
    );
  }
  parts.push(text.slice(cursor));
  return parts;
}

export function DocumentCanvas({
  workspace,
  sections,
  verifiedSections,
  selectedSectionId,
  loading,
  loadError,
  onSelectSection,
  onInspectSection,
  onClickCitation,
  onRefresh,
  onOpenSettings,
}: {
  workspace: WorkspaceSnapshot | null;
  sections: SlotRow[];
  verifiedSections: number | null;
  selectedSectionId: string | null;
  loading: boolean;
  loadError: ApiError | null;
  onSelectSection: (sectionId: string) => void;
  onInspectSection: (sectionId: string, tab: "evidence" | "ai") => void;
  onClickCitation: (citeKey: string, sectionId: string) => void;
  onRefresh: () => void;
  onOpenSettings: () => void;
}) {
  const { paperFont } = useTypography();

  const ready = Boolean(workspace?.initialized && workspace.outline.status === "ok");
  const uninitialized = Boolean(workspace && !workspace.initialized);
  const outlineMissing = Boolean(
    workspace?.initialized && workspace.outline.status === "missing",
  );
  const outlineInvalid = Boolean(
    workspace?.initialized && workspace.outline.status === "error",
  );

  const totalWords = sections.reduce((sum, sec) => sum + (sec.unit === "words" ? sec.count ?? 0 : 0), 0);
  const totalCharacters = sections.reduce((sum, sec) => sum + (sec.unit === "characters" ? sec.count ?? 0 : 0), 0);
  const counts = [
    sections.some((sec) => sec.unit === "words") && `${totalWords} 词`,
    sections.some((sec) => sec.unit === "characters") && `${totalCharacters} 字`,
  ].filter(Boolean).join(" · ");

  return (
    <div className="flex min-h-0 flex-1 flex-col overflow-hidden bg-desk">
      <div className="min-h-0 flex-1 overflow-y-auto px-6 pt-7 pb-16">
        {loadError ? (
          <div className="mx-auto mb-5 max-w-[760px]">
            <ErrorBanner
              title="无法读取论文工作区"
              code={loadError.code}
              message={sanitizeWriterMessage(loadError.message)}
              hint={sanitizeWriterMessage(loadError.hint)}
              onRetry={onRefresh}
            />
          </div>
        ) : null}

        {workspace && workspace.warnings.length > 0 ? (
          <div className="mx-auto mb-5 max-w-[760px]">
            <Warnings items={workspace.warnings.map(sanitizeWriterMessage)} />
          </div>
        ) : null}

        {uninitialized ? (
          <EmptyState
            eyebrow="欢迎使用 PaperFlow"
            title="当前目录尚未建立论文工作区"
            description="完成工作区初始化并准备论文大纲与正文草稿后，即可在此画布连续阅读与起草。"
            steps={[
              '在工作区根目录执行初始化命令：uv run pf init --workspace "<当前工作区>"',
              "准备论文结构与正文文件",
              "点击底部「重新读取」或打开设置查看环境诊断",
            ]}
          />
        ) : null}

        {outlineMissing ? (
          <EmptyState
            eyebrow="待建立论文结构"
            title="尚未找到论文章节结构"
            description="创建论文章节大纲与正文草稿后，系统会自动汇总各节内容并生成连续论文画布。"
            steps={[
              "在工作区创建论文大纲与正文文件",
              "可在左下角「设置」导入文献与检查本地运行环境",
              "点击底部「重新读取」刷新论文视图",
            ]}
          />
        ) : null}

        {outlineInvalid ? (
          <EmptyState
            eyebrow="结构文件待修正"
            title="论文结构配置无法读取"
            description={
              workspace?.outline.error?.message
                ? sanitizeWriterMessage(workspace.outline.error.message)
                : "请检查大纲语法与正文结构标记后重新读取。"
            }
            steps={[
              "检查大纲配置的缩进与章节声明",
              "确认正文中对应的起止标记完整配对",
              "点击底部「重新读取」刷新画布",
            ]}
          />
        ) : null}

        {loading && !workspace ? <p role="status" className="text-sm text-muted">正在读取论文…</p> : null}

        {ready ? (
          <article
            aria-label="论文正文画布"
            className="mx-auto w-full max-w-[760px] rounded-[4px] border border-line bg-surface px-6 py-8 text-fg-body sm:px-14 sm:py-12 paper-sheet"
          >
            <header className="mb-7 border-b border-line pb-[18px]">
              <h2 className="text-[22px] font-bold leading-[1.35] tracking-[-0.015em] text-fg">
                {workspace?.name ?? "论文文稿"}
              </h2>
              <p className="mt-1.5 text-xs text-muted">
                共 {sections.length} 节{counts ? ` · 正文 ${counts}` : ""} · 旧稿只读
              </p>
            </header>

            {sections.length === 0 ? (
              <p className="py-10 text-center text-sm text-muted">
                当前论文大纲尚未添加任何章节。
              </p>
            ) : (
              <div
                className={cn(
                  "space-y-[30px] text-fg-body",
                  paperFont === "serif" ? "paper-prose-serif" : "paper-prose-sans",
                )}
              >
                {sections.map((section, index) => {
                  const selected = selectedSectionId === section.slot_id;
                  const paragraphs = composeSectionParagraphs(section);
                  const heading = sectionTitle(section, index);
                  const hasIssue =
                    Boolean(section.error) ||
                    !section.fence_ok ||
                    section.citations_outside_allowed_refs.length > 0;

                  return (
                    <section
                      key={section.slot_id}
                      id={`paper-section-${section.slot_id}`}
                      tabIndex={0}
                      aria-label={heading}
                      onClick={() => onSelectSection(section.slot_id)}
                      onKeyDown={(event) => {
                        if (event.key === "Enter") {
                          onSelectSection(section.slot_id);
                        }
                      }}
                      className="group relative scroll-mt-6 cursor-text outline-none"
                    >
                      {/* 左侧页边距 2px 淡蓝竖线：仅 Hover 或选中时显现 */}
                      <span
                        aria-hidden="true"
                        className={cn(
                          "pointer-events-none absolute -left-3.5 top-1 bottom-1 w-0.5 rounded-full transition-opacity sm:-left-6",
                          selected
                            ? "bg-accent opacity-100"
                            : "bg-accent/35 opacity-0 group-hover:opacity-100",
                        )}
                      />

                      {/* 章节标题行与轻量悬浮动作 */}
                      <div className="mb-2.5 flex flex-wrap items-center justify-between gap-2">
                        <h3 className="font-sans text-[16.5px] font-bold text-fg">
                          {index + 1}. {heading}
                        </h3>
                        <div
                          className={cn(
                            "flex shrink-0 items-center gap-1 transition-opacity",
                            selected ? "opacity-100" : "opacity-0 group-hover:opacity-100 group-focus-within:opacity-100",
                          )}
                        >
                          <Button
                            variant="ghost"
                            size="xs"
                            onClick={(event) => {
                              event.stopPropagation();
                              onInspectSection(section.slot_id, "evidence");
                            }}
                            className="h-6 px-2 text-[11px] text-muted hover:text-accent"
                          >
                            <ShieldCheck className="h-3 w-3" />
                            <span>核验溯源</span>
                            {hasIssue ? <StatusDot kind="risk" /> : null}
                          </Button>
                          <Button
                            variant="outline"
                            size="xs"
                            onClick={(event) => {
                              event.stopPropagation();
                              onInspectSection(section.slot_id, "ai");
                            }}
                            className="h-6 border-accent-border bg-accent-soft px-2 text-[11px] text-accent hover:bg-accent/15"
                          >
                            <Sparkles className="h-3 w-3" />
                            <span>AI 起草 / 改写本节</span>
                          </Button>
                        </div>
                      </div>

                      {paragraphs.length > 0 ? (
                        paragraphs.map((text, pIndex) => (
                          <p key={pIndex} className="whitespace-pre-wrap break-words text-fg-body">
                            {renderParagraphWithCitations(
                              text,
                              section,
                              (citeKey) => onClickCitation(citeKey, section.slot_id),
                            )}
                          </p>
                        ))
                      ) : (
                        <p className="italic text-muted">本节暂无正文。</p>
                      )}

                      {section.error ? (
                        <p className="mt-2 flex items-center gap-1.5 font-sans text-xs text-error">
                          <StatusDot kind="mismatch" />
                          <span>{sanitizeWriterMessage(section.error.message)}</span>
                        </p>
                      ) : null}
                    </section>
                  );
                })}
              </div>
            )}
          </article>
        ) : null}
      </div>

      {/* 底部 30px 极简状态条 */}
      <footer className="flex h-[30px] shrink-0 items-center justify-between gap-2 border-t border-line bg-surface px-4 text-[11px] text-muted">
        <div className="flex min-w-0 items-center gap-2 truncate">
          {ready ? (
            <span>
              {sections.length} 节{counts ? ` · 正文 ${counts}` : ""}
              {verifiedSections !== null ? ` · 旧稿已核验 ${verifiedSections} 节` : ""}
            </span>
          ) : null}
          <span className="hidden sm:inline">· 字体：{paperFont === "serif" ? "学术衬线" : "系统无衬线"}</span>
        </div>
        <div className="flex shrink-0 items-center gap-2.5">
          <span className="hidden md:inline">Ctrl+\ 左栏 · Ctrl+J 右栏</span>
          <button
            type="button"
            onClick={onOpenSettings}
            className="hidden cursor-pointer hover:text-fg sm:inline"
          >
            排版设置
          </button>
          <button
            type="button"
            disabled={loading}
            onClick={onRefresh}
            className="inline-flex cursor-pointer items-center gap-1 hover:text-fg disabled:opacity-50"
          >
            <RefreshCw className={cn("h-3 w-3", loading ? "animate-spin" : "")} />
            <span>{loading ? "同步中…" : "重新读取"}</span>
          </button>
        </div>
      </footer>
    </div>
  );
}
