import { fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";

import App from "../App";
import { api } from "../api/client";
import type {
  AgentOptionsResponse,
  AgentTask,
  EventCursor,
  FigureRecord,
  MetricsTableDetailResponse,
  MetricsTableSummary,
} from "../api/types";
import { TypographyProvider } from "../lib/typography";

const JARGON_REGEX =
  /\bslot\b|槽位|\bE1\b|\bE2\b|\bmanifest\b|ERR_MANIFEST_CHANGED|\bpf doctor\b|\bsqlite-vec\b|\bFastEmbed\b|\bMCP\b/i;
const EMOJI_REGEX = /[\u{1F300}-\u{1FAFF}\u{2600}-\u{26FF}\u{2700}-\u{27BF}]/u;

const CURSOR: EventCursor = {
  workspace_id: "0123456789abcdef",
  server_epoch: "epoch-m4-1",
  event_id: 10,
};

function makeFigure(overrides: Partial<FigureRecord> = {}): FigureRecord {
  return {
    fig_key: "fig:arch",
    file_path: "figures/arch.png",
    original_filename: "arch.png",
    caption: "Multi-scale encoder architecture.",
    mime_type: "image/png",
    width: 1600,
    height: 900,
    dpi_x: null,
    dpi_y: null,
    file_size: 42000,
    gallery_order: 0,
    display_number: 1,
    ai_summary: "Encoder processes 10m/30m/60m windows.",
    created_at: "2026-12-06T01:00:00Z",
    updated_at: "2026-12-06T01:00:00Z",
    ...overrides,
  };
}

function makeAgentOptions(): AgentOptionsResponse {
  return {
    ok: true,
    agents: ["codex"],
    default_runner: "codex",
    default_model: "gpt-5",
    runner_models: { codex: "gpt-5", claude_code: "claude-sonnet-4" },
    selection: {
      runner: "codex",
      model: "gpt-5",
      executable: null,
      openai_compat: null,
    },
    runners: [
      {
        runner: "codex",
        label: "Codex CLI",
        kind: "cli",
        available: true,
        executable: "codex",
        models: ["gpt-5", "gpt-5-mini"],
        detail: "本地 Codex CLI 就绪",
      },
      {
        runner: "claude_code",
        label: "Claude Code CLI",
        kind: "cli",
        available: true,
        executable: "claude",
        models: ["claude-sonnet-4"],
        detail: "本地 Claude Code CLI 就绪",
      },
      {
        runner: "cursor",
        label: "Cursor CLI",
        kind: "cli",
        available: false,
        executable: null,
        models: [],
        detail: "未检测到 cursor 可执行文件",
      },
      {
        runner: "openai_compat",
        label: "OpenAI 兼容 API",
        kind: "api",
        available: true,
        executable: null,
        models: ["gpt-4o-mini"],
        detail: "按需配置 Base URL 与 API Key",
      },
    ],
    openai_compat: {
      base_url: "https://api.example.com/v1",
      api_key: "***",
      model: "gpt-4o-mini",
      timeout_seconds: 120,
    },
  };
}

function mockBaseM4Apis(docContent: string) {
  vi.spyOn(api, "workspace").mockResolvedValue({
    ok: true,
    name: "Coastal Wind Benchmark",
    path: "D:/tmp/ws",
    initialized: true,
    database: {
      status: "ok",
      exists: true,
      path: ".paperflow/state.sqlite",
      schema_version: "1",
      embedding_model: "bge-small",
      embedding_dim: 384,
      journal_mode: "wal",
      integrity: "ok",
      tables: [],
      error: null,
    },
    outline: {
      status: "ok",
      exists: true,
      path: "manuscript/paper.md",
      draft_file: null,
      slot_count: 0,
      baseline: {
        status: "missing",
        exists: false,
        path: "",
        protected_text_sha256: null,
        approved_protected_text_sha256: null,
        reason: "",
      },
      error: null,
    },
    warnings: [],
  });
  vi.spyOn(api, "slots").mockResolvedValue({
    ok: true,
    outline_status: "ok",
    outline_error: null,
    slots: [],
  });
  vi.spyOn(api, "references").mockResolvedValue({
    references: [
      {
        cite_key: "Hulse2009",
        title: "Coastal Wind Extremes",
        year: 2009,
        page_count: 8,
      },
    ],
  });
  vi.spyOn(api, "assets").mockResolvedValue({
    manifest_path: "artifacts/results_manifest.json",
    manifest_sha256: "0".repeat(64),
    registered_at: null,
    manifest_version: 1,
    assets: [],
  });
  vi.spyOn(api, "wordProposals").mockResolvedValue({ proposals: [] });
  vi.spyOn(api, "doctor").mockResolvedValue({
    passed: true,
    strict: false,
    checks: [],
    tools: [],
  });
  vi.spyOn(api, "searchStatus").mockResolvedValue({
    ok: true,
    offline: true,
    model_loaded: false,
    loaded_model: null,
    idle_unload_seconds: 60,
    index: {
      state: "ready",
      ready: true,
      model_name: "bge-small",
      dimension: 384,
      table_dimension: 384,
      chunk_target_chars: 800,
      chunk_overlap_chars: 120,
      chunk_config_version: "1",
      chunks: 4,
      vectors: 4,
      pages: 8,
      references: 1,
      updated_at: null,
    },
    last_job: null,
  });
  vi.spyOn(api, "migrationOptions").mockResolvedValue({
    templates: [],
    papilot_source_bound: false,
    force_confirmation: "FORCE",
    last_job: null,
  });
  vi.spyOn(api, "rebuttalOptions").mockResolvedValue({
    migrations: [],
    last_diff_job: null,
    last_refresh_job: null,
  });
  vi.spyOn(api, "document").mockResolvedValue({
    ok: true,
    source_mode: "v2_manuscript",
    read_only: false,
    migration_available: false,
    file_path: "manuscript/paper.md",
    files: ["manuscript/paper.md"],
    content: docContent,
    doc_sha256: "a".repeat(64),
    head_commit: "1".repeat(40),
    pending_diff_count: 0,
    sections: [
      {
        section_id: "sec-method",
        title: "2. Method",
        file_path: "manuscript/paper.md",
        level: 2,
        start_line: 1,
        end_line: 4,
      },
    ],
    event_cursor: CURSOR,
  });
  vi.spyOn(api, "documentOutline").mockResolvedValue({
    ok: true,
    sections: [
      {
        section_id: "sec-method",
        title: "2. Method",
        file_path: "manuscript/paper.md",
        level: 2,
        start_line: 1,
        end_line: 4,
      },
    ],
  });
  vi.spyOn(api, "saveDocument").mockResolvedValue({
    ok: true,
    file_path: "manuscript/paper.md",
    doc_sha256: "b".repeat(64),
    updated_at: "2026-12-06T01:05:00Z",
    event_cursor: CURSOR,
  });
  vi.spyOn(api, "worktrees").mockResolvedValue({
    ok: true,
    tasks: [],
    pending_counts: {},
    event_cursor: CURSOR,
  });
  vi.spyOn(api, "auditAnnotations").mockResolvedValue({
    ok: true,
    annotations: [],
    counts: { verified: 0, warning: 0, mismatch: 0, risk: 0 },
    event_cursor: CURSOR,
  });
  vi.spyOn(api, "annotations").mockResolvedValue({
    ok: true,
    annotations: [],
    event_cursor: CURSOR,
  });
  vi.spyOn(api, "tasks").mockResolvedValue({
    ok: true,
    tasks: [],
    total: 0,
    event_cursor: CURSOR,
  });
  vi.spyOn(api, "agentRuntime").mockResolvedValue({
    version: 1,
    timeout_seconds: 300,
    prompt_mode: "stdin",
    output_mode: "stdout",
    delivery_mode: "worktree",
    output_format: "markdown",
  });
  vi.spyOn(api, "agentOptions").mockResolvedValue(makeAgentOptions());
}

describe("PaperFlow v2.0 Milestone 4 Workbench", () => {
  beforeEach(() => {
    vi.restoreAllMocks();
    window.localStorage.clear();
  });

  it("supports figure upload, reorder with live Fig. N renumbering, honest missing-DPI preview, caption update, insert, and unresolved indicator after delete", async () => {
    const figArch = makeFigure({
      fig_key: "fig:arch",
      original_filename: "arch.png",
      gallery_order: 0,
      display_number: 1,
      dpi_x: null,
      dpi_y: null,
    });
    const figAblation = makeFigure({
      fig_key: "fig:ablation",
      file_path: "figures/ablation.svg",
      original_filename: "ablation.svg",
      caption: "Window ablation comparison.",
      mime_type: "image/svg+xml",
      width: null,
      height: null,
      gallery_order: 1,
      display_number: 2,
    });
    let currentFigures = [figArch, figAblation];

    mockBaseM4Apis(
      "<!-- pf:sec=sec-method -->\n## 2. Method\n\nArchitecture in [Fig:fig:arch] and ablation in [Fig:fig:ablation].\n",
    );
    vi.spyOn(api, "metricsTables").mockResolvedValue({
      ok: true,
      tables: [],
      manifest_sha256: null,
      event_cursor: CURSOR,
    });
    vi.spyOn(api, "figures").mockImplementation(async () => ({
      ok: true,
      figures: currentFigures,
      event_cursor: CURSOR,
    }));
    const uploadSpy = vi.spyOn(api, "uploadFigure").mockImplementation(async (file) => {
      const uploaded = makeFigure({
        fig_key: "fig:gust-curve",
        file_path: `figures/${file.name}`,
        original_filename: file.name,
        caption: "Uploaded gust curve",
        gallery_order: currentFigures.length,
        display_number: currentFigures.length + 1,
        dpi_x: 300,
        dpi_y: 300,
      });
      currentFigures = [...currentFigures, uploaded];
      return { ok: true, figure: uploaded };
    });
    const reorderSpy = vi.spyOn(api, "reorderFigures").mockImplementation(async (keys) => {
      currentFigures = keys.map((k, idx) => {
        const found = currentFigures.find((f) => f.fig_key === k)!;
        return { ...found, gallery_order: idx, display_number: idx + 1 };
      });
      return { ok: true, figures: currentFigures };
    });
    const updateSpy = vi.spyOn(api, "updateFigure").mockImplementation(async (key, body) => {
      currentFigures = currentFigures.map((f) =>
        f.fig_key === key
          ? {
              ...f,
              caption: body.caption ?? f.caption,
              ai_summary: body.ai_summary ?? f.ai_summary,
            }
          : f,
      );
      return { ok: true, figure: currentFigures.find((f) => f.fig_key === key)! };
    });
    const deleteSpy = vi.spyOn(api, "deleteFigure").mockImplementation(async (key) => {
      currentFigures = currentFigures
        .filter((f) => f.fig_key !== key)
        .map((f, idx) => ({ ...f, gallery_order: idx, display_number: idx + 1 }));
      return { ok: true, deleted_key: key, figures: currentFigures };
    });

    const { container } = render(
      <TypographyProvider>
        <App initialOverride={{ leftOpen: true, leftTab: "sources", rightMode: "collapsed" }} />
      </TypographyProvider>,
    );

    // Inline badges in Tiptap render Fig. 1 and Fig. 2
    const editorEl = await screen.findByLabelText("论文连续正文编辑器");
    await waitFor(() => {
      expect(within(editorEl).getByRole("button", { name: "Fig. 1 (fig:arch)" })).toBeInTheDocument();
      expect(within(editorEl).getByRole("button", { name: "Fig. 2 (fig:ablation)" })).toBeInTheDocument();
    });

    // LeftSidebar displays real /api/figures/{key}/file thumbnails and immutable keys
    const sidebar = screen.getByRole("complementary", { name: "大纲与资料侧边栏" });
    expect(within(sidebar).getByText("论文图片库 (2)")).toBeInTheDocument();
    const archThumb = within(sidebar).getByAltText("Multi-scale encoder architecture.");
    expect(archThumb.getAttribute("src")).toContain("/api/figures/fig%3Aarch/file");

    // Reorder: move fig:ablation up -> fig:ablation becomes Fig. 1 and fig:arch becomes Fig. 2
    fireEvent.click(within(sidebar).getByRole("button", { name: "上移 fig:ablation" }));
    await waitFor(() => {
      expect(reorderSpy).toHaveBeenCalledWith(["fig:ablation", "fig:arch"]);
      expect(within(editorEl).getByRole("button", { name: "Fig. 1 (fig:ablation)" })).toBeInTheDocument();
      expect(within(editorEl).getByRole("button", { name: "Fig. 2 (fig:arch)" })).toBeInTheDocument();
    });

    // Click inline Fig. 2 badge -> opens RightInspector FigurePreview showing honest "DPI: 未知"
    fireEvent.click(within(editorEl).getByRole("button", { name: "Fig. 2 (fig:arch)" }));
    const inspector = await screen.findByRole("complementary", { name: "证据溯源与 AI 助手" });
    expect(within(inspector).getByText(/论文图片原图预览 · 稳定键 fig:arch/)).toBeInTheDocument();
    expect(within(inspector).getAllByText(/DPI: 未知/).length).toBeGreaterThan(0);

    // Edit caption & AI summary
    fireEvent.change(within(inspector).getByLabelText("图题 Caption"), {
      target: { value: "Updated encoder figure caption" },
    });
    fireEvent.click(within(inspector).getByRole("button", { name: "保存图题与要点" }));
    await waitFor(() => {
      expect(updateSpy).toHaveBeenCalledWith("fig:arch", {
        caption: "Updated encoder figure caption",
        ai_summary: "Encoder processes 10m/30m/60m windows.",
      });
    });

    // Upload a new figure via file input
    const fileInput = within(sidebar).getByLabelText("上传论文插图文件");
    const pngFile = new File(["png-bytes"], "gust_curve.png", { type: "image/png" });
    fireEvent.change(fileInput, { target: { files: [pngFile] } });
    await waitFor(() => {
      expect(uploadSpy).toHaveBeenCalledWith(pngFile);
      expect(within(sidebar).getByText("论文图片库 (3)")).toBeInTheDocument();
      expect(within(inspector).getByText(/稳定键 fig:gust-curve/)).toBeInTheDocument();
    });

    // Insert into current section
    fireEvent.click(within(inspector).getByRole("button", { name: "插入当前章节" }));
    await waitFor(() => {
      expect(within(editorEl).getByRole("button", { name: "Fig. 3 (fig:gust-curve)" })).toBeInTheDocument();
    });

    // Delete fig:arch -> inline [Fig:fig:arch] turns into clear unresolved indicator
    fireEvent.click(within(sidebar).getByRole("button", { name: "删除 fig:arch" }));
    await waitFor(() => {
      expect(deleteSpy).toHaveBeenCalledWith("fig:arch");
      expect(within(editorEl).getByRole("button", { name: "Fig. ? 未解析 (fig:arch)" })).toBeInTheDocument();
    });

    // Strict CSP & terminology & emoji checks
    expect(container.querySelectorAll("[style]").length).toBe(0);
    expect(document.body.textContent ?? "").not.toMatch(JARGON_REGEX);
    expect(document.body.textContent ?? "").not.toMatch(EMOJI_REGEX);
  });

  it("supports experiment table import, inline PATCH with expected_manifest_sha256, drift notice bar, and sync-diff", async () => {
    let tablesSummary: MetricsTableSummary[] = [];
    let tableDetail: MetricsTableDetailResponse = {
      ok: true,
      table: {
        table_id: "benchmark_results",
        name: "Benchmark Results",
        source_filename: "benchmark.csv",
        columns: [
          { key: "model", unit: "", stat_method: "" },
          { key: "accuracy", unit: "%", stat_method: "mean±std" },
        ],
        rows: [
          { row_id: "r1", values: { model: "MultiScale", accuracy: 94.2 } },
        ],
      },
      manifest_sha256: "e".repeat(64),
      projection_pending: false,
      affected_references: [],
    };

    mockBaseM4Apis("<!-- pf:sec=sec-method -->\n## 2. Method\n\nAccuracy reaches 94.2%.\n");
    vi.spyOn(api, "figures").mockResolvedValue({
      ok: true,
      figures: [],
      event_cursor: CURSOR,
    });
    vi.spyOn(api, "metricsTables").mockImplementation(async () => ({
      ok: true,
      tables: tablesSummary,
      manifest_sha256: tablesSummary.length ? tableDetail.manifest_sha256 : null,
      event_cursor: CURSOR,
    }));
    const importSpy = vi.spyOn(api, "importMetrics").mockImplementation(async () => {
      tablesSummary = [
        {
          table_id: "benchmark_results",
          name: "Benchmark Results",
          row_count: 1,
          source_filename: "benchmark.csv",
        },
      ];
      return tableDetail;
    });
    vi.spyOn(api, "metricsTable").mockImplementation(async () => tableDetail);
    const patchSpy = vi.spyOn(api, "patchMetricsTable").mockImplementation(async (_tid, body) => {
      tableDetail = {
        ok: true,
        table: {
          ...tableDetail.table,
          columns: [
            { key: "model", unit: "", stat_method: "" },
            { key: "accuracy", unit: "pp", stat_method: "mean±std" },
          ],
          rows: [{ row_id: "r1", values: { model: "MultiScale", accuracy: body.updates[0].value } }],
        },
        manifest_sha256: "f".repeat(64),
        projection_pending: false,
        affected_references: [
          {
            file_path: "manuscript/paper.md",
            block_id: "b1",
            table_id: "benchmark_results",
            row_id: "r1",
            metric_key: "accuracy",
            doc_sha256: "a".repeat(64),
          },
        ],
      };
      return tableDetail;
    });
    const syncSpy = vi.spyOn(api, "syncMetricsDiff").mockResolvedValue({
      ok: true,
      task: {
        task_id: "task-sync-1",
        skill: "sync-metrics",
        instruction: "Sync updated benchmark_results values",
        runner: "codex",
        model: "gpt-5",
        status: "queued",
        permission_prompt: null,
        scope: { file_path: "manuscript/paper.md", section_id: null },
        ref_keys: [],
        metric_table_ids: ["benchmark_results"],
        worktree_task_id: null,
        parent_task_id: null,
        error: null,
        created_at: "2026-12-06T01:10:00Z",
        finished_at: null,
      },
    });

    render(
      <TypographyProvider>
        <App initialOverride={{ leftOpen: true, leftTab: "sources", rightMode: "collapsed" }} />
      </TypographyProvider>,
    );

    const sidebar = await screen.findByRole("complementary", { name: "大纲与资料侧边栏" });
    const metricsFileInput = within(sidebar).getByLabelText("上传实验数据表文件");
    const csvFile = new File(["model,accuracy\nMultiScale,94.2\n"], "benchmark.csv", {
      type: "text/csv",
    });
    fireEvent.change(metricsFileInput, { target: { files: [csvFile] } });

    await waitFor(() => {
      expect(importSpy).toHaveBeenCalledWith(csvFile);
      expect(within(sidebar).getByText("1 行")).toBeInTheDocument();
    });

    // RightInspector opens MetricsTablePreview
    const inspector = await screen.findByRole("complementary", { name: "证据溯源与 AI 助手" });
    expect(await within(inspector).findByText("Benchmark Results")).toBeInTheDocument();

    // Inline edit numeric cell and unit
    fireEvent.click(within(inspector).getByRole("button", { name: "编辑数值" }));
    fireEvent.change(within(inspector).getByLabelText("编辑 r1 accuracy"), {
      target: { value: "95.1" },
    });
    fireEvent.change(within(inspector).getByLabelText("单位 accuracy"), {
      target: { value: "pp" },
    });
    fireEvent.click(within(inspector).getByRole("button", { name: "保存修改" }));

    await waitFor(() => {
      expect(patchSpy).toHaveBeenCalledWith("benchmark_results", {
        expected_manifest_sha256: "e".repeat(64),
        updates: [{ row_id: "r1", column: "accuracy", value: 95.1, unit: "pp" }],
      });
    });

    // Affected references & DocumentCanvas drift notice bar appear (non-blocking!)
    expect(within(inspector).getByText("检测到 1 处正文数值引用受影响")).toBeInTheDocument();
    const driftBar = await screen.findByRole("status", { name: "实验数据更新同步提醒" });
    expect(driftBar).toHaveTextContent("检测到实验数据表「Benchmark Results」已更新，涉及 1 处正文数值引用。");

    // Click 一键生成同步 Diff -> triggers POST /api/metrics/sync-diff
    const outbound = vi.spyOn(api, "previewDispatch").mockResolvedValue({
      preview_sha256: "f".repeat(64), runner: "codex", receiver: "controlled-cli",
      mode: "exec", model: null, target_files: ["manuscript/paper.md"], doc_sha256: "d".repeat(64),
      boundary: "cli_input", prompt: "controlled prompt", selected: { refs: [], tables: [], figures: [] },
      references: [], tables: [], figures: [], automatic: [], recommendations: [], omitted: [],
      scope: {}, policy: {}, outline: false, selection: null, prior_sections: 0, tail_limit: 0, terms_limit: 0,
    });
    fireEvent.click(within(driftBar).getByRole("button", { name: "一键生成同步 Diff" }));
    const confirm = await screen.findByRole("button", { name: "确认发送" });
    await waitFor(() => expect(confirm).toBeEnabled());
    expect(outbound).toHaveBeenCalled();
    expect(syncSpy).not.toHaveBeenCalled();
    fireEvent.click(confirm);
    await waitFor(() => {
      expect(syncSpy).toHaveBeenCalledWith({ ...{ table_id: "benchmark_results" }, runner: undefined, model: undefined, materials: expect.objectContaining({ include_context: true }), preview_sha256: "f".repeat(64) });
    });

    expect(document.body.textContent ?? "").not.toMatch(JARGON_REGEX);
  });

  it("supports all 6 skills + /describe-figure, @ chips, runner/model selection, single-task SSE, retry, and Web Settings probe", async () => {
    const figArch = makeFigure();
    const completedTask: AgentTask = {
      task_id: "task-orig-1",
      skill: "custom",
      instruction: "/describe-figure (fig:arch) 结合图表撰写方法段",
      runner: "codex",
      model: "gpt-5",
      status: "failed",
      permission_prompt: null,
      scope: { file_path: "manuscript/paper.md", section_id: "sec-method", figure_keys: ["fig:arch"] },
      ref_keys: ["Hulse2009"],
      metric_table_ids: ["benchmark_results"],
      worktree_task_id: null,
      parent_task_id: null,
      error: { error_code: "ERR_AGENT_EXIT", message: "CLI timed out", hint: "Try another engine" },
      created_at: "2026-12-06T01:00:00Z",
      finished_at: "2026-12-06T01:01:00Z",
    };
    const retriedTask: AgentTask = {
      ...completedTask,
      task_id: "task-retry-2",
      runner: "claude_code",
      model: "claude-sonnet-4",
      status: "running",
      parent_task_id: "task-orig-1",
      error: null,
      finished_at: null,
    };

    mockBaseM4Apis("<!-- pf:sec=sec-method -->\n## 2. Method\n\nText with [Fig:fig:arch].\n");
    vi.spyOn(api, "figures").mockResolvedValue({
      ok: true,
      figures: [figArch],
      event_cursor: CURSOR,
    });
    vi.spyOn(api, "metricsTables").mockResolvedValue({
      ok: true,
      tables: [{ table_id: "benchmark_results", name: "Benchmark Results", row_count: 1 }],
      manifest_sha256: "e".repeat(64),
      event_cursor: CURSOR,
    });
    vi.spyOn(api, "metricsTable").mockResolvedValue({
      ok: true,
      table: {
        table_id: "benchmark_results",
        name: "Benchmark Results",
        columns: [
          { key: "model", unit: "", stat_method: "categorical" },
          { key: "accuracy", unit: "%", stat_method: "mean" },
        ],
        rows: [{ row_id: "r1", values: { model: "MultiScale", accuracy: 95.1 } }],
      },
      manifest_sha256: "e".repeat(64),
      projection_pending: false,
      affected_references: [],
    });
    const tasksSpy = vi.spyOn(api, "tasks").mockResolvedValue({
      ok: true,
      tasks: [completedTask],
      total: 1,
      event_cursor: CURSOR,
    });
    vi.spyOn(api, "task").mockImplementation(async (tid) => ({
      ok: true,
      task: tid === "task-retry-2" ? retriedTask : completedTask,
    }));
    const previewTaskSpy = vi.spyOn(api, "previewTask").mockImplementation(async (body) => ({
      preview_sha256: "e".repeat(64),
      runner: body.runner ?? "claude_code",
      receiver: body.runner ?? "claude_code",
      identity: body.runner ?? "claude_code",
      mode: "exec",
      model: body.model ?? "claude-sonnet-4",
      target_files: ["manuscript/paper.md"],
      target_section: "sec-method",
      doc_sha256: "d".repeat(64),
      boundary: "cli_input",
      prompt: `Preview prompt for ${body.instruction ?? ""}`,
      selected: {
        refs: body.ref_keys ?? [],
        tables: body.metric_table_ids ?? [],
        figures: body.scope?.figure_keys ?? [],
      },
      references: (body.ref_keys ?? []).map((key) => ({
        cite_key: key,
        title: `Reference ${key}`,
        year: 2009,
        page_count: 10,
      })),
      tables: (body.metric_table_ids ?? []).map((tid) => ({
        id: tid,
        name: "Benchmark Results",
        total: 1,
        rows: ["r1"],
        columns: ["model", "accuracy"],
        truncated: false,
      })),
      figures: (body.scope?.figure_keys ?? []).map((fk) => ({
        key: fk,
        delivery: "metadata_only" as const,
        content: "Figure metadata",
      })),
      automatic: ["section:sec-method"],
      recommendations: [],
      omitted: [],
      scope: body.scope ?? {},
      policy: body.scope?.materials ?? { include_context: true, include_reviews: false },
      outline: true,
      selection: null,
      prior_sections: 0,
      tail_limit: 2000,
      terms_limit: 20,
    }));
    const createTaskSpy = vi.spyOn(api, "createTask").mockResolvedValue({
      ok: true,
      task: completedTask,
    });
    const retryTaskSpy = vi.spyOn(api, "retryTask").mockResolvedValue({
      ok: true,
      task: retriedTask,
    });
    const probeSpy = vi.spyOn(api, "probeAgent").mockResolvedValue({
      ok: true,
      runner: "openai_compat",
      available: true,
      models: ["gpt-4o-mini", "gpt-4.1"],
      default_model: "gpt-4o-mini",
      detail: "OpenAI-compatible endpoint reachable",
    });
    const selectAgentSpy = vi.spyOn(api, "selectAgent").mockResolvedValue({
      ok: true,
      selection: {
        runner: "openai_compat",
        model: "gpt-4o-mini",
        executable: null,
        openai_compat: {
          base_url: "https://api.example.com/v1",
          api_key: "***",
          model: "gpt-4o-mini",
        },
      },
      default_runner: "openai_compat",
      default_model: "gpt-4o-mini",
    });

    // Mock fetch for SSE streams (/api/events and /api/tasks/{id}/events)
    const encoder = new TextEncoder();
    const fetchSpy = vi.spyOn(globalThis, "fetch").mockImplementation(async (input) => {
      const url = typeof input === "string" ? input : input instanceof Request ? input.url : String(input);
      if (url.includes("/api/tasks/") && url.endsWith("/events")) {
        const stream = new ReadableStream<Uint8Array>({
          start(controller) {
            controller.enqueue(
              encoder.encode(
                `event: stream.connected\ndata: ${JSON.stringify({ ...CURSOR, latest_event_id: 10 })}\n\n` +
                  `event: task.log\ndata: ${JSON.stringify({
                    ...CURSOR,
                    event_id: 11,
                    task_id: "task-retry-2",
                    payload: { task_id: "task-retry-2", stream: "stdout", line: "Single-task SSE log line", truncated: false },
                  })}\n\n`,
              ),
            );
          },
        });
        return new Response(stream, {
          status: 200,
          headers: { "Content-Type": "text/event-stream" },
        });
      }
      // Keep workspace /api/events quiet after stream.connected
      const stream = new ReadableStream<Uint8Array>({
        start(controller) {
          controller.enqueue(
            encoder.encode(
              `event: stream.connected\ndata: ${JSON.stringify({ ...CURSOR, latest_event_id: 10 })}\n\n`,
            ),
          );
        },
      });
      return new Response(stream, {
        status: 200,
        headers: { "Content-Type": "text/event-stream" },
      });
    });

    render(
      <TypographyProvider>
        <App initialOverride={{ leftOpen: true, leftTab: "sources", rightMode: "dock", rightTab: "ai" }} />
      </TypographyProvider>,
    );

    const inspector = await screen.findByRole("complementary", { name: "证据溯源与 AI 助手" });

    // Open `/` skills menu and verify all 6 core skills + /describe-figure
    fireEvent.click(within(inspector).getByRole("button", { name: "添加资料、技能或预览" }));
    fireEvent.click(within(inspector).getByRole("button", { name: "调出技能菜单" }));
    const skillsMenu = await within(inspector).findByRole("menu", { name: "AI 写作技能菜单" });
    for (const cmd of [
      "/draft-section",
      "/polish",
      "/fact-check",
      "/reviewer-attack",
      "/sync-metrics",
      "/rebuttal-draft",
      "/describe-figure",
    ]) {
      expect(within(skillsMenu).getByText(cmd)).toBeInTheDocument();
    }

    fireEvent.click(within(inspector).getByRole("button", { name: "关闭技能或资料菜单" }));
    // Attach ref, figure, and metric table chips via `@` menu
    fireEvent.click(within(inspector).getByRole("button", { name: "添加资料、技能或预览" }));
    fireEvent.click(within(inspector).getByRole("button", { name: "附加文献或实验表" }));
    const attachMenu = await within(inspector).findByRole("menu", { name: "附加参考资料菜单" });
    fireEvent.click(within(attachMenu).getByText(/@fig:arch/));
    fireEvent.click(within(attachMenu).getByText(/@benchmark_results/));
    fireEvent.click(within(attachMenu).getByText(/@Hulse2009/));
    fireEvent.click(within(inspector).getByRole("button", { name: "关闭技能或资料菜单" }));

    // Select runner & model in Composer footer and submit /describe-figure -> preview -> confirm createTask
    fireEvent.change(within(inspector).getByLabelText("选择 AI 引擎"), {
      target: { value: "claude_code" },
    });
    const chatBox = within(inspector).getByLabelText("AI 写作指令输入框");
    fireEvent.change(chatBox, { target: { value: "/describe-figure 结合图表撰写方法段" } });
    fireEvent.submit(chatBox.closest("form")!);

    const previewDialog1 = await screen.findByRole("dialog", { name: "发送前外发资料预览与确认" });
    await waitFor(() => {
      expect(within(previewDialog1).getByRole("button", { name: "确认发送" })).toBeEnabled();
      expect(previewTaskSpy).toHaveBeenCalledWith(
        expect.objectContaining({
          skill: "custom",
          instruction: "/describe-figure (fig:arch) 结合图表撰写方法段",
          runner: "claude_code",
          model: "claude-sonnet-4",
          ref_keys: ["Hulse2009"],
          metric_table_ids: ["benchmark_results"],
        }),
      );
    });
    fireEvent.click(within(previewDialog1).getByRole("button", { name: "确认发送" }));

    await waitFor(() => {
      expect(createTaskSpy).toHaveBeenCalledWith({
        skill: "custom",
        instruction: "/describe-figure (fig:arch) 结合图表撰写方法段",
        scope: {
          file_path: "manuscript/paper.md",
          section_id: "sec-method",
          figure_keys: ["fig:arch"],
          materials: {
            excluded_refs: [],
            excluded_tables: [],
            excluded_figures: [],
            rows: {},
            columns: {},
            include_context: false,
            include_reviews: false,
          },
        },
        runner: "claude_code",
        model: "claude-sonnet-4",
        ref_keys: ["Hulse2009"],
        metric_table_ids: ["benchmark_results"],
        preview_sha256: "e".repeat(64),
      });
      expect(screen.queryByRole("dialog", { name: "发送前外发资料预览与确认" })).not.toBeInTheDocument();
    });

    // Also verify submitting /polish sends skill="polish" after preview confirmation
    fireEvent.change(chatBox, { target: { value: "/polish Tighten method section" } });
    fireEvent.submit(chatBox.closest("form")!);
    const previewDialog2 = await screen.findByRole("dialog", { name: "确认本次发送" });
    await waitFor(() => {
      expect(within(previewDialog2).getByRole("button", { name: "确认发送" })).toBeEnabled();
    });
    fireEvent.click(within(previewDialog2).getByRole("button", { name: "确认发送" }));
    await waitFor(() => {
      expect(createTaskSpy).toHaveBeenCalledWith(
        expect.objectContaining({
          skill: "polish",
          instruction: "Tighten method section",
          runner: "claude_code",
          model: "claude-sonnet-4",
          preview_sha256: "e".repeat(64),
        }),
      );
      expect(screen.queryByRole("dialog", { name: "发送前外发资料预览与确认" })).not.toBeInTheDocument();
    });

    // Click "换 Agent 重试" on failed task -> preview -> confirm POST /api/tasks/{id}/retry and connect to /api/tasks/{id}/events
    fireEvent.change(within(inspector).getByLabelText("重试使用的 AI 引擎"), {
      target: { value: "claude_code" },
    });
    fireEvent.click(within(inspector).getByRole("button", { name: "换 Agent 重试" }));
    const previewDialog3 = await screen.findByRole("dialog", { name: "重试任务外发资料确认" });
    await waitFor(() => {
      expect(within(previewDialog3).getByRole("button", { name: "确认发送" })).toBeEnabled();
    });
    fireEvent.click(within(previewDialog3).getByRole("button", { name: "确认发送" }));

    await waitFor(() => {
      expect(retryTaskSpy).toHaveBeenCalledWith("task-orig-1", {
        effort: null,
        runner: "claude_code",
        model: "claude-sonnet-4",
        instruction: "/describe-figure (fig:arch) 结合图表撰写方法段",
        preview_sha256: "e".repeat(64),
      });
      expect(within(inspector).getByText("运行中")).toBeInTheDocument();
    });
    expect(within(inspector).queryByText(/重试自 task-ori/)).not.toBeInTheDocument();
    const techToggle = within(inspector).getByRole("button", { name: /技术详情（排障用）/ });
    expect(techToggle).toHaveAttribute("aria-expanded", "false");
    fireEvent.click(techToggle);
    expect(techToggle).toHaveAttribute("aria-expanded", "true");
    expect(within(inspector).getByText(/重试自 task-ori/)).toBeInTheDocument();

    await waitFor(() => {
      expect(
        fetchSpy.mock.calls.some(([arg]) => String(arg).includes("/api/tasks/task-retry-2/events")),
      ).toBe(true);
    });
    const logToggle = await within(inspector).findByRole("button", { name: /运行日志/ });
    expect(logToggle).toHaveAttribute("aria-expanded", "false");
    expect(within(inspector).queryByText(/Single-task SSE log line/)).not.toBeInTheDocument();
    fireEvent.click(logToggle);
    expect(logToggle).toHaveAttribute("aria-expanded", "true");
    await waitFor(() => {
      expect(within(inspector).getByText(/Single-task SSE log line/)).toBeInTheDocument();
    });

    // LeftSidebar Tasks tab preserves both original and retried tasks and supports runner filter
    const sidebar = screen.getByRole("complementary", { name: "大纲与资料侧边栏" });
    fireEvent.click(within(sidebar).getByRole("tab", { name: "任务" }));
    expect(within(sidebar).getByText(/task-ori/)).toBeInTheDocument();
    expect(within(sidebar).getByText(/task-ret/)).toBeInTheDocument();
    fireEvent.change(within(sidebar).getByLabelText("按 AI 引擎筛选任务"), {
      target: { value: "claude_code" },
    });
    await waitFor(() => {
      expect(tasksSpy).toHaveBeenCalledWith(0, 50, "claude_code");
    });

    // Web mode SettingsModal: probe & configure OpenAI-compatible runner (without window.paperflowWorkbench!)
    expect(window.paperflowWorkbench).toBeUndefined();
    fireEvent.click(within(sidebar).getByRole("button", { name: "打开设置" }));
    const dialog = await screen.findByRole("dialog", { name: "工作台设置" });
    fireEvent.click(within(dialog).getByRole("tab", { name: "AI 引擎" }));

    const runnerSelect = await within(dialog).findByLabelText("默认 AI 引擎");
    fireEvent.change(runnerSelect, { target: { value: "openai_compat" } });
    fireEvent.change(within(dialog).getByLabelText("OpenAI Base URL"), {
      target: { value: "https://api.example.com/v1" },
    });
    fireEvent.change(within(dialog).getByLabelText("OpenAI API Key"), {
      target: { value: "sk-test-123456" },
    });
    fireEvent.change(within(dialog).getByLabelText("OpenAI 模型"), {
      target: { value: "gpt-4o-mini" },
    });

    fireEvent.click(within(dialog).getByRole("button", { name: "在线探测可用性" }));
    await waitFor(() => {
      expect(probeSpy).toHaveBeenCalled();
    });

    fireEvent.click(within(dialog).getByRole("button", { name: "保存配置" }));
    await waitFor(() => {
      expect(selectAgentSpy).toHaveBeenCalledWith(
        expect.objectContaining({
          runner: "openai_compat",
          openai_compat: expect.objectContaining({
            base_url: "https://api.example.com/v1",
            api_key: "sk-test-123456",
            model: "gpt-4o-mini",
          }),
        }),
      );
    });

    expect(dialog.textContent ?? "").not.toMatch(JARGON_REGEX);
    expect(document.body.textContent ?? "").not.toMatch(EMOJI_REGEX);
  });

  it("skips legacy v1 assets probe in v2 mode and skips agentRuntime when runtime config is not yet saved", async () => {
    mockBaseM4Apis("<!-- pf:sec=sec-method -->\n## 2. Method\n\nClean v2 workspace.\n");
    const assetsSpy = vi.spyOn(api, "assets");
    const runtimeSpy = vi.spyOn(api, "agentRuntime");
    vi.spyOn(api, "metricsTables").mockResolvedValue({
      ok: true,
      tables: [],
      manifest_sha256: null,
      event_cursor: CURSOR,
    });
    vi.spyOn(api, "figures").mockResolvedValue({
      ok: true,
      figures: [],
      event_cursor: CURSOR,
    });
    vi.spyOn(api, "agentOptions").mockResolvedValue({
      ...makeAgentOptions(),
      default_runner: null,
      default_model: null,
      selection: null,
      openai_compat: null,
    });

    render(
      <TypographyProvider>
        <App initialOverride={{ leftOpen: true, leftTab: "sources", rightMode: "collapsed" }} />
      </TypographyProvider>,
    );

    await screen.findByLabelText("论文连续正文编辑器");
    await waitFor(() => {
      expect(api.metricsTables).toHaveBeenCalled();
    });
    expect(assetsSpy).not.toHaveBeenCalled();

    const sidebar = screen.getByRole("complementary", { name: "大纲与资料侧边栏" });
    fireEvent.click(within(sidebar).getByRole("button", { name: "打开设置" }));
    const dialog = await screen.findByRole("dialog", { name: "工作台设置" });
    fireEvent.click(within(dialog).getByRole("tab", { name: "AI 引擎" }));

    await within(dialog).findByLabelText("默认 AI 引擎");
    expect(runtimeSpy).not.toHaveBeenCalled();
    expect(within(dialog).queryByText("无法读取运行时配置")).not.toBeInTheDocument();
  });

  it("requests agent options while a large pending diff history is still loading", async () => {
    mockBaseM4Apis("<!-- pf:sec=sec-method -->\n## 2. Method\n\nPending diffs.\n");
    vi.spyOn(api, "metricsTables").mockResolvedValue({
      ok: true,
      tables: [],
      manifest_sha256: null,
      event_cursor: CURSOR,
    });
    vi.spyOn(api, "figures").mockResolvedValue({
      ok: true,
      figures: [],
      event_cursor: CURSOR,
    });
    const tasks = Array.from({ length: 18 }, (_, index) => ({
      task_id: `bulk-task-${String(index + 1).padStart(2, "0")}`,
      branch_name: `pf/wt/bulk-${index + 1}`,
      worktree_path: `.paperflow/worktrees/bulk-${index + 1}`,
      base_commit: "b".repeat(40),
      head_commit: "c".repeat(40),
      status: "diff_ready" as const,
      target_files: ["manuscript/paper.md"],
      created_at: "2026-12-19T00:00:00Z",
      cleaned_at: null,
    }));
    vi.spyOn(api, "worktrees").mockResolvedValue({
      ok: true,
      tasks,
      pending_counts: Object.fromEntries(tasks.map((task) => [task.task_id, 1])),
      event_cursor: CURSOR,
    });
    const diffSpy = vi.spyOn(api, "worktreeDiff").mockImplementation(
      () =>
        new Promise(() => {
          // Deliberately unresolved: options and editor readiness must not wait for it.
        }),
    );
    const optionsSpy = vi.mocked(api.agentOptions);
    optionsSpy.mockClear();

    render(
      <TypographyProvider>
        <App initialOverride={{ leftOpen: true, rightTab: "ai", rightMode: "collapsed" }} />
      </TypographyProvider>,
    );

    await waitFor(() => {
      expect(optionsSpy).toHaveBeenCalled();
    });
    await waitFor(() => {
      expect(diffSpy).toHaveBeenCalledTimes(4);
    });
    expect((await screen.findByLabelText("论文连续正文编辑器"))).toBeInTheDocument();
  });
});
