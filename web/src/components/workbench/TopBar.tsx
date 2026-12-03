import {
  ExternalLink,
  FileText,
  PanelLeftOpen,
  PanelRightClose,
  PanelRightOpen,
} from "lucide-react";

import { Button } from "../ui/button";
import { SegmentedTabs, type TabOption } from "../ui/tabs";
import { Tooltip } from "../ui/tooltip";

export type WorkbenchView = "write" | "diff" | "rebuttal";

export function TopBar({
  paperTitle,
  activeView,
  onChangeView,
  pendingDiffCount,
  leftOpen,
  onToggleLeft,
  rightOpen,
  onToggleRight,
  onOpenWordModal,
  onOpenLatexModal,
}: {
  paperTitle: string;
  activeView: WorkbenchView;
  onChangeView: (view: WorkbenchView) => void;
  pendingDiffCount: number;
  leftOpen: boolean;
  onToggleLeft: () => void;
  rightOpen: boolean;
  onToggleRight: () => void;
  onOpenWordModal: () => void;
  onOpenLatexModal: () => void;
}) {
  const viewTabs: TabOption<WorkbenchView>[] = [
    { id: "write", label: "写作" },
    { id: "diff", label: "Diff 审阅", badge: pendingDiffCount > 0 ? pendingDiffCount : null },
    { id: "rebuttal", label: "审稿回复" },
  ];

  return (
    <header className="sticky top-0 z-30 flex h-11 shrink-0 items-center justify-between gap-2.5 border-b border-line bg-surface px-3.5">
      {/* 左侧：左栏展开按钮（折叠时显示）+ 三切主导航 */}
      <div className="flex min-w-0 items-center gap-2">
        {!leftOpen ? (
          <Tooltip label="展开左栏 (Ctrl+\)">
            <Button
              variant="ghost"
              size="icon"
              aria-label="展开左栏"
              aria-expanded={leftOpen}
              onClick={onToggleLeft}
            >
              <PanelLeftOpen className="h-4 w-4" />
            </Button>
          </Tooltip>
        ) : null}

        <nav aria-label="主工作区视图" className="shrink-0">
          <SegmentedTabs
            tabs={viewTabs}
            value={activeView}
            onChange={onChangeView}
            ariaLabel="主工作区视图切换"
            compact
          />
        </nav>

        {!leftOpen ? (
          <span
            className="hidden min-w-0 truncate pl-1 text-xs font-medium text-muted md:inline"
            title={paperTitle}
          >
            {paperTitle}
          </span>
        ) : null}
      </div>

      {/* 右侧：双出口与右栏开关 */}
      <div className="flex shrink-0 items-center gap-2">
        <Tooltip label="导师审阅导出与回流 (Word)">
          <Button
            variant="outline"
            size="xs"
            onClick={onOpenWordModal}
            aria-label="导师审阅 (Word)"
          >
            <FileText className="h-3.5 w-3.5" />
            <span className="hidden sm:inline">导师审阅 (Word)</span>
          </Button>
        </Tooltip>

        <Tooltip label="导出期刊 LaTeX / 在 Papilot 中打开">
          <Button
            variant="outline"
            size="xs"
            onClick={onOpenLatexModal}
            aria-label="Papilot / LaTeX"
            className="border-accent-border text-accent hover:bg-accent-soft hover:text-accent"
          >
            <ExternalLink className="h-3.5 w-3.5" />
            <span className="hidden sm:inline">Papilot / LaTeX</span>
          </Button>
        </Tooltip>

        <Tooltip label={rightOpen ? "收起右栏 (Ctrl+J)" : "打开右栏 (Ctrl+J)"}>
          <Button
            variant={rightOpen ? "soft" : "ghost"}
            size="icon"
            aria-label={rightOpen ? "收起右栏" : "打开右栏"}
            aria-expanded={rightOpen}
            onClick={onToggleRight}
          >
            {rightOpen ? <PanelRightClose className="h-4 w-4" /> : <PanelRightOpen className="h-4 w-4" />}
          </Button>
        </Tooltip>
      </div>
    </header>
  );
}
