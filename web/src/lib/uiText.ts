import type { SlotRow } from "../api/types";

function compactWhitespace(value: string): string {
  return value.replace(/\s+/g, " ").trim();
}

export function truncateLabel(value: string, maxLength = 34): string {
  const clean = compactWhitespace(value);
  if (clean.length <= maxLength) return clean;
  return `${clean.slice(0, maxLength).trimEnd()}…`;
}

/**
 * Derive a writer-facing section title without exposing internal identifiers.
 */
export function sectionTitle(section: SlotRow, index: number): string {
  const lead = compactWhitespace(section.topic_sentence || section.body || "");
  if (lead) {
    return truncateLabel(lead, 30);
  }
  return `第 ${index + 1} 节`;
}

/**
 * Heading prefixes that already carry their own chapter/section numbering.
 * Keep this display-only: Markdown source, section identifiers and stored outlines stay untouched.
 * Bare numbers such as "2024 年研究现状" are intentionally not matched.
 */
const OUTLINE_NUMBER_PREFIX = new RegExp(
  [
    String.raw`^\d+\.(?:\s|[\u4e00-\u9fff]|$)`,
    String.raw`^\d+(?:\.\d+)+\.?(?:\s|[\u4e00-\u9fff]|$)`,
    String.raw`^\d+[、．]`,
    String.raw`^第\s*[〇零一二三四五六七八九十百千\d]+\s*[章节篇部]`,
    String.raw`^(?:chapter|section)\s+\d+(?:[.\-]\d+)*(?=\s|[:：、.．\-]|$)`,
  ].join("|"),
  "i",
);

/** True when a heading title already begins with an explicit numbering prefix. */
export function hasOutlineNumberPrefix(title: string): boolean {
  return OUTLINE_NUMBER_PREFIX.test(title.trim());
}

/**
 * Display-only outline label: keep author numbering when present, otherwise prepend the ordinal.
 */
export function formatOutlineLabel(title: string, index: number): string {
  const clean = title.trim();
  if (hasOutlineNumberPrefix(clean)) return clean;
  return clean ? `${index + 1}. ${clean}` : `${index + 1}.`;
}

export function sectionLanguageLabel(language: string): string {
  if (language.toLowerCase() === "zh") return "中文";
  if (language.toLowerCase() === "en") return "英文";
  return language.toUpperCase();
}

export function sectionUnitLabel(unit: string | null): string {
  if (unit === "characters") return "字";
  if (unit === "words") return "词";
  return "";
}

/**
 * Writer-facing labels for agent skills. Keep command/enum identifiers out of the main view.
 */
const AGENT_SKILL_LABELS: Record<string, string> = {
  "draft-section": "起草章节",
  polish: "学术润色",
  "fact-check": "核验引用",
  "reviewer-attack": "审稿风险分析",
  "sync-metrics": "同步实验表",
  "rebuttal-draft": "起草审稿回复",
  custom: "自定义写作",
};

export function skillLabel(skill: string): string {
  return Object.hasOwn(AGENT_SKILL_LABELS, skill) ? AGENT_SKILL_LABELS[skill] : "写作任务";
}

/**
 * Writer-facing labels for task lifecycle statuses. Raw enums stay in technical details.
 */
const AGENT_TASK_STATUS_LABELS: Record<string, string> = {
  succeeded: "已完成",
  failed: "未完成",
  aborted: "已中止",
  queued: "排队中",
  running: "运行中",
  waiting_permission: "等待权限确认",
};

export function taskStatusLabel(status: string): string {
  return Object.hasOwn(AGENT_TASK_STATUS_LABELS, status)
    ? AGENT_TASK_STATUS_LABELS[status]
    : "状态未知";
}

/**
 * System-generated audit instructions are translated for the main assistant view.
 * Author-entered instructions are returned verbatim.
 */
const SYSTEM_TASK_INSTRUCTIONS: Record<string, string> = {
  "Run async fact_check verification": "后台引用与数值核验",
  "Run async reviewer_attack verification": "后台审稿风险扫描",
};

export function formatTaskInstruction(instruction: string): string {
  const compact = compactWhitespace(instruction);
  if (!compact) return "";
  return Object.hasOwn(SYSTEM_TASK_INSTRUCTIONS, compact)
    ? SYSTEM_TASK_INSTRUCTIONS[compact]
    : instruction;
}

const SYSTEM_AUDIT_SUMMARY_PATTERN =
  /^已完成非阻塞核验（(fact-check|reviewer-attack)）(，未确认只读能力，已跳过外部补充分析)?$/u;

function formatSystemAuditSummary(raw: string): string | null {
  const match = SYSTEM_AUDIT_SUMMARY_PATTERN.exec(raw);
  if (!match) return null;
  const skill = match[1];
  const suffix = match[2] ?? "";
  const label = Object.hasOwn(AGENT_SKILL_LABELS, skill)
    ? AGENT_SKILL_LABELS[skill]
    : "写作任务";
  return `已完成非阻塞核验（${label}）${suffix}`;
}

/**
 * Translate the system audit result preview without touching author/model prose.
 * Any other persisted preview is returned verbatim.
 */
export function formatTaskResultPreview(preview: string): string {
  const mapped = formatSystemAuditSummary(preview.trim());
  return mapped ?? preview;
}

/**
 * Writer-facing task summary: hide internal draft paths/task IDs while preserving meaning.
 * The original summary stays available in the folded troubleshooting details.
 */
export function formatTaskSummary(summary: string): string {
  const raw = summary.trim();
  if (!raw) return "";

  const systemAuditSummary = formatSystemAuditSummary(raw);
  if (systemAuditSummary !== null) return systemAuditSummary;

  if (
    /^已生成独立审稿回复草稿（未写回审稿条目）[，,]\s*保存位置[：:]\s*rebuttal[\\/]drafts[\\/]\S+$/iu.test(
      raw,
    )
  ) {
    return "已生成独立审稿回复草稿（未写回审稿条目）";
  }
  if (/^已写回目标审稿条目，完整草稿已保存至[：:]\s*rebuttal[\\/]drafts[\\/]\S+$/iu.test(raw)) {
    return "已写回目标审稿条目，完整草稿已保存";
  }

  const cleaned = raw
    .replace(/[，,；;]?\s*保存位置[：:]\s*rebuttal[\\/]drafts[\\/][^\s，,。；;）)]+/giu, "")
    .replace(/\s*已保存至[：:]\s*rebuttal[\\/]drafts[\\/][^\s，,。；;）)]+/giu, "已保存")
    .replace(/\s*rebuttal[\\/]drafts[\\/][^\s，,。；;）)]+/giu, "")
    .replace(/[，,；;]\s*[，,；;]+/gu, "，")
    .replace(/^[，,；;：:\s]+/u, "")
    .replace(/[，,；;：:\s]+$/u, "")
    .replace(/\s{2,}/gu, " ")
    .trim();
  return cleaned || "任务已完成";
}

const AUDIT_ERROR_MESSAGES: Record<string, string> = {
  ERR_DOC_SECTION_NOT_FOUND:
    "未找到要核验的章节，可能章节已调整或不在当前文稿中。请回到当前文稿重新选择章节后再发起核验。",
  ERR_DOC_NOT_FOUND:
    "未找到要核验的文稿。请确认当前分章仍在工作区中，再重新发起核验。",
  ERR_DOC_READONLY_COMPAT:
    "当前工作区处于旧稿只读兼容模式，暂时无法发起后台核验。",
  ERR_AUDIT_WORKSPACE_CHANGED: "工作区已切换，请在当前文稿重新发起核验。",
  ERR_AUDIT_TARGET_FILE_CHANGED:
    "核验目标文稿已切换，未使用旧核验记录重试。请切回原文件后重试，或在当前文稿重新发起核验。",
};

function stripInternalSectionIdentifiers(text: string): string {
  return text
    .replace(/\bsec[_-][A-Za-z0-9_-]+\b/gi, "目标章节")
    .replace(/\bsection_id\b\s*[=:：]?\s*[A-Za-z0-9_-]+/gi, "目标章节")
    .replace(/\bsection_id\b/gi, "章节标识");
}

/**
 * Writer-facing audit error copy that never leaks raw section identifiers.
 */
export function formatAuditErrorMessage(error: {
  code?: string;
  message?: string;
  hint?: string;
}): string {
  const code = (error.code ?? "").trim();
  if (code && Object.hasOwn(AUDIT_ERROR_MESSAGES, code)) {
    return sanitizeWriterMessage(AUDIT_ERROR_MESSAGES[code]);
  }
  const cleaned = [error.message, error.hint]
    .filter((part): part is string => Boolean(part && part.trim()))
    .map((part) => stripInternalSectionIdentifiers(sanitizeWriterMessage(part)))
    .join(" ")
    .trim();
  return cleaned || "请稍后重试，或打开证据溯源查看已有核验结果。";
}

/**
 * Compose coherent paragraph text from a section's lead, body, and closing sentence.
 */
export function composeSectionParagraphs(section: SlotRow): string[] {
  const parts: string[] = [];
  if (section.topic_sentence.trim()) {
    parts.push(section.topic_sentence.trim());
  }
  if (section.body?.trim()) {
    const bodyBlocks = section.body
      .trim()
      .split(/\n{2,}/)
      .map((block) => block.trim())
      .filter(Boolean);
    parts.push(...bodyBlocks);
  }
  if (section.closing_bridge.trim()) {
    parts.push(section.closing_bridge.trim());
  }
  return parts;
}

/**
 * Strip legacy engineering jargon from display strings when surfacing backend notes.
 */
export function sanitizeWriterMessage(text: string): string {
  return text
    .replace(/尚未批准保护区基线，可从编译闸门预览后批准。?/g, "当前论文含锁定句段（只读兼容提示，不影响阅读与起草）。")
    .replace(/编译闸门/g, "结构检查")
    .replace(/保护区基线/g, "锁定句段")
    .replace(/prewrite\/outline\.yaml/gi, "大纲配置")
    .replace(/\boutline\.yaml\b/gi, "大纲配置")
    .replace(/\bERR_MANIFEST_CHANGED\b/gi, "数据表版本已变更")
    .replace(/\b(?:artifacts\/)?results_manifest\.json\b/gi, "实验数据表")
    .replace(/\b(?:slot_audits|finalize_slot_audit)\b/gi, "事实核验")
    .replace(/\bSLOT_(?:START|END)\b/gi, "段落边界标记")
    .replace(/\bmanifest\b/gi, "实验数据表")
    .replace(/\bslot_id\b/gi, "章节")
    .replace(/\bslots?\b/gi, "章节")
    .replace(/槽位/g, "章节")
    .replace(/围栏/g, "段落边界")
    .replace(/\bE1\b/g, "结构检查")
    .replace(/\bE2\b/g, "AI 起草")
    .replace(/试运行/g, "生成预览")
    .replace(/\b(?:F1|W9|R2|PHASE 2)\b/gi, "当前流程")
    .replace(/\bpf doctor\b/gi, "环境诊断")
    .replace(/\bsqlite-vec\b/gi, "本地向量引擎")
    .replace(/\bfastembed\b/gi, "本地嵌入模型")
    .replace(/\bmcp\b/gi, "本地资料工具");
}
