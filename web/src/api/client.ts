import type { DispatchOptions, AgentConfigReport, LoginStatus, AgentRunnerOption, TaskInput, TaskPreview } from "./types";
import type {
  AgentOptionsResponse,
  AgentProbeRequest,
  AgentProbeResponse,
  AgentRuntimeSummary,
  AgentSelectRequest,
  PapilotEvidenceItem,
  AgentPermissionChoice,
  RebuttalVersionPreview,
  WordApproval, WordExportResult, WordImport, WordProposal,
  AuditCards, AuditList,
  AssetsSnapshot, BaselinePreview, CompileResult, DemoBootstrapResponse,
  DemoReadonlyDiff, DoctorResult, OnboardingPaperResult,
  ExperimentAsset, HealthResponse, ImportReport,
  JobView, LibraryImport, ManifestInfo, ManifestRegistration, MigrationOptions,
  MigrationReport, MigrationSummary, PapilotOpenResponse,
  RebuttalAnchorInput, RebuttalDiffReport, RebuttalDraftRecord, RebuttalItem, RebuttalItemHistory,
  RebuttalLetterExportRecord, RebuttalLetterMode, RebuttalLocationConfirmBody,
  RebuttalLocationView, RebuttalOptions, RebuttalRound, RebuttalStatus, RebuttalTreatment,
  ReferencePage, ReferenceSummary, SearchResult, SearchStatus, SlotResponse, SlotsResponse,
  WorkspaceSnapshot,
  AgentRunnerKind, AgentTask, AgentTaskStatus,
  AuditAnnotation, AuditCounts, AuditMetricCoverage,
  BlockDiffDocument, DiffHunkComment, DocumentHistoryCommit, DocumentMigrateResult,
  DocumentSaveResult, DocumentSection, DocumentSnapshot, EventCursor,
  FigureDeleteResponse, FigureReorderResponse, FigureResponse, FiguresListResponse,
  MetricsPatchRequest, MetricsSyncDiffRequest, MetricsTableDetailResponse, MetricsTablesResponse,
  ReviewAnnotation, ReviewAnnotationColor, ReviewAnnotationStatus,
  TaskDetailResponse, TaskListResponse, TaskRetryRequest,
  WorktreeAcceptResult, WorktreeRejectResult, WorktreeTask, WorktreeUndoResult,
} from "./types";

export class ApiError extends Error {
  readonly code: string;
  readonly hint: string;
  readonly status: number;

  constructor(
    code: string, message: string, hint: string, status: number,
    readonly details?: Record<string, unknown>,
  ) {
    super(message);
    this.name = "ApiError";
    this.code = code;
    this.hint = hint;
    this.status = status;
  }
}

interface ErrorEnvelope {
  ok?: false;
  error_code?: string;
  message?: string;
  hint?: string;
  details?: Record<string, unknown>;
}

async function request<T>(path: string, options?: RequestInit): Promise<T> {
  let response: Response;
  try {
    response = await fetch(path, {
      ...options,
      headers: { Accept: "application/json", ...options?.headers },
      cache: "no-store",
    });
  } catch (cause) {
    throw new ApiError(
      "ERR_NETWORK",
      cause instanceof Error ? cause.message : "无法连接到本地服务。",
      "确认 `pf web serve` 仍在运行，然后重试。",
      0,
    );
  }
  const payload = (await response.json().catch(() => null)) as
    | (T & Partial<ErrorEnvelope>)
    | ErrorEnvelope
    | null;
  if (!response.ok || payload === null || payload.ok === false) {
    const body = (payload ?? {}) as ErrorEnvelope;
    throw new ApiError(
      body.error_code ?? "ERR_HTTP",
      body.message ?? `请求失败（HTTP ${response.status}）。`,
      body.hint ?? "",
      response.status,
      body.details,
    );
  }
  return payload as T;
}

function physicalPagePath(citeKey: string, page: number): string {
  return "/api/refs/" + encodeURIComponent(citeKey) + "/pages/" + page;
}

function wordPost<T>(path: string, body: object): Promise<T> {
  return request<T>("/api/word" + path, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(body),
  });
}

function agentQuery(query?: Record<string, string | boolean | undefined>) {
  const search = new URLSearchParams();
  for (const [key, value] of Object.entries(query ?? {})) {
    if (value !== undefined) search.set(key, String(value));
  }
  return search.size ? "?" + search.toString() : "";
}
function agentPost<T>(path: string, body: object) {
  return request<T>(path, {
    method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body),
  });
}

export const api = {
  agentModelCatalog: (refresh = false) =>
    request<{entries: {runner: AgentRunnerKind; label: string; status: string; models: {
      id: string; label: string; efforts: string[]; variants: Record<string, string>;
    }[]}[]}>("/api/agent/model-catalog" + agentQuery({ refresh })),
  agentRuntime: () => request<AgentRuntimeSummary>("/api/agent/runtime"),
  agentOptions: (query?: { runner?: AgentRunnerKind; refresh?: boolean; capability?: "text" | "readonly" | "tools" | "image" }) =>
    request<AgentOptionsResponse>("/api/agent/options" + agentQuery(query)),
  agentConfig: (body: { action: "validate" | "backup" | "reset"; scope?: "workspace" | "machine"; confirmed?: boolean; revision?: string }) =>
    agentPost<AgentConfigReport>("/api/agent/config", body),
  startAgentLogin: (method: "browser" | "device", confirmed: true) =>
    agentPost<LoginStatus>("/api/agent/login", { runner: "codex", method, confirmed }),
  agentLogin: (id: string) => request<LoginStatus>("/api/agent/login/" + encodeURIComponent(id)),
  cancelAgentLogin: (id: string) => agentPost<LoginStatus>("/api/agent/login/" + encodeURIComponent(id) + "/cancel", {}),
  agentCapabilities: (query?: { runner?: AgentRunnerKind; online?: boolean; refresh?: boolean }) =>
    request<{ checks: { key: string; status: string; reason: string; hint: string }[]; runners: AgentRunnerOption[] }>(
      "/api/agent/capabilities" + agentQuery(query)),
  previewDispatch: (path: string, body: object) =>
    agentPost<TaskPreview>(path, { ...body, preview_only: true }),
  previewTask: (body: TaskInput) => agentPost<TaskPreview>("/api/tasks/preview", body),
  probeAgent: (selection: AgentProbeRequest) => request<AgentProbeResponse>(
    "/api/agent/probe", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(selection) },
  ),
  selectAgent: (selection: AgentSelectRequest) => request<{
    ok?: true;
    selection: AgentOptionsResponse["selection"];
    default_runner?: AgentRunnerKind | null;
    default_model?: string | null;
    runner_models?: Record<string, string>;
    openai_compat?: AgentOptionsResponse["openai_compat"];
  }>(
    "/api/agent/options", { method: "PUT", headers: { "Content-Type": "application/json" }, body: JSON.stringify(selection) },
  ),
  agentJobAction: (id: string, action: "cancel" | "confirm") => request<{ job: JobView }>(
    "/api/agent/jobs/" + encodeURIComponent(id) + "/" + action,
    { method: "POST", headers: { "Content-Type": "application/json" }, body: "{}" },
  ),
  answerAgentPermission: (jobId: string, requestId: string, decision: AgentPermissionChoice) =>
    request<{ job: JobView }>(`/api/agent/jobs/${encodeURIComponent(jobId)}/permission`, {
      method: "POST", headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ request_id: requestId, decision }),
    }),
  latestExpansion: (slotId: string) => request<{ job: JobView | null }>(
    `/api/slots/${encodeURIComponent(slotId)}/expand/latest`,
  ),
  previewExpansion: (slotId: string, dryRun: boolean) =>
    agentPost<Pick<TaskPreview, "runner" | "model" | "receiver" | "prompt" | "boundary" | "preview_sha256"> & { dry_run: boolean }>(
      "/api/slots/" + encodeURIComponent(slotId) + "/expand", { dry_run: dryRun, preview_only: true },
    ),
  expandSlot: (slotId: string, dryRun: boolean, digest: string) =>
    request<{ job: JobView }>("/api/slots/" + encodeURIComponent(slotId) + "/expand", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ dry_run: dryRun, preview_sha256: digest }),
    }),
  wordExport: (
    options?: string | {
      docx_path?: string;
      expected_doc_sha256?: string;
      force?: boolean;
      allow_missing_figures?: boolean;
    },
  ) => {
    const body =
      typeof options === "string" || options === undefined
        ? { docx_path: options }
        : options;
    return wordPost<WordExportResult>("/export", body);
  },
  wordImport: (docx_path: string, exported_docx_path?: string) =>
    wordPost<WordImport>("/import", { docx_path, exported_docx_path }),
  wordProposals: () => request<{ proposals: WordProposal[] }>("/api/word/proposals"),
  wordProposal: (id: string) =>
    request<{ proposal: WordProposal }>("/api/word/proposals/" + encodeURIComponent(id)),
  wordApprove: (id: string, body: {
    replacement?: string;
    acknowledge?: boolean;
    refresh_baseline?: boolean;
    expected_doc_sha256?: string;
    target_block_id?: string;
    after_markdown?: string;
  }) => wordPost<WordApproval>("/proposals/" + encodeURIComponent(id) + "/approve", body),
  wordReject: (id: string) => wordPost<{ proposal: WordProposal }>(
    "/proposals/" + encodeURIComponent(id) + "/reject", {},
  ),
  wordComment: (id: string, body: DispatchOptions & {
    comment: string;
    action?: "save_only" | "revise_now";
    runner?: AgentRunnerKind;
    model?: string | null;
  }) => wordPost<{ ok: true; proposal: WordProposal; task?: AgentTask | null }>(
    "/proposals/" + encodeURIComponent(id) + "/comment",
    body,
  ),
  audits: (slotId: string) =>
    request<AuditList>(`/api/slots/${encodeURIComponent(slotId)}/audits`),
  auditCards: (slotId: string, auditId: string) =>
    request<AuditCards>(`/api/slots/${encodeURIComponent(slotId)}/audits/${encodeURIComponent(auditId)}/cards`),
  papilotEvidence: () => request<{ items: PapilotEvidenceItem[] }>("/api/papilot/evidence"),
  savePapilotEvidence: (slotId: string, auditId: string, cardId: string) => request<{ ok: true }>(
    `/api/papilot/evidence/${encodeURIComponent(slotId)}/${encodeURIComponent(auditId)}/${encodeURIComponent(cardId)}`,
    { method: "PUT" },
  ),
  removePapilotEvidence: (cardId: string) => request<{ ok: true }>(
    `/api/papilot/evidence/${encodeURIComponent(cardId)}`, { method: "DELETE" },
  ),
  previewRebuttalVersions: (body: { migration_id: string; base_ref: string; revised_ref: string }) => request<{ versions: RebuttalVersionPreview }>(
    "/api/rebuttal/versions/preview", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) },
  ),
  assets: (query = "") =>
    request<AssetsSnapshot>("/api/assets?query=" + encodeURIComponent(query)),
  asset: (assetId: string) =>
    request<ManifestInfo & { asset: ExperimentAsset }>("/api/assets/" + encodeURIComponent(assetId)),
  registerAssets: (approval?: { confirm: string; expected_manifest_sha256: string }) =>
    request<ManifestRegistration>("/api/assets/register", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(approval ? { force: true, ...approval } : {}),
    }),
  references: () => request<{ references: ReferenceSummary[] }>("/api/refs"),
  importReferences: (source: LibraryImport) => request<{ report: ImportReport }>("/api/refs/import", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(source),
  }),
  referencePage: (citeKey: string, page: number) =>
    request<ReferencePage>(physicalPagePath(citeKey, page)),
  renderPage: (citeKey: string, page: number) =>
    request<{ ok: true }>(physicalPagePath(citeKey, page) + "/render", { method: "POST" }),
  pageImage: (citeKey: string, page: number) => physicalPagePath(citeKey, page) + "/image",
  compile: () => request<CompileResult>("/api/outline/compile", { method: "POST" }),
  baseline: () => request<BaselinePreview>("/api/outline/baseline"),
  approveBaseline: (confirm: string, { draft_file, protected_text_sha256 }: BaselinePreview) =>
    request<{ ok: true }>("/api/outline/baseline", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ confirm, force: true, draft_file, protected_text_sha256 }),
    }),
  health: () => request<HealthResponse>("/api/health"),
  doctor: (strict: boolean, scope?: "core" | "optional" | "all") =>
    request<DoctorResult>(
      scope && scope !== "all"
        ? `/api/doctor?strict=${strict}&scope=${scope}`
        : "/api/doctor?strict=" + strict,
    ),
  openPapilot: (migrationId: string) =>
    request<PapilotOpenResponse>("/api/papilot/open", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ migration_id: migrationId }),
    }),
  bootstrapDemo: (force = false) =>
    request<DemoBootstrapResponse>("/api/demo/bootstrap", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ force }),
    }),
  demoReadonlyDiff: () => request<DemoReadonlyDiff>("/api/demo/readonly-diff"),
  createBlankPaper: (title?: string) =>
    request<OnboardingPaperResult>("/api/workspace/new-paper", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(title ? { title } : {}),
    }),
  importMarkdown: (filename: string, content: string) =>
    request<OnboardingPaperResult>("/api/workspace/import-markdown", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ filename, content }),
    }),
  workspace: () => request<WorkspaceSnapshot>("/api/workspace"),
  slots: () => request<SlotsResponse>("/api/slots"),
  slot: (slotId: string) =>
    request<SlotResponse>(`/api/slots/${encodeURIComponent(slotId)}`),
  searchStatus: () => request<SearchStatus>("/api/search/status"),
  startIndex: (force = false) =>
    request<{ job: JobView }>("/api/search/index", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ force }),
    }),
  job: (jobId: string) =>
    request<{ job: JobView }>(`/api/jobs/${encodeURIComponent(jobId)}`),
  migrationOptions: () => request<MigrationOptions>("/api/migrations/options"),
  migrations: () =>
    request<{ migrations: MigrationSummary[]; unreadable: string[] }>("/api/migrations"),
  migration: (id: string) =>
    request<{ report: MigrationReport }>(`/api/migrations/${encodeURIComponent(id)}`),
  startMigration: (body: {
    branch: string;
    template: string;
    force: boolean;
    confirm?: string;
    expected_doc_sha256?: string;
  }) =>
    request<{ job: JobView; source_doc_sha256?: string }>("/api/migrations", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(body),
    }),
  search: (body: {
    slot_id?: string;
    scope?: "workspace" | "selected" | "section" | "slot";
    section_id?: string;
    query: string;
    allowed_refs?: string[];
    top_k: number;
  }) =>
    request<SearchResult>("/api/search", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(body),
    }),
  rebuttalOptions: () => request<RebuttalOptions>("/api/rebuttal/options"),
  rebuttalRounds: () => request<{ rounds: RebuttalRound[] }>("/api/rebuttal/rounds"),
  createRebuttalRound: (display_name: string) =>
    request<{ round: RebuttalRound }>("/api/rebuttal/rounds", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ display_name }),
    }),
  rebuttalItems: (roundId: string) =>
    request<{ items: RebuttalItem[] }>(`/api/rebuttal/rounds/${encodeURIComponent(roundId)}/items`),
  createRebuttalItem: (
    roundId: string,
    body: {
      reviewer: string;
      order: number;
      comment: string;
      reply: string;
      treatment: RebuttalTreatment;
      anchors: RebuttalAnchorInput[];
    },
  ) =>
    request<{ item: RebuttalItem }>(`/api/rebuttal/rounds/${encodeURIComponent(roundId)}/items`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(body),
    }),
  rebuttalItem: (itemId: string) =>
    request<{ item: RebuttalItem }>(`/api/rebuttal/items/${encodeURIComponent(itemId)}`),
  updateRebuttalItem: (
    itemId: string,
    body: {
      expected_version: number;
      comment?: string;
      reply?: string;
      treatment?: RebuttalTreatment;
      status?: RebuttalStatus;
      anchors?: RebuttalAnchorInput[];
    },
  ) =>
    request<{ item: RebuttalItem }>(`/api/rebuttal/items/${encodeURIComponent(itemId)}`, {
      method: "PATCH",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(body),
    }),
  rebuttalItemHistory: (itemId: string) =>
    request<{ history: RebuttalItemHistory[] }>(
      `/api/rebuttal/items/${encodeURIComponent(itemId)}/history`,
    ),
  rebuttalRuns: (roundId: string) =>
    request<{ runs: RebuttalDiffReport[]; last_diff_job: JobView | null }>(
      `/api/rebuttal/rounds/${encodeURIComponent(roundId)}/runs`,
    ),
  startRebuttalDiff: (
    roundId: string,
    body: { migration_id: string; base_ref: string; revised_ref: string },
  ) =>
    request<{ job: JobView }>(`/api/rebuttal/rounds/${encodeURIComponent(roundId)}/diff`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(body),
    }),
  rebuttalRun: (runId: string) =>
    request<{ run: RebuttalDiffReport }>(`/api/rebuttal/runs/${encodeURIComponent(runId)}`),
  rebuttalRunLog: (runId: string, path: string) =>
    request<{ path: string; content: string }>(
      `/api/rebuttal/runs/${encodeURIComponent(runId)}/logs?path=${encodeURIComponent(path)}`,
    ),
  rebuttalArtifactUrl: (runId: string, key: string) =>
    `/api/rebuttal/runs/${encodeURIComponent(runId)}/artifacts/${encodeURIComponent(key)}`,
  rebuttalLocations: (roundId: string, runId?: string | null, includeStale = true) => {
    const query = new URLSearchParams({ include_stale: String(includeStale) });
    if (runId) query.set("run_id", runId);
    return request<{ locations: RebuttalLocationView[]; last_refresh_job: JobView | null }>(
      `/api/rebuttal/rounds/${encodeURIComponent(roundId)}/locations?${query.toString()}`,
    );
  },
  startRebuttalRefresh: (roundId: string, body: { run_id: string; force?: boolean }) =>
    request<{ job: JobView }>(
      `/api/rebuttal/rounds/${encodeURIComponent(roundId)}/locations/refresh`,
      {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(body),
      },
    ),
  confirmRebuttalLocation: (roundId: string, body: RebuttalLocationConfirmBody) =>
    request<{ location: RebuttalLocationView }>(
      `/api/rebuttal/rounds/${encodeURIComponent(roundId)}/locations/confirm`,
      {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(body),
      },
    ),
  rebuttalExports: (roundId: string) =>
    request<{ exports: RebuttalLetterExportRecord[] }>(
      `/api/rebuttal/rounds/${encodeURIComponent(roundId)}/exports`,
    ),
  exportRebuttalLetter: (
    roundId: string,
    body: { mode: RebuttalLetterMode; run_id?: string | null },
  ) =>
    request<{ export: RebuttalLetterExportRecord }>(
      `/api/rebuttal/rounds/${encodeURIComponent(roundId)}/exports`,
      {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(body),
      },
    ),
  rebuttalExportDownloadUrl: (exportId: string) =>
    `/api/rebuttal/exports/${encodeURIComponent(exportId)}/download`,
  rebuttalDrafts: (status?: "unlinked" | "linked" | "conflict_preserved") =>
    request<{ drafts: RebuttalDraftRecord[] }>(
      status
        ? `/api/rebuttal/drafts?status=${encodeURIComponent(status)}`
        : "/api/rebuttal/drafts",
    ),
  assignRebuttalDraft: (
    draftId: string,
    body: { item_id: string; expected_version: number; mode?: "replace" | "append" },
  ) =>
    request<{ draft: RebuttalDraftRecord; item: RebuttalItem }>(
      `/api/rebuttal/drafts/${encodeURIComponent(draftId)}/assign`,
      {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(body),
      },
    ),

  // M2 Document-First, Worktree Diff, and Persistent AgentTasks
  document: (filePath?: string | null) =>
    request<DocumentSnapshot>(
      filePath ? `/api/document?file_path=${encodeURIComponent(filePath)}` : "/api/document",
      { signal: AbortSignal.timeout(15000) },
    ),
  saveDocument: (body: {
    content: string;
    file_path?: string | null;
    expected_doc_sha256: string;
  }, workspace?: string) =>
    request<DocumentSaveResult>("/api/document", {
      method: "PUT",
      signal: AbortSignal.timeout(15000),
      headers: { "Content-Type": "application/json",
        ...(workspace ? {"X-PaperFlow-Workspace": workspace} : {}) },
      body: JSON.stringify(body),
    }),
  migrateDocument: (body: {
    confirm: "MIGRATE_TO_V2";
    target_layout?: "single_file" | "by_section";
  }) =>
    request<DocumentMigrateResult>("/api/document/migrate", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(body),
    }),
  documentOutline: () =>
    request<{ ok: true; sections: DocumentSection[] }>("/api/document/outline"),
  documentSection: (sectionId: string) =>
    request<{ ok: true; section: DocumentSection; content: string; word_count: number }>(
      `/api/document/sections/${encodeURIComponent(sectionId)}`,
    ),
  documentHistory: () =>
    request<{ ok: true; commits: DocumentHistoryCommit[] }>("/api/document/history"),

  worktrees: () =>
    request<{
      ok: true;
      tasks: WorktreeTask[];
      pending_counts: Record<string, number>;
      event_cursor: EventCursor;
    }>("/api/worktrees"),
  worktreeDiff: (taskId: string) =>
    request<BlockDiffDocument>(`/api/worktrees/${encodeURIComponent(taskId)}/diff`),
  acceptWorktree: (
    taskId: string,
    body: {
      scope: "task" | "hunk";
      hunk_ids?: string[];
      expected_base_commit: string;
      expected_head_commit: string;
      expected_doc_sha256: string;
      commit_message?: string;
    },
  ) =>
    request<WorktreeAcceptResult>(`/api/worktrees/${encodeURIComponent(taskId)}/accept`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(body),
    }),
  rejectWorktree: (
    taskId: string,
    body: { scope: "task" | "hunk"; hunk_ids?: string[]; reason?: string },
  ) =>
    request<WorktreeRejectResult>(`/api/worktrees/${encodeURIComponent(taskId)}/reject`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(body),
    }),
  commentWorktree: (
    taskId: string,
    body: DispatchOptions & {
      hunk_id: string;
      comment: string;
      action?: "save_only" | "revise_now";
      runner?: AgentRunnerKind;
      model?: string | null;
    },
  ) =>
    request<{ ok: true; comment: DiffHunkComment; followup_task: AgentTask | null }>(
      `/api/worktrees/${encodeURIComponent(taskId)}/comment`,
      {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(body),
      },
    ),
  undoWorktree: (body: {
    commit_sha: string;
    expected_head_commit?: string;
    expected_doc_sha256?: string;
  }) =>
    request<WorktreeUndoResult>("/api/worktrees/undo", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(body),
    }),

  tasks: (
    offsetOrOpts?:
      | number
      | {
          offset?: number;
          limit?: number;
          runner?: AgentRunnerKind | null;
          status?: AgentTaskStatus | null;
          q?: string | null;
          before_created_at?: string | null;
          before_task_id?: string | null;
          signal?: AbortSignal;
        },
    limit = 50,
    runner?: AgentRunnerKind,
  ) => {
    const opts =
      typeof offsetOrOpts === "object" && offsetOrOpts !== null
        ? offsetOrOpts
        : { offset: offsetOrOpts ?? 0, limit, runner };
    const query = new URLSearchParams({
      offset: String(opts.offset ?? 0),
      limit: String(opts.limit ?? 50),
    });
    if (opts.runner) query.set("runner", opts.runner);
    if (opts.status) query.set("status", opts.status);
    if (opts.q && opts.q.trim()) query.set("q", opts.q.trim());
    if (opts.before_created_at) query.set("before_created_at", opts.before_created_at);
    if (opts.before_task_id) query.set("before_task_id", opts.before_task_id);
    return request<TaskListResponse>(
      `/api/tasks?${query.toString()}`,
      opts.signal ? { signal: opts.signal } : undefined,
    );
  },
  taskEventsUrl: (taskId: string) =>
    `/api/tasks/${encodeURIComponent(taskId)}/events`,
  retryTask: (taskId: string, body: TaskRetryRequest) =>
    request<{ ok: true; task: AgentTask }>(
      `/api/tasks/${encodeURIComponent(taskId)}/retry`,
      {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(body),
      },
    ),
  createTask: (body: TaskInput) =>
    request<{ ok: true; task: AgentTask }>("/api/tasks", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(body),
    }),
  task: (taskId: string) =>
    request<TaskDetailResponse>(`/api/tasks/${encodeURIComponent(taskId)}`),
  abortTask: (taskId: string) =>
    request<{ ok: true; task: AgentTask }>(
      `/api/tasks/${encodeURIComponent(taskId)}/abort`,
      { method: "POST", headers: { "Content-Type": "application/json" }, body: "{}" },
    ),
  replyTaskPermission: (
    taskId: string,
    body: { request_id: string; decision: AgentPermissionChoice },
  ) =>
    request<{ ok: true; task: AgentTask }>(
      `/api/tasks/${encodeURIComponent(taskId)}/permission`,
      {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(body),
      },
    ),

  // M3 Async Audit & Selection Annotations
  auditAnnotations: (filePath?: string | null, sectionId?: string | null) => {
    const query = new URLSearchParams();
    if (filePath) query.set("file_path", filePath);
    if (sectionId) query.set("section_id", sectionId);
    const suffix = query.toString() ? `?${query.toString()}` : "";
    return request<{
      ok: true;
      annotations: AuditAnnotation[];
      counts: AuditCounts;
      metric_coverage?: AuditMetricCoverage;
      event_cursor: EventCursor;
    }>(`/api/audit/annotations${suffix}`);
  },
  auditAnnotation: (annotationId: string) =>
    request<{ ok: true; annotation: AuditAnnotation }>(
      `/api/audit/annotations/${encodeURIComponent(annotationId)}`,
    ),
  runAudit: (body: {
    file_path?: string | null;
    section_id?: string | null;
    mode: "fact_check" | "reviewer_attack";
  }) =>
    request<{ ok: true; task: AgentTask }>("/api/audit/run", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(body),
    }),
  annotations: (filters?: {
    file_path?: string | null;
    color?: ReviewAnnotationColor;
    status?: ReviewAnnotationStatus;
  }) => {
    const query = new URLSearchParams();
    if (filters?.file_path) query.set("file_path", filters.file_path);
    if (filters?.color) query.set("color", filters.color);
    if (filters?.status) query.set("status", filters.status);
    const suffix = query.toString() ? `?${query.toString()}` : "";
    return request<{ ok: true; annotations: ReviewAnnotation[]; event_cursor: EventCursor }>(
      `/api/annotations${suffix}`,
    );
  },
  createAnnotation: (body: {
    file_path: string;
    doc_sha256: string;
    color: ReviewAnnotationColor;
    char_start: number;
    char_end: number;
    comment: string;
  }) =>
    request<{ ok: true; annotation: ReviewAnnotation }>("/api/annotations", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(body),
    }),
  updateAnnotation: (
    annotationId: string,
    body: {
      comment?: string;
      color?: ReviewAnnotationColor;
      status?: ReviewAnnotationStatus;
    },
  ) =>
    request<{ ok: true; annotation: ReviewAnnotation }>(
      `/api/annotations/${encodeURIComponent(annotationId)}`,
      {
        method: "PATCH",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(body),
      },
    ),
  deleteAnnotation: (annotationId: string) =>
    request<{ ok: true; deleted_id: string }>(
      `/api/annotations/${encodeURIComponent(annotationId)}`,
      { method: "DELETE" },
    ),
  dispatchAnnotations: (body: DispatchOptions & {
    color?: ReviewAnnotationColor;
    annotation_ids?: string[];
    runner?: AgentRunnerKind;
    model?: string | null;
  }) =>
    request<{ ok: true; task: AgentTask }>("/api/annotations/dispatch", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(body),
    }),

  // M4 Experiment Metrics Tables
  metricsTables: () => request<MetricsTablesResponse>("/api/metrics/tables"),
  metricsTable: (tableId: string) =>
    request<MetricsTableDetailResponse>(`/api/metrics/tables/${encodeURIComponent(tableId)}`),
  importMetrics: (
    file: File,
    options?: {
      table_id?: string;
      primary_key_column?: string;
      expected_manifest_sha256?: string;
      column_metadata?: Record<string, { unit?: string; stat_method?: string }>;
    },
  ) => {
    const form = new FormData();
    form.append("file", file);
    if (options?.table_id) form.append("table_id", options.table_id);
    if (options?.primary_key_column) form.append("primary_key_column", options.primary_key_column);
    if (options?.expected_manifest_sha256) {
      form.append("expected_manifest_sha256", options.expected_manifest_sha256);
    }
    if (options?.column_metadata) {
      form.append("column_metadata", JSON.stringify(options.column_metadata));
    }
    return request<MetricsTableDetailResponse>("/api/metrics/import", {
      method: "POST",
      body: form,
    });
  },
  patchMetricsTable: (tableId: string, body: MetricsPatchRequest) =>
    request<MetricsTableDetailResponse>(`/api/metrics/tables/${encodeURIComponent(tableId)}`, {
      method: "PATCH",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(body),
    }),
  syncMetricsDiff: (body: MetricsSyncDiffRequest) =>
    request<{ ok: true; task: AgentTask }>("/api/metrics/sync-diff", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(body),
    }),

  // M4 Paper Figure Library
  figures: () => request<FiguresListResponse>("/api/figures"),
  uploadFigure: (
    file: File,
    options?: { fig_key?: string; caption?: string; ai_summary?: string },
  ) => {
    const form = new FormData();
    form.append("file", file);
    if (options?.fig_key) form.append("fig_key", options.fig_key);
    if (options?.caption !== undefined) form.append("caption", options.caption);
    if (options?.ai_summary !== undefined) form.append("ai_summary", options.ai_summary);
    return request<FigureResponse>("/api/figures", {
      method: "POST",
      body: form,
    });
  },
  updateFigure: (figKey: string, body: { caption?: string; ai_summary?: string }) =>
    request<FigureResponse>(`/api/figures/${encodeURIComponent(figKey)}`, {
      method: "PATCH",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(body),
    }),
  reorderFigures: (figKeys: string[]) =>
    request<FigureReorderResponse>("/api/figures/reorder", {
      method: "PUT",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ fig_keys: figKeys }),
    }),
  deleteFigure: (figKey: string) =>
    request<FigureDeleteResponse>(`/api/figures/${encodeURIComponent(figKey)}`, {
      method: "DELETE",
    }),
  relinkFigure: (figKey: string, file: File) => {
    const form = new FormData();
    form.append("file", file);
    return request<FigureResponse>(`/api/figures/${encodeURIComponent(figKey)}/relink`, {
      method: "POST",
      body: form,
    });
  },
  figureFileUrl: (figKey: string, cacheBust?: string) =>
    `/api/figures/${encodeURIComponent(figKey)}/file${
      cacheBust ? `?v=${encodeURIComponent(cacheBust)}` : ""
    }`,
};

export function toApiError(cause: unknown): ApiError {
  if (cause instanceof ApiError) {
    return cause;
  }
  return new ApiError(
    "ERR_UNKNOWN",
    cause instanceof Error ? cause.message : String(cause),
    "",
    0,
  );
}
