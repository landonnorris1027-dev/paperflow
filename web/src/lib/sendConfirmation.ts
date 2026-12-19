import type { AgentRunnerKind, TaskPreview } from "../api/types";

type Boundary = Pick<TaskPreview, "receiver_revision" | "runner" | "receiver" | "model" |
  "target_files" | "scope" | "prompt">;
export type SendConfirmation = { key: string; size: number };

// Show an identifiable HTTP receiver without URL credentials, query, fragment or local CLI paths.
export function displayReceiver(runner: AgentRunnerKind, receiver: string): string {
  if (runner !== "openai_compat") {
    return !receiver || receiver === "unavailable" ? "本机程序不可用" : "本机程序";
  }
  const raw = receiver.trim();
  if (!raw || raw === "unconfigured") return "未配置服务地址";
  try {
    const url = new URL(raw);
    if (url.protocol !== "http:" && url.protocol !== "https:") return "服务地址";
    return `${url.protocol}//${url.host}${url.pathname}`;
  } catch {
    return "未识别的服务地址";
  }
}

// Keep only the confirmed boundary and length in memory. Never retain the prompt.
export function confirmationFor(p: Boundary): SendConfirmation | null {
  if (!p.scope || !p.target_files?.length || !p.prompt) return null;
  const { selection, section_id, deny_extra_reads } = p.scope;
  if (!p.receiver_revision || !p.model || (!selection && !section_id)) return null;
  const size = selection ? selection.end - selection.start : p.prompt.length;
  if (!(size > 0)) return null;
  return {
    key: JSON.stringify([p.runner, p.receiver, p.receiver_revision, p.model,
      p.target_files, !!selection, section_id, !!deny_extra_reads]),
    size,
  };
}

export function withinConfirmation(previous: SendConfirmation | null, preview: Boundary) {
  const next = confirmationFor(preview);
  return !!previous && !!next && next.key === previous.key &&
    next.size <= Math.min(previous.size * 2, previous.size + 200);
}
