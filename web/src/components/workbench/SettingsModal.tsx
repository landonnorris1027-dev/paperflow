import { useCallback, useEffect, useState } from "react";
import type { FormEvent } from "react";

import { api, toApiError, type ApiError } from "../../api/client";
import type {
  AgentRunnerOption,
  DocumentSection,
  HealthResponse,
  ImportReport,
  IndexState,
  JobView,
  LibraryImport,
  ReferenceSummary,
  SearchStatus,
  SlotRow,
} from "../../api/types";
import { RUNNER_LABELS } from "../../lib/agentConfig";
import { useTypography, type PaperFont } from "../../lib/typography";
import { cn } from "../../lib/utils";
import { Badge, type Tone } from "../Badge";
import { ErrorBanner } from "../Feedback";
import { Button } from "../ui/button";
import { ModalDialog } from "../ui/dialog";
import { Input } from "../ui/input";
import { SegmentedTabs, type TabOption } from "../ui/tabs";
import { AgentCenterTab } from "./AgentCenterTab";
import { DoctorAndCapabilitiesTab } from "./DoctorAndCapabilitiesTab";
import { ModelPicker } from "./inspector/ModelPicker";
import { useHiddenRunners } from "./inspector/pickerMemory";
import {
  readWritingPreferences,
  writeWritingPreferences,
  type WritingPreferences,
} from "./inspector/writingPreferences";
import { ReferenceSearch } from "./ReferenceSearch";

export type SettingsTab =
  | "general"
  | "typography"
  | "agent"
  | "library"
  | "search"
  | "doctor"
  | "about";

const settingsTabs: TabOption<SettingsTab>[] = [
  { id: "general", label: "常规设置" },
  { id: "typography", label: "排版偏好" },
  { id: "agent", label: "AI 引擎" },
  { id: "library", label: "索引与资料库" },
  { id: "search", label: "文献检索" },
  { id: "doctor", label: "环境诊断" },
  { id: "about", label: "关于" },
];

function AboutSettingsTab() {
  const [health, setHealth] = useState<HealthResponse | null>(null);
  const [error, setError] = useState<ApiError | null>(null);
  const [loading, setLoading] = useState(true);

  const load = useCallback(async () => {
    setLoading(true);
    setError(null);
    try {
      setHealth(await api.health());
    } catch (cause) {
      setError(toApiError(cause));
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => {
    void load();
  }, [load]);

  return (
    <section
      aria-label="关于 PaperFlow 与构建身份"
      className="space-y-3 rounded-md border border-line bg-surface p-4 text-xs"
    >
      <div className="flex flex-wrap items-center justify-between gap-2">
        <div>
          <h3 className="text-sm font-semibold text-fg">关于 PaperFlow</h3>
          <p className="mt-1 text-muted">
            本地优先的科研写作工作台，与 Papilot 协同完成写作、核验与投稿交接。
          </p>
        </div>
        <Button type="button" variant="outline" size="xs" onClick={() => void load()}>
          刷新
        </Button>
      </div>
      {error ? (
        <ErrorBanner
          title="无法读取版本信息"
          code={error.code}
          message={error.message}
          hint={error.hint}
          onRetry={() => void load()}
        />
      ) : null}
      {loading && !health ? <p className="text-muted">正在读取版本信息…</p> : null}
      {health ? (
        <dl className="grid gap-x-4 gap-y-2 sm:grid-cols-[8rem_minmax(0,1fr)]">
          <dt className="text-muted">产品版本</dt>
          <dd className="font-mono text-fg">{health.version}</dd>
          <dt className="text-muted">构建标识</dt>
          <dd className="break-all font-mono text-fg">{health.build_id ?? "dev"}</dd>
          <dt className="text-muted">构建提交</dt>
          <dd className="break-all font-mono text-fg">
            {health.git_commit ? `${health.git_commit}${health.git_branch ? `（${health.git_branch}）` : ""}` : "未记录（本地开发运行）"}
          </dd>
          <dt className="text-muted">产品快照指纹</dt>
          <dd className="break-all font-mono text-fg">
            {health.product_snapshot_sha256 ?? "未记录（本地开发运行）"}
          </dd>
          <dt className="text-muted">构建时间</dt>
          <dd className="font-mono text-fg">{health.built_at_utc ?? "未记录"}</dd>
          <dt className="text-muted">身份来源</dt>
          <dd className="text-fg">
            {health.identity_source === "bundled"
              ? "随安装包固化写入"
              : health.identity_source === "environment"
                ? "运行环境变量提供"
                : "本地开发默认值"}
          </dd>
        </dl>
      ) : null}
      <p className="border-t border-line pt-3 leading-5 text-muted">
        发行说明与历史安装包哈希记录见仓库文档 docs/发布记录.md；若构建输入或产品快照变化，应重新生成安装包并核对上述字段。
      </p>
    </section>
  );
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

const effortText = (value?: string | null) =>
  value === "xhigh"
    ? "Extra High"
    : value
      ? value.charAt(0).toUpperCase() + value.slice(1)
      : "跟随默认";

const briefModel = (id: string) => id.split("/").pop() || id;

function GeneralSettingsTab({
  workspaceKey,
  runnerOptions = [],
  onManageAgents,
}: {
  workspaceKey?: string | null;
  runnerOptions?: AgentRunnerOption[];
  onManageAgents?: () => void;
}) {
  const preferenceKey = workspaceKey ?? "";
  const [draft, setDraft] = useState<WritingPreferences>(() =>
    readWritingPreferences(preferenceKey),
  );
  const [feedback, setFeedback] = useState<{ ok: boolean; message: string } | null>(null);
  const { hidden } = useHiddenRunners();

  useEffect(() => {
    setDraft(readWritingPreferences(preferenceKey));
    setFeedback(null);
  }, [preferenceKey]);

  const fallbackRunner =
    runnerOptions.find(
      (runner) =>
        !hidden.includes(runner.runner) &&
        runner.available &&
        runner.identity !== "pending",
    ) ??
    runnerOptions.find(
      (runner) => !hidden.includes(runner.runner) && runner.available,
    ) ??
    runnerOptions.find((runner) => !hidden.includes(runner.runner)) ??
    runnerOptions[0];
  const pickerRunner = draft.pinned?.runner ?? fallbackRunner?.runner ?? "codex";
  const pickerModel = draft.pinned
    ? draft.pinned.model
    : fallbackRunner?.default_model ?? fallbackRunner?.models?.[0] ?? "";
  const pickerEffort = draft.pinned ? draft.pinned.effort ?? null : null;

  const pinnedRunner = draft.pinned
    ? runnerOptions.find((runner) => runner.runner === draft.pinned?.runner)?.label ||
      RUNNER_LABELS[draft.pinned.runner] ||
      draft.pinned.runner
    : "";
  const pinnedModel = draft.pinned
    ? draft.pinned.model
      ? briefModel(draft.pinned.model)
      : "跟随配置默认"
    : "";

  function updateDraft(next: WritingPreferences) {
    setDraft(next);
    setFeedback(null);
  }

  function save() {
    let ok = false;
    try {
      ok = writeWritingPreferences(preferenceKey, draft);
    } catch {
      ok = false;
    }
    if (ok) {
      setDraft(readWritingPreferences(preferenceKey));
      setFeedback({ ok: true, message: "已保存，下次任务生效。" });
    } else {
      setFeedback({
        ok: false,
        message: "保存失败：无法写入本机偏好存储，请检查磁盘空间或应用数据目录权限后重试。",
      });
    }
  }

  return (
    <div className="space-y-4">
      <div>
        <h3 className="text-sm font-semibold text-fg">常规设置 / AI 写作偏好</h3>
        <p className="mt-1 text-xs text-muted">
          保存后从下一次写作任务起生效。这里只保存本机写作偏好，不改动 AI 引擎的真实配置。
        </p>
      </div>

      <section
        aria-label="默认写作模型"
        className="space-y-3 rounded-md border border-line bg-surface p-4"
      >
        <div className="flex flex-wrap items-start justify-between gap-2">
          <div>
            <h4 className="text-sm font-semibold text-fg">默认写作模型</h4>
            <p className="mt-0.5 text-xs text-muted">
              固定后，新任务优先使用此模型。取消固定后沿用最近选择或引擎配置。
            </p>
          </div>
          <Badge tone={draft.pinned ? "accent" : "muted"} showDot>
            {draft.pinned ? "已固定" : "未固定"}
          </Badge>
        </div>

        <p className="rounded-md border border-line bg-surface-subtle px-3 py-2 text-xs text-fg-soft">
          {draft.pinned
            ? `当前固定：${pinnedRunner} · ${pinnedModel} · ${effortText(draft.pinned.effort)}`
            : "未固定：每次任务沿用输入区的最近选择或原配置。"}
        </p>

        {runnerOptions.length > 0 ? (
          <div className="flex flex-wrap items-center gap-2">
            <ModelPicker
              settings
              workspaceKey={preferenceKey || undefined}
              runner={pickerRunner}
              model={pickerModel}
              effort={pickerEffort}
              runners={runnerOptions}
              onManage={onManageAgents}
              onSelect={(runner, model, effort) => {
                updateDraft({
                  ...draft,
                  pinned: { runner, model, effort },
                });
              }}
            />
          </div>
        ) : (
          <p className="text-xs text-muted">
            尚未发现可用的 AI 引擎，请先到“AI 引擎”页完成配置。
            {onManageAgents ? (
              <Button
                type="button"
                variant="outline"
                size="xs"
                className="ml-2"
                onClick={onManageAgents}
              >
                前往 AI 引擎
              </Button>
            ) : null}
          </p>
        )}

        {draft.pinned ? (
          <div>
            <Button
              type="button"
              variant="outline"
              size="xs"
              onClick={() => updateDraft({ auto: draft.auto })}
            >
              取消固定
            </Button>
          </div>
        ) : null}
      </section>

      <section
        aria-label="章节辅助参考"
        className="space-y-3 rounded-md border border-line bg-surface p-4"
      >
        <div>
          <h4 className="text-sm font-semibold text-fg">章节辅助参考</h4>
          <p className="mt-0.5 text-xs text-muted">
            控制章节写作的默认辅助材料。选区与全文参考仍只在单次任务中生效，不会自动带入下一任务。
          </p>
        </div>
        <label className="flex cursor-pointer items-start gap-2.5 rounded-md border border-line bg-surface-subtle p-3 text-xs">
          <input
            type="checkbox"
            className="mt-0.5 h-4 w-4 accent-accent"
            checked={draft.auto}
            onChange={(event) => updateDraft({ ...draft, auto: event.target.checked })}
          />
          <span>
            <span className="block font-medium text-fg">章节写作时参考大纲、前文与术语</span>
            <span className="mt-0.5 block text-muted">
              默认关闭。开启后从下一次章节写作任务起作为默认参考。
            </span>
          </span>
        </label>
      </section>

      <div className="flex flex-wrap items-center justify-between gap-3 border-t border-line pt-3">
        <p className="text-xs text-muted">仅对本机当前论文生效。</p>
        <div className="flex items-center gap-2">
          {feedback ? (
            <span
              role={feedback.ok ? "status" : "alert"}
              className={feedback.ok ? "text-xs text-ok" : "text-xs text-error"}
            >
              {feedback.message}
            </span>
          ) : null}
          <Button type="button" variant="primary" size="sm" onClick={save}>
            保存偏好
          </Button>
        </div>
      </div>
    </div>
  );
}

export function SettingsModal({
  open,
  initialTab = "typography",
  workspaceKey = null,
  runnerOptions,
  onClose,
  onMaterialsChanged,
  onAgentChanged,
  sections,
  sectionsLoading,
  docSections = [],
  selectedDocSectionId = null,
  references = [],
  isV1Legacy = false,
  onSearchResult,
}: {
  open: boolean;
  initialTab?: SettingsTab;
  workspaceKey?: string | null;
  runnerOptions?: AgentRunnerOption[];
  onClose: () => void;
  onMaterialsChanged?: () => void;
  onAgentChanged?: (write?: () => Promise<unknown>) => Promise<boolean>;
  sections: SlotRow[];
  sectionsLoading: boolean;
  docSections?: DocumentSection[];
  selectedDocSectionId?: string | null;
  references?: ReferenceSummary[];
  isV1Legacy?: boolean;
  onSearchResult: (citeKey: string, page: number, excerpt?: string, pdfSha256?: string) => void;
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
      description="配置常规写作偏好、排版字体、AI 引擎管理中心、文献索引与能力级环境诊断。"
      maxWidthClass="max-w-4xl"
    >
      <div className="space-y-5">
        <SegmentedTabs
          tabs={settingsTabs}
          value={tab}
          onChange={setTab}
          ariaLabel="设置分类"
          className="flex-wrap"
        />
        {tab === "general" ? (
          <GeneralSettingsTab
            workspaceKey={workspaceKey}
            runnerOptions={runnerOptions}
            onManageAgents={() => setTab("agent")}
          />
        ) : null}
        {tab === "typography" ? <TypographySettingsTab /> : null}
        {tab === "agent" ? (
          <AgentCenterTab onAgentChanged={onAgentChanged} workspaceKey={workspaceKey} />
        ) : null}
        {tab === "library" ? <LibraryAndIndexTab onImported={onMaterialsChanged} /> : null}
        {tab === "search" ? (
          <ReferenceSearch
            sections={sections}
            docSections={docSections}
            selectedDocSectionId={selectedDocSectionId}
            references={references}
            isV1Legacy={isV1Legacy}
            loading={sectionsLoading}
            workspaceKey={workspaceKey}
            onMaterialsChanged={onMaterialsChanged}
            onOpenResult={onSearchResult}
          />
        ) : null}
        {tab === "doctor" ? <DoctorAndCapabilitiesTab /> : null}
        {tab === "about" ? <AboutSettingsTab /> : null}
      </div>
    </ModalDialog>
  );
}
