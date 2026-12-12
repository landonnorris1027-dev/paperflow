export type CompatCredentialMode = "reuse" | "new" | "none" | "pending_choice";

export function normalizeCompatBaseUrl(raw: string): string | null {
  const trimmed = raw.trim();
  if (!trimmed || /[\\?#@\x00-\x20]/.test(trimmed)) return null;
  try {
    const url = new URL(trimmed);
    if (url.protocol !== "http:" && url.protocol !== "https:") return null;
    if (!url.hostname || url.username || url.password || url.search || url.hash) return null;
    const host = url.port ? `${url.hostname}:${url.port}` : url.hostname;
    const path = url.pathname.replace(/\/+$/, "");
    return `${url.protocol}//${host}${path}`;
  } catch {
    return null;
  }
}

export function validateCompatBaseUrl(raw: string): string | null {
  const trimmed = raw.trim();
  if (!trimmed) return "请输入 OpenAI 兼容服务地址（例如 http://127.0.0.1:11434/v1）。";
  if (/[\\?#@\x00-\x20]/.test(trimmed)) {
    return "服务地址不能包含 URL 内凭据（@）、查询串（?）、片段（#）或反斜杠。";
  }
  if (!normalizeCompatBaseUrl(trimmed)) {
    return "请输入有效的 http:// 或 https:// 服务地址。";
  }
  return null;
}

export function isRunnerAvailable(
  option: { available?: boolean } | null | undefined,
): boolean {
  return option ? option.available !== false : true;
}

export function runnerAvailabilityTag(
  option: { runner: string; available?: boolean },
): string {
  if (option.available !== false) return "";
  return option.runner === "openai_compat" ? "（未配置）" : "（不可用）";
}

export function copyTextToClipboard(text: string): Promise<boolean> {
  if (typeof navigator !== "undefined" && navigator.clipboard?.writeText) {
    return navigator.clipboard
      .writeText(text)
      .then(() => true)
      .catch(() => false);
  }
  return Promise.resolve(false);
}
