import { useEffect, useLayoutEffect, useRef, useState } from "react";
import { Check, ChevronDown, ChevronRight, Clock3, Plus, RefreshCw, Search, ShieldCheck, Star, X } from "lucide-react";
import { api } from "../../../api/client";
import type { AgentRunnerKind, AgentRunnerOption } from "../../../api/types";
import { loginLabel, RUNNER_LABELS } from "../../../lib/agentConfig";
import { modelKey, useHiddenRunners, usePickerMemory } from "./pickerMemory";
import "./ModelPicker.css";

type Entry = Awaited<ReturnType<typeof api.agentModelCatalog>>["entries"][number];
type Item = Entry["models"][number] & { runner: AgentRunnerKind; key: string; group: string };
interface Props {
  runner: AgentRunnerKind;
  model: string;
  effort?: string | null;
  runners: AgentRunnerOption[];
  disabled?: boolean;
  retry?: boolean;
  compact?: boolean;
  skipRestore?: boolean;
  settings?: boolean;
  denyExtraReads?: boolean;
  onReadPolicyChange?: (deny: boolean) => void;
  workspaceKey?: string;
  onSelect: (runner: AgentRunnerKind, model: string, effort: string | null) => void;
  onManage?: () => void;
}

const brief = (id: string) => id.split("/").pop() || id;
const name = (runner: AgentRunnerKind) => (RUNNER_LABELS[runner] || runner).replace(/ CLI$/, "");
const effortLabel = (value?: string | null) => value === "xhigh" ? "Extra High"
  : value ? value.charAt(0).toUpperCase() + value.slice(1) : "跟随默认";

function channel(id: string, runner: AgentRunnerKind) {
  if (!id.includes("/")) return name(runner);
  return id.split("/").slice(0, -1).map((part) => ({
    magpie: "Magpie", auto: "Auto", workbuddy: "WorkBuddy", opencode: "OpenCode",
    "opencode-go": "OpenCode Go",
  } as Record<string, string>)[part] || part).join(" · ");
}

export function RunnerMark({ runner }: { runner: AgentRunnerKind }) {
  const marks: Partial<Record<AgentRunnerKind, string>> = {
    codex: "codex-light", opencode: "opencode-light", grok: "grok",
    antigravity: "antigravity", claude_code: "claudeAgent-light", cursor: "cursor-light",
  };
  const icon = marks[runner];
  return icon ? <img className="pf-provider-logo" src={`/assets/providers/${icon}.svg`} alt="" />
    : <span aria-hidden className="pf-runner-mark">API</span>;
}

export function ModelPicker({ denyExtraReads, onReadPolicyChange, runner, model, effort = null, runners, onSelect, disabled, workspaceKey, retry, compact, skipRestore, settings, onManage }: Props) {
  const panel = useRef<HTMLDivElement>(null);
  const root = useRef<HTMLDivElement>(null);
  const trigger = useRef<HTMLButtonElement>(null);
  const effortTrigger = useRef<HTMLButtonElement>(null);
  const returnFocus = useRef<HTMLButtonElement | null>(null);
  const search = useRef<HTMLInputElement>(null);
  const [open, setOpen] = useState(false);
  const [detail, setDetail] = useState(false);
  const [tab, setTab] = useState<AgentRunnerKind | "favorites">(runner);
  const [entries, setEntries] = useState<Entry[]>([]);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState(false);
  const [query, setQuery] = useState("");
  const [recent, setRecent] = useState(false);
  const [folded, setFolded] = useState<string[]>([]);
  const [cursor, setCursor] = useState<string | null>(null);
  const [rights, setRights] = useState(false);
  const seq = useRef(0);
  const updated = useRef(0);
  const memory = usePickerMemory(workspaceKey);
  const { hidden } = useHiddenRunners();
  const restored = useRef<string | undefined>(undefined);
  const visible = runners.filter((r) =>
    !hidden.includes(r.runner) && r.identity !== "pending" &&
    (r.available || (r.discovered && r.identity === "verified")));
  const items = visible.flatMap((r) => {
    const entry = entries.find((e) => e.runner === r.runner);
    const fallback = (r.models ?? []).map((id) => ({ id, label: brief(id), efforts: [], variants: {} }));
    return (entry ? entry.models : fallback).map((m): Item => ({
      ...m, runner: r.runner, key: modelKey(r.runner, m.id), group: channel(m.id, r.runner),
    }));
  });
  const active = items.find((item) => item.runner === runner &&
    (item.id === model || Object.values(item.variants).includes(model)));
  const scope = visible.find((v) => v.runner === tab);
  const entry = entries.find((e) => e.runner === tab);
  const absent = !busy && !error && model && !active &&
    entries.some((e) => e.runner === runner && e.status === "available" && e.models.length > 0);
  const words = query.toLowerCase().trim().split(/\s+/);
  const groups = new Map<string, Item[]>();
  const matches = items.filter((item) =>
    (tab === "favorites" ? memory.favorites.includes(item.key) : item.runner === tab) &&
    (!recent || memory.recent.includes(item.key)) &&
    words.every((word) => [item.label, item.id, item.group, name(item.runner)].join(" ").toLowerCase().includes(word)));
  if (recent) matches.sort((a, b) => memory.recent.indexOf(a.key) - memory.recent.indexOf(b.key));
  for (const item of matches) {
    const group = recent ? "最近选择" : tab === "favorites" ? name(item.runner) + " / " + item.group : item.group;
    if (!groups.has(group)) groups.set(group, []);
    groups.get(group)!.push(item);
  }
  const rows = Array.from(groups).flatMap(([g, list]) => folded.includes(g) ? [] : list);
  const previous = memory.last.find((l) => l.runner === tab);
  const focused = rows.find((r) => r.key === cursor)
    ?? rows.find((r) => r.key === active?.key)
    ?? rows.find((r) => r.id === previous?.model || Object.values(r.variants).includes(previous?.model ?? ""))
    ?? rows[0];
  function selected(item: Item) {
    const saved = active?.key === item.key ? effort : memory.strengths[item.key];
    if (saved && item.efforts.includes(saved)) return saved;
    const id = active?.key === item.key ? model : previous?.runner === item.runner ? previous.model : "";
    return Object.keys(item.variants).find((k) => item.variants[k] === id) ?? null;
  }
  const available = (id: AgentRunnerKind) => Boolean(
    runners.find((r) => r.runner === id && r.available !== false && !["logged_out", "expired"].includes(r.login ?? "")) &&
    !entries.some((e) => e.runner === id && ["missing", "unconfigured"].includes(e.status)));
  const currentEffort = focused ? selected(focused) : null;

  useEffect(() => {
    if (retry || settings || skipRestore || !workspaceKey || !runners.length || restored.current === workspaceKey) return;
    // Wait until real discovery replaces placeholder runners so a late options
    // response cannot overwrite the restored model/effort with config defaults.
    if (runners.some((r) => r.identity === "pending")) return;
    const last = memory.last[0];
    if (last && !runners.some((r) => r.runner === last.runner)) return;
    restored.current = workspaceKey;
    if (last && !hidden.includes(last.runner)) onSelect(last.runner, last.model, last.effort);
  }, [workspaceKey, retry, settings, skipRestore, runners, memory.last, hidden, onSelect]);

  async function request(refresh = false) {
    const epoch = ++seq.current;
    setBusy(true);
    try {
      const result = await api.agentModelCatalog(refresh);
      if (epoch !== seq.current) return;
      if (!Array.isArray(result.entries)) throw Error();
      updated.current = Date.now();
      setEntries(result.entries);
      setError(false);
    } catch {
      if (epoch === seq.current) setError(true);
    } finally {
      if (epoch === seq.current) setBusy(false);
    }
  }
  useEffect(() => {
    updated.current = 0;
    setEntries([]);
    void request();
    return () => { seq.current++; };
  }, [workspaceKey]);
  useEffect(() => {
    if (!open || disabled) { setOpen(false); return; }
    const outside = (event: PointerEvent) => {
      if (!root.current?.contains(event.target as Node)) setOpen(false);
    };
    const escape = (event: KeyboardEvent) => {
      if (event.key !== "Escape" || event.isComposing) return;
      event.stopPropagation();
      event.preventDefault();
      if (rights) setRights(false);
      else close();
    };
    document.addEventListener("pointerdown", outside, true);
    document.addEventListener("keydown", escape, true);
    const timer = window.setInterval(() => void request(), 120000);
    return () => {
      document.removeEventListener("pointerdown", outside, true);
      document.removeEventListener("keydown", escape, true);
      window.clearInterval(timer);
    };
  }, [open, disabled, rights]);

  useLayoutEffect(() => {
    const el = panel.current;
    if (!el || !open) return;
    el.showPopover?.();
    if (detail) el.querySelector<HTMLButtonElement>(".pf-params button[aria-pressed=true], .pf-params button")?.focus({ preventScroll: true });
    if (!detail && !window.matchMedia("(pointer: coarse)").matches) search.current?.focus();
    return () => { if (el.isConnected) el.hidePopover?.(); };
  }, [open, detail]);

  useEffect(() => {
    if (retry || disabled || settings) return;
    const form = root.current?.closest("form");
    const hotkey = (event: KeyboardEvent) => {
      if (event.isComposing || !event.ctrlKey || event.key.toLowerCase() !== "m") return;
      event.preventDefault();
      if (open) close();
      else { returnFocus.current = trigger.current; reveal(false); }
    };
    form?.addEventListener("keydown", hotkey);
    return () => form?.removeEventListener("keydown", hotkey);
  }, [runner, open, retry, disabled, settings]);

  function close() {
    setOpen(false);
    (returnFocus.current ?? trigger.current)?.focus({ preventScroll: true });
    returnFocus.current = null;
  }
  function changeTab(next: typeof tab) {
    setTab(next); setRecent(false); setQuery(""); setFolded([]); setCursor(null);
    setRights(false); setDetail(false);
    search.current?.focus();
  }
  function reveal(parameters: boolean) {
    changeTab(visible.some(r => r.runner === runner) ? runner : visible[0]?.runner ?? "favorites");
    setDetail(parameters);
    setOpen(true);
    if (!busy && Date.now() - updated.current >= 120000) void request();
  }
  function choose(id: AgentRunnerKind, item?: Item, strength: string | null = null) {
    if (disabled || !available(id)) return;
    const value = item && Object.keys(item.variants).length
      ? (strength ? item.variants[strength] : null) : item?.id ?? "";
    if (value == null) { setCursor(item?.key ?? null); setDetail(true); return; }
    const choice = { runner: id, model: value, effort: strength };
    if (!retry && !settings) memory.choose(item?.key ?? "", choice);
    onSelect(id, value, strength);
    close();
  }
  function pick(item: Item) {
    choose(item.runner, item, selected(item));
  }
  function focusAt(index: number) {
    const row = rows[index];
    if (!row) return;
    setCursor(row.key);
    panel.current?.querySelectorAll(".pf-model-row")[index]?.scrollIntoView({ block: "nearest" });
  }

  const compactEffort = effortLabel(effort ?? (active && selected(active)));
  const compactLabel = active ? brief(active.label) : brief(model) || "默认模型";

  return <div className={"pf-picker" + (retry ? " pf-picker-retry" : "") + (compact ? " pf-picker-compact" : "") + (settings ? " pf-picker-skip-restore" : "")} ref={root}>
    {compact ? <button ref={trigger} type="button" aria-keyshortcuts={retry ? undefined : "Control+m"}
      aria-label={"选择智能体与模型，当前 " + name(runner) + " " + (model || "默认模型") + "，强度 " + compactEffort}
      disabled={disabled} aria-expanded={open} onClick={() => {
        if (open) { close(); return; }
        returnFocus.current = trigger.current;
        reveal(false);
      }}
      className="pf-trigger pf-trigger-compact"
      title={name(runner) + " · " + (model || "使用配置默认") + " · " + compactEffort + (retry ? "" : "  Ctrl+M")}>
      <RunnerMark runner={runner} />
      <span className={absent ? "pf-compact-model text-warn" : "pf-compact-model"}>{compactLabel}</span>
      <em className="pf-compact-effort">{compactEffort}</em>
      <ChevronDown />
    </button> : <>
      <button ref={trigger} type="button" aria-keyshortcuts={retry ? undefined : "Control+m"} aria-label={"选择智能体与模型，当前 " + name(runner) + " " + (model || "默认模型")}
        disabled={disabled} aria-expanded={open} onClick={() => {
          if (open) { close(); return; }
          returnFocus.current = trigger.current;
          reveal(false);
        }}
        className="pf-trigger" title={name(runner) + " · " + (model || "使用配置默认") + (retry ? "" : "  Ctrl+M")}>
        <RunnerMark runner={runner} /><b>{name(runner)}</b>
        <span className={absent ? "text-warn" : ""}>{active ? brief(active.label) : brief(model) || "默认模型"}</span>
        <ChevronDown />
      </button>
      <button ref={effortTrigger} type="button" aria-label="思考强度" disabled={disabled} onClick={() => {
        returnFocus.current = effortTrigger.current;
        reveal(true);
      }}
        title="选择模型的思考强度" className="pf-effort">
        {compactEffort}<ChevronDown />
      </button>
    </>}
    {absent && <span role="status" className="pf-warning">型号未列出，请刷新或重选</span>}
    {open && <div role="dialog" aria-label="智能体和模型" ref={panel} popover="manual"
      className={"pf-catalog" + (detail ? " show-effort" : "")}>
      <div className="pf-grid">
        <div className="pf-rail">
          <button type="button" aria-label="收藏模型" title="收藏模型" aria-pressed={tab === "favorites"}
            onClick={() => changeTab("favorites")}><Star /></button>
          {visible.map((r) => <button key={r.runner} type="button" aria-label={name(r.runner)} aria-pressed={tab === r.runner}
            title={name(r.runner) + " · " + (r.available ? "程序可用" : "不可用") + " · " + loginLabel(r.login).text}
            onClick={() => changeTab(r.runner)}><RunnerMark runner={r.runner} /></button>)}
          {onManage && <button type="button" title="添加和管理智能体" aria-label="添加和管理智能体" className="mt-auto"
            onClick={() => { close(); onManage(); }}><Plus /></button>}
        </div>
        <div className="pf-middle">
          <div className="pf-search">
            <Search /><input ref={search} type="search" aria-label="搜索模型或渠道" placeholder="搜索模型或渠道…"
              value={query} autoComplete="off" onChange={(e) => { setQuery(e.target.value); setCursor(null); setFolded([]); }}
              onKeyDown={(e) => {
                if (e.nativeEvent.isComposing) return;
                if (e.key === "Enter") { e.preventDefault(); if (focused) pick(focused); }
                if (e.key === "ArrowDown" || e.key === "ArrowUp") {
                  e.preventDefault();
                  if (focused) focusAt((rows.indexOf(focused) + (e.key === "ArrowDown" ? 1 : -1) + rows.length) % rows.length);
                }
              }} />
            <button type="button" aria-label="刷新模型目录" disabled={busy} onClick={() => void request(true)}>
              <RefreshCw className={busy ? "animate-spin" : ""} /></button>
          </div>
          <div className="pf-heading"><b>{tab === "favorites" ? "收藏" : name(tab)} · {matches.length}</b>
            <button type="button" aria-pressed={recent} onClick={() => { setRecent(!recent); setFolded([]); setCursor(null); }}>
              <Clock3 />最近选择</button></div>
          <div className="pf-results">
            {error || ["failed", "timeout"].includes(entry?.status ?? "") ?
              <p role="status">目录刷新失败，保留已有选择。请重试或检查设置。</p> : null}
            {scope && !available(scope.runner) ? <p role="status">当前不可用，请检查程序或登录状态。</p> : null}
            {scope && !query && !recent && <button type="button" disabled={!available(scope.runner)}
              className="pf-default" onClick={() => choose(scope.runner)}>
              跟随配置默认模型{runner === scope.runner && !model && <Check />}
            </button>}
            {!matches.length && <p>{busy ? "正在读取模型…" : query ? "没有匹配的模型" : recent ? "暂无最近选择"
              : tab === "favorites" ? "点击模型旁的星标即可收藏" : "未获取型号，请刷新或在设置中检查配置。"}</p>}
            {Array.from(groups).map(([group, list]) => <div key={group}>
              <button type="button" className="pf-group" aria-expanded={!folded.includes(group)}
                onClick={() => setFolded(folded.includes(group) ? folded.filter((g) => g !== group) : [...folded, group])}>
                {folded.includes(group) ? <ChevronRight /> : <ChevronDown />}<span>{group}</span><small>{list.length}</small>
              </button>
              {!folded.includes(group) && list.map((item) => {
                const favorite = memory.favorites.includes(item.key);
                return <div key={item.key} className="pf-model-row" data-current={active?.key === item.key}
                  data-focused={focused?.key === item.key} onPointerMove={(e) => {
                    if (e.pointerType === "mouse") setCursor(item.key);
                  }}>
                  <button type="button" disabled={!available(item.runner)} onClick={() => pick(item)}
                    onFocus={() => setCursor(item.key)} title={name(item.runner) + " · " + item.id}>
                    <RunnerMark runner={item.runner} /><span>{brief(item.label || item.id)}</span>
                    {active?.key === item.key && <Check />}
                  </button>
                  <button type="button" aria-label={(favorite ? "取消收藏 " : "收藏 ") + item.id}
                    className="pf-star" aria-pressed={favorite} onClick={() => memory.star(item.key)}><Star /></button>
                </div>;
              })}
            </div>)}
          </div>
        </div>
        <div className="pf-params">
          <b>思考强度</b>
          {focused ? <>
            <div title={focused.id}>{brief(focused.label || focused.id)}</div>
            <small>{focused.group}</small>
            {!Object.keys(focused.variants).length && <button type="button" aria-pressed={!currentEffort}
              disabled={!available(focused.runner)} onClick={() => choose(focused.runner, focused)}>
              跟随默认{!currentEffort && <Check />}</button>}
            {focused.efforts.map((option) => <button type="button" key={option}
              aria-pressed={currentEffort === option} disabled={!available(focused.runner)}
              title={focused.variants[option] ?? (option === "none" ? "显式指定 none" : option)}
              onClick={() => choose(focused.runner, focused, option)}>
              {effortLabel(option)}{currentEffort === option && <Check />}
            </button>)}
            <p>{!focused.efforts.length ? "此型号没有可确认的强度选项。" :
              Object.keys(focused.variants).length ? "选择强度后使用对应型号。" : "跟随默认时不覆盖推理设置。"}</p>
          </> : <p>请选择模型。</p>}
        </div>
      </div>
      <div className="pf-footer">
        <button type="button" className="pf-mobile" onClick={() => setDetail(!detail)}>{detail ? "模型列表" : "思考强度"}</button>
        <button type="button" disabled title="当前没有已核实的快速模式">默认速度</button>
        <button type="button" aria-expanded={rights} onClick={() => setRights(!rights)}><ShieldCheck />{denyExtraReads ? "拒绝额外读取" : "执行权限"}</button>
        <button type="button" aria-label="关闭模型选择" onClick={close}><X /></button>
      </div>
      {rights && <div className="pf-rights">
        <b>当前任务权限</b>
        <p>核验任务只读。写作任务生成候选修改，采纳后才更新正文。实际工具权限由执行通道限制。</p>
        {onReadPolicyChange && <fieldset>
          <legend>收到额外读取请求时</legend>
          <button type="button" aria-pressed={!denyExtraReads} onClick={() => onReadPolicyChange(false)}>逐次询问</button>
          <button type="button" aria-pressed={!!denyExtraReads} onClick={() => onReadPolicyChange(true)}>全部拒绝</button>
        </fieldset>}
        <p>仅约束提交给工作台的读取请求。不会更改本机权限或开放完全访问。</p>
        <button type="button" onClick={() => setRights(false)}>返回选择</button>
      </div>}
    </div>}
  </div>;
}
