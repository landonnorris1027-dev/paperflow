import type { AgentMode, AgentRunnerKind } from "../api/types";
import type { Tone } from "../components/Badge";

export type CompatCredentialMode = "reuse" | "new" | "none" | "pending_choice";

export const APPROVED_RUNNERS: readonly AgentRunnerKind[] = [
  "codex",
  "claude_code",
  "cursor",
  "opencode",
  "antigravity",
  "grok",
  "openai_compat",
];

export const RUNNER_LABELS: Record<AgentRunnerKind, string> = {
  codex: "Codex CLI",
  claude_code: "Claude Code CLI",
  cursor: "Cursor CLI",
  opencode: "OpenCode",
  grok: "Grok CLI",
  antigravity: "Antigravity CLI",
  openai_compat: "OpenAI 兼容 API",
};

export const MODE_LABELS: Record<string, string> = {
  exec: "标准命令行 (exec)",
  app_server: "官方协议会话 (app_server)",
  acp: "ACP 协议会话 (acp)",
  http: "HTTP 兼容接口 (http)",
  template: "旧版命令模板 (template)",
};

export function allowedModesForRunner(runner: AgentRunnerKind): AgentMode[] {
  if (runner === "codex") return ["exec", "app_server"];
  if (runner === "opencode" || runner === "antigravity") return ["acp"];
  if (runner === "claude_code" || runner === "cursor" || runner === "grok") return ["exec"];
  return [];
}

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

export function identityLabel(identity?: string): { text: string; tone: Tone } {
  switch (identity) {
    case "verified":
      return { text: "身份已确认", tone: "ok" };
    case "configured":
      return { text: "服务已配置", tone: "accent" };
    case "mismatch":
      return { text: "身份冲突", tone: "error" };
    case "invalid_path":
      return { text: "指定路径无效", tone: "error" };
    case "launcher_only":
      return { text: "仅有启动脚本", tone: "warn" };
    case "missing":
      return { text: "未发现程序", tone: "muted" };
    case "unconfigured":
      return { text: "尚未配置", tone: "muted" };
    case "timeout":
      return { text: "探测超时", tone: "warn" };
    case "failed":
      return { text: "探测失败", tone: "error" };
    default:
      return { text: identity || "未检查", tone: "muted" };
  }
}

export function loginLabel(login?: string): { text: string; tone: Tone } {
  switch (login) {
    case "logged_in":
      return { text: "已登录", tone: "ok" };
    case "logged_out":
      return { text: "未登录", tone: "warn" };
    case "expired":
      return { text: "会话已过期", tone: "error" };
    default:
      return { text: "未知", tone: "muted" };
  }
}

export function authorizationLabel(
  auth?: string,
  accountType?: string | null,
): { text: string; tone: Tone } {
  const suffix = accountType ? ` (${accountType})` : "";
  switch (auth) {
    case "session":
      return { text: `已检测到本地会话${suffix}`, tone: "ok" };
    case "accepted":
      return { text: "接口鉴权已通过", tone: "ok" };
    case "required":
      return { text: "需要登录授权", tone: "warn" };
    case "expired":
      return { text: "授权已过期", tone: "error" };
    case "unauthorized":
      return { text: "未授权 (401)", tone: "error" };
    case "forbidden":
      return { text: "无访问权限 (403)", tone: "error" };
    case "network":
      return { text: "网络不可达", tone: "warn" };
    case "timeout":
      return { text: "查询超时", tone: "warn" };
    case "failed":
      return { text: "查询失败", tone: "error" };
    case "unsupported":
      return { text: "当前通道不支持在线查询", tone: "muted" };
    case "empty":
      return { text: "无授权信息", tone: "muted" };
    default:
      return { text: "未知（尚未在线核实）", tone: "muted" };
  }
}

export function modelStatusLabel(status?: string, count = 0): { text: string; tone: Tone } {
  switch (status) {
    case "listed":
      return { text: `已获取 ${count} 个模型`, tone: "accent" };
    case "empty":
      return { text: "目录为空 (0 个模型)", tone: "warn" };
    case "unsupported":
      return { text: "服务不支持模型列表", tone: "muted" };
    case "unauthorized":
      return { text: "未授权获取模型", tone: "error" };
    case "expired":
      return { text: "授权已过期", tone: "error" };
    case "forbidden":
      return { text: "无权获取模型列表", tone: "error" };
    case "network":
      return { text: "网络不可达", tone: "warn" };
    case "timeout":
      return { text: "获取模型超时", tone: "warn" };
    case "failed":
      return { text: "获取模型失败", tone: "error" };
    default:
      return { text: "尚未查询模型目录", tone: "muted" };
  }
}

export function modelSelectionLabel(selection?: string): { text: string; tone: Tone } {
  switch (selection) {
    case "listed":
      return { text: "在当前模型目录中", tone: "ok" };
    case "default":
      return { text: "使用引擎默认模型", tone: "muted" };
    case "unavailable":
      return { text: "不在当前目录中（可能不可用）", tone: "warn" };
    default:
      return { text: "尚未验证", tone: "muted" };
  }
}

export function configSourceLabel(source?: string): string {
  switch (source) {
    case "workspace":
      return "当前论文覆盖";
    case "machine":
      return "本机默认配置";
    default:
      return "自动发现";
  }
}

export function programSourceLabel(source?: string | null): string {
  switch (source) {
    case "manual":
      return "手动指定";
    case "path":
      return "环境变量 PATH";
    case "installed":
      return "本机常见安装目录";
    case "launcher":
      return "启动脚本";
    default:
      return "自动发现";
  }
}

export function capabilityBadge(key: string, status?: string): { text: string; tone: Tone } {
  switch (status) {
    case "ready":
      return { text: "就绪", tone: "ok" };
    case "found":
      return { text: "已发现", tone: "ok" };
    case "verified":
      return { text: "身份已确认", tone: "ok" };
    case "confirmed":
      return { text: "近期调用已确认", tone: "ok" };
    case "listed":
      return { text: "目录已获取", tone: "accent" };
    case "supported":
      return { text: "支持", tone: "ok" };
    case "supported_input":
      return { text: "支持视觉原图输入", tone: "ok" };
    case "supported_readonly_tool":
      return { text: "受控只读读图工具", tone: "accent" };
    case "accepted":
      return { text: "已接受", tone: "ok" };
    case "session":
      return { text: "已有会话", tone: "ok" };
    case "logged_in":
      return { text: "已登录", tone: "ok" };
    case "configured":
      return { text: "已配置", tone: "accent" };
    case "default":
      return { text: "默认", tone: "muted" };
    case "metadata_only":
      return { text: "仅传图题文字（不传原图）", tone: "warn" };
    case "permission_required":
      return { text: "需用户逐次授权", tone: "warn" };
    case "unverified":
      return { text: key === "papilot" ? "仅发现入口（未实测打开）" : "未验证", tone: "warn" };
    case "readonly":
      return { text: "只读", tone: "warn" };
    case "empty":
      return { text: "为空", tone: "warn" };
    case "uninitialized":
      return { text: "未初始化", tone: "warn" };
    case "cache_missing":
      return { text: "缺少本地模型缓存", tone: "warn" };
    case "logged_out":
      return { text: "未登录", tone: "warn" };
    case "required":
      return { text: "待授权", tone: "warn" };
    case "launcher_only":
      return { text: "仅启动脚本", tone: "warn" };
    case "timeout":
      return { text: "超时", tone: "warn" };
    case "network":
      return { text: "网络异常", tone: "warn" };
    case "missing":
      return { text: "未安装 / 缺失", tone: "muted" };
    case "unconfigured":
      return { text: "未配置", tone: "muted" };
    case "unknown":
      return { text: key === "image" ? "能力未知" : "未知", tone: "muted" };
    case "unsupported":
      return { text: "不支持", tone: "muted" };
    case "unavailable":
      return { text: "不可用", tone: "error" };
    case "blocked":
      return { text: "已阻止调用", tone: "error" };
    case "mismatch":
      return { text: "身份冲突", tone: "error" };
    case "invalid_path":
      return { text: "路径无效", tone: "error" };
    case "expired":
      return { text: "已过期", tone: "error" };
    case "unauthorized":
      return { text: "未授权", tone: "error" };
    case "forbidden":
      return { text: "无权限", tone: "error" };
    case "failed":
      return { text: "检查失败", tone: "error" };
    default:
      return { text: status || "未知", tone: "muted" };
  }
}

export function configIssueLabel(issue: string): string {
  const direct: Record<string, string> = {
    yaml: "配置文件语法错误（YAML 解析失败）",
    missing_field: "缺少必填配置字段",
    invalid_field: "存在格式或取值无效的配置字段",
    unknown_field: "存在未识别的未知配置字段",
    legacy: "包含旧版运行时兼容字段",
    legacy_secret: "配置文件中存在明文密钥，请迁移或重建",
    credential: "系统凭据引用缺失或无法解密",
    model: "配置的模型名称格式无效",
    invalid_config: "配置逻辑校验未通过",
    io: "无法读取或写入配置文件",
  };
  if (direct[issue]) return direct[issue];
  const sep = issue.indexOf(":");
  if (sep > 0) {
    const runner = issue.slice(0, sep) as AgentRunnerKind;
    const status = issue.slice(sep + 1);
    const rLabel = RUNNER_LABELS[runner] ?? runner;
    return `${rLabel} 路径或身份异常（${identityLabel(status).text}）`;
  }
  return issue;
}

export const CORE_CAPABILITY_LABELS: Record<string, string> = {
  editing: "文稿读取与编辑权限",
  worktree: "Git 隔离修订工作树",
  literature: "文献全文检索索引",
  embedding: "本地嵌入模型缓存",
  vector: "本地向量语义检索",
  pdf_text: "PDF 文本解析",
  pdf_render: "PDF 原页图像渲染",
  word: "Word 文档转换",
  latex: "LaTeX 文档转换",
  papilot: "Papilot 排版启动入口",
};

export const RUNNER_CAPABILITY_LABELS: Record<string, string> = {
  discovery: "本机程序发现",
  identity: "产品身份核对",
  login: "账号登录状态",
  authorization: "授权状态",
  models: "模型目录获取",
  selection: "当前选中模型",
  text: "文本生成验证",
  image: "图片输入方式",
  tools: "工具调用能力",
  readonly: "只读核验通道",
};
