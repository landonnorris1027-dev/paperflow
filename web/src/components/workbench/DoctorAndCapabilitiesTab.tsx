import { useCallback, useEffect, useRef, useState } from "react";
import { RefreshCw } from "lucide-react";

import { api, toApiError, type ApiError } from "../../api/client";
import type {
  AgentRunnerKind,
  AgentRunnerOption,
  DoctorItem,
  DoctorResult,
} from "../../api/types";
import {
  APPROVED_RUNNERS,
  CORE_CAPABILITY_LABELS,
  RUNNER_CAPABILITY_LABELS,
  RUNNER_LABELS,
  capabilityBadge,
} from "../../lib/agentConfig";
import { sanitizeWriterMessage } from "../../lib/uiText";
import { cn } from "../../lib/utils";
import { Badge } from "../Badge";
import { ErrorBanner } from "../Feedback";
import { Button } from "../ui/button";
import { Select } from "../ui/select";

type CapabilityCheck = { key: string; status: string; reason: string; hint: string };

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
            <p className="mt-1 break-words text-[11px] text-muted">{sanitizeWriterMessage(item.detail)}</p>
          </li>
        ))}
      </ul>
    </div>
  );
}

export function DoctorAndCapabilitiesTab() {
  const [strict, setStrict] = useState(false);
  const [scope, setScope] = useState<"all" | "core" | "optional">("all");
  const [runnerFilter, setRunnerFilter] = useState<AgentRunnerKind | "all">("all");
  const [busy, setBusy] = useState(false);
  const [capBusy, setCapBusy] = useState(false);
  const [result, setResult] = useState<DoctorResult | null>(null);
  const [error, setError] = useState<ApiError | null>(null);
  const [capChecks, setCapChecks] = useState<CapabilityCheck[]>([]);
  const [capRunners, setCapRunners] = useState<AgentRunnerOption[]>([]);
  const [capError, setCapError] = useState<ApiError | null>(null);
  const [capOnlineUsed, setCapOnlineUsed] = useState(false);

  const epochRef = useRef(0);

  const diagnoseDoctor = useCallback(
    async (
      strictMode: boolean,
      targetScope: "all" | "core" | "optional" = "all",
    ) => {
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
    },
    [],
  );

  const diagnoseCapabilities = useCallback(
    async (opts?: {
      runner?: AgentRunnerKind | "all";
      online?: boolean;
      refresh?: boolean;
    }) => {
      const epoch = ++epochRef.current;
      const targetRunner = opts?.runner ?? runnerFilter;
      const online = opts?.online ?? false;
      const refresh = opts?.refresh ?? false;
      setCapBusy(true);
      setCapError(null);
      try {
        const res = await api.agentCapabilities({
          runner: targetRunner === "all" ? undefined : targetRunner,
          online,
          refresh,
        });
        if (epoch !== epochRef.current) return;
        setCapChecks(res.checks ?? []);
        setCapRunners(res.runners ?? []);
        setCapOnlineUsed(online);
      } catch (cause) {
        if (epoch !== epochRef.current) return;
        setCapError(toApiError(cause));
      } finally {
        if (epoch === epochRef.current) setCapBusy(false);
      }
    },
    [runnerFilter],
  );

  useEffect(() => {
    void diagnoseDoctor(false, "all");
    void diagnoseCapabilities({ runner: "all", online: false, refresh: false });
  }, [diagnoseDoctor, diagnoseCapabilities]);

  const missingTools = (result?.tools ?? []).filter((t) => t.status !== "ok");
  const coreChecks = capChecks.filter((c) => !c.key.includes("."));
  const runnerChecksByKind = new Map<string, CapabilityCheck[]>();
  for (const check of capChecks) {
    const dotIdx = check.key.indexOf(".");
    if (dotIdx <= 0) continue;
    const rName = check.key.slice(0, dotIdx);
    const list = runnerChecksByKind.get(rName) ?? [];
    list.push(check);
    runnerChecksByKind.set(rName, list);
  }

  return (
    <div className="space-y-4">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <div>
          <h3 className="text-sm font-semibold text-fg">能力级诊断与按需外部工具</h3>
          <p className="mt-0.5 text-xs text-muted">
            基础写作、保存与版本管理完全独立于外部引擎与排版工具；缺失可选依赖不会阻断正文编辑。
          </p>
        </div>
        <div className="flex flex-wrap items-center gap-1.5">
          <Button
            type="button"
            variant="outline"
            size="sm"
            disabled={busy || capBusy}
            onClick={() => {
              void diagnoseDoctor(strict, scope);
              void diagnoseCapabilities({ online: false, refresh: true });
            }}
          >
            <RefreshCw className={cn("h-3.5 w-3.5", (busy || capBusy) && "animate-spin")} />
            <span>{busy || capBusy ? "检测中…" : "本地重新诊断"}</span>
          </Button>
          <Button
            type="button"
            variant="primary"
            size="sm"
            disabled={busy || capBusy}
            onClick={() => void diagnoseCapabilities({ online: true, refresh: true })}
          >
            深入联网诊断
          </Button>
        </div>
      </div>

      {/* 分项能力实测结果（GET /api/agent/capabilities） */}
      <section aria-label="工作区与引擎分项能力诊断" className="space-y-3 rounded-md border border-line bg-surface-subtle p-3.5">
        <div className="flex flex-wrap items-center justify-between gap-2">
          <div className="flex items-center gap-2 text-xs">
            <span className="font-semibold text-fg">分项能力实测矩阵</span>
            <Badge tone={capOnlineUsed ? "accent" : "muted"}>
              {capOnlineUsed ? "含在线账号与模型查询" : "仅本地检测（未联网）"}
            </Badge>
          </div>
          <Select
            aria-label="按引擎筛选能力诊断"
            value={runnerFilter}
            disabled={capBusy}
            onChange={(event) => {
              const next = event.target.value as AgentRunnerKind | "all";
              setRunnerFilter(next);
              void diagnoseCapabilities({ runner: next, online: capOnlineUsed, refresh: false });
            }}
            className="h-7 w-auto text-[11px]"
          >
            <option value="all">全部 AI 引擎</option>
            {APPROVED_RUNNERS.map((r) => (
              <option key={r} value={r}>
                {RUNNER_LABELS[r]}
              </option>
            ))}
          </Select>
        </div>

        {capError ? (
          <ErrorBanner
            title="分项能力诊断失败"
            code={capError.code}
            message={sanitizeWriterMessage(capError.message)}
            hint={sanitizeWriterMessage(capError.hint)}
          />
        ) : null}

        {coreChecks.length > 0 ? (
          <div className="space-y-2">
            <h4 className="text-xs font-semibold text-fg">核心写作与本地工具链</h4>
            <ul className="grid gap-2 text-xs sm:grid-cols-2">
              {coreChecks.map((item) => {
                const badge = capabilityBadge(item.key, item.status);
                return (
                  <li key={item.key} className="rounded-md border border-line bg-surface p-2.5">
                    <div className="flex items-center justify-between gap-2">
                      <span className="font-medium text-fg">
                        {CORE_CAPABILITY_LABELS[item.key] ?? item.key}
                      </span>
                      <Badge tone={badge.tone} showDot>
                        {badge.text}
                      </Badge>
                    </div>
                    <p className="mt-1 text-[11px] text-fg-soft">{sanitizeWriterMessage(item.reason)}</p>
                    {item.hint ? (
                      <p className="mt-0.5 text-[10.5px] text-muted">建议：{sanitizeWriterMessage(item.hint)}</p>
                    ) : null}
                  </li>
                );
              })}
            </ul>
          </div>
        ) : null}

        {runnerChecksByKind.size > 0 ? (
          <div className="space-y-2.5">
            <h4 className="text-xs font-semibold text-fg">AI 引擎分项能力与授权详情</h4>
            {Array.from(runnerChecksByKind.entries()).map(([rKey, items]) => {
              const rMeta = capRunners.find((r) => r.runner === rKey);
              return (
                <div key={rKey} className="space-y-2 rounded-md border border-line bg-surface p-3">
                  <div className="flex flex-wrap items-center justify-between gap-2">
                    <span className="text-xs font-semibold text-fg">
                      {rMeta?.label || RUNNER_LABELS[rKey as AgentRunnerKind] || rKey}
                    </span>
                    {rMeta?.version ? (
                      <span className="font-mono text-[10.5px] text-muted">{rMeta.version}</span>
                    ) : null}
                  </div>
                  <ul className="grid gap-1.5 text-[11px] sm:grid-cols-2">
                    {items.map((item) => {
                      const subKey = item.key.slice(rKey.length + 1);
                      const badge = capabilityBadge(subKey, item.status);
                      return (
                        <li key={item.key} className="rounded border border-line bg-surface-subtle p-2">
                          <div className="flex items-center justify-between gap-1.5">
                            <span className="font-medium text-fg">
                              {RUNNER_CAPABILITY_LABELS[subKey] ?? subKey}
                            </span>
                            <Badge tone={badge.tone} showDot>
                              {badge.text}
                            </Badge>
                          </div>
                          <p className="mt-1 text-fg-soft">{sanitizeWriterMessage(item.reason)}</p>
                          {item.hint ? (
                            <p className="mt-0.5 text-[10.5px] text-muted">{sanitizeWriterMessage(item.hint)}</p>
                          ) : null}
                        </li>
                      );
                    })}
                  </ul>
                </div>
              );
            })}
          </div>
        ) : null}
      </section>

      {/* 既有综合诊断视图（保持 M5/Batch1 兼容） */}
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
                void diagnoseDoctor(strict, item.id);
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
              void diagnoseDoctor(next, scope);
            }}
          />
          <span>严格模式（要求外部排版工具完整可用）</span>
        </label>
      </div>

      {error ? (
        <ErrorBanner
          title="环境诊断失败"
          code={error.code}
          message={sanitizeWriterMessage(error.message)}
          hint={sanitizeWriterMessage(error.hint)}
        />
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
            <DoctorList
              title="外部排版与工具链"
              items={[...result.tools, ...(result.features ?? [])]}
            />
          ) : null}
        </div>
      ) : null}
    </div>
  );
}
