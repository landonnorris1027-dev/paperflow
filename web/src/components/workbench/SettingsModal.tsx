import { useCallback, useEffect, useState } from "react";
import type { FormEvent } from "react";
import { Check, Copy, KeyRound, ShieldAlert, ShieldCheck } from "lucide-react";

import { api, toApiError, type ApiError } from "../../api/client";
import type {
  AgentOptionsResponse,
  AgentProbeResponse,
  AgentRunnerKind,
  AgentRunnerOption,
  AgentRuntimeSummary,
  DoctorItem,
  DoctorResult,
  ImportReport,
  IndexState,
  JobView,
  LibraryImport,
  ProtocolAgent,
  SearchStatus,
  SlotRow,
} from "../../api/types";
import {
  copyTextToClipboard,
  normalizeCompatBaseUrl,
  runnerAvailabilityTag,
  validateCompatBaseUrl,
  type CompatCredentialMode,
} from "../../lib/agentConfig";
import { useTypography, type PaperFont } from "../../lib/typography";
import { sanitizeWriterMessage } from "../../lib/uiText";
import { cn } from "../../lib/utils";
import { Badge, type Tone } from "../Badge";
import { ErrorBanner } from "../Feedback";
import { Button } from "../ui/button";
import { ModalDialog } from "../ui/dialog";
import { Input } from "../ui/input";
import { Select } from "../ui/select";
import { SegmentedTabs, type TabOption } from "../ui/tabs";
import { ReferenceSearch } from "./ReferenceSearch";

export type SettingsTab = "typography" | "agent" | "library" | "search" | "doctor";

const settingsTabs: TabOption<SettingsTab>[] = [
  { id: "typography", label: "排版偏好" },
  { id: "agent", label: "AI 引擎" },
  { id: "library", label: "索引与资料库" },
  { id: "search", label: "文献检索" },
  { id: "doctor", label: "环境诊断" },
];

const RUNNER_LABELS: Record<string, string> = {
  codex: "Codex CLI",
  claude_code: "Claude Code CLI",
  cursor: "Cursor CLI",
  openai_compat: "OpenAI 兼容 API",
  opencode: "OpenCode",
  antigravity: "antigravity-cli",
};

function isProtocolAgent(runner: string): runner is ProtocolAgent {
  return runner === "codex" || runner === "opencode" || runner === "antigravity";
}

const INDEX_LABELS: Record<IndexState, string> = {
  uninitialized: "工作区未初始化",
  empty: "尚未建立索引",
  stale: "切片配置已更新",
  incomplete: "向量索引待补齐",
  model_mismatch: "本地模型不匹配",
  ready: "索引就绪",
};

function indexTone(state: IndexState): Tone {
  if (state === "ready") return "ok";
  if (state === "empty" || state === "stale") return "warn";
  if (state === "uninitialized") return "muted";
  return "error";
}

function TypographySettingsTab() {
  const { paperFont, setPaperFont } = useTypography();

  const options: Array<{ id: PaperFont; title: string; subtitle: string; sampleClass: string }> = [
    {
      id: "serif",
      title: "学术衬线体（默认）",
      subtitle: "经典纸面排印质感，16px / 1.82 行高，适合长文精读与校稿",
      sampleClass: "font-paper",
    },
    {
      id: "sans",
      title: "系统无衬线",
      subtitle: "清晰现代，15px / 1.78 行高，适合屏幕快速浏览与审阅",
      sampleClass: "font-sans",
    },
  ];

  return (
    <div className="space-y-4">
      <div>
        <h3 className="text-sm font-semibold text-fg">论文画布字体</h3>
        <p className="mt-1 text-xs text-muted">
          使用本机系统字体栈渲染论文画布，仅影响阅读视觉，不改动底层文稿文件。
        </p>
      </div>

      <div className="grid gap-3 sm:grid-cols-2">
        {options.map((opt) => {
          const active = paperFont === opt.id;
          return (
            <button
              key={opt.id}
              type="button"
              aria-pressed={active}
              onClick={() => setPaperFont(opt.id)}
              className={cn(
                "cursor-pointer rounded-lg border p-4 text-left transition-colors",
                active
                  ? "border-accent bg-accent-soft"
                  : "border-line bg-surface hover:bg-surface-subtle",
              )}
            >
              <div className="flex items-center justify-between gap-2">
                <span className="text-sm font-semibold text-fg">{opt.title}</span>
                {active ? <Badge tone="accent">当前</Badge> : null}
              </div>
              <p className="mt-1 text-xs text-muted">{opt.subtitle}</p>
              <p className={cn("mt-3 rounded border border-line bg-surface px-3 py-2 text-sm text-fg", opt.sampleClass)}>
                The measured accuracy reached 94.2% across all benchmarks.
              </p>
            </button>
          );
        })}
      </div>
    </div>
  );
}

function CopyTextButton({ text, label }: { text: string; label: string }) {
  const [copied, setCopied] = useState(false);

  return (
    <Button
      type="button"
      variant="ghost"
      size="xs"
      aria-label={label}
      onClick={() => {
        void copyTextToClipboard(text).then((ok) => {
          if (!ok) return;
          setCopied(true);
          window.setTimeout(() => setCopied(false), 1500);
        });
      }}
      className="h-6 shrink-0 px-1.5 text-[11px] text-muted hover:text-fg"
    >
      {copied ? <Check className="h-3 w-3 text-ok" /> : <Copy className="h-3 w-3" />}
      <span>{copied ? "已复制" : "复制"}</span>
    </Button>
  );
}

function AgentSettingsTab({ onAgentChanged }: { onAgentChanged?: () => void }) {
  const [runtime, setRuntime] = useState<AgentRuntimeSummary | null>(null);
  const [runtimeError, setRuntimeError] = useState<ApiError | null>(null);
  const [optionsData, setOptionsData] = useState<AgentOptionsResponse | null>(null);
  const [runnerOptions, setRunnerOptions] = useState<AgentRunnerOption[]>([]);
  const [selectedRunner, setSelectedRunner] = useState<AgentRunnerKind>("codex");
  const [selectedModel, setSelectedModel] = useState<string>("");
  const [executable, setExecutable] = useState<string>("");
  const [compatBaseUrl, setCompatBaseUrl] = useState<string>("");
  const [compatModel, setCompatModel] = useState<string>("");
  const [compatTimeout, setCompatTimeout] = useState<number | undefined>(undefined);
  const [savedCompatBaseUrl, setSavedCompatBaseUrl] = useState<string | null>(null);
  const [savedCompatHasCredential, setSavedCompatHasCredential] = useState(false);
  const [compatCredentialMode, setCompatCredentialMode] =
    useState<CompatCredentialMode>("new");
  const [newApiKey, setNewApiKey] = useState<string>("");
  const [clearConfirmed, setClearConfirmed] = useState(false);
  const [hasSwitchedAwayFromSaved, setHasSwitchedAwayFromSaved] = useState(false);

  const [probedModels, setProbedModels] = useState<string[]>([]);
  const [lastProbeResult, setLastProbeResult] = useState<AgentProbeResponse | null>(null);
  const [busy, setBusy] = useState(false);
  const [savedNote, setSavedNote] = useState("");
  const [error, setError] = useState<ApiError | null>(null);

  const loadAgent = useCallback(async () => {
    setRuntimeError(null);
    setError(null);
    let hasConfiguredRuntime = false;
    try {
      const settings = await api.agentOptions();
      setOptionsData(settings);
      hasConfiguredRuntime = Boolean(settings.selection || settings.default_runner);
      const normalizedRunners: AgentRunnerOption[] =
        settings.runners && settings.runners.length > 0
          ? settings.runners
          : (settings.agents ?? []).map((id) => ({
              runner: id as AgentRunnerKind,
              label: RUNNER_LABELS[id] ?? id,
              kind: id === "openai_compat" ? "api" : "cli",
              available: true,
              models: [],
            }));
      setRunnerOptions(normalizedRunners);

      const activeRunner =
        settings.default_runner ??
        settings.selection?.runner ??
        (settings.selection?.agent as AgentRunnerKind | undefined) ??
        normalizedRunners[0]?.runner ??
        "codex";
      setSelectedRunner(activeRunner);

      const activeModel =
        settings.selection?.model ??
        settings.runner_models?.[activeRunner] ??
        settings.default_model ??
        "";
      setSelectedModel(activeModel);
      setExecutable(settings.selection?.executable ?? "");

      const compat = settings.openai_compat ?? settings.selection?.openai_compat;
      if (compat) {
        const normUrl = normalizeCompatBaseUrl(compat.base_url ?? "");
        const hasCred = compat.api_key === "***";
        setCompatBaseUrl(compat.base_url ?? "");
        setCompatModel(compat.model ?? "");
        setCompatTimeout(compat.timeout_seconds);
        setSavedCompatBaseUrl(normUrl);
        setSavedCompatHasCredential(hasCred);
        setCompatCredentialMode(hasCred ? "reuse" : "none");
        setNewApiKey("");
        setClearConfirmed(false);
        setHasSwitchedAwayFromSaved(false);
      } else {
        setCompatBaseUrl("");
        setCompatModel("");
        setCompatTimeout(undefined);
        setSavedCompatBaseUrl(null);
        setSavedCompatHasCredential(false);
        setCompatCredentialMode("new");
        setNewApiKey("");
        setClearConfirmed(false);
        setHasSwitchedAwayFromSaved(false);
      }

      const activeRunnerOpt = normalizedRunners.find((r) => r.runner === activeRunner);
      setProbedModels(activeRunnerOpt?.models ?? []);
      setLastProbeResult(null);
    } catch (cause) {
      setError(toApiError(cause));
    }

    if (hasConfiguredRuntime) {
      try {
        const rt = await api.agentRuntime();
        setRuntime(rt);
      } catch (cause) {
        const err = toApiError(cause);
        if (err.code !== "ERR_AGENT_CONFIG_MISSING") {
          setRuntimeError(err);
        } else {
          setRuntime(null);
        }
      }
    } else {
      setRuntime(null);
    }
  }, []);

  useEffect(() => {
    void loadAgent();
  }, [loadAgent]);

  const legacyOnlyMode = Boolean(
    optionsData && (!optionsData.runners || optionsData.runners.length === 0),
  );

  const currentCompatNorm = normalizeCompatBaseUrl(compatBaseUrl);
  const compatUrlError =
    selectedRunner === "openai_compat" ? validateCompatBaseUrl(compatBaseUrl) : null;
  const canReuseSavedCredential = Boolean(
    savedCompatHasCredential &&
      savedCompatBaseUrl &&
      currentCompatNorm === savedCompatBaseUrl &&
      !hasSwitchedAwayFromSaved,
  );
  const needsClearConfirmation = Boolean(
    compatCredentialMode === "none" &&
      savedCompatHasCredential &&
      currentCompatNorm === savedCompatBaseUrl &&
      !hasSwitchedAwayFromSaved &&
      !clearConfirmed,
  );
  const compatCredentialError: string | null = (() => {
    if (selectedRunner !== "openai_compat") return null;
    if (compatUrlError) return compatUrlError;
    if (compatCredentialMode === "pending_choice") {
      return "请为当前服务地址输入新的 API Key，或明确选择「不使用密钥」。";
    }
    if (compatCredentialMode === "reuse" && !canReuseSavedCredential) {
      return "服务地址已变更，原凭据已取消自动沿用，请重新输入或选择不使用密钥。";
    }
    if (compatCredentialMode === "new") {
      if (!newApiKey.trim()) {
        return "请输入 API Key（若当前服务无需密钥，请切换为「明确不使用密钥」）。";
      }
      if (newApiKey.trim() === "***") {
        return "不能将脱敏占位符 *** 作为新密钥提交，请输入真实密钥。";
      }
    }
    if (needsClearConfirmation) {
      return "请勾选确认清空当前服务地址下已保存的密钥后再继续。";
    }
    if (!compatModel.trim() && !selectedModel.trim()) {
      return "请输入 API 模型标识（例如 gpt-4o-mini / example）。";
    }
    return null;
  })();

  function resolveCompatApiKey(): string {
    if (compatCredentialMode === "reuse" && canReuseSavedCredential) {
      return "***";
    }
    if (compatCredentialMode === "none") {
      return "";
    }
    return newApiKey;
  }

  function buildRequestPayload() {
    const trimmedModel = selectedModel.trim() || null;
    const trimmedExe = executable.trim() || null;

    if (legacyOnlyMode && isProtocolAgent(selectedRunner)) {
      return {
        agent: selectedRunner,
        model: trimmedModel,
        executable: trimmedExe,
      };
    }
    if (selectedRunner === "openai_compat") {
      return {
        runner: selectedRunner,
        model: compatModel.trim() || trimmedModel,
        executable: null,
        openai_compat: {
          base_url: compatBaseUrl.trim(),
          api_key: resolveCompatApiKey(),
          model: compatModel.trim() || trimmedModel || "",
          ...(compatTimeout ? { timeout_seconds: compatTimeout } : {}),
        },
      };
    }
    // Omit openai_compat when configuring CLI runners so existing API config is preserved untouched.
    return {
      runner: selectedRunner,
      model: trimmedModel,
      executable: trimmedExe,
    };
  }

  function handleCompatBaseUrlChange(nextUrl: string) {
    const prevNorm = normalizeCompatBaseUrl(compatBaseUrl);
    const nextNorm = normalizeCompatBaseUrl(nextUrl);
    setCompatBaseUrl(nextUrl);
    setLastProbeResult(null);
    setError(null);
    setSavedNote("");
    if (prevNorm !== nextNorm) {
      // Clear any typed secret and disallow reusing old placeholder when URL changes.
      setNewApiKey("");
      setClearConfirmed(false);
      if (savedCompatBaseUrl && nextNorm !== savedCompatBaseUrl) {
        setHasSwitchedAwayFromSaved(true);
      }
      if (prevNorm !== null || savedCompatHasCredential) {
        setCompatCredentialMode("pending_choice");
      }
    }
  }

  async function update(save: boolean) {
    if (selectedRunner === "openai_compat" && compatCredentialError) {
      return;
    }
    setBusy(true);
    setError(null);
    setSavedNote("");
    try {
      const payload = buildRequestPayload();
      if (save) {
        await api.selectAgent(payload);
        setNewApiKey("");
        setSavedNote("AI 引擎配置已保存。");
        await loadAgent();
        onAgentChanged?.();
      } else {
        const result = await api.probeAgent(payload);
        setLastProbeResult(result);
        const modelsList = result.models ?? [];
        setProbedModels(modelsList);
        if (result.available === false) {
          setSavedNote("");
        } else {
          const fallbackModel = result.default_model ?? modelsList[0] ?? "";
          if (!selectedModel && fallbackModel) {
            setSelectedModel(fallbackModel);
          }
          if (selectedRunner === "openai_compat" && !compatModel && fallbackModel) {
            setCompatModel(fallbackModel);
          }
          setSavedNote(
            modelsList.length > 0
              ? `探测通过，发现 ${modelsList.length} 个可用模型。`
              : result.detail || "探测通过，本机可执行环境已确认。",
          );
        }
      }
    } catch (cause) {
      const apiErr = toApiError(cause);
      if (apiErr.code === "ERR_AGENT_CREDENTIAL_MISMATCH") {
        setSavedCompatHasCredential(false);
        setCompatCredentialMode("pending_choice");
        setNewApiKey("");
        setClearConfirmed(false);
      }
      setError(apiErr);
    } finally {
      setBusy(false);
    }
  }

  const currentRunnerOption = runnerOptions.find((r) => r.runner === selectedRunner) ?? null;
  const effectiveStatus = lastProbeResult ?? currentRunnerOption;
  const effectiveAvailable = effectiveStatus ? effectiveStatus.available !== false : true;
  const effectiveExecutable = effectiveStatus?.executable ?? null;
  const effectiveDetail = effectiveStatus?.detail ?? null;
  const knownModels = [
    ...new Set([
      ...(currentRunnerOption?.models ?? []),
      ...probedModels,
      ...(selectedModel ? [selectedModel] : []),
    ]),
  ];
  const compatSubmitDisabled = selectedRunner === "openai_compat" && Boolean(compatCredentialError);

  return (
    <div className="space-y-4">
      <div>
        <h3 className="text-sm font-semibold text-fg">AI 引擎与运行时配置</h3>
        <p className="mt-1 text-xs text-muted">
          默认优先使用本机已登录 CLI（Codex / Claude Code / Cursor），也可按需配置 OpenAI 兼容 API 作为备选。
        </p>
      </div>

      {runtimeError ? (
        <ErrorBanner
          title="无法读取运行时配置"
          code={runtimeError.code}
          message={sanitizeWriterMessage(runtimeError.message)}
          hint={sanitizeWriterMessage(runtimeError.hint)}
        />
      ) : null}

      {runtime ? (
        <div className="rounded-md border border-line bg-surface-subtle p-3 text-xs text-fg-soft">
          <div className="flex flex-wrap gap-x-4 gap-y-1">
            <span>配置版本：v{runtime.version}</span>
            <span>超时阈值：{runtime.timeout_seconds} 秒</span>
            <span>交互模式：{runtime.prompt_mode} → {runtime.output_mode}</span>
            <span>输出格式：{runtime.output_format}</span>
          </div>
        </div>
      ) : null}

      {runnerOptions.length > 0 ? (
        <form
          className="space-y-3 rounded-md border border-line bg-surface p-4"
          onSubmit={(event) => {
            event.preventDefault();
            void update(true);
          }}
        >
          <div className="grid gap-3 sm:grid-cols-2">
            <label className="space-y-1 text-xs">
              <span className="font-medium text-muted">默认 AI 引擎</span>
              <Select
                aria-label="默认 AI 引擎"
                value={selectedRunner}
                disabled={busy}
                onChange={(event) => {
                  const nextRunner = event.target.value as AgentRunnerKind;
                  setSelectedRunner(nextRunner);
                  const opt = runnerOptions.find((r) => r.runner === nextRunner);
                  const savedForRunner = optionsData?.runner_models?.[nextRunner] ?? "";
                  setSelectedModel(savedForRunner || opt?.models?.[0] || "");
                  setProbedModels(opt?.models ?? []);
                  setLastProbeResult(null);
                  setSavedNote("");
                  setError(null);
                }}
              >
                {runnerOptions.map((opt) => (
                  <option key={opt.runner} value={opt.runner}>
                    {opt.label || RUNNER_LABELS[opt.runner] || opt.runner}
                    {runnerAvailabilityTag(opt)}
                  </option>
                ))}
              </Select>
            </label>

            <label className="space-y-1 text-xs">
              <span className="font-medium text-muted">模型选择</span>
              {knownModels.length > 0 ? (
                <Select
                  aria-label="模型选择"
                  value={selectedModel}
                  disabled={busy}
                  onChange={(event) => setSelectedModel(event.target.value)}
                >
                  <option value="">使用引擎默认模型</option>
                  {knownModels.map((model) => (
                    <option key={model} value={model}>
                      {model}
                    </option>
                  ))}
                </Select>
              ) : (
                <Input
                  aria-label="模型名称"
                  value={selectedModel}
                  placeholder="留空使用默认模型，或点击探测"
                  disabled={busy}
                  onChange={(event) => setSelectedModel(event.target.value)}
                />
              )}
            </label>
          </div>

          {selectedRunner !== "openai_compat" ? (
            <>
              <label className="block space-y-1 text-xs">
                <span className="font-medium text-muted">可执行文件路径（留空自动探测）</span>
                <Input
                  value={executable}
                  placeholder="例如 codex / claude / cursor 或完整路径"
                  disabled={busy}
                  onChange={(event) => {
                    setExecutable(event.target.value);
                    setProbedModels([]);
                    setLastProbeResult(null);
                    setSavedNote("");
                  }}
                />
              </label>

              {/* 03 本机程序真实身份与不可用原因展示 */}
              <div
                aria-label="本机程序身份与探测状态"
                className={cn(
                  "space-y-2 rounded-md border p-3 text-xs",
                  effectiveAvailable
                    ? "border-line bg-surface-subtle"
                    : "border-warn/35 bg-warn-soft",
                )}
              >
                <div className="flex flex-wrap items-center justify-between gap-2">
                  <span className="inline-flex items-center gap-1.5 font-semibold text-fg">
                    {effectiveAvailable ? (
                      <ShieldCheck className="h-3.5 w-3.5 text-ok" />
                    ) : (
                      <ShieldAlert className="h-3.5 w-3.5 text-warn" />
                    )}
                    <span>
                      {effectiveAvailable
                        ? "已确认程序身份与可执行路径"
                        : "当前不可用（身份不符或未安装）"}
                    </span>
                  </span>
                  <Badge tone={effectiveAvailable ? "ok" : "warn"} showDot>
                    {effectiveAvailable ? "可用" : "不可用"}
                  </Badge>
                </div>

                {effectiveExecutable ? (
                  <div className="flex items-start justify-between gap-2 rounded border border-line bg-surface px-2.5 py-1.5">
                    <div className="min-w-0 flex-1">
                      <div className="text-[10.5px] font-medium text-muted">已核验程序路径</div>
                      <div className="break-all font-mono text-[11px] text-fg">
                        {effectiveExecutable}
                      </div>
                    </div>
                    <CopyTextButton text={effectiveExecutable} label="复制已核验程序路径" />
                  </div>
                ) : (
                  <p className="text-[11px] text-muted">
                    已解析执行路径：<span className="font-mono">无可用路径</span>
                  </p>
                )}

                {effectiveDetail ? (
                  <div className="flex items-start justify-between gap-2 rounded border border-line bg-surface px-2.5 py-1.5">
                    <div className="min-w-0 flex-1">
                      <div className="text-[10.5px] font-medium text-muted">
                        {effectiveAvailable ? "程序版本与身份" : "实际发现与不可用原因"}
                      </div>
                      <p className="whitespace-pre-wrap break-words font-mono text-[11px] leading-5 text-fg-body">
                        {effectiveDetail}
                      </p>
                    </div>
                    <CopyTextButton text={effectiveDetail} label="复制程序身份与原因说明" />
                  </div>
                ) : null}

                {!effectiveAvailable ? (
                  <p className="text-[11px] leading-5 text-fg-soft">
                    处理建议：请安装对应官方 CLI，或在上方填写合格可执行文件的完整路径后重新探测。
                    若本机存在同名或兼容提示程序（如 Grok Build），系统不会将其当作目标 CLI 自动派发。
                  </p>
                ) : null}

                <p className="text-[10.5px] text-muted">
                  说明：本地探测仅核验程序存在与产品身份，不代表已完成账号登录授权或保证实际模型调用成功。
                </p>
              </div>
            </>
          ) : (
            <div className="space-y-3 rounded-md border border-line bg-surface-subtle p-3">
              <div className="flex flex-wrap items-center justify-between gap-2">
                <div className="flex items-center gap-1.5 text-xs font-semibold text-fg">
                  <KeyRound className="h-3.5 w-3.5 text-accent" />
                  <span>OpenAI 兼容 API 配置（备选）</span>
                </div>
                {canReuseSavedCredential ? (
                  <Badge tone="ok" showDot>
                    系统凭据库已绑定当前地址
                  </Badge>
                ) : null}
              </div>

              <p className="text-[11px] leading-5 text-muted">
                密钥保存在系统凭据库并与工作区及规范化服务地址绑定，工作区配置文件仅留内部引用，不会明文落盘。
              </p>

              <div className="grid gap-2.5 sm:grid-cols-2">
                <label className="space-y-1 text-xs sm:col-span-2">
                  <span className="font-medium text-muted">Base URL</span>
                  <Input
                    aria-label="OpenAI Base URL"
                    value={compatBaseUrl}
                    placeholder="https://api.openai.com/v1 或 http://127.0.0.1:11434/v1"
                    disabled={busy}
                    onChange={(event) => handleCompatBaseUrlChange(event.target.value)}
                  />
                </label>

                <div className="space-y-2 text-xs sm:col-span-2">
                  <span className="block font-medium text-muted">凭据策略（与当前服务地址绑定）</span>

                  <div className="flex flex-wrap gap-3">
                    {canReuseSavedCredential ? (
                      <label className="inline-flex cursor-pointer items-center gap-1.5">
                        <input
                          type="radio"
                          name="compat-cred-mode"
                          checked={compatCredentialMode === "reuse"}
                          disabled={busy}
                          onChange={() => {
                            setCompatCredentialMode("reuse");
                            setNewApiKey("");
                            setClearConfirmed(false);
                            setError(null);
                          }}
                        />
                        <span>沿用当前地址已保存凭据</span>
                      </label>
                    ) : null}

                    <label className="inline-flex cursor-pointer items-center gap-1.5">
                      <input
                        type="radio"
                        name="compat-cred-mode"
                        checked={compatCredentialMode === "new"}
                        disabled={busy}
                        onChange={() => {
                          setCompatCredentialMode("new");
                          setClearConfirmed(false);
                          setError(null);
                        }}
                      />
                      <span>{canReuseSavedCredential ? "输入新 API Key 替换" : "输入 API Key"}</span>
                    </label>

                    <label className="inline-flex cursor-pointer items-center gap-1.5">
                      <input
                        type="radio"
                        name="compat-cred-mode"
                        checked={compatCredentialMode === "none"}
                        disabled={busy}
                        onChange={() => {
                          setCompatCredentialMode("none");
                          setNewApiKey("");
                          setClearConfirmed(false);
                          setError(null);
                        }}
                      />
                      <span>明确不使用密钥</span>
                    </label>
                  </div>

                  {compatCredentialMode === "reuse" && canReuseSavedCredential ? (
                    <p className="rounded border border-ok/30 bg-ok-soft px-2.5 py-1.5 text-[11px] text-fg-soft">
                      已为当前服务地址（<span className="font-mono">{currentCompatNorm}</span>）保存安全凭据。探测与保存将继续安全复用该引用，无需重复输入；如需替换，请在下方直接输入新密钥。
                    </p>
                  ) : null}

                  {compatCredentialMode === "new" || compatCredentialMode === "reuse" ? (
                    <label className="block space-y-1">
                      <span className="text-[11px] text-muted">
                        OpenAI API Key（仅提交到系统凭据库，不写入本地浏览器存储）
                      </span>
                      <Input
                        aria-label="OpenAI API Key"
                        type="password"
                        autoComplete="off"
                        value={newApiKey}
                        placeholder={
                          compatCredentialMode === "reuse" && canReuseSavedCredential
                            ? "已绑定当前地址凭据（留空沿用，输入新密钥将替换）"
                            : "请输入新的 API Key"
                        }
                        disabled={busy}
                        onChange={(event) => {
                          const nextKey = event.target.value;
                          setNewApiKey(nextKey);
                          if (nextKey.length > 0) {
                            setCompatCredentialMode("new");
                          } else if (canReuseSavedCredential) {
                            setCompatCredentialMode("reuse");
                          }
                          setError(null);
                        }}
                      />
                    </label>
                  ) : null}

                  {compatCredentialMode === "none" ? (
                    <div className="space-y-1.5 rounded border border-line bg-surface px-2.5 py-2 text-[11px] text-fg-soft">
                      <p>探测与生成请求将不携带 Authorization 授权头。</p>
                      {savedCompatHasCredential &&
                      currentCompatNorm === savedCompatBaseUrl &&
                      !hasSwitchedAwayFromSaved ? (
                        <label className="inline-flex cursor-pointer items-center gap-1.5 font-medium text-warn">
                          <input
                            type="checkbox"
                            checked={clearConfirmed}
                            disabled={busy}
                            onChange={(event) => setClearConfirmed(event.target.checked)}
                          />
                          <span>确认清空当前地址下已保存的密钥绑定</span>
                        </label>
                      ) : null}
                    </div>
                  ) : null}

                  {compatCredentialMode === "pending_choice" ? (
                    <p role="status" className="rounded border border-warn/35 bg-warn-soft px-2.5 py-1.5 text-[11px] text-warn">
                      服务地址已变化或尚未选择凭据策略：已清除旧输入与占位状态，请选择「输入 API Key」或「明确不使用密钥」后再探测或保存。
                    </p>
                  ) : null}
                </div>

                <label className="space-y-1 text-xs sm:col-span-2">
                  <span className="font-medium text-muted">API 模型标识</span>
                  <Input
                    aria-label="OpenAI 模型"
                    value={compatModel}
                    placeholder="例如 gpt-4o-mini / qwen2.5"
                    disabled={busy}
                    onChange={(event) => {
                      const val = event.target.value;
                      setCompatModel(val);
                      setSelectedModel(val);
                    }}
                  />
                </label>
              </div>

              {compatCredentialError && compatCredentialMode !== "pending_choice" ? (
                <p role="status" className="text-[11px] text-warn">
                  {compatCredentialError}
                </p>
              ) : null}
            </div>
          )}

          <div className="flex flex-wrap items-center gap-2 pt-1">
            <Button
              type="button"
              variant="outline"
              size="sm"
              disabled={busy || compatSubmitDisabled}
              onClick={() => void update(false)}
            >
              {busy ? "探测中…" : "在线探测可用性"}
            </Button>
            <Button
              type="submit"
              variant="primary"
              size="sm"
              disabled={busy || compatSubmitDisabled}
            >
              保存配置
            </Button>
            {savedNote ? (
              <span role="status" className="text-xs text-ok">
                {savedNote}
              </span>
            ) : null}
          </div>
        </form>
      ) : (
        <p className="rounded-md border border-line bg-surface-subtle p-3 text-xs text-muted">
          正在读取可用 AI 引擎列表，请确认本地服务已就绪。
        </p>
      )}

      {error ? (
        <ErrorBanner title="Agent 配置异常" code={error.code} message={error.message} hint={error.hint} />
      ) : null}
    </div>
  );
}

function LibraryAndIndexTab({ onImported }: { onImported?: () => void }) {
  const [status, setStatus] = useState<SearchStatus | null>(null);
  const [job, setJob] = useState<JobView | null>(null);
  const [indexError, setIndexError] = useState<ApiError | null>(null);
  const [source, setSource] = useState<LibraryImport["source"]>("bbt");
  const [importing, setImporting] = useState(false);
  const [importReport, setImportReport] = useState<ImportReport | null>(null);
  const [importError, setImportError] = useState<ApiError | null>(null);

  const loadStatus = useCallback(async () => {
    try {
      const next = await api.searchStatus();
      setStatus(next);
      if (next.last_job) setJob(next.last_job);
    } catch (cause) {
      setIndexError(toApiError(cause));
    }
  }, []);

  useEffect(() => {
    void loadStatus();
  }, [loadStatus]);

  const activeJob = job && (job.status === "queued" || job.status === "running");

  useEffect(() => {
    if (!job || !activeJob) return;
    let cancelled = false;
    const timer = window.setTimeout(async () => {
      try {
        const res = await api.job(job.job_id);
        if (cancelled) return;
        setJob(res.job);
        if (res.job.status === "succeeded" || res.job.status === "failed") {
          await loadStatus();
        }
      } catch (cause) {
        if (!cancelled) setIndexError(toApiError(cause));
      }
    }, 800);
    return () => {
      cancelled = true;
      window.clearTimeout(timer);
    };
  }, [activeJob, job, loadStatus]);

  async function startIndex() {
    if (activeJob) return;
    setIndexError(null);
    try {
      const res = await api.startIndex(false);
      setJob(res.job);
    } catch (cause) {
      setIndexError(toApiError(cause));
    }
  }

  async function handleImport(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (importing) return;
    const data = new FormData(event.currentTarget);
    const readField = (name: string) => (data.get(name) as string | null)?.trim() || undefined;
    setImporting(true);
    setImportReport(null);
    setImportError(null);
    try {
      const res = await api.importReferences({
        source,
        library_path: readField("library_path"),
        bib_path: readField("bib_path"),
        pdf_dir: readField("pdf_dir"),
      });
      setImportReport(res.report);
      onImported?.();
      await loadStatus();
    } catch (cause) {
      setImportError(toApiError(cause));
    } finally {
      setImporting(false);
    }
  }

  const index = status?.index;

  return (
    <div className="space-y-5">
      <section className="space-y-3 rounded-md border border-line bg-surface p-4">
        <div className="flex flex-wrap items-center justify-between gap-2">
          <div>
            <h3 className="text-sm font-semibold text-fg">本地文献检索索引</h3>
            <p className="mt-0.5 text-xs text-muted">
              100% 本地零 Token 解析 PDF 与构建向量切片索引。
            </p>
          </div>
          <Button
            variant="primary"
            size="sm"
            disabled={Boolean(activeJob)}
            onClick={() => void startIndex()}
          >
            {activeJob ? "正在构建索引…" : "更新 / 重建索引"}
          </Button>
        </div>

        {indexError ? (
          <ErrorBanner title="索引状态异常" code={indexError.code} message={indexError.message} hint={indexError.hint} />
        ) : null}

        {index ? (
          <dl className="grid grid-cols-2 gap-3 rounded-md border border-line bg-surface-subtle p-3 text-xs sm:grid-cols-4">
            <div>
              <dt className="text-muted">索引状态</dt>
              <dd className="mt-1">
                <Badge tone={indexTone(index.state)} showDot>{INDEX_LABELS[index.state]}</Badge>
              </dd>
            </div>
            <div>
              <dt className="text-muted">文献 / 页数</dt>
              <dd className="mt-1 font-mono text-fg">{index.references} 篇 / {index.pages} 页</dd>
            </div>
            <div>
              <dt className="text-muted">切片 / 向量</dt>
              <dd className="mt-1 font-mono text-fg">{index.chunks} / {index.vectors}</dd>
            </div>
            <div>
              <dt className="text-muted">Embedding 模型</dt>
              <dd className="mt-1 truncate font-mono text-fg" title={index.model_name ?? ""}>
                {index.model_name ?? "—"}
              </dd>
            </div>
          </dl>
        ) : null}

        {job?.error ? (
          <ErrorBanner title="索引构建失败" code={job.error.error_code} message={job.error.message} hint={job.error.hint} />
        ) : null}
      </section>

      <section className="space-y-3 rounded-md border border-line bg-surface p-4">
        <div>
          <h3 className="text-sm font-semibold text-fg">导入参考文献与 PDF</h3>
          <p className="mt-0.5 text-xs text-muted">
            只读读取 Better BibTeX 导出或本地 PDF 目录（留空使用工作区默认路径）。
          </p>
        </div>

        <form className="space-y-3" onSubmit={(event) => void handleImport(event)}>
          <div className="flex flex-wrap gap-4 text-xs">
            <label className="inline-flex cursor-pointer items-center gap-2">
              <input type="radio" name="source" checked={source === "bbt"} onChange={() => setSource("bbt")} />
              <span>Better BibTeX JSON</span>
            </label>
            <label className="inline-flex cursor-pointer items-center gap-2">
              <input type="radio" name="source" checked={source === "dir"} onChange={() => setSource("dir")} />
              <span>本地 PDF 目录</span>
            </label>
          </div>

          <div className="grid gap-3 sm:grid-cols-2">
            {source === "bbt" ? (
              <label className="space-y-1 text-xs">
                <span className="text-muted">BBT JSON 路径</span>
                <Input name="library_path" placeholder="refs/library.json" disabled={importing} />
              </label>
            ) : (
              <label className="space-y-1 text-xs">
                <span className="text-muted">PDF 目录路径</span>
                <Input name="pdf_dir" placeholder="refs/pdfs" disabled={importing} />
              </label>
            )}
            <label className="space-y-1 text-xs">
              <span className="text-muted">BibTeX 路径</span>
              <Input name="bib_path" placeholder="refs/references.bib" disabled={importing} />
            </label>
          </div>

          <Button type="submit" variant="outline" size="sm" disabled={importing}>
            {importing ? "导入中…" : "导入文献"}
          </Button>
        </form>

        {importError ? (
          <ErrorBanner title="导入失败" code={importError.code} message={importError.message} hint={importError.hint} />
        ) : null}

        {importReport ? (
          <p role="status" className="text-xs text-ok">
            导入完成：新增 {importReport.imported} · 更新 {importReport.updated} · 复用 {importReport.reused} · 解析 {importReport.parsed_pages} 页
          </p>
        ) : null}
      </section>
    </div>
  );
}

function DoctorList({ title, items }: { title: string; items: DoctorItem[] }) {
  return (
    <div className="space-y-2">
      <h4 className="text-xs font-semibold text-fg">{title}</h4>
      <ul className="grid gap-2 text-xs sm:grid-cols-2">
        {items.map((item) => (
          <li key={item.name} className="rounded-md border border-line bg-surface p-2.5">
            <div className="flex items-center justify-between gap-2">
              <span className="font-medium text-fg">{item.name}</span>
              <Badge tone={item.status === "ok" ? "ok" : "warn"} showDot>
                {item.status}
              </Badge>
            </div>
            <p className="mt-1 break-words text-[11px] text-muted">{item.detail}</p>
          </li>
        ))}
      </ul>
    </div>
  );
}

function DoctorSettingsTab() {
  const [strict, setStrict] = useState(false);
  const [scope, setScope] = useState<"all" | "core" | "optional">("all");
  const [busy, setBusy] = useState(false);
  const [result, setResult] = useState<DoctorResult | null>(null);
  const [error, setError] = useState<ApiError | null>(null);

  const diagnose = useCallback(async (strictMode: boolean, targetScope: "all" | "core" | "optional" = "all") => {
    setBusy(true);
    setError(null);
    try {
      setResult(
        targetScope === "all"
          ? await api.doctor(strictMode)
          : await api.doctor(strictMode, targetScope),
      );
    } catch (cause) {
      setError(toApiError(cause));
    } finally {
      setBusy(false);
    }
  }, []);

  useEffect(() => {
    void diagnose(false, "all");
  }, [diagnose]);

  const missingTools = (result?.tools ?? []).filter((t) => t.status !== "ok");

  return (
    <div className="space-y-4">
      <div className="flex flex-wrap items-center justify-between gap-2">
          <div>
            <h3 className="text-sm font-semibold text-fg">环境诊断与按需外部工具</h3>
            <p className="mt-0.5 text-xs text-muted">
              基础本地数据库、PDF 解析与版本对比零外部依赖；Word 导出与 LaTeX/Papilot 排版按需启用。
            </p>
          </div>
        <Button variant="primary" size="sm" disabled={busy} onClick={() => void diagnose(strict, scope)}>
          {busy ? "检测中…" : "重新诊断"}
        </Button>
      </div>

      <div className="flex flex-wrap items-center justify-between gap-3">
        <div className="flex items-center gap-1.5 text-xs" role="group" aria-label="诊断范围">
          {(
            [
              { id: "all", label: "全部检查" },
              { id: "core", label: "仅核心能力" },
              { id: "optional", label: "仅外部排版工具" },
            ] as const
          ).map((item) => (
            <Button
              key={item.id}
              variant={scope === item.id ? "soft" : "outline"}
              size="xs"
              disabled={busy}
              onClick={() => {
                setScope(item.id);
                void diagnose(strict, item.id);
              }}
            >
              {item.label}
            </Button>
          ))}
        </div>

        <label className="inline-flex cursor-pointer items-center gap-2 text-xs text-fg-soft">
          <input
            type="checkbox"
            checked={strict}
            disabled={busy}
            onChange={(event) => {
              const next = event.target.checked;
              setStrict(next);
              void diagnose(next, scope);
            }}
          />
          <span>严格模式（要求外部排版工具完整可用）</span>
        </label>
      </div>

      {error ? (
        <ErrorBanner title="环境诊断失败" code={error.code} message={error.message} hint={error.hint} />
      ) : null}

      {missingTools.length > 0 ? (
        <div className="rounded-md border border-line bg-surface-subtle p-3 text-xs text-fg-soft">
          <p className="font-medium text-fg">按需依赖安装提示</p>
          <p className="mt-1 text-muted">
            以下可选工具尚未检测到：{missingTools.map((t) => t.name).join("、")}。基础写作、文献阅读与实验表核验不受影响；
            如需导出导师 Word 稿请安装 Pandoc 3.x，如需投稿 LaTeX 编译与精细排版请安装 TeX 发行版与 Papilot。
          </p>
        </div>
      ) : null}

      {result ? (
        <div className="space-y-4">
          <p role="status" className="text-xs font-medium text-fg">
            诊断状态：{result.passed ? "全部基础检查通过" : "存在待处理项"}
          </p>
          {result.checks.length > 0 ? (
            <DoctorList title="核心运行时与工作区" items={result.checks} />
          ) : null}
          {result.tools.length > 0 || (result.features ?? []).length > 0 ? (
            <DoctorList title="外部排版与工具链" items={[...result.tools, ...(result.features ?? [])]} />
          ) : null}
        </div>
      ) : null}
    </div>
  );
}

export function SettingsModal({
  open,
  initialTab = "typography",
  onClose,
  onMaterialsChanged,
  onAgentChanged,
  sections,
  sectionsLoading,
  onSearchResult,
}: {
  open: boolean;
  initialTab?: SettingsTab;
  onClose: () => void;
  onMaterialsChanged?: () => void;
  onAgentChanged?: () => void;
  sections: SlotRow[];
  sectionsLoading: boolean;
  onSearchResult: (citeKey: string, page: number) => void;
}) {
  const [tab, setTab] = useState<SettingsTab>(initialTab);

  useEffect(() => {
    if (open) setTab(initialTab);
  }, [open, initialTab]);

  return (
    <ModalDialog
      open={open}
      onClose={onClose}
      title="工作台设置"
      description="配置排版字体、本机 AI 引擎、文献索引与运行环境诊断。"
      maxWidthClass="max-w-3xl"
    >
      <div className="space-y-5">
        <SegmentedTabs
          tabs={settingsTabs}
          value={tab}
          onChange={setTab}
          ariaLabel="设置分类"
          className="flex-wrap"
        />
        {tab === "typography" ? <TypographySettingsTab /> : null}
        {tab === "agent" ? <AgentSettingsTab onAgentChanged={onAgentChanged} /> : null}
        {tab === "library" ? <LibraryAndIndexTab onImported={onMaterialsChanged} /> : null}
        {tab === "search" ? <ReferenceSearch sections={sections} loading={sectionsLoading} onOpenResult={onSearchResult} /> : null}
        {tab === "doctor" ? <DoctorSettingsTab /> : null}
      </div>
    </ModalDialog>
  );
}
