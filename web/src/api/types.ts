export type BaselineStatus = "match" | "mismatch" | "missing" | "unavailable";
export type OutlineStatus = "ok" | "missing" | "error" | "unavailable";

export interface ErrorDetail {
  error_code: string;
  message: string;
  hint: string;
  details?: Record<string, unknown> | null;
}

export interface DatabaseSnapshot {
  status: OutlineStatus;
  exists: boolean;
  path: string;
  schema_version: string | null;
  embedding_model: string | null;
  embedding_dim: number | null;
  journal_mode: string | null;
  integrity: string | null;
  tables: string[];
  error: ErrorDetail | null;
}

export interface BaselineSnapshot {
  status: BaselineStatus;
  exists: boolean;
  path: string;
  protected_text_sha256: string | null;
  approved_protected_text_sha256: string | null;
  reason: string;
}

export interface OutlineSnapshot {
  status: OutlineStatus;
  exists: boolean;
  path: string;
  draft_file: string | null;
  slot_count: number;
  baseline: BaselineSnapshot;
  error: ErrorDetail | null;
}

export interface WorkspaceSnapshot {
  ok: true;
  name: string;
  path: string;
  initialized: boolean;
  document_available?: boolean;
  database: DatabaseSnapshot;
  outline: OutlineSnapshot;
  warnings: string[];
}

export interface SlotRow {
  slot_id: string;
  language: string;
  unit: string | null;
  count: number | null;
  budget: number | null;
  limit: number | null;
  content_hash: string | null;
  topic_sentence: string;
  closing_bridge: string;
  allowed_refs: string[];
  citations: string[];
  citations_outside_allowed_refs: string[];
  body: string | null;
  fence_ok: boolean;
  error: ErrorDetail | null;
}

export interface SlotsResponse {
  ok: true;
  slots: SlotRow[];
  outline_status: OutlineStatus;
  outline_error: ErrorDetail | null;
}

export interface SlotResponse {
  ok: true;
  slot: SlotRow;
}
export interface CompileResult {
  slots: Pick<SlotRow, "slot_id" | "unit" | "count" | "budget" | "limit" | "citations">[];
  source_sha256: string;
}

export interface BaselinePreview {
  draft_file: string;
  baseline_path: string;
  protected_text: string;
  protected_text_sha256: string;
  approved_protected_text_sha256: string | null;
}

export interface DoctorItem {
  name: string;
  detail: string;
  status: "ok" | "missing" | "broken" | "fail";
}

export interface DoctorResult {
  passed: boolean;
  strict: boolean;
  checks: DoctorItem[];
  tools: DoctorItem[];
  features?: DoctorItem[];
}
export interface ReferenceSummary {
  cite_key: string;
  title: string;
  year: number | null;
  page_count: number;
}

export interface ReferencePage {
  cite_key: string;
  page_num: number;
  total_pages: number;
  pdf_sha256: string;
  raw_text: string;
  normalized_text: string;
  image_cached: boolean;
}

export interface LibraryImport {
  source: "bbt" | "dir";
  library_path?: string;
  bib_path?: string;
  pdf_dir?: string;
}

export type JobStatus = "queued" | "running" | "succeeded" | "failed";
export type IndexState =
  | "uninitialized"
  | "empty"
  | "stale"
  | "incomplete"
  | "model_mismatch"
  | "ready";

export interface JobView {
  job_id: string;
  kind: string;
  status: JobStatus;
  created_at: string;
  started_at: string | null;
  finished_at: string | null;
  elapsed_seconds: number | null;
  result: Record<string, unknown> | null;
  error: ErrorDetail | null;
  logs: string[];
  permission?: AgentPermissionPrompt;
}

export interface MigrationSummary {
  migration_id: string;
  created_at: string;
  branch: string;
  handoff_commit: string | null;
  markdown_source_of_truth: boolean;
}

export interface MigrationOptions {
  templates: string[];
  papilot_source_bound: boolean;
  force_confirmation: string;
  last_job: JobView | null;
}

type MigrationCount = "formulas" | "figures" | "tables" | "citations" | "cross_references";
interface MigrationIssue {
  message: string;
  file: string;
  line: number | null;
  key: string;
}

export interface MigrationReport extends MigrationSummary {
  draft_file: string;
  source_files?: string[];
  source_doc_sha256?: string | null;
  submission_dir: string;
  template_path: string;
  template_sha256: string;
  document_class: string;
  class_version: string;
  class_sha256: string;
  pandoc_version: string;
  latex_source_of_truth: boolean;
  source: Record<MigrationCount, number>;
  latex: Record<MigrationCount, number>;
  differences: Array<{
    message: string;
    source_lines: number[];
    source_locations?: string[];
    latex_lines: number[];
  }>;
  failure_reasons: string[];
  compile: {
    ok: boolean;
    exit_code: number;
    log_path: string;
    pdf_path: string | null;
    undefined_references: MigrationIssue[];
    undefined_citations: MigrationIssue[];
    errors: MigrationIssue[];
    warnings: string[];
  };
  papilot: {
    ok: boolean;
    method: string;
    version: string;
    project_id: string | null;
    detail: string;
  };
}

export interface IndexSnapshot {
  state: IndexState;
  ready: boolean;
  model_name: string | null;
  dimension: number | null;
  table_dimension: number | null;
  chunk_target_chars: number | null;
  chunk_overlap_chars: number | null;
  chunk_config_version: string | null;
  chunks: number;
  vectors: number;
  pages: number;
  references: number;
  updated_at: string | null;
  references_with_pdf?: number;
  missing_pdf_refs?: string[];
  unindexed_pdf_refs?: string[];
  stale_pdf_refs?: string[];
  status_reason?: string;
}

export interface SearchStatus {
  ok: true;
  offline: boolean;
  model_loaded: boolean;
  loaded_model: string | null;
  idle_unload_seconds: number;
  index: IndexSnapshot;
  last_job: JobView | null;
}

export interface SearchHit {
  cite_key: string;
  page_num: number;
  section_hint: string;
  snippet: string;
  rrf_score: number;
  pdf_sha256: string;
  chunk_id: number;
  vector_rank: number | null;
  fts_rank: number | null;
  title?: string;
  authors?: string[];
  year?: number | null;
  venue?: string;
  char_start?: number | null;
  char_end?: number | null;
  pdf_path?: string | null;
  pdf_available?: boolean;
  pdf_status?: string;
  match_reason?: string;
  cited_in_section?: boolean;
}

export interface SearchResult {
  slot_id: string | null;
  scope?: "workspace" | "selected" | "section" | "slot";
  section_id?: string | null;
  query: string;
  top_k: number;
  slot_whitelist: string[];
  requested_allowed_refs: string[] | null;
  ignored_allowed_refs: string[];
  narrowed_by_client: boolean;
  applied_whitelist: string[];
  section_cited_refs?: string[];
  missing_pdf_refs?: string[];
  unindexed_pdf_refs?: string[];
  stale_pdf_refs?: string[];
  index_state?: IndexState;
  status_reason?: string | null;
  total_hits?: number;
  vector_candidates: number;
  fts_candidates: number;
  hits: SearchHit[];
}

export interface ImportReport {
  source: LibraryImport["source"];
  source_path: string;
  entries_seen: number;
  imported: number;
  updated: number;
  reused: number;
  metadata_only: number;
  missing_pdf: number;
  parsed_pages: number;
  pages_written: number;
  warnings: string[];
}
export interface ExperimentAsset {
  asset_id: string;
  source_file: string;
  description: string;
  metrics: { metric_key: string; value: number; unit: string; stat_method: string }[];
}

export interface ManifestInfo {
  manifest_path: string;
  manifest_sha256: string;
  registered_at: string | null;
  manifest_version: number;
}

export interface AssetsSnapshot extends ManifestInfo {
  assets: ExperimentAsset[];
}

export interface ManifestRegistration {
  asset_count: number;
  metric_count: number;
  already_locked: boolean;
  relocked: boolean;
}
export interface AuditRound {
  audit_id: string;
  content_hash: string;
  status: "in_progress" | "passed" | "failed";
  stale: boolean | null;
  total_cards: number;
  green_count: number;
  yellow_count: number;
  red_count: number;
  orange_count: number;
  missing_citations: string[] | null;
  unauthorized_citations: string[] | null;
  failure_reasons: string[] | null;
  created_at: string;
  finalized_at: string | null;
}

export interface EvidenceCard {
  card_id: string;
  basis_type: "literature" | "artifact" | "synthesis";
  status: "green" | "yellow" | "red" | "orange";
  error_category: string;
  claim_text: string;
  claim_judgment: { supports_claim: boolean; reasoning: string };
  quote_match: {
    verified: boolean; cite_key: string; physical_page: number; pdf_sha256: string;
    matched_pdf_excerpt: string; match_score: number; numeric_tokens_verified: string[];
    soft_warnings: string[]; raw_start: number; raw_end: number;
  } | null;
  artifact_ref: {
    asset_id: string; metric_key: string; source_file: string; verified: boolean;
    claimed_value: number; claimed_unit: string; claimed_stat_method: string;
    manifest_value: number; manifest_unit: string; manifest_stat_method: string;
  } | null;
  synthesis_target: {
    risk_type: string; target_reasoning_step: string; reviewer_question: string; suggested_fix: string;
  } | null;
}

export interface AuditContext {
  current_content_hash: string | null;
  body_error: string | null;
}

export interface AuditList extends AuditContext { audits: AuditRound[] }
export interface AuditCards extends AuditContext { audit: AuditRound; cards: EvidenceCard[] }
export interface PapilotEvidenceItem {
  slot_id: string;
  audit_id: string;
  card_id: string;
  content_hash: string;
  citation: string;
  page: number;
  pdf_sha256: string;
  excerpt: string;
  claim: string;
  judgment: EvidenceCard["claim_judgment"];
}
export interface WordProposalTargetBlock {
  file_path: string;
  section_id?: string | null;
  block_id: string;
  anchor_id: string;
  start_line: number;
  end_line: number;
}

export interface WordProposalComment {
  comment_id: string;
  comment: string;
  followup_task_id?: string | null;
  created_at: string;
}

export interface WordProposal {
  proposal_id: string;
  import_id?: string;
  docx_path: string;
  baseline_path: string;
  kind: "comment" | "insert" | "delete" | "replace";
  mode?: "v1_slot" | "v2_manuscript";
  mapping_status: "mapped" | "partial" | "protected" | "unmapped";
  status: "pending" | "accepted" | "rejected";
  author: string | null;
  occurred_at: string | null;
  anchor_text: string;
  original_text: string;
  proposed_text: string;
  context_before: string;
  context_after: string;
  mapping_reason: string;
  affected_slots: string[];
  file_path?: string | null;
  section_id?: string | null;
  block_id?: string | null;
  target_blocks?: WordProposalTargetBlock[];
  before_markdown?: string;
  after_markdown?: string;
  comments?: WordProposalComment[];
}

export interface HealthResponse {
  ok: true;
  name?: string;
  version: string;
  workspace: string;
  uptime_seconds: number;
  degraded: boolean;
  warnings: string[];
  mode?: "workbench" | "demo" | string;
  capabilities?: Record<string, boolean>;
  build_id?: string;
  git_commit?: string | null;
  git_branch?: string | null;
  product_snapshot_sha256?: string | null;
  product_file_count?: number | null;
  built_at_utc?: string | null;
  identity_source?: string;
}

export interface PapilotOpenResponse {
  ok: true;
  migration_id: string;
  branch: string;
  url: string;
  origin: string;
  version: string;
  pid: number;
  project_id: string;
  main_file: string;
  handoff_commit: string;
}

export interface DemoBootstrapResponse {
  ok: true;
  mode: "demo";
  workspace: string;
  document_path: string;
  isolated_subdir: boolean;
  doc_sha256: string;
  demo_meta_path: string;
  seeded_worktree_task_id?: string | null;
  rebuttal_round_id: string;
}

export interface OnboardingPaperResult {
  ok: true;
  file_path: string;
  files: string[];
  doc_sha256: string;
  source_mode: DocumentSourceMode;
  content?: string;
}

export interface DemoReadonlyDiffSection {
  section_id: string;
  title: string;
  file_path: string;
  summary: string;
  before: string;
  after: string;
  removed: string[];
  added: string[];
}

export interface DemoReadonlyDiff {
  ok: true;
  readonly: true;
  mode: "demo_readonly_example";
  task_label: string;
  explanation: string;
  unavailable_reason: string;
  sections: DemoReadonlyDiffSection[];
}

export interface WordImport {
  inserted: number;
  skipped: number;
  mapped: number;
  partial: number;
  protected: number;
  unmapped: number;
  warnings: string[];
}

export interface WordApproval {
  message: string;
  draft_changed: boolean;
  outline_changed: boolean;
  baseline_refreshed: boolean;
}
export interface AgentRuntimeSummary {
  version: number;
  timeout_seconds: number;
  prompt_mode: string;
  output_mode: string;
  delivery_mode: string;
  output_format: string;
  protocol?: ProtocolAgent;
}

export type ProtocolAgent = "codex" | "opencode" | "antigravity";
export type AgentPermissionChoice = "allow_once" | "deny";
export interface AgentPermissionPrompt {
  request_id: string;
  agent: ProtocolAgent;
  title: string;
  read_paths: string[];
}
export interface OpenAICompatibleConfig {
  base_url: string;
  api_key: string;
  model: string;
  timeout_seconds?: number;
}

export interface ProtocolAgentSelection {
  agent?: ProtocolAgent;
  runner?: AgentRunnerKind;
  model: string | null;
  executable?: string | null;
  openai_compat?: OpenAICompatibleConfig | null;
}

export type AgentMode = "exec" | "app_server" | "acp";
export interface AgentStatus {
  discovered?: boolean;
  identity?: string;
  launcher?: string | null;
  version?: string | null;
  source?: string | null;
  mode?: AgentMode | "http" | "template";
  configured_path?: string | null;
  config_source?: "workspace" | "machine" | "auto";
  selected_model?: string | null;
  default_model?: string | null;
  login_hint?: string;
  login_methods?: ("browser" | "device")[];
  login?: string;
  account_type?: string | null;
  authorization?: string;
  model_status?: string;
  model_selection?: string;
  model_count?: number;
  capabilities?: Record<"text" | "readonly" | "tools" | "image", string>;
  image_capability?: {
    status: string;
    mode: string;
    supported_mimes: string[];
    model_verified: boolean;
    reason: string;
  };
  last_call?: { status: string; model: string | null; at: number } | null;
  cached?: boolean;
  online?: boolean;
}
export interface AgentConfigReport {
  exists: boolean;
  revision: string;
  issues: string[];
  hint: string;
  backup?: string | null;
}
export interface LoginStatus {
  state: "starting" | "waiting" | "completed" | "failed" | "cancelled" | "timeout";
  attempt: string;
  runner?: AgentRunnerKind;
  reason?: string;
  user_code?: string;
  verification_url?: string;
  reused?: boolean;
  account?: AgentStatus & { models?: string[]; default_model?: string };
}
export interface AgentRunnerOption extends AgentStatus {
  runner: AgentRunnerKind;
  label: string;
  kind?: "cli" | "api";
  available: boolean;
  executable?: string | null;
  models: string[];
  detail?: string;
}

export interface AgentOptionsResponse {
  ok?: true;
  config?: AgentConfigReport;
  agents: Array<ProtocolAgent | string>;
  selection: ProtocolAgentSelection | null;
  runners?: AgentRunnerOption[];
  default_runner?: AgentRunnerKind | null;
  default_model?: string | null;
  runner_models?: Record<string, string>;
  openai_compat?: OpenAICompatibleConfig | null;
}

export interface AgentProbeRequest {
  online?: boolean;
  refresh?: boolean;
  agent?: ProtocolAgent;
  runner?: AgentRunnerKind;
  model?: string | null;
  executable?: string | null;
  openai_compat?: OpenAICompatibleConfig | null;
}

export interface AgentProbeResponse extends AgentStatus {
  ok?: true;
  available?: boolean;
  runner?: AgentRunnerKind;
  executable?: string | null;
  default_model?: string | null;
  models: string[];
  detail?: string;
}

export interface AgentSelectRequest {
  mode?: AgentMode;
  scope?: "workspace" | "machine";
  revision?: string;
  inherit?: boolean;
  agent?: ProtocolAgent;
  runner?: AgentRunnerKind;
  model?: string | null;
  executable?: string | null;
  openai_compat?: OpenAICompatibleConfig | null;
}

export interface ExpansionJobReport {
  dry_run: boolean;
  published: boolean;
  candidate_path?: string | null;
  candidate_body?: string;
  can_confirm?: boolean;
  validation: {
    status: "passed" | "failed" | "not_run";
    count?: number;
    unit?: string;
    budget?: number;
    citations?: string[];
  };
  agent: {
    run_dir: string;
    exit_code: number | null;
    duration_seconds: number | null;
    timed_out: boolean;
    stdout_tail: string;
    stderr_tail: string;
    agent?: ProtocolAgent;
    model?: string;
    run_id?: string;
  } | null;
}

export type RebuttalTreatment = "manuscript_change" | "explain_only";
export type RebuttalStatus = "pending" | "drafting" | "completed";
export type RebuttalLocationStatus = "verified_line" | "page_only" | "ambiguous" | "unresolved";
export type RebuttalLocationSource = "auto" | "manual";
export type RebuttalLetterMode = "draft" | "final";

export interface RebuttalMigrationOption {
  migration_id: string;
  created_at: string;
  branch: string;
  submission_dir: string;
  handoff_commit: string;
}

export interface RebuttalOptions {
  migrations: RebuttalMigrationOption[];
  last_diff_job: JobView | null;
  last_refresh_job: JobView | null;
}

export interface RebuttalVersionPreview {
  migration_id: string;
  branch: string;
  main_file: string;
  base_commit: string;
  revised_commit: string;
  dirty_paths: string[];
}

export interface RebuttalRound {
  round_id: string;
  display_name: string;
  created_at: string;
}

export interface RebuttalAnchorInput {
  anchor_id?: string | null;
  tex_path: string;
  source_quote: string;
  context_before?: string | null;
  context_after?: string | null;
  visible_quote?: string | null;
  source_line_hint?: number | null;
}

export interface RebuttalAnchorRecord {
  anchor_id: string;
  tex_path: string;
  source_quote: string;
  context_before: string | null;
  context_after: string | null;
  visible_quote: string | null;
  source_line_hint: number | null;
}

export interface RebuttalItem {
  item_id: string;
  round_id: string;
  reviewer: string;
  order: number;
  comment: string;
  reply: string;
  treatment: RebuttalTreatment;
  status: RebuttalStatus;
  anchors: RebuttalAnchorRecord[];
  version: number;
  created_at: string;
  updated_at: string;
}

export interface RebuttalItemHistory {
  item_id: string;
  version: number;
  changed_at: string;
  snapshot: RebuttalItem;
}

export interface RebuttalDiffArtifact {
  path: string;
  sha256: string;
  size: number;
}

export interface RebuttalDiffCommand {
  stage: string;
  argv: string[];
  cwd: string;
  timeout_seconds: number;
  exit_code: number | null;
  stdout_path: string;
  stderr_path: string;
}

export interface RebuttalDiffFailure {
  stage: string;
  code: string;
  message: string;
}

export interface RebuttalDiffReport {
  version: number;
  run_id: string;
  round_id: string;
  migration_id: string;
  base_ref: string;
  revised_ref: string;
  base_commit: string | null;
  revised_commit: string | null;
  handoff_commit: string | null;
  submission_dir: string | null;
  main_file: string | null;
  started_at: string;
  finished_at: string;
  status: "succeeded" | "failed";
  failure: RebuttalDiffFailure | null;
  dirty_paths: string[];
  warnings: string[];
  commands: RebuttalDiffCommand[];
  compiles: Record<string, MigrationReport["compile"]>;
  changed_images: string[];
  original_only_files: string[];
  artifacts: Record<string, RebuttalDiffArtifact>;
  revised_tree: string | null;
  revised_files: Record<string, string>;
  synctex_inputs: Record<string, string>;
}

export interface RebuttalPdfSpan {
  page: number;
  x0: number;
  y0: number;
  x1: number;
  y1: number;
  printed_line_start: number | null;
  printed_line_end: number | null;
  matched_text: string;
}

export interface RebuttalLocationCandidate {
  candidate_index: number;
  tex_path: string;
  tex_line_start: number;
  tex_line_end: number;
  pdf_page_start: number | null;
  pdf_page_end: number | null;
  printed_line_start: number | null;
  printed_line_end: number | null;
  has_printed_lines: boolean;
  pdf_spans: RebuttalPdfSpan[];
  synctex_boxes: RebuttalPdfSpan[];
  matched_pdf_excerpt: string;
  reason: string;
}

export interface RebuttalLocationRecord {
  location_id: string;
  location_version: number;
  round_id: string;
  item_id: string;
  item_version: number;
  anchor_id: string;
  anchor_fingerprint: string;
  run_id: string;
  revised_commit: string;
  revised_pdf_sha256: string;
  status: RebuttalLocationStatus;
  source: RebuttalLocationSource;
  page_only_approved: boolean;
  manual_note: string | null;
  selected_candidate_index: number | null;
  reviewed_at: string | null;
  tex_path: string;
  tex_line_start: number | null;
  tex_line_end: number | null;
  pdf_page_start: number | null;
  pdf_page_end: number | null;
  printed_line_start: number | null;
  printed_line_end: number | null;
  pdf_spans: RebuttalPdfSpan[];
  synctex_boxes: RebuttalPdfSpan[];
  matched_pdf_excerpt: string;
  diagnostic_code: string;
  diagnostic_message: string;
  candidates: RebuttalLocationCandidate[];
  created_at: string;
}

export interface RebuttalLocationView {
  location: RebuttalLocationRecord;
  reviewer: string;
  order: number;
  is_current: boolean;
  stale_reasons: string[];
  current_item_version: number | null;
  current_anchor_fingerprint: string | null;
}

export interface RebuttalConcurrentConflict {
  item_id: string;
  reviewer: string;
  order: number;
  expected_version: number;
  current_version: number | null;
  reason: string;
}

export interface RebuttalLocationRefreshResult {
  round_id: string;
  run_id: string;
  revised_commit: string;
  revised_pdf_sha256: string;
  refreshed_at: string;
  locations: RebuttalLocationView[];
  abandoned_items: RebuttalConcurrentConflict[];
  preserved_manual: string[];
  summary: Record<string, number>;
}

export interface RebuttalLocationConfirmBody {
  run_id: string;
  anchor_id: string;
  candidate_index?: number | null;
  accept_page_only?: boolean;
  tex_line_start?: number | null;
  tex_line_end?: number | null;
  pdf_page_start?: number | null;
  pdf_page_end?: number | null;
  printed_line_start?: number | null;
  printed_line_end?: number | null;
  note: string;
}

export interface RebuttalExportBlocker {
  item_id: string;
  reviewer: string;
  order: number;
  anchor_id: string | null;
  reason: string;
  message: string;
}

export interface RebuttalLetterExportAnchor {
  anchor_id: string;
  anchor_fingerprint: string;
  tex_path: string;
  source_quote: string;
  location_id: string | null;
  location_version: number | null;
  location_status: RebuttalLocationStatus | null;
  location_source: RebuttalLocationSource | null;
  page_only_approved: boolean;
  is_stale: boolean;
  stale_reasons: string[];
}

export interface RebuttalLetterExportItem {
  item_id: string;
  item_version: number;
  reviewer: string;
  order: number;
  status: RebuttalStatus;
  treatment: RebuttalTreatment;
  anchors: RebuttalLetterExportAnchor[];
}

export interface RebuttalLetterExportRecord {
  export_id: string;
  round_id: string;
  round_name: string;
  mode: RebuttalLetterMode;
  run_id: string | null;
  base_commit: string | null;
  revised_commit: string | null;
  original_pdf_sha256: string | null;
  revised_pdf_sha256: string | null;
  changes_pdf_sha256: string | null;
  explain_only_batch: boolean;
  output_path: string;
  markdown_sha256: string;
  markdown: string;
  exported_at: string;
  items: RebuttalLetterExportItem[];
  unresolved_items: RebuttalExportBlocker[];
}

export interface RebuttalDraftRecord {
  draft_id: string;
  task_id: string;
  round_id?: string | null;
  item_id?: string | null;
  mode: "item" | "standalone";
  status: "unlinked" | "linked" | "conflict_preserved";
  draft_path: string;
  content: string;
  content_sha256: string;
  created_at: string;
  updated_at: string;
}

export interface RebuttalTargetSummary {
  mode: "item" | "standalone";
  round_id?: string | null;
  round_name?: string | null;
  item_id?: string | null;
  reviewer?: string | null;
  order?: number | null;
  comment?: string | null;
  existing_reply?: string | null;
  treatment?: RebuttalTreatment | null;
  expected_version?: number | null;
}

export interface WordExportFigureLocation {
  file_path: string;
  section_id?: string | null;
  line: number;
}

export interface WordExportMissingFigure {
  fig_key?: string | null;
  figure_name: string;
  file_path: string;
  display_number?: number | null;
  reason: "missing_file" | "corrupted" | "unregistered_key" | "invalid_path" | "convert_failed" | "ooxml_missing";
  message: string;
  locations: WordExportFigureLocation[];
  has_record: boolean;
  placeholder_inserted: boolean;
}

export interface WordExportEmbeddedFigure {
  fig_key?: string | null;
  figure_name: string;
  file_path: string;
  display_number?: number | null;
  media_sha256: string;
  occurrence_count: number;
}

export interface WordExportResult {
  ok: true;
  mode: "v1_slot" | "v2_manuscript";
  export_status?: "complete" | "partial_with_placeholders";
  docx_path: string;
  baseline_path: string;
  docx_sha256?: string;
  doc_sha256?: string;
  source_sha256?: string;
  protected_text_sha256?: string;
  pandoc_version?: string;
  source_files?: string[];
  has_missing_figures?: boolean;
  missing_figures?: WordExportMissingFigure[];
  embedded_figures?: WordExportEmbeddedFigure[];
}

export interface EventCursor {
  workspace_id: string;
  server_epoch: string;
  event_id: number;
}

export type DocumentSourceMode = "v2_manuscript" | "v1_readonly_compat";

export interface DocumentSection {
  section_id: string;
  title: string;
  file_path: string;
  level: number;
  start_line: number;
  end_line: number;
}

export interface DocumentSnapshot {
  ok: true;
  source_mode: DocumentSourceMode;
  read_only: boolean;
  migration_available: boolean;
  file_path: string | null;
  files: string[];
  content: string;
  doc_sha256: string;
  head_commit: string | null;
  pending_diff_count: number;
  sections: DocumentSection[];
  event_cursor: EventCursor;
}

export interface DocumentSaveResult {
  ok: true;
  file_path: string;
  doc_sha256: string;
  updated_at: string;
  event_cursor: EventCursor;
}

export interface DocumentMigrateResult {
  ok: true;
  source_mode: DocumentSourceMode;
  files: string[];
  doc_sha256: string;
  event_cursor: EventCursor;
}

export interface DocumentHistoryCommit {
  commit_sha: string;
  subject: string;
  can_undo: boolean;
}

export type WorktreeStatus =
  | "running"
  | "diff_ready"
  | "merged"
  | "partial"
  | "rejected"
  | "aborted"
  | "failed";

export type DiffHunkOp = "insert" | "delete" | "replace";
export type DiffHunkStatus = "pending" | "accepted" | "rejected" | "conflicted";

export interface DiffHunkComment {
  comment_id: string;
  hunk_id: string;
  comment: string;
  followup_task_id: string | null;
  created_at: string;
}

export interface DiffHunk {
  hunk_id: string;
  file_path: string;
  section_id: string | null;
  op: DiffHunkOp;
  before_start_line: number;
  before_end_line: number;
  after_start_line: number;
  after_end_line: number;
  before_markdown: string;
  after_markdown: string;
  unified_patch: string;
  status: DiffHunkStatus;
  comments: DiffHunkComment[];
}

export interface WorktreeTask {
  task_id: string;
  branch_name: string;
  worktree_path: string;
  base_commit: string;
  head_commit: string | null;
  status: WorktreeStatus;
  target_files: string[];
  created_at: string;
  cleaned_at: string | null;
}

export interface BlockDiffDocument {
  ok: true;
  task_id: string;
  base_commit: string;
  current_head_commit: string;
  current_doc_sha256: string;
  has_concurrent_user_edits: boolean;
  warnings?: string[];
  hunks: DiffHunk[];
  event_cursor: EventCursor;
}

export interface WorktreeAcceptResult {
  ok: true;
  task_id: string;
  merged_commit: string;
  pre_merge_commit: string | null;
  applied_hunk_ids: string[];
  remaining_hunk_ids: string[];
  preserved_user_edits: boolean;
  worktree_cleaned: boolean;
}

export interface WorktreeRejectResult {
  ok: true;
  task_id: string;
  rejected_hunk_ids: string[];
  remaining_hunk_ids: string[];
  status: WorktreeStatus;
  worktree_cleaned: boolean;
}

export interface WorktreeUndoResult {
  ok: true;
  commit_sha: string;
  undo_commit: string;
  reverted: boolean;
}

export type AgentSkill =
  | "draft-section"
  | "polish"
  | "fact-check"
  | "reviewer-attack"
  | "sync-metrics"
  | "rebuttal-draft"
  | "custom";

export type AgentRunnerKind =
  | "codex"
  | "claude_code"
  | "cursor"
  | "openai_compat"
  | "opencode"
  | "grok"
  | "antigravity";

export type AgentTaskStatus =
  | "queued"
  | "running"
  | "waiting_permission"
  | "succeeded"
  | "failed"
  | "aborted";

export interface MaterialScope {
  excluded_refs?: string[];
  excluded_tables?: string[];
  excluded_figures?: string[];
  rows?: Record<string, string[]>;
  columns?: Record<string, string[]>;
  include_context?: boolean;
  context_sources?: ("outline" | "neighbors" | "terms" | "section" | "document")[];
  include_reviews?: boolean;
}
export interface TaskInput {
  skill: AgentSkill;
  instruction?: string;
  scope?: AgentTaskScope;
  runner?: AgentRunnerKind;
  model?: string | null;
  ref_keys?: string[];
  metric_table_ids?: string[];
  preview_sha256?: string;
}
export interface TaskPreview {
  receiver_revision?: string;
  preview_sha256: string;
  runner: AgentRunnerKind;
  receiver: string;
  identity?: string;
  mode: string;
  model: string | null;
  target_files: string[];
  target_section?: string | null;
  doc_sha256: string;
  boundary: "cli_input" | "http_body";
  prompt: string;
  selected: { refs: string[]; figures: string[]; tables: string[] };
  references: { cite_key: string; title: string; year: number | null; page_count: number }[];
  tables: { id: string; name: string; total: number; rows: string[]; columns: string[]; truncated: boolean }[];
  figures: {
    key: string;
    fig_number?: number;
    delivery: "multimodal_image" | "readonly_tool" | "metadata_only" | "unavailable";
    content: string;
    sha256?: string;
    mime_type?: string;
    byte_size?: number;
    caption?: string;
    fallback_reason?: string;
  }[];
  image_capability?: {
    delivery_mode: "none" | "multimodal_image" | "readonly_tool" | "metadata_only" | "mixed" | "unavailable";
    selected_count: number;
    transmitted_count: number;
    tool_authorized_count: number;
    metadata_only_count: number;
    unavailable_count: number;
    can_read_image: boolean;
    warning_message?: string;
  };
  automatic: string[];
  recommendations: string[];
  omitted: string[];
  scope: AgentTaskScope;
  policy: MaterialScope;
  rebuttal_target?: RebuttalTargetSummary | null;
  outline: boolean;
  selection: [number,number] | null;
  prior_sections: number;
  tail_limit: number;
  terms_limit: number;
  full_doc_strategy?: "single_pass" | "segmented" | "scoped";
  segment_digests?: string[];
  segment_max_chars?: number;
  segments?: {
    segment_index: number;
    total_segments: number;
    file_path: string;
    start_line: number;
    end_line: number;
    char_count: number;
    section_ids: string[];
    segment_sha256: string;
  }[];
  reanchored?: boolean;
  relocation_status?: string;
  relocation?: {
    reanchored?: boolean;
    relocation_status?: string;
    old_range?: { start: number; end: number };
    new_range?: { start: number; end: number };
  };
}
export interface AgentSelectionRange {
  start: number;
  end: number;
  doc_sha256?: string | null;
  file_sha256?: string | null;
  selected_text?: string | null;
  occurrence_count?: number | null;
  context_before?: string | null;
  context_after?: string | null;
}

export interface AgentTaskScope {
  deny_extra_reads?: boolean;
  effort?: string | null;
  materials?: MaterialScope;
  file_path?: string | null;
  section_id?: string | null;
  selection?: AgentSelectionRange | null;
  annotation_ids?: string[];
  figure_keys?: string[];
  rebuttal_round_id?: string | null;
  rebuttal_item_id?: string | null;
  rebuttal_mode?: "item" | "standalone" | null;
  rebuttal_expected_version?: number | null;
}

export interface TaskLogEntry {
  stream: string;
  line: string;
  truncated?: boolean;
  timestamp?: string;
}

export interface ActiveInstanceInfo {
  instance_id: string;
  pid: number;
  mode: string;
  started_at: string;
  heartbeat_at: string;
  lease_expires_at: string;
  is_current?: boolean;
}

export interface AgentTaskFigureRecord {
  fig_key: string;
  fig_number: number;
  mime_type: string;
  sha256: string;
  byte_size: number;
  delivery: "multimodal_image" | "readonly_tool" | "metadata_only" | "unavailable";
  fallback_reason: string;
}

export interface AgentTaskImageProvenance {
  image_input_mode: "none" | "multimodal_image" | "readonly_tool" | "metadata_only" | "mixed" | "unavailable";
  selected_figures: AgentTaskFigureRecord[];
  transmitted_figures: string[];
  tool_authorized: boolean;
  tool_authorized_figures: string[];
  tool_invoked: boolean;
  tool_read_figures: string[];
  metadata_only_figures: string[];
  model_returned: boolean;
  warning_message: string;
}

export interface AgentTask {
  confirmed_model?: string | null;
  task_id: string;
  skill: AgentSkill;
  instruction: string;
  runner: AgentRunnerKind;
  model: string | null;
  status: AgentTaskStatus;
  summary?: string;
  warnings?: string[];
  image_provenance?: AgentTaskImageProvenance | null;
  permission_prompt: {
    request_id: string;
    title: string;
    read_paths: string[];
    expires_at: string;
  } | null;
  scope: AgentTaskScope;
  ref_keys: string[];
  metric_table_ids: string[];
  worktree_task_id: string | null;
  parent_task_id: string | null;
  owner_instance_id?: string | null;
  recovery_state?: "none" | "recovering" | "recovered";
  worktree_status?: WorktreeStatus | "cleaned" | null;
  error: ErrorDetail | null;
  created_at: string;
  finished_at: string | null;
}

export interface TaskListResponse {
  ok: true;
  tasks: AgentTask[];
  total: number;
  has_more?: boolean;
  next_cursor?: { before_created_at: string; before_task_id: string } | null;
  instance_id?: string;
  active_instances?: ActiveInstanceInfo[];
  event_cursor: EventCursor;
}

export interface TaskDetailResponse {
  ok: true;
  task: AgentTask;
  logs?: TaskLogEntry[];
  worktree?: WorktreeTask | null;
  diff_available?: boolean;
  result_preview?: string;
  full_reply?: string;
  rebuttal_draft?: RebuttalDraftRecord | null;
  parent_task?: AgentTask | null;
  child_tasks?: AgentTask[];
}

export type AuditAnnotationKind = "citation" | "metric" | "synthesis_risk";
export type AuditAnnotationStatus = "verified" | "warning" | "mismatch" | "risk";

export interface PdfHighlightBox {
  page: number;
  x0: number;
  y0: number;
  x1: number;
  y1: number;
}

export interface MetricVerificationDetail {
  binding_status?: "bound" | "ambiguous" | "legacy";
  candidate_count?: number;
  experiment?: string | null;
  table_id: string;
  row_id: string;
  metric_key: string;
  claimed_value: number;
  claimed_unit: string;
  claimed_stat_method: string;
  table_value: number | null;
  table_unit: string | null;
  table_stat_method: string | null;
}

export interface SynthesisRiskDetail {
  risk_type: "assumption_mismatch" | "omitted_limitation" | "logical_leap";
  reviewer_question: string;
  suggested_fix: string;
  one_click_prompt: string;
}

export interface AuditCounts {
  verified: number;
  warning: number;
  mismatch: number;
  risk: number;
}

export interface AuditSkippedMetricItem {
  table_id: string;
  row_id?: string | null;
  metric_key: string;
  target_text: string;
  file_path: string;
  section_id?: string | null;
  reason: "missing_unit" | "missing_stat_method" | "missing_metadata" | "invalid_value";
  detail: string;
}

export interface AuditMetricCoverage {
  denominator_claims: number;
  numerator_compared: number;
  coverage_ratio: number;
  verified_count: number;
  mismatch_count: number;
  warning_count: number;
  ambiguous_count: number;
  skipped_missing_metadata_count: number;
  skipped_invalid_value_count: number;
  pass_rate: number | null;
  tables_total: number;
  tables_ready: number;
  total_metric_cells: number;
  verifiable_cells: number;
  status: "covered" | "partial" | "zero_coverage" | "no_claims" | "no_tables";
  summary_message: string;
  skipped_items: AuditSkippedMetricItem[];
}

export interface AuditAnnotation {
  annotation_id: string;
  file_path: string;
  section_id: string | null;
  block_id: string;
  doc_sha256: string;
  evidence_version_key: string;
  claim_key: string;
  target_text: string;
  context_before: string;
  context_after: string;
  char_start: number;
  char_end: number;
  fact_fingerprint: string;
  recheck_recommended: boolean;
  kind: AuditAnnotationKind;
  status: AuditAnnotationStatus;
  summary: string;
  cite_key: string | null;
  physical_page: number | null;
  pdf_sha256: string | null;
  matched_pdf_excerpt: string | null;
  match_score: number | null;
  page_image_url: string | null;
  page_image_cached: boolean;
  highlight_boxes: PdfHighlightBox[];
  metric_ref: MetricVerificationDetail | null;
  risk_detail: SynthesisRiskDetail | null;
  created_at: string;
  updated_at: string;
}

export type ReviewAnnotationColor = "yellow" | "blue" | "green" | "red" | "purple";
export type ReviewAnnotationStatus = "open" | "bundled" | "resolved" | "orphaned";

export interface ReviewAnnotation {
  annotation_id: string;
  file_path: string;
  doc_sha256: string;
  color: ReviewAnnotationColor;
  selected_text: string;
  context_before: string;
  context_after: string;
  char_start: number;
  char_end: number;
  comment: string;
  status: ReviewAnnotationStatus;
  linked_task_id: string | null;
  created_at: string;
  updated_at: string;
}

// M4 Experiment Metrics Tables
export interface MetricsColumn {
  key: string;
  unit: string;
  stat_method: string;
}

export interface MetricsRow {
  row_id: string;
  values: Record<string, number | string>;
}

export interface MetricsTable {
  table_id: string;
  name: string;
  source_filename?: string | null;
  columns: MetricsColumn[];
  rows: MetricsRow[];
  created_at?: string | null;
  updated_at?: string | null;
}

export type MetricsUnitKind =
  | "missing_unit"
  | "dimensionless"
  | "percentage"
  | "decimal"
  | "physical_unit"
  | "not_applicable";

export interface MetricsColumnReadiness {
  column_key: string;
  role: "identifier" | "metric" | "text";
  unit: string;
  stat_method: string;
  unit_classification: MetricsUnitKind;
  verifiable: boolean;
  numeric_cells: number;
  invalid_cells: number;
  verifiable_cells: number;
  skip_reasons: string[];
  detail: string;
}

export interface MetricsTableReadiness {
  status: "ready" | "partial" | "not_ready";
  has_explicit_object_column: boolean;
  total_metric_columns: number;
  verifiable_metric_columns: number;
  total_metric_cells: number;
  verifiable_cells: number;
  skipped_cells: number;
  skip_reasons: string[];
  summary: string;
  columns: MetricsColumnReadiness[];
}

export interface MetricsTableSummary {
  table_id: string;
  name: string;
  row_count: number;
  source_filename?: string | null;
  updated_at?: string | null;
  readiness_status?: "ready" | "partial" | "not_ready" | null;
  verifiable_metric_columns?: number;
  total_metric_columns?: number;
  verifiable_cells?: number;
  total_metric_cells?: number;
}

export interface AffectedReference {
  file_path: string;
  block_id: string;
  table_id: string;
  row_id: string;
  metric_key: string;
  doc_sha256: string;
}

export interface MetricsTablesResponse {
  ok: true;
  tables: MetricsTableSummary[];
  manifest_sha256: string | null;
  event_cursor: EventCursor;
}

export interface MetricsTableDetailResponse {
  ok: true;
  table: MetricsTable;
  manifest_sha256: string;
  projection_pending: boolean;
  affected_references: AffectedReference[];
  readiness?: MetricsTableReadiness | null;
}

export interface MetricsPatchUpdate {
  row_id: string;
  column: string;
  value: number | string;
  unit?: string;
  stat_method?: string;
}

export interface MetricsPatchRequest {
  expected_manifest_sha256: string;
  updates: MetricsPatchUpdate[];
}

export interface DispatchOptions {
  runner?: AgentRunnerKind;
  model?: string | null;
  materials?: MaterialScope;
  preview_sha256?: string;
}
export interface MetricsSyncDiffRequest extends DispatchOptions {
  table_id: string;
  runner?: AgentRunnerKind;
  model?: string | null;
}

// M4 Paper Figure Library
export interface FigureRecord {
  fig_key: string;
  file_path: string;
  original_filename: string;
  caption: string;
  mime_type: string;
  width: number | null;
  height: number | null;
  dpi_x: number | null;
  dpi_y: number | null;
  file_size: number;
  gallery_order: number;
  display_number?: number | null;
  fig_num?: number | null;
  ai_summary: string;
  created_at: string;
  updated_at: string;
}

export interface FiguresListResponse {
  ok: true;
  figures: FigureRecord[];
  event_cursor?: EventCursor;
}

export interface FigureResponse {
  ok: true;
  figure: FigureRecord;
}

export interface FigureReorderResponse {
  ok: true;
  figures: FigureRecord[];
}

export interface FigureDeleteResponse {
  ok: true;
  deleted_key?: string;
  figures?: FigureRecord[];
}

export interface TaskRetryRequest {
  effort?: string | null;
  preview_sha256?: string;
  runner?: AgentRunnerKind;
  model?: string | null;
  instruction?: string;
  file_path?: string | null;
  selection?: AgentSelectionRange | null;
}

declare global {
  interface Window {
    paperflowWorkbench?: {
      draft?: (id: string, content: string | null) => boolean;
      drafts?: () => string[];
      onSaveRequest?: (save: () => Promise<boolean>) => () => void;
      openPapilot: (migrationId: string) => Promise<{ main: string; version: string }>;
      chooseWorkspace?: () => Promise<boolean>;
      readWritingPreferences?: () => unknown;
      writeWritingPreferences?: (preferences: {
        auto: boolean;
        pinned?: { runner: AgentRunnerKind; model: string; effort?: string | null };
      }) => boolean;
    };
  }
}
