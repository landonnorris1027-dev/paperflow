import type { AgentSkill, PdfHighlightBox } from "../../../api/types";

export type RightInspectorMode = "collapsed" | "dock" | "float";
export type RightInspectorTab = "ai" | "annotations" | "evidence";

export interface AnnotationDraftTarget {
  file_path: string;
  doc_sha256: string;
  text: string;
  selectedSource?: string;
  start: number;
  end: number;
  sectionId: string | null;
}

export type EvidenceTarget =
  | { kind: "section"; scope?: "section" | "all"; scopeSeq?: number }
  | {
      kind: "pdf";
      citeKey: string;
      page?: number;
      excerpt?: string | null;
      excerptSha256?: string;
      auditAnnotationId?: string;
      highlightBoxes?: PdfHighlightBox[];
      autoRender?: boolean;
    }
  | { kind: "csv"; assetId: string }
  | { kind: "metrics"; tableId: string }
  | { kind: "figure"; figKey?: string };

export const RUNNER_DISPLAY_LABELS: Record<string, string> = {
  codex: "Codex CLI",
  claude_code: "Claude Code CLI",
  cursor: "Cursor CLI",
  openai_compat: "OpenAI 兼容 API",
  opencode: "OpenCode",
  grok: "Grok CLI",
  antigravity: "Antigravity CLI",
};

export const CORE_SKILL_MENU_ITEMS: ReadonlyArray<{
  command: string;
  skill: AgentSkill;
  desc: string;
  needsFigure?: boolean;
}> = [
  { command: "/draft-section", skill: "draft-section", desc: "整章或全文连贯起草" },
  { command: "/polish", skill: "polish", desc: "学术润色与语言精炼" },
  { command: "/fact-check", skill: "fact-check", desc: "引用、数值与事实核验" },
  { command: "/reviewer-attack", skill: "reviewer-attack", desc: "审稿人质疑与推理漏洞扫描" },
  { command: "/sync-metrics", skill: "sync-metrics", desc: "同步实验数据表最新数值" },
  { command: "/rebuttal-draft", skill: "rebuttal-draft", desc: "起草或优化审稿回复" },
  { command: "/describe-figure", skill: "custom", desc: "结合已挂接图片撰写分析段落", needsFigure: true },
  { command: "/custom", skill: "custom", desc: "自定义改写与修改指令" },
];
