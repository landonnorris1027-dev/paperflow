import { useHiddenRunners } from "./inspector/pickerMemory";
import { RunnerMark } from "./inspector/ModelPicker";
import { useCallback, useEffect, useRef, useState } from "react";
import {
  AlertTriangle,
  Check,
  Copy,
  KeyRound,
  LogIn,
  RefreshCw,
  RotateCcw,
  ShieldAlert,
  ShieldCheck,
  Terminal,
  Wrench,
} from "lucide-react";

import { api, toApiError, type ApiError } from "../../api/client";
import type {
  AgentConfigReport,
  AgentMode,
  AgentOptionsResponse,
  AgentProbeResponse,
  AgentRunnerKind,
  AgentRunnerOption,
  AgentRuntimeSummary,
  AgentSelectRequest,
  LoginStatus,
  ProtocolAgent,
} from "../../api/types";
import {
  MODE_LABELS,
  RUNNER_LABELS,
  allowedModesForRunner,
  authorizationLabel,
  capabilityBadge,
  configIssueLabel,
  configSourceLabel,
  copyTextToClipboard,
  identityLabel,
  loginLabel,
  modelSelectionLabel,
  modelStatusLabel,
  normalizeCompatBaseUrl,
  programSourceLabel,
  runnerAvailabilityTag,
  validateCompatBaseUrl,
  type CompatCredentialMode,
} from "../../lib/agentConfig";
import { sanitizeWriterMessage } from "../../lib/uiText";
import { cn } from "../../lib/utils";
import { Badge } from "../Badge";
import { ErrorBanner } from "../Feedback";
import { Button } from "../ui/button";
import { Input } from "../ui/input";
import { Select } from "../ui/select";

type CapabilityFilter = "all" | "text" | "readonly" | "tools" | "image";

const CAPABILITY_FILTERS: ReadonlyArray<{ id: CapabilityFilter; label: string }> = [
  { id: "all", label: "全部引擎" },
  { id: "text", label: "文本生成" },
  { id: "readonly", label: "只读核验" },
  { id: "tools", label: "工具调用" },
  { id: "image", label: "图片输入" },
];

const LOGIN_STATE_LABELS: Record<LoginStatus["state"], string> = {
  starting: "正在启动官方登录会话…",
  waiting: "等待授权完成（可在浏览器或设备页面确认）…",
  completed: "登录已完成",
  failed: "登录未完成",
  cancelled: "已取消登录",
  timeout: "登录超时",
};

function isProtocolAgent(runner: string): runner is ProtocolAgent {
  return runner === "codex" || runner === "opencode" || runner === "antigravity";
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

function formatCallTime(unixSeconds: number): string {
  try {
    return new Date(unixSeconds * 1000).toLocaleString();
  } catch {
    return String(unixSeconds);
  }
}

export function AgentCenterTab({
  onAgentChanged,
  workspaceKey,
}: {
  onAgentChanged?: (write?: () => Promise<unknown>) => Promise<boolean>;
  workspaceKey?: string | null;
}) {
  const { hidden, toggle } = useHiddenRunners();
  const [runtime, setRuntime] = useState<AgentRuntimeSummary | null>(null);
  const [runtimeError, setRuntimeError] = useState<ApiError | null>(null);
  const [optionsData, setOptionsData] = useState<AgentOptionsResponse | null>(null);
  const [runnerOptions, setRunnerOptions] = useState<AgentRunnerOption[]>([]);
  const [capabilityFilter, setCapabilityFilter] = useState<CapabilityFilter>("all");
  const [loadingOptions, setLoadingOptions] = useState(false);

  const [selectedRunner, setSelectedRunner] = useState<AgentRunnerKind>("codex");
  const [saveScope, setSaveScope] = useState<"workspace" | "machine">("workspace");
  const [selectedMode, setSelectedMode] = useState<AgentMode>("exec");
  const [selectedModel, setSelectedModel] = useState<string>("");
  const [manualModelMode, setManualModelMode] = useState(false);

  const [executable, setExecutable] = useState<string>("");
  const [initialExecutable, setInitialExecutable] = useState<string>("");
  const [executableEdited, setExecutableEdited] = useState(false);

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

  const [probedResults, setProbedResults] = useState<
    Partial<Record<AgentRunnerKind, AgentProbeResponse>>
  >({});
  const [busy, setBusy] = useState(false);
  const [savedNote, setSavedNote] = useState("");
  const [error, setError] = useState<ApiError | null>(null);

  // 07 Login lifecycle state
  const [loginConfirmMethod, setLoginConfirmMethod] = useState<"browser" | "device" | null>(null);
  const [loginStatus, setLoginStatus] = useState<LoginStatus | null>(null);
  const [loginBusy, setLoginBusy] = useState(false);
  const [loginError, setLoginError] = useState<ApiError | null>(null);

  // 11 Config validation & self-rescue state
  const [configScope, setConfigScope] = useState<"workspace" | "machine">("workspace");
  const [configReport, setConfigReport] = useState<AgentConfigReport | null>(null);
  const [configError, setConfigError] = useState<ApiError | null>(null);
  const [configNotice, setConfigNotice] = useState<string>("");
  const [configBusy, setConfigBusy] = useState(false);
  const [confirmAction, setConfirmAction] = useState<"backup" | "reset" | null>(null);

  const statusRef = useRef<HTMLSpanElement>(null);
  useEffect(() => {
    if (savedNote && document.activeElement === document.body) {
      statusRef.current?.closest("dialog")?.querySelector<HTMLButtonElement>("button")?.focus();
    }
  }, [savedNote]);
  const loadEpochRef = useRef(0);
  const loginEpochRef = useRef(0);
  const loginTimerRef = useRef<number | null>(null);
  const mountedRef = useRef(true);
  const selectedRunnerRef = useRef<AgentRunnerKind>(selectedRunner);
  selectedRunnerRef.current = selectedRunner;

  useEffect(() => {
    mountedRef.current = true;
    return () => {
      mountedRef.current = false;
      if (loginTimerRef.current !== null) {
        window.clearTimeout(loginTimerRef.current);
        loginTimerRef.current = null;
      }
    };
  }, []);

  const syncRunnerForm = useCallback(
    (
      runner: AgentRunnerKind,
      settings: AgentOptionsResponse,
      runners: AgentRunnerOption[],
    ) => {
      const opt = runners.find((r) => r.runner === runner);
      const isDefaultRunner =
        settings.default_runner === runner || settings.selection?.runner === runner;
      const savedModel =
        (isDefaultRunner ? settings.selection?.model : undefined) ??
        opt?.selected_model ??
        settings.runner_models?.[runner] ??
        (isDefaultRunner ? settings.default_model : undefined) ??
        "";
      setSelectedModel(savedModel ?? "");
      const known = opt?.models ?? [];
      setManualModelMode(Boolean(savedModel && known.length > 0 && !known.includes(savedModel)));

      const allowed = allowedModesForRunner(runner);
      const optMode = opt?.mode;
      if (optMode && allowed.includes(optMode as AgentMode)) {
        setSelectedMode(optMode as AgentMode);
      } else if (allowed.length > 0) {
        setSelectedMode(allowed[0]);
      }

      const runnerCfgPath =
        opt?.configured_path ??
        (isDefaultRunner ? settings.selection?.executable : null) ??
        "";
      setExecutable(runnerCfgPath ?? "");
      setInitialExecutable(runnerCfgPath ?? "");
      setExecutableEdited(false);
    },
    [],
  );

  const loadConfigReport = useCallback(
    async (scope: "workspace" | "machine", opts?: { preserveError?: boolean }) => {
      try {
        const report = await api.agentConfig({ action: "validate", scope });
        if (!mountedRef.current) return;
        setConfigReport(report);
        if (!opts?.preserveError) {
          setConfigError(null);
        }
      } catch (cause) {
        if (!mountedRef.current) return;
        setConfigError(toApiError(cause));
      }
    },
    [],
  );

  const loadAgent = useCallback(
    async (opts?: {
      refresh?: boolean;
      capability?: CapabilityFilter;
      preserveRunner?: boolean;
      retainLoginProbe?: boolean;
    }) => {
      const epoch = ++loadEpochRef.current;
      const cap = opts?.capability ?? capabilityFilter;
      setLoadingOptions(true);
      if (!opts?.retainLoginProbe && (opts?.capability !== undefined || opts?.refresh)) {
        setProbedResults({});
      }
      setRuntimeError(null);
      setError(null);

      let hasConfiguredRuntime = false;
      try {
        const settings = await api.agentOptions({
          refresh: opts?.refresh ? true : undefined,
          capability: cap === "all" ? undefined : cap,
        });
        if (!mountedRef.current || epoch !== loadEpochRef.current) return;
        setOptionsData(settings);
        if (settings.config && configScope === "workspace") {
          setConfigReport(settings.config);
        }
        hasConfiguredRuntime = Boolean(settings.selection || settings.default_runner);

        const normalizedRunners: AgentRunnerOption[] =
          settings.runners !== undefined
            ? settings.runners
            : (settings.agents ?? []).map((id) => ({
                runner: id as AgentRunnerKind,
                label: RUNNER_LABELS[id as AgentRunnerKind] ?? id,
                kind: id === "openai_compat" ? "api" : "cli",
                available: false,
                models: [],
              }));
        setRunnerOptions(normalizedRunners);

        const preferred = opts?.preserveRunner ? selectedRunnerRef.current : undefined;
        const defaultId = settings.default_runner ?? settings.selection?.runner ?? settings.selection?.agent;
        const nextRunner = [preferred, defaultId].find(
          (id): id is AgentRunnerKind => normalizedRunners.some((r) => r.runner === id),
        ) ?? normalizedRunners[0]?.runner ?? "codex";
        if (nextRunner !== selectedRunnerRef.current || !normalizedRunners.length) {
          setSavedNote("");
          setLoginConfirmMethod(null);
          setLoginStatus(null);
          setLoginError(null);
          if (nextRunner === "openai_compat") setSaveScope("workspace");
        }
        setSelectedRunner(nextRunner);
        syncRunnerForm(nextRunner, settings, normalizedRunners);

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
      } catch (cause) {
        if (!mountedRef.current || epoch !== loadEpochRef.current) return;
        setRunnerOptions([]);
        setError(toApiError(cause));
      } finally {
        if (mountedRef.current && epoch === loadEpochRef.current) {
          setLoadingOptions(false);
        }
      }

      if (hasConfiguredRuntime) {
        try {
          const rt = await api.agentRuntime();
          if (!mountedRef.current || epoch !== loadEpochRef.current) return;
          setRuntime(rt);
        } catch (cause) {
          if (!mountedRef.current || epoch !== loadEpochRef.current) return;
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
    },
    [capabilityFilter, configScope, syncRunnerForm],
  );

  useEffect(() => {
    loginEpochRef.current += 1;
    if (loginTimerRef.current !== null) {
      window.clearTimeout(loginTimerRef.current);
      loginTimerRef.current = null;
    }
    setLoginStatus(null);
    setLoginBusy(false);
    setLoginError(null);
    setLoginConfirmMethod(null);
    setProbedResults({});
    void loadAgent({ preserveRunner: false });
    void loadConfigReport(configScope);
  }, [workspaceKey]); // eslint-disable-line react-hooks/exhaustive-deps

  const legacyOnlyMode = Boolean(
    optionsData && optionsData.runners === undefined,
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

  function buildSavePayload(overrideExe?: string | null): AgentSelectRequest {
    const trimmedModel = selectedModel.trim() || null;
    const trimmedExe =
      overrideExe !== undefined ? overrideExe : executable.trim() || null;

    if (legacyOnlyMode && isProtocolAgent(selectedRunner)) {
      return {
        agent: selectedRunner,
        model: trimmedModel,
        ...(executableEdited || overrideExe !== undefined ? { executable: trimmedExe } : {}),
      };
    }
    if (selectedRunner === "openai_compat") {
      return {
        runner: selectedRunner,
        scope: "workspace",
        ...(optionsData?.config?.revision ? { revision: optionsData.config.revision } : {}),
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
    const payload: AgentSelectRequest = {
      runner: selectedRunner,
      scope: saveScope,
      mode: selectedMode,
      model: trimmedModel,
    };
    if (saveScope === "workspace" && optionsData?.config?.revision) {
      payload.revision = optionsData.config.revision;
    }
    if (executableEdited || overrideExe !== undefined) {
      payload.executable = trimmedExe;
    }
    return payload;
  }

  function buildProbePayload(online: boolean) {
    const trimmedModel = selectedModel.trim() || null;
    const trimmedExe = executable.trim() || null;
    if (selectedRunner === "openai_compat") {
      return {
        runner: selectedRunner,
        online,
        refresh: true,
        model: compatModel.trim() || trimmedModel,
        openai_compat: {
          base_url: compatBaseUrl.trim(),
          api_key: resolveCompatApiKey(),
          model: compatModel.trim() || trimmedModel || "",
          ...(compatTimeout ? { timeout_seconds: compatTimeout } : {}),
        },
      };
    }
    return {
      runner: selectedRunner,
      online,
      refresh: true,
      model: trimmedModel,
      ...(executableEdited ? { executable: trimmedExe } : {}),
    };
  }

  function handleCompatBaseUrlChange(nextUrl: string) {
    const prevNorm = normalizeCompatBaseUrl(compatBaseUrl);
    const nextNorm = normalizeCompatBaseUrl(nextUrl);
    setCompatBaseUrl(nextUrl);
    setProbedResults((prev) => {
      const next = { ...prev };
      delete next.openai_compat;
      return next;
    });
    setError(null);
    setSavedNote("");
    if (prevNorm !== nextNorm) {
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

  const formLocked = busy || loadingOptions || configBusy;

  function handleSelectRunnerTab(nextRunner: AgentRunnerKind) {
    if (formLocked) return;
    loginEpochRef.current += 1;
    if (loginTimerRef.current !== null) {
      window.clearTimeout(loginTimerRef.current);
      loginTimerRef.current = null;
    }
    setLoginConfirmMethod(null);
    setLoginBusy(false);
    setLoginError(null);
    if (loginStatus && (loginStatus.state === "starting" || loginStatus.state === "waiting")) {
      // Stop polling in UI for previous runner without hiding error states unnecessarily
      setLoginStatus(null);
    } else {
      setLoginStatus(null);
    }

    setSelectedRunner(nextRunner);
    if (nextRunner === "openai_compat" && saveScope === "machine") {
      setSaveScope("workspace");
    }
    if (optionsData) {
      syncRunnerForm(nextRunner, optionsData, runnerOptions);
    }
    setSavedNote("");
    setError(null);
  }

  async function runProbe(online: boolean) {
    if (formLocked) return;
    const epoch = loadEpochRef.current;
    const stillCurrent = () => mountedRef.current && epoch === loadEpochRef.current
      && selectedRunnerRef.current === selectedRunner;
    if (selectedRunner === "openai_compat" && compatCredentialError) return;
    setBusy(true);
    setError(null);
    setSavedNote("");
    try {
      const result = await api.probeAgent(buildProbePayload(online));
      if (!stillCurrent()) return;
      setProbedResults((prev) => ({ ...prev, [selectedRunner]: result }));
      const modelsList = result.models ?? [];
      if (result.available !== false) {
        const fallbackModel = result.default_model ?? (modelsList.length === 1 ? modelsList[0] : "");
        if (!selectedModel && fallbackModel) {
          setSelectedModel(fallbackModel);
        }
        if (selectedRunner === "openai_compat" && !compatModel && fallbackModel) {
          setCompatModel(fallbackModel);
        }
        setSavedNote(
          modelsList.length > 0
            ? `${online ? "在线" : "本地"}探测完成，当前目录返回 ${modelsList.length} 个模型。`
            : result.detail || `${online ? "在线" : "本地"}探测完成，请查看分项状态。`,
        );
      }
    } catch (cause) {
      if (!stillCurrent()) return;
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

  async function applyConfig(write: () => Promise<unknown>) {
    if (!onAgentChanged) {
      await write();
    } else if (!await onAgentChanged(write)) {
      throw new Error("配置已写入，但工作台未能刷新。请点击“刷新发现”后重新预览。");
    }
  }

  async function saveSelection(overrideExe?: string | null) {
    if (!currentRunnerOption || loadingOptions || busy) return;
    if (selectedRunner === "openai_compat" && compatCredentialError) return;
    if (saveScope === "machine" && selectedRunner === "openai_compat") {
      setError(
        toApiError(new Error("本机默认配置仅支持内置 CLI 引擎，OpenAI 兼容接口请保存在当前论文工作区。")),
      );
      return;
    }
    setBusy(true);
    setError(null);
    setSavedNote("");
    try {
      await applyConfig(() => api.selectAgent(buildSavePayload(overrideExe)));
      setNewApiKey("");
      setSavedNote(
        saveScope === "machine"
          ? "已保存为本机默认 AI 引擎配置。"
          : "AI 引擎配置已保存至当前论文工作区。",
      );
      await loadAgent({ refresh: true, preserveRunner: true });
      await loadConfigReport(configScope);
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

  async function handleInheritWorkspace() {
    if (busy || loadingOptions || !currentRunnerOption) return;
    setBusy(true);
    setError(null);
    setSavedNote("");
    try {
      await applyConfig(() => api.selectAgent({
        runner: selectedRunner,
        inherit: true,
        ...(optionsData?.config?.revision ? { revision: optionsData.config.revision } : {}),
      }));
      setSavedNote("已撤销当前论文覆盖，恢复继承本机默认或自动发现配置。");
      await loadAgent({ refresh: true, preserveRunner: true });
      await loadConfigReport(configScope);
    } catch (cause) {
      setError(toApiError(cause));
    } finally {
      setBusy(false);
    }
  }

  const pollLoginAttempt = useCallback(
    async (attempt: string, runner: AgentRunnerKind, epoch: number) => {
      if (!mountedRef.current || epoch !== loginEpochRef.current) return;
      try {
        const next = await api.agentLogin(attempt);
        if (!mountedRef.current || epoch !== loginEpochRef.current) return;
        setLoginStatus(next);
        if (next.state === "starting" || next.state === "waiting") {
          loginTimerRef.current = window.setTimeout(() => {
            void pollLoginAttempt(attempt, runner, epoch);
          }, 800);
          return;
        }
        setLoginBusy(false);
        if (next.state === "completed") {
          try {
            const probed = await api.probeAgent({
              runner,
              online: true,
              refresh: true,
            });
            if (mountedRef.current && epoch === loginEpochRef.current) {
              setProbedResults((prev) => ({ ...prev, [runner]: probed }));
            }
          } catch {
            // Options refresh below will still update status
          }
          if (mountedRef.current && epoch === loginEpochRef.current) {
            await loadAgent({ refresh: true, preserveRunner: true, retainLoginProbe: true });
            onAgentChanged?.();
          }
        }
      } catch (cause) {
        if (!mountedRef.current || epoch !== loginEpochRef.current) return;
        setLoginBusy(false);
        setLoginError(toApiError(cause));
      }
    },
    [loadAgent, onAgentChanged],
  );

  async function handleStartLogin(method: "browser" | "device") {
    if (loginBusy) return;
    const epoch = ++loginEpochRef.current;
    if (loginTimerRef.current !== null) {
      window.clearTimeout(loginTimerRef.current);
      loginTimerRef.current = null;
    }
    setLoginConfirmMethod(null);
    setLoginBusy(true);
    setLoginError(null);
    try {
      const result = await api.startAgentLogin(method, true);
      if (!mountedRef.current || epoch !== loginEpochRef.current) return;
      setLoginStatus(result);
      if (result.state === "starting" || result.state === "waiting") {
        loginTimerRef.current = window.setTimeout(() => {
          void pollLoginAttempt(result.attempt, selectedRunner, epoch);
        }, 500);
      } else {
        setLoginBusy(false);
        if (result.state === "completed") {
          await api.probeAgent({ runner: selectedRunner, online: true, refresh: true }).then((p) => {
            if (mountedRef.current && epoch === loginEpochRef.current) {
              setProbedResults((prev) => ({ ...prev, [selectedRunner]: p }));
            }
          }).catch(() => {});
          if (!mountedRef.current || epoch !== loginEpochRef.current) return;
          await loadAgent({ refresh: true, preserveRunner: true, retainLoginProbe: true });
          onAgentChanged?.();
        }
      }
    } catch (cause) {
      if (!mountedRef.current || epoch !== loginEpochRef.current) return;
      setLoginBusy(false);
      setLoginError(toApiError(cause));
    }
  }

  async function handleCancelLogin() {
    if (!loginStatus?.attempt) return;
    const epoch = loginEpochRef.current;
    setLoginError(null);
    try {
      const next = await api.cancelAgentLogin(loginStatus.attempt);
      if (!mountedRef.current || epoch !== loginEpochRef.current) return;
      setLoginStatus(next);
      if (next.state === "starting" || next.state === "waiting") {
        if (loginTimerRef.current !== null) {
          window.clearTimeout(loginTimerRef.current);
        }
        loginTimerRef.current = window.setTimeout(() => {
          void pollLoginAttempt(next.attempt, selectedRunner, epoch);
        }, 400);
      } else {
        setLoginBusy(false);
      }
    } catch (cause) {
      if (!mountedRef.current || epoch !== loginEpochRef.current) return;
      setLoginError(toApiError(cause));
    }
  }

  async function handleConfigAction(action: "validate" | "backup" | "reset") {
    if (configBusy) return;
    setConfigBusy(true);
    setConfigError(null);
    setConfigNotice("");
    try {
      if (action === "validate") {
        const report = await api.agentConfig({ action: "validate", scope: configScope });
        setConfigReport(report);
        setConfirmAction(null);
        setConfigNotice(
          report.issues.length === 0 ? "配置文件校验正常。" : `发现 ${report.issues.length} 项配置问题。`,
        );
        return;
      }
      if (!configReport) {
        const fresh = await api.agentConfig({ action: "validate", scope: configScope });
        setConfigReport(fresh);
        setConfirmAction(null);
        return;
      }
      let result: AgentConfigReport | undefined;
      const write = async () => {
        result = await api.agentConfig({
          action, scope: configScope, revision: configReport.revision, confirmed: true,
        });
      };
      if (action === "reset") await applyConfig(write);
      else await write();
      const res = result;
      if (!res) return;
      setConfigReport(res);
      setConfirmAction(null);
      const backupMsg = res.backup ? `已生成加密备份文件：${res.backup}` : "原配置文件不存在，已直接生成默认配置。";
      setConfigNotice(
        action === "backup"
          ? backupMsg
          : `已完成默认配置重建。${backupMsg}`,
      );
      if (action === "reset") {
        await loadAgent({ refresh: true, preserveRunner: false });
      }
    } catch (cause) {
      const apiErr = toApiError(cause);
      setConfigError(apiErr);
      setConfirmAction(null);
      if (apiErr.code === "ERR_AGENT_CONFIG_CONFLICT") {
        await loadConfigReport(configScope, { preserveError: true });
      }
    } finally {
      setConfigBusy(false);
    }
  }

  const currentRunnerOption =
    runnerOptions.find((r) => r.runner === selectedRunner) ?? null;
  const activeProbe = probedResults[selectedRunner] ?? null;
  const effectiveStatus = activeProbe ?? currentRunnerOption;
  const effectiveAvailable = effectiveStatus?.available === true;
  const effectiveExecutable = effectiveStatus?.executable ?? null;
  const effectiveLauncher = effectiveStatus?.launcher ?? null;
  const effectiveDetail = effectiveStatus?.detail ?? null;
  const effectiveIdentity = effectiveStatus?.identity;
  const effectiveLogin = effectiveStatus?.login;
  const effectiveAuth = effectiveStatus?.authorization;
  const effectiveAccountType = effectiveStatus?.account_type;
  const effectiveModelStatus = effectiveStatus?.model_status;
  const effectiveModelSelection = effectiveStatus?.model_selection;
  const effectiveCapabilities = effectiveStatus?.capabilities;
  const effectiveLastCall = effectiveStatus?.last_call;
  const effectiveLoginMethods =
    activeProbe?.login_methods ?? currentRunnerOption?.login_methods ?? [];
  const effectiveLoginHint = effectiveStatus?.login_hint;
  const effectiveSource = effectiveStatus?.source;
  const effectiveConfigSource =
    effectiveStatus?.config_source ?? currentRunnerOption?.config_source;

  const knownModels = [
    ...new Set([
      ...(currentRunnerOption?.models ?? []),
      ...(activeProbe?.models ?? []),
    ]),
  ];
  const allowedModes = allowedModesForRunner(selectedRunner);
  const compatSubmitDisabled =
    selectedRunner === "openai_compat" && Boolean(compatCredentialError);
  const anyAvailableRunner = runnerOptions.some((r) => r.available);
  const activeIssues = configReport?.issues ?? optionsData?.config?.issues ?? [];
  const hasConfigIssues = activeIssues.length > 0;
  const loginInProgress =
    loginBusy || loginStatus?.state === "starting" || loginStatus?.state === "waiting";
  const effectiveModelOutOfCatalog = Boolean(
    selectedModel.trim() &&
      ((effectiveModelStatus === "listed" && !knownModels.includes(selectedModel.trim())) ||
        effectiveModelSelection === "unavailable"),
  );

  return (
    <div className="space-y-4">
      <div className="flex flex-wrap items-start justify-between gap-2">
        <div>
          <h3 className="text-sm font-semibold text-fg">AI 引擎管理中心</h3>
          <p className="mt-0.5 text-xs text-muted">
            统一查看受支持引擎的程序身份、账号登录、可用模型、分项能力与工作区覆盖。
          </p>
        </div>
        <div className="flex flex-wrap items-center gap-1.5">
          <Button
            type="button"
            variant="outline"
            size="xs"
            disabled={formLocked}
            onClick={() => {
              void loadAgent({ refresh: true, preserveRunner: true }).then(async () => {
                if (onAgentChanged && !await onAgentChanged()) {
                  setError(toApiError(new Error("工作台刷新失败，请重试刷新发现。")));
                }
              });
            }}
          >
            <RefreshCw className={cn("h-3 w-3", loadingOptions && "animate-spin")} />
            <span>{loadingOptions ? "发现中…" : "刷新发现"}</span>
          </Button>
        </div>
      </div>

      {/* 11: 配置文件校验与损坏自救面板 */}
      <section
        aria-label="配置文件状态与修复"
        className={cn(
          "space-y-2.5 rounded-md border p-3 text-xs",
          hasConfigIssues ? "border-error/40 bg-error-soft/60" : "border-line bg-surface-subtle",
        )}
      >
        <div className="flex flex-wrap items-center justify-between gap-2">
          <div className="flex items-center gap-2">
            <Wrench className={cn("h-3.5 w-3.5", hasConfigIssues ? "text-error" : "text-muted")} />
            <span className="font-semibold text-fg">
              {hasConfigIssues ? "检测到引擎配置异常（仍可发现其他本机程序）" : "配置文件诊断与加密备份"}
            </span>
            <Badge tone={hasConfigIssues ? "error" : "ok"} showDot>
              {hasConfigIssues ? `${activeIssues.length} 项异常` : "配置正常"}
            </Badge>
          </div>
          <div className="flex items-center gap-1.5">
            <Select
              aria-label="配置校验作用域"
              value={configScope}
              disabled={formLocked}
              onChange={(event) => {
                const nextScope = event.target.value as "workspace" | "machine";
                setConfigScope(nextScope);
                setConfirmAction(null);
                setConfigNotice("");
                void loadConfigReport(nextScope);
              }}
              className="h-7 w-auto text-[11px]"
            >
              <option value="workspace">当前论文配置</option>
              <option value="machine">本机默认配置</option>
            </Select>
            <Button
              type="button"
              variant="outline"
              size="xs"
              disabled={formLocked}
              onClick={() => void handleConfigAction("validate")}
            >
              重新校验
            </Button>
          </div>
        </div>

        {hasConfigIssues ? (
          <ul className="list-disc space-y-1 pl-5 text-[11px] text-error">
            {activeIssues.map((issue, idx) => (
              <li key={`${issue}-${idx}`}>{configIssueLabel(issue)}</li>
            ))}
          </ul>
        ) : null}

        {configReport?.hint ? (
          <p className="text-[11px] text-fg-soft">{configReport.hint}</p>
        ) : null}

        {configReport?.backup ? (
          <p className="rounded border border-line bg-surface px-2.5 py-1.5 font-mono text-[11px] text-fg">
            最新备份文件：{configReport.backup}（已使用当前 Windows 用户凭据加密，恢复失败时请保留原文件并在原 Windows 账户下手工核对）
          </p>
        ) : null}

        {configNotice ? (
          <p role="status" className="text-[11px] font-medium text-ok">
            {configNotice}
          </p>
        ) : null}

        {configError ? (
          <ErrorBanner
            title="配置检查或恢复失败"
            code={configError.code}
            message={sanitizeWriterMessage(configError.message)}
            hint={sanitizeWriterMessage(configError.hint)}
          />
        ) : null}

        <div className="flex flex-wrap items-center gap-2">
          <Button
            type="button"
            variant="outline"
            size="xs"
            disabled={formLocked || !configReport?.exists}
            onClick={() => setConfirmAction("backup")}
          >
            备份当前配置
          </Button>
          <Button
            type="button"
            variant={hasConfigIssues ? "primary" : "outline"}
            size="xs"
            disabled={formLocked}
            onClick={() => setConfirmAction("reset")}
          >
            加密备份并重建默认配置
          </Button>
        </div>

        {confirmAction ? (
          <div
            role="alertdialog"
            aria-label="确认配置备份或重建"
            className="space-y-2 rounded border border-warn/40 bg-warn-soft p-2.5 text-[11px] text-fg"
          >
            <p className="font-medium">
              {confirmAction === "backup"
                ? "确认将当前配置文件加密备份？"
                : "确认重建为默认配置？已有配置文件将先生成仅限当前 Windows 用户解密的加密备份（无法跨机器直接导入），原内容不会被直接丢弃。"}
            </p>
            <p className="font-mono text-[10.5px] text-muted">
              当前校验版本：{configReport?.revision?.slice(0, 12) || "未知"}
            </p>
            <div className="flex items-center gap-2">
              <Button
                type="button"
                variant="primary"
                size="xs"
                disabled={formLocked}
                onClick={() => void handleConfigAction(confirmAction)}
              >
                {configBusy
                  ? "处理中…"
                  : confirmAction === "backup"
                    ? "确认备份"
                    : "确认加密备份并重建"}
              </Button>
              <Button
                type="button"
                variant="ghost"
                size="xs"
                disabled={formLocked}
                onClick={() => setConfirmAction(null)}
              >
                取消
              </Button>
            </div>
          </div>
        ) : null}
      </section>

      {runtimeError && !hasConfigIssues ? (
        <ErrorBanner
          title="无法读取运行时配置"
          code={runtimeError.code}
          message={sanitizeWriterMessage(runtimeError.message)}
          hint={sanitizeWriterMessage(runtimeError.hint)}
        />
      ) : null}

      {runtime ? (
        <div className="rounded-md border border-line bg-surface-subtle px-3 py-2 text-[11px] text-fg-soft">
          <div className="flex flex-wrap gap-x-4 gap-y-1">
            <span>配置版本：v{runtime.version}</span>
            <span>超时阈值：{runtime.timeout_seconds} 秒</span>
            <span>交互通道：{runtime.prompt_mode} → {runtime.output_mode}</span>
            <span>输出格式：{runtime.output_format}</span>
          </div>
        </div>
      ) : null}

      {/* 能力筛选条 */}
      <div className="flex flex-wrap items-center justify-between gap-2">
        <div className="flex flex-wrap items-center gap-1" role="group" aria-label="按能力筛选引擎">
          {CAPABILITY_FILTERS.map((f) => (
            <Button
              key={f.id}
              type="button"
              variant={capabilityFilter === f.id ? "soft" : "outline"}
              size="xs"
              disabled={formLocked || loginBusy}
              onClick={() => {
                setCapabilityFilter(f.id);
                void loadAgent({ capability: f.id, preserveRunner: true });
              }}
            >
              {f.label}
            </Button>
          ))}
        </div>
        {optionsData?.default_runner ? (
          <span className="text-[11px] text-muted">
            当前默认引擎：<strong className="text-fg">{RUNNER_LABELS[optionsData.default_runner] ?? optionsData.default_runner}</strong>
            {optionsData.default_model ? ` · ${optionsData.default_model}` : ""}
          </span>
        ) : (
          <span className="text-[11px] text-warn">尚未设定默认引擎</span>
        )}
      </div>

      {/* 无可用引擎诚实空态 */}
      {!loadingOptions && runnerOptions.length > 0 && !anyAvailableRunner ? (
        <div
          role="status"
          className="rounded-md border border-warn/35 bg-warn-soft px-3 py-2.5 text-xs text-fg-soft"
        >
          <p className="font-semibold text-warn">本机暂未检测到可直接使用的 AI 引擎</p>
          <p className="mt-1 text-[11px]">
            请在下方选择任一受支持引擎：安装官方命令行程序、手动指定绝对路径，或配置 OpenAI 兼容服务地址作为备选。系统不会自动代选或切换至其他提供方。
          </p>
        </div>
      ) : null}

      {/* 引擎概览网格 */}
      {runnerOptions.length > 0 ? (
        <div
          role="listbox"
          aria-label="受支持 AI 引擎列表"
          className="grid gap-2 sm:grid-cols-2 lg:grid-cols-3"
        >
          {runnerOptions.map((opt) => {
            const active = selectedRunner === opt.runner;
            const idBadge = identityLabel(opt.identity);
            const lgBadge = loginLabel(opt.login);
            return (
              <button
                key={opt.runner}
                type="button"
                role="option"
                aria-selected={active}
                disabled={formLocked}
                onClick={() => handleSelectRunnerTab(opt.runner)}
                className={cn(
                  "cursor-pointer rounded-lg border p-2.5 text-left transition-colors",
                  active
                    ? "border-accent bg-accent-soft/60 ring-1 ring-accent/30"
                    : "border-line bg-surface hover:border-line-strong hover:bg-surface-subtle",
                )}
              >
                <div className="flex items-center justify-between gap-1.5">
                  <span className="inline-flex min-w-0 items-center gap-1.5 truncate text-xs font-semibold text-fg">
                    <RunnerMark runner={opt.runner} />
                    {opt.label || RUNNER_LABELS[opt.runner] || opt.runner}
                  </span>
                  <Badge tone={opt.available ? "ok" : opt.identity === "mismatch" ? "error" : "muted"} showDot>
                    {opt.runner === "openai_compat" && opt.identity === "configured"
                      ? "服务已配置"
                      : opt.available && opt.identity === "verified" ? "程序就绪" : idBadge.text}
                  </Badge>
                </div>
                <div className="mt-1.5 flex flex-wrap items-center gap-1 text-[10.5px] text-muted">
                  <span>{opt.discovered ? "已发现" : "未发现"}</span>
                  <span>·</span>
                  <span>{configSourceLabel(opt.config_source)}</span>
                  {opt.mode ? (
                    <>
                      <span>·</span>
                      <span className="font-mono">{opt.mode}</span>
                    </>
                  ) : null}
                </div>
                <div className="mt-1 flex flex-wrap items-center gap-1.5 text-[10.5px]">
                  <span
                    className={cn(
                      "rounded px-1.5 py-0.5",
                      lgBadge.tone === "ok"
                        ? "bg-ok-soft text-ok"
                        : lgBadge.tone === "warn"
                          ? "bg-warn-soft text-warn"
                          : lgBadge.tone === "error"
                            ? "bg-error-soft text-error"
                            : "bg-surface-raised text-muted",
                    )}
                  >
                    登录：{lgBadge.text}
                  </span>
                  <span className="text-muted">
                    {opt.models.length > 0 ? `${opt.models.length} 个模型` : "模型待查"}
                  </span>
                  {opt.cached ? <span className="text-muted-soft">· 缓存</span> : null}
                </div>
              </button>
            );
          })}
        </div>
      ) : !loadingOptions ? (
        <div className="rounded-md border border-dashed border-line bg-surface-subtle p-4 text-center text-xs text-muted">
          当前能力筛选条件「{CAPABILITY_FILTERS.find((f) => f.id === capabilityFilter)?.label}」下暂无符合条件的可用引擎，请切换为「全部引擎」或先完成配置与探测。
        </div>
      ) : null}

      {/* 主配置与详情表单 */}
      {currentRunnerOption && <form
        className="space-y-4 rounded-md border border-line bg-surface p-4"
        onSubmit={(event) => {
          event.preventDefault();
          void saveSelection();
        }}
      >
        <fieldset className="contents" disabled={loadingOptions || configBusy}>
        <div className="grid gap-3 sm:grid-cols-2">
          <label className="space-y-1 text-xs">
            <span className="font-medium text-muted">默认 AI 引擎</span>
            <Select
              aria-label="默认 AI 引擎"
              value={selectedRunner}
              disabled={busy}
              onChange={(event) => handleSelectRunnerTab(event.target.value as AgentRunnerKind)}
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
            <span className="font-medium text-muted">保存作用域</span>
            <Select
              aria-label="保存作用域"
              value={selectedRunner === "openai_compat" ? "workspace" : saveScope}
              disabled={busy || selectedRunner === "openai_compat"}
              onChange={(event) => setSaveScope(event.target.value as "workspace" | "machine")}
            >
              <option value="workspace">当前论文工作区覆盖</option>
              <option value="machine">本机默认配置（仅内置 CLI）</option>
            </Select>
          </label>
        </div>

        <label className="flex items-center gap-2 text-xs text-fg-soft">
          <input type="checkbox" checked={!hidden.includes(selectedRunner)}
            onChange={() => toggle(selectedRunner)} />
          在本机写作栏显示此智能体（当前使用的引擎在切换后隐藏）
        </label>

        {/* 06, 09, 10: 选中引擎实时详情与 11 项指标展示 */}
        <section
          aria-label="引擎程序身份与状态详情"
          className={cn(
            "space-y-2.5 rounded-md border p-3 text-xs",
            effectiveIdentity === "mismatch"
              ? "border-error/40 bg-error-soft/50"
              : effectiveAvailable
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
                {RUNNER_LABELS[selectedRunner] ?? selectedRunner} ·{" "}
                {!effectiveAvailable
                  ? "当前不可用，请核对配置与探测结果"
                  : selectedRunner === "openai_compat"
                    ? "兼容服务已配置（调用结果另行显示）"
                    : effectiveIdentity === "verified"
                      ? "本机程序身份已确认（不代表已登录或调用成功）"
                      : "程序身份尚未确认，请核对路径与探测结果"}
              </span>
            </span>
            <div className="flex flex-wrap items-center gap-1.5">
              {effectiveStatus?.cached !== undefined ? (
                <Badge tone="muted">
                  {effectiveStatus.cached ? "命中本地缓存" : "实时探测结果"}
                </Badge>
              ) : null}
              <Badge tone={identityLabel(effectiveIdentity).tone} showDot>
                {identityLabel(effectiveIdentity).text}
              </Badge>
            </div>
          </div>

          <dl className="grid gap-2 rounded border border-line bg-surface p-2.5 text-[11px] sm:grid-cols-2 lg:grid-cols-3">
            <div>
              <dt className="text-muted">1. 程序发现与来源</dt>
              <dd className="mt-0.5 font-medium text-fg">
                {selectedRunner === "openai_compat"
                  ? effectiveIdentity === "configured" ? "服务已配置" : "未配置"
                  : effectiveStatus?.discovered ? "本机已发现" : "未发现"} ·{" "}
                {programSourceLabel(effectiveSource)}
              </dd>
            </div>
            <div>
              <dt className="text-muted">2. 账号登录状态</dt>
              <dd className="mt-0.5">
                <Badge tone={loginLabel(effectiveLogin).tone} showDot>
                  {loginLabel(effectiveLogin).text}
                </Badge>
              </dd>
            </div>
            <div>
              <dt className="text-muted">3. 当前授权状态</dt>
              <dd className="mt-0.5 font-medium text-fg">
                {authorizationLabel(effectiveAuth, effectiveAccountType).text}
              </dd>
            </div>
            <div>
              <dt className="text-muted">4. 模型目录获取</dt>
              <dd className="mt-0.5 font-medium text-fg">
                {modelStatusLabel(effectiveModelStatus, knownModels.length).text}
                {knownModels.length > 0 && effectiveLogin !== "logged_in" && selectedRunner !== "openai_compat"
                  ? "（仅目录，未验证权限）"
                  : ""}
              </dd>
            </div>
            <div>
              <dt className="text-muted">5. 当前配置选中模型</dt>
              <dd className="mt-0.5 truncate font-mono text-fg" title={selectedModel || "引擎默认"}>
                {selectedModel || effectiveStatus?.selected_model || "默认"} ·{" "}
                <span className="font-sans text-muted">
                  {modelSelectionLabel(effectiveModelSelection).text}
                </span>
              </dd>
            </div>
            <div>
              <dt className="text-muted">6. 配置来源与最近调用</dt>
              <dd className="mt-0.5 text-fg">
                {configSourceLabel(effectiveConfigSource)} ·{" "}
                {effectiveLastCall
                  ? `${effectiveLastCall.status} (${effectiveLastCall.model || "默认"} · ${formatCallTime(effectiveLastCall.at)})`
                  : "尚未实际调用（未验证）"}
              </dd>
            </div>
          </dl>

          {/* 启动脚本 vs 原生可执行文件 + 最终路径 */}
          {selectedRunner !== "openai_compat" ? (
            <div className="space-y-1.5">
              {effectiveStatus?.version ? (
                <div className="text-[11px] text-fg-soft">
                  程序版本：<span className="font-mono font-medium text-fg">{effectiveStatus.version}</span>
                </div>
              ) : null}

              {effectiveLauncher && effectiveLauncher !== effectiveExecutable ? (
                <div className="flex items-start justify-between gap-2 rounded border border-line bg-surface px-2.5 py-1.5">
                  <div className="min-w-0 flex-1">
                    <div className="text-[10.5px] font-medium text-muted">
                      启动脚本入口（不同于最终执行程序）
                    </div>
                    <div className="break-all font-mono text-[11px] text-fg-soft">
                      {effectiveLauncher}
                    </div>
                  </div>
                  <CopyTextButton text={effectiveLauncher} label="复制启动脚本路径" />
                </div>
              ) : null}

              {effectiveExecutable ? (
                <div className="flex items-start justify-between gap-2 rounded border border-line bg-surface px-2.5 py-1.5">
                  <div className="min-w-0 flex-1">
                    <div className="text-[10.5px] font-medium text-muted">
                      最终原生程序路径
                    </div>
                    <div className="break-all font-mono text-[11px] text-fg">
                      {effectiveExecutable}
                    </div>
                  </div>
                  <CopyTextButton text={effectiveExecutable} label="复制已核验程序路径" />
                </div>
              ) : (
                <p className="text-[11px] text-muted">
                  最终原生程序路径：<span className="font-mono">无可用路径</span>
                </p>
              )}
            </div>
          ) : null}

          {effectiveDetail ? (
            <div className="flex items-start justify-between gap-2 rounded border border-line bg-surface px-2.5 py-1.5">
              <div className="min-w-0 flex-1">
                <div className="text-[10.5px] font-medium text-muted">
                  {effectiveAvailable ? "识别详情与说明" : "实际发现与不可用原因"}
                </div>
                <p className="whitespace-pre-wrap break-words font-mono text-[11px] leading-5 text-fg-body">
                  {effectiveDetail}
                </p>
              </div>
              <CopyTextButton text={effectiveDetail} label="复制程序身份与原因说明" />
            </div>
          ) : null}

          {/* 分项能力标签 */}
          {effectiveCapabilities ? (
            <div className="space-y-1 pt-0.5">
              <div className="flex flex-wrap items-center gap-1.5 text-[10.5px]">
                <span className="text-muted">能力矩阵：</span>
                {(["text", "readonly", "tools", "image"] as const).map((capKey) => {
                  const capVal = effectiveCapabilities[capKey];
                  const b = capabilityBadge(capKey, capVal);
                  const labelMap = {
                    text: "文本生成",
                    readonly: "只读核验",
                    tools: "工具调用",
                    image: "图片读取",
                  };
                  return (
                    <Badge key={capKey} tone={b.tone}>
                      {labelMap[capKey]}：{b.text}
                    </Badge>
                  );
                })}
              </div>
              {effectiveStatus?.image_capability?.reason ? (
                <p className="text-[10.5px] text-muted">
                  读图模式（{effectiveStatus.image_capability.mode}）：
                  {effectiveStatus.image_capability.reason}
                </p>
              ) : null}
            </div>
          ) : null}

          {effectiveIdentity === "mismatch" ? (
            <p className="flex items-start gap-1.5 rounded border border-error/30 bg-error-soft px-2.5 py-1.5 text-[11px] text-error">
              <AlertTriangle className="mt-0.5 h-3.5 w-3.5 shrink-0" />
              <span>
                检测到命令别名冲突（例如 Grok Build 等兼容程序），已自动阻止向该程序派发写作任务或重试。请安装官方程序或指定正确的绝对路径。
              </span>
            </p>
          ) : null}

          <p className="text-[10.5px] text-muted">
            说明：本地探测仅核验程序存在与产品身份，不代表已完成账号登录授权或保证实际模型调用成功。
          </p>
        </section>

        {/* 07: 账号登录、浏览器授权、设备码与取消面板 */}
        {selectedRunner !== "openai_compat" ? (
          <section
            aria-label="账号授权与探测操作"
            className="space-y-2.5 rounded-md border border-line bg-surface-subtle p-3 text-xs"
          >
            <div className="flex flex-wrap items-center justify-between gap-2">
              <div className="flex items-center gap-1.5 font-semibold text-fg">
                <LogIn className="h-3.5 w-3.5 text-accent" />
                <span>账号查询与本地登录复用</span>
              </div>
              <div className="flex flex-wrap items-center gap-1.5">
                <Button
                  type="button"
                  variant="outline"
                  size="xs"
                  disabled={busy || loginInProgress}
                  onClick={() => void runProbe(false)}
                >
                  仅本地检查
                </Button>
                <Button
                  type="button"
                  variant="outline"
                  size="xs"
                  disabled={busy || loginInProgress}
                  onClick={() => void runProbe(true)}
                >
                  {busy ? "探测中…" : "在线探测可用性"}
                </Button>
              </div>
            </div>

            {effectiveLoginMethods.length > 0 ? (
              <div className="space-y-2">
                <p className="text-[11px] text-muted">
                  点击下方授权按钮前将先请您确认，仅在确认后由后端安全流程启动系统默认浏览器或设备码授权（已有本地登录会话会自动复用，PaperFlow 不收集密码或令牌）。
                </p>
                <div className="flex flex-wrap items-center gap-2">
                  {effectiveLoginMethods.includes("browser") ? (
                    <Button
                      type="button"
                      variant="outline"
                      size="xs"
                      disabled={busy || loginInProgress}
                      onClick={() => setLoginConfirmMethod("browser")}
                    >
                      浏览器授权登录
                    </Button>
                  ) : null}
                  {effectiveLoginMethods.includes("device") ? (
                    <Button
                      type="button"
                      variant="outline"
                      size="xs"
                      disabled={busy || loginInProgress}
                      onClick={() => setLoginConfirmMethod("device")}
                    >
                      设备码授权登录
                    </Button>
                  ) : null}
                  {loginInProgress && loginStatus?.attempt ? (
                    <Button
                      type="button"
                      variant="reject"
                      size="xs"
                      onClick={() => void handleCancelLogin()}
                    >
                      取消登录
                    </Button>
                  ) : null}
                </div>

                {loginConfirmMethod ? (
                  <div
                    role="alertdialog"
                    aria-label="确认启动外部授权"
                    className="space-y-2 rounded border border-accent-border bg-accent-soft p-2.5 text-[11px]"
                  >
                    <p className="font-medium text-fg">
                      {loginConfirmMethod === "browser"
                        ? "确认在系统默认浏览器中发起官方授权？（若本机已登录，将直接复用现有会话）"
                        : "确认启动设备码授权流程？系统将生成一次性设备码并在本机打开官方验证页面。"}
                    </p>
                    <div className="flex items-center gap-2">
                      <Button
                        type="button"
                        variant="primary"
                        size="xs"
                        disabled={loginInProgress}
                        onClick={() => void handleStartLogin(loginConfirmMethod)}
                      >
                        确认开始授权
                      </Button>
                      <Button
                        type="button"
                        variant="ghost"
                        size="xs"
                        onClick={() => setLoginConfirmMethod(null)}
                      >
                        暂不登录
                      </Button>
                    </div>
                  </div>
                ) : null}
              </div>
            ) : (
              <div className="space-y-1.5 rounded border border-line bg-surface px-2.5 py-2 text-[11px] text-fg-soft">
                <div className="flex items-center justify-between gap-2">
                  <span className="font-medium text-fg">原生客户端登录指引</span>
                  <Button
                    type="button"
                    variant="outline"
                    size="xs"
                    disabled={busy}
                    onClick={() => void runProbe(true)}
                  >
                    重新检测
                  </Button>
                </div>
                <p className="text-muted">
                  当前引擎不在工作台内代办浏览器授权，请在系统终端或官方客户端完成登录后点击「重新检测」：
                </p>
                {effectiveLoginHint ? (
                  <div className="flex items-center justify-between gap-2 rounded bg-surface-subtle px-2 py-1 font-mono text-[11px] text-fg">
                    <span className="inline-flex items-center gap-1.5 truncate">
                      <Terminal className="h-3 w-3 shrink-0 text-muted" />
                      {effectiveLoginHint}
                    </span>
                    <CopyTextButton text={effectiveLoginHint} label="复制登录命令" />
                  </div>
                ) : null}
              </div>
            )}

            {loginStatus ? (
              <div
                role="status"
                className={cn(
                  "space-y-1.5 rounded border p-2.5 text-[11px]",
                  loginStatus.state === "completed"
                    ? "border-ok/35 bg-ok-soft text-fg"
                    : loginStatus.state === "failed" || loginStatus.state === "timeout"
                      ? "border-error/35 bg-error-soft text-error"
                      : "border-line bg-surface text-fg-soft",
                )}
              >
                <div className="font-medium">
                  {LOGIN_STATE_LABELS[loginStatus.state]}
                  {loginStatus.reused ? "（已复用本机现有会话）" : ""}
                  {loginStatus.reason ? ` · 原因：${loginStatus.reason}` : ""}
                </div>
                {loginStatus.state === "waiting" && loginStatus.user_code ? (
                  <div className="space-y-1 rounded border border-line bg-surface-subtle p-2">
                    <div className="flex items-center justify-between gap-2">
                      <span>
                        临时设备码：<strong className="font-mono text-fg">{loginStatus.user_code}</strong>
                      </span>
                      <CopyTextButton text={loginStatus.user_code} label="复制设备码" />
                    </div>
                    {loginStatus.verification_url ? (
                      <div className="flex items-center justify-between gap-2 text-muted">
                        <span className="truncate font-mono">{loginStatus.verification_url}</span>
                        <CopyTextButton text={loginStatus.verification_url} label="复制验证地址" />
                      </div>
                    ) : null}
                  </div>
                ) : null}
              </div>
            ) : null}

            {loginError ? (
              <ErrorBanner
                title="登录流程异常"
                code={loginError.code}
                message={sanitizeWriterMessage(loginError.message)}
                hint={sanitizeWriterMessage(loginError.hint)}
              />
            ) : null}
          </section>
        ) : null}

        {/* 08, 09, 10: 独立配置表单（路径、协议模式、模型与兼容接口凭据） */}
        {selectedRunner !== "openai_compat" ? (
          <div className="space-y-3 rounded-md border border-line bg-surface-subtle p-3">
            <div className="grid gap-3 sm:grid-cols-2">
              <label className="space-y-1 text-xs">
                <span className="font-medium text-muted">运行协议 / 模式（独立于程序路径）</span>
                <Select
                  aria-label="运行协议模式"
                  value={selectedMode}
                  disabled={busy || allowedModes.length <= 1}
                  onChange={(event) => setSelectedMode(event.target.value as AgentMode)}
                >
                  {allowedModes.map((m) => (
                    <option key={m} value={m}>
                      {MODE_LABELS[m] ?? m}
                    </option>
                  ))}
                </Select>
              </label>

              <div className="space-y-1 text-xs">
                <div className="flex items-center justify-between gap-2">
                  <span className="font-medium text-muted">模型选择</span>
                  {knownModels.length > 0 ? (
                    <button
                      type="button"
                      className="cursor-pointer text-[11px] font-medium text-accent hover:underline"
                      onClick={() => setManualModelMode((prev) => !prev)}
                    >
                      {manualModelMode ? "从目录选择" : "手动填写模型"}
                    </button>
                  ) : null}
                </div>
                {knownModels.length > 0 && !manualModelMode ? (
                  <Select
                    aria-label="模型选择"
                    value={knownModels.includes(selectedModel) ? selectedModel : ""}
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
                    placeholder="留空使用默认模型，或手动填写模型名"
                    disabled={busy}
                    onChange={(event) => setSelectedModel(event.target.value)}
                  />
                )}
                {effectiveModelOutOfCatalog ? (
                  <p className="text-[11px] text-warn">
                    当前所选模型不在最新返回的模型目录中（尚未验证权限）。
                  </p>
                ) : null}
              </div>
            </div>

            {effectiveStatus?.mode === "template" ? (
              <p className="rounded border border-warn/35 bg-warn-soft px-2.5 py-1.5 text-[11px] text-warn">
                当前工作区存在旧版自定义命令模板配置（template）。保留原模板可继续使用；若选择上方内置运行模式并保存，将切换为受控内置适配器。
              </p>
            ) : null}

            <div className="space-y-1 text-xs">
              <div className="flex items-center justify-between gap-2">
                <label htmlFor="agent-executable-input" className="font-medium text-muted">
                  可执行文件路径或命令名（留空恢复自动发现）
                </label>
                {initialExecutable || executable ? (
                  <Button
                    type="button"
                    variant="ghost"
                    size="xs"
                    disabled={busy}
                    onClick={() => {
                      setExecutable("");
                      setExecutableEdited(true);
                      setProbedResults((prev) => {
                        const next = { ...prev };
                        delete next[selectedRunner];
                        return next;
                      });
                      void saveSelection(null);
                    }}
                    className="h-6 px-1.5 text-[11px] text-accent"
                  >
                    <RotateCcw className="h-3 w-3" />
                    <span>清除手填路径并恢复自动</span>
                  </Button>
                ) : null}
              </div>
              <Input
                id="agent-executable-input"
                aria-label="可执行文件路径"
                value={executable}
                placeholder="例如 codex / claude / C:\Program Files\...\codex.exe"
                disabled={busy}
                onChange={(event) => {
                  const next = event.target.value;
                  setExecutable(next);
                  setExecutableEdited(next !== initialExecutable);
                  setProbedResults((prev) => {
                    const nextMap = { ...prev };
                    delete nextMap[selectedRunner];
                    return nextMap;
                  });
                  setSavedNote("");
                }}
              />
            </div>
          </div>
        ) : (
          <div className="space-y-3 rounded-md border border-line bg-surface-subtle p-3">
            <div className="flex flex-wrap items-center justify-between gap-2">
              <div className="flex items-center gap-1.5 text-xs font-semibold text-fg">
                <KeyRound className="h-3.5 w-3.5 text-accent" />
                <span>OpenAI 兼容 API 配置（仅当前论文工作区）</span>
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

            <div className="flex flex-wrap items-center gap-2">
              <Button
                type="button"
                variant="outline"
                size="xs"
                disabled={busy || compatSubmitDisabled}
                onClick={() => void runProbe(true)}
              >
                {busy ? "探测中…" : "在线探测可用性"}
              </Button>
            </div>
          </div>
        )}

        <div className="flex flex-wrap items-center justify-between gap-2 pt-1">
          <div className="flex flex-wrap items-center gap-2">
            <Button
              type="submit"
              variant="primary"
              size="sm"
              disabled={busy || compatSubmitDisabled}
            >
              保存配置
            </Button>
            {saveScope === "workspace" && effectiveConfigSource === "workspace" ? (
              <Button
                type="button"
                variant="outline"
                size="sm"
                disabled={busy}
                onClick={() => void handleInheritWorkspace()}
              >
                撤销当前论文覆盖
              </Button>
            ) : null}
          </div>
          {savedNote ? (
            <span ref={statusRef} role="status" className="text-xs text-ok">
              {savedNote}
            </span>
          ) : null}
        </div>
        </fieldset>
      </form>}

      {error ? (
        <ErrorBanner
          title="Agent 配置异常"
          code={error.code}
          message={sanitizeWriterMessage(error.message)}
          hint={sanitizeWriterMessage(error.hint)}
        />
      ) : null}
    </div>
  );
}
