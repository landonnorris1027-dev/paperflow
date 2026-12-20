import { afterEach, describe, expect, it, vi } from "vitest";
import { cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";

import { api } from "../api/client";
import type {
  AgentOptionsResponse,
  AgentTask,
  AuditMetricCoverage,
  DocumentSection,
  FigureRecord,
  MetricsTableDetailResponse,
  MetricsTableSummary,
  ReferenceSummary,
  SearchResult,
  TaskPreview,
} from "../api/types";
import { ReferenceSearch } from "../components/workbench/ReferenceSearch";
import { MetricsTablePreview } from "../components/workbench/EvidencePreviews";
import { SectionAuditEvidence } from "../components/workbench/inspector/SectionAuditEvidence";
import { TaskPreviewModal, type TaskPreviewSession } from "../components/workbench/TaskPreviewModal";
import { AiComposer } from "../components/workbench/inspector/AiComposer";
import { AiAssistantTab } from "../components/workbench/inspector/AiAssistantTab";

const JARGON_REGEX =
  /\bslot\b|槽位|\bE1\b|\bE2\b|\bmanifest\b|ERR_MANIFEST_CHANGED|\bpf doctor\b|\bsqlite-vec\b|\bFastEmbed\b|\bMCP\b/i;
const EMOJI_REGEX = /[\u{1F300}-\u{1FAFF}]/u;

function makeDocSections(): DocumentSection[] {
  return [
    {
      section_id: "sec-intro",
      title: "Introduction",
      file_path: "manuscript/paper.md",
      level: 1,
      start_line: 1,
      end_line: 8,
    },
    {
      section_id: "sec-res",
      title: "Results",
      file_path: "manuscript/paper.md",
      level: 1,
      start_line: 9,
      end_line: 16,
    },
  ];
}

function makeRefs(): ReferenceSummary[] {
  return [
    {
      cite_key: "Smith2024",
      title: "Calibration Study",
      year: 2024,
      page_count: 6,
    },
    {
      cite_key: "Doe2025",
      title: "Missing PDF Paper",
      year: 2025,
      page_count: 0,
    },
  ];
}

afterEach(() => {
  cleanup();
  vi.restoreAllMocks();
});

describe("Batch 4 UI regression & user journey tests", () => {
  it("Task 17: supports pure v2 manuscript search scopes, race guard, stale index recovery, and workspace reset", async () => {
    const statusSpy = vi.spyOn(api, "searchStatus").mockResolvedValue({
      ok: true,
      offline: true,
      model_loaded: false,
      loaded_model: null,
      idle_unload_seconds: 300,
      index: {
        state: "stale",
        ready: false,
        model_name: "BAAI/bge-small-en",
        dimension: 384,
        table_dimension: 384,
        chunk_target_chars: 450,
        chunk_overlap_chars: 80,
        chunk_config_version: "2",
        chunks: 10,
        vectors: 10,
        pages: 6,
        references: 2,
        references_with_pdf: 1,
        missing_pdf_refs: ["Doe2025"],
        unindexed_pdf_refs: [],
        stale_pdf_refs: [],
        status_reason: "部分文献待同步索引。",
        updated_at: "2026-12-15T00:00:00Z",
      },
      last_job: null,
    });

    let resolveFirst!: (val: SearchResult) => void;
    const firstPromise = new Promise<SearchResult>((res) => {
      resolveFirst = res;
    });
    const searchSpy = vi
      .spyOn(api, "search")
      .mockReturnValueOnce(firstPromise)
      .mockResolvedValueOnce({
        slot_id: null,
        scope: "section",
        section_id: "sec-intro",
        query: "calibration second",
        top_k: 5,
        slot_whitelist: ["Smith2024"],
        requested_allowed_refs: null,
        ignored_allowed_refs: [],
        narrowed_by_client: false,
        applied_whitelist: ["Smith2024"],
        section_cited_refs: ["Smith2024"],
        missing_pdf_refs: [],
        index_state: "ready",
        status_reason: "ok",
        total_hits: 1,
        vector_candidates: 1,
        fts_candidates: 1,
        hits: [
          {
            cite_key: "Smith2024",
            page_num: 3,
            section_hint: "",
            snippet: "Matched calibration sentence on physical page 3.",
            rrf_score: 0.9,
            pdf_sha256: "a".repeat(64),
            chunk_id: 11,
            vector_rank: 1,
            fts_rank: 1,
            title: "Calibration Study",
            pdf_available: true,
            match_reason: "关键词与语义联合命中",
            cited_in_section: true,
          },
        ],
      });

    const onOpenResult = vi.fn();
    const { rerender } = render(
      <ReferenceSearch
        sections={[]}
        docSections={makeDocSections()}
        selectedDocSectionId="sec-intro"
        references={makeRefs()}
        isV1Legacy={false}
        workspaceKey="D:/paper-a"
        onOpenResult={onOpenResult}
      />,
    );

    await waitFor(() => expect(statusSpy).toHaveBeenCalled());
    expect(screen.getByText("索引已过期")).toBeInTheDocument();

    const input = screen.getByPlaceholderText("输入关键词、指标或方法描述…");
    fireEvent.change(input, { target: { value: "first slow query" } });
    fireEvent.click(screen.getByRole("button", { name: "检索" }));

    // Switch scope to 按章节上下文 & launch faster second query while first is still pending
    fireEvent.click(screen.getByRole("button", { name: "按章节上下文" }));
    fireEvent.change(input, { target: { value: "calibration second" } });
    fireEvent.click(screen.getByRole("button", { name: "检索" }));

    await waitFor(() => expect(searchSpy).toHaveBeenCalledTimes(2));
    expect(screen.getByText(/Matched calibration sentence/)).toBeInTheDocument();

    // Resolving slow first response MUST NOT overwrite the newer search result
    resolveFirst({
      slot_id: null,
      scope: "workspace",
      section_id: null,
      query: "first slow query",
      top_k: 5,
      slot_whitelist: ["Smith2024"],
      requested_allowed_refs: null,
      ignored_allowed_refs: [],
      narrowed_by_client: false,
      applied_whitelist: ["Smith2024"],
      vector_candidates: 1,
      fts_candidates: 1,
      hits: [
        {
          cite_key: "Doe2025",
          page_num: 1,
          section_hint: "",
          snippet: "STALE_RESPONSE_SHOULD_BE_IGNORED",
          rrf_score: 0.1,
          pdf_sha256: "b".repeat(64),
          chunk_id: 99,
          vector_rank: 1,
          fts_rank: null,
        },
      ],
    });
    await waitFor(() => {
      expect(screen.queryByText("STALE_RESPONSE_SHOULD_BE_IGNORED")).not.toBeInTheDocument();
    });

    // Clicking result jumps to physical PDF page & excerpt
    fireEvent.click(screen.getByRole("button", { name: /Smith2024 · 第 3 页/ }));
    expect(onOpenResult).toHaveBeenCalledWith(
      "Smith2024",
      3,
      "Matched calibration sentence on physical page 3.",
      "a".repeat(64),
    );

    // Switching workspace resets transient search results
    rerender(
      <ReferenceSearch
        sections={[]}
        docSections={makeDocSections()}
        selectedDocSectionId="sec-intro"
        references={[]}
        isV1Legacy={false}
        workspaceKey="D:/paper-b"
        onOpenResult={onOpenResult}
      />,
    );
    await waitFor(() => {
      expect(screen.queryByText(/Matched calibration sentence/)).not.toBeInTheDocument();
      expect(screen.queryByDisplayValue("calibration second")).not.toBeInTheDocument();
    });
    expect(document.body.textContent).not.toMatch(JARGON_REGEX);
    expect(document.body.textContent).not.toMatch(EMOJI_REGEX);
  });

  it("Task 18: renders readiness diagnostics, dimensionless preset, and prevents zero-coverage false green", async () => {
    const tableDetail: MetricsTableDetailResponse = {
      ok: true,
      table: {
        table_id: "bench",
        name: "Benchmark",
        columns: [
          { key: "Model", unit: "", stat_method: "" },
          { key: "F1", unit: "", stat_method: "" },
        ],
        rows: [{ row_id: "row_Alpha", values: { Model: "Alpha", F1: 0.92 } }],
      },
      manifest_sha256: "c".repeat(64),
      projection_pending: false,
      affected_references: [],
      readiness: {
        status: "not_ready",
        has_explicit_object_column: true,
        total_metric_columns: 1,
        verifiable_metric_columns: 0,
        total_metric_cells: 1,
        verifiable_cells: 0,
        skipped_cells: 1,
        skip_reasons: ["missing_unit", "missing_stat_method"],
        summary: "当前表没有可核验的指标数值：请为指标列补充单位与统计口径。",
        columns: [
          {
            column_key: "Model",
            role: "identifier",
            unit: "",
            stat_method: "",
            unit_classification: "not_applicable",
            verifiable: false,
            numeric_cells: 0,
            invalid_cells: 0,
            verifiable_cells: 0,
            skip_reasons: [],
            detail: "实验对象标识列",
          },
          {
            column_key: "F1",
            role: "metric",
            unit: "",
            stat_method: "",
            unit_classification: "missing_unit",
            verifiable: false,
            numeric_cells: 1,
            invalid_cells: 0,
            verifiable_cells: 0,
            skip_reasons: ["missing_unit", "missing_stat_method"],
            detail: "缺少单位声明；缺少统计口径",
          },
        ],
      },
    };
    const summary: MetricsTableSummary[] = [
      {
        table_id: "bench",
        name: "Benchmark",
        row_count: 1,
        readiness_status: "not_ready",
        verifiable_metric_columns: 0,
        total_metric_columns: 1,
        verifiable_cells: 0,
        total_metric_cells: 1,
      },
    ];
    vi.spyOn(api, "metricsTable").mockResolvedValue(tableDetail);

    const zeroCoverage: AuditMetricCoverage = {
      denominator_claims: 2,
      numerator_compared: 0,
      coverage_ratio: 0,
      verified_count: 0,
      mismatch_count: 0,
      warning_count: 0,
      ambiguous_count: 0,
      skipped_missing_metadata_count: 2,
      skipped_invalid_value_count: 0,
      pass_rate: null,
      tables_total: 1,
      tables_ready: 0,
      total_metric_cells: 1,
      verifiable_cells: 0,
      status: "zero_coverage",
      summary_message: "检测到 2 处实验数值引用，实际完成核验 0 处（覆盖率 0%）：缺少单位/统计口径。",
      skipped_items: [
        {
          table_id: "bench",
          metric_key: "F1",
          target_text: "Alpha F1 was 0.92.",
          file_path: "manuscript/paper.md",
          section_id: "sec-res",
          reason: "missing_metadata",
          detail: "实验表 bench 列 F1 缺少单位与统计口径",
        },
      ],
    };

    const onChangeTarget = vi.fn();
    render(
      <div>
        <MetricsTablePreview
          tableId="bench"
          tables={summary}
          onSelectTable={() => {}}
          onUsePrompt={() => {}}
        />
        <SectionAuditEvidence
          isV2Doc={true}
          selectedDocSection={makeDocSections()[1]}
          auditAnnotations={[]}
          auditMetricCoverage={zeroCoverage}
          metricsTables={summary}
          assets={[]}
          selectedSection={null}
          selectedIndex={0}
          onChangeEvidenceTarget={onChangeTarget}
          onUsePrompt={() => {}}
          onChangeTab={() => {}}
        />
      </div>,
    );

    await waitFor(() => expect(screen.getByText("暂不可核验")).toBeInTheDocument());
    expect(screen.getByText(/可核验 0\/1 格/)).toBeInTheDocument();
    // Must NEVER display the green empty-state reassurance when zero coverage!
    expect(screen.queryByText(/暂未发现需要提示/)).not.toBeInTheDocument();
    expect(screen.getByText(/已比对通过率：暂无有效比对/)).toBeInTheDocument();
    expect(screen.getByText(/实验数据核验覆盖：0\/2/)).toBeInTheDocument();

    // Clicking "补全单位与统计口径" reveals quick "明确无量纲" button
    fireEvent.click(screen.getByRole("button", { name: "补全单位与统计口径" }));
    const unitInput = screen.getByLabelText("单位 F1") as HTMLInputElement;
    fireEvent.click(screen.getAllByRole("button", { name: "明确无量纲" })[1]);
    expect(unitInput.value).toBe("dimensionless");
    expect(document.body.textContent).not.toMatch(JARGON_REGEX);
  });

  it("Task 19: shows truthful image delivery in composer/preview/history without base64 or jargon", async () => {
    const figures: FigureRecord[] = [
      {
        fig_key: "fig:arch",
        file_path: "figures/arch.png",
        original_filename: "arch.png",
        caption: "Architecture",
        mime_type: "image/png",
        width: 120,
        height: 80,
        dpi_x: 72,
        dpi_y: 72,
        file_size: 2048,
        gallery_order: 1,
        ai_summary: "",
        created_at: "2026-12-15T00:00:00Z",
        updated_at: "2026-12-15T00:00:00Z",
      },
    ];
    const agentOptions: AgentOptionsResponse = {
      ok: true,
      agents: ["openai_compat", "claude_code"],
      selection: { runner: "claude_code", model: "claude-sonnet-4" },
      default_runner: "claude_code",
      runner_models: { openai_compat: "gpt-4o-mini", claude_code: "claude-sonnet-4" },
      runners: [
        {
          runner: "claude_code",
          label: "Claude Code CLI",
          available: true,
          models: ["claude-sonnet-4"],
          capabilities: {
            text: "unverified",
            readonly: "supported",
            tools: "unknown",
            image: "metadata_only",
          },
        },
        {
          runner: "openai_compat",
          label: "OpenAI-Compatible API",
          available: true,
          models: ["gpt-4o-mini"],
          capabilities: {
            text: "confirmed",
            readonly: "supported",
            tools: "unsupported",
            image: "supported_input",
          },
        },
      ],
    };

    const previewResponse: TaskPreview = {
      preview_sha256: "d".repeat(64),
      runner: "claude_code",
      receiver: "C:\\bin\\claude.exe",
      mode: "exec",
      model: "claude-sonnet-4",
      target_files: ["manuscript/paper.md"],
      doc_sha256: "e".repeat(64),
      boundary: "cli_input",
      prompt: "Describe figure.",
      selected: { refs: [], tables: [], figures: ["fig:arch"] },
      references: [],
      tables: [],
      figures: [
        {
          key: "fig:arch",
          fig_number: 1,
          delivery: "metadata_only",
          sha256: "f".repeat(64),
          mime_type: "image/png",
          byte_size: 2048,
          content: "- [Fig:fig:arch] caption='Architecture'",
          fallback_reason: "所选引擎当前运行模式不支持直接读图，仅传递图题、尺寸与文字元信息。",
        },
      ],
      image_capability: {
        delivery_mode: "metadata_only",
        selected_count: 1,
        transmitted_count: 0,
        tool_authorized_count: 0,
        metadata_only_count: 1,
        unavailable_count: 0,
        can_read_image: false,
        warning_message: "所选引擎当前运行模式不支持直接读图，仅传递图题、尺寸与文字元信息。",
      },
      automatic: [],
      recommendations: [],
      omitted: [],
      scope: { figure_keys: ["fig:arch"] },
      policy: {},
      outline: true,
      selection: null,
      prior_sections: 0,
      tail_limit: 300,
      terms_limit: 30,
    };

    vi.spyOn(api, "previewTask").mockResolvedValue(previewResponse);

    const completedTask: AgentTask = {
      task_id: "t-mm-1",
      skill: "custom",
      instruction: "/describe-figure Fig. 1",
      runner: "openai_compat",
      model: "gpt-4o-mini",
      status: "succeeded",
      summary: "已描述图 1",
      permission_prompt: null,
      scope: { section_id: "sec-res", figure_keys: ["fig:arch"] },
      ref_keys: [],
      metric_table_ids: [],
      worktree_task_id: null,
      parent_task_id: null,
      error: null,
      created_at: "2026-12-15T00:00:00Z",
      finished_at: "2026-12-15T00:00:05Z",
      image_provenance: {
        image_input_mode: "multimodal_image",
        selected_figures: [
          {
            fig_key: "fig:arch",
            fig_number: 1,
            mime_type: "image/png",
            sha256: "f".repeat(64),
            byte_size: 2048,
            delivery: "multimodal_image",
            fallback_reason: "",
          },
        ],
        transmitted_figures: ["fig:arch"],
        tool_authorized: false,
        tool_authorized_figures: [],
        tool_invoked: false,
        tool_read_figures: [],
        metadata_only_figures: [],
        model_returned: true,
        warning_message: "",
      },
    };

    const session: TaskPreviewSession = {
      mode: "create",
      input: {
        skill: "custom",
        instruction: "/describe-figure Architecture",
        runner: "claude_code",
        model: "claude-sonnet-4",
        scope: { section_id: "sec-res", figure_keys: ["fig:arch"] },
      },
      onCompleted: () => {},
    };

    const setRunnerSpy = vi.fn();
    const { rerender } = render(
      <div>
        <AiComposer
          onPreview={() => {}}
          composerText="/describe-figure"
          setComposerText={() => {}}
          scopeKind="section"
          setScopeKind={() => {}}
          selectedSkill="custom"
          setSelectedSkill={() => {}}
          skillsMenuOpen={false}
          setSkillsMenuOpen={() => {}}
          attachMenuOpen={false}
          setAttachMenuOpen={() => {}}
          refChips={[]}
          setRefChips={() => {}}
          metricChips={[]}
          setMetricChips={() => {}}
          figChips={["fig:arch"]}
          setFigChips={() => {}}
          composerRunner="claude_code"
          setComposerRunner={setRunnerSpy}
          composerModel="claude-sonnet-4"
          setComposerModel={() => {}}
          submitting={false}
          runnerOptions={agentOptions.runners ?? []}
          agentOptions={agentOptions}
          hasFigureForDescribe={true}
          selectedFigureForDescribe={figures[0]}
          selectedDocSection={makeDocSections()[1]}
          editorSelection={null}
          figures={figures}
          metricsTables={[]}
          references={[]}
          assets={[]}
          onSubmit={async () => {}}
          onOpenSettings={() => {}}
        />
        <TaskPreviewModal
          session={session}
          runnerOptions={agentOptions.runners ?? []}
          agentOptions={agentOptions}
          onClose={() => {}}
        />
        <AiAssistantTab
          legacySection={null}
          selectedIndex={0}
          isV2Doc={true}
          activeAgentTask={completedTask}
          taskDetail={{
            ok: true,
            task: completedTask,
            logs: [],
            worktree: null,
            diff_available: false,
          }}
          taskLogs={{}}
          taskTokens={{}}
          taskSseConnected={true}
          runnerOptions={agentOptions.runners ?? []}
          agentOptions={agentOptions}
          submitError={null}
          selectedSection={null}
          onPublished={async () => {}}
          onOpenSettings={() => {}}
          onAbortTask={async () => {}}
          onOpenDiffForTask={() => {}}
          onQuickStartPrompt={() => {}}
        />
      </div>,
    );

    // Composer shows metadata-only warning & one-click switch to OpenAI-Compatible API
    expect(
      screen.getByText("当前引擎仅支持发送图题与文字元信息，无法读取图片画面内容"),
    ).toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: "OpenAI-Compatible API" }));
    expect(setRunnerSpy).toHaveBeenCalledWith("openai_compat");

    // TaskPreviewModal loads and shows honest metadata_only badge & fallback switch button
    await waitFor(() =>
      expect(screen.getByText(/仅文字元信息 \(metadata_only\)/)).toBeInTheDocument(),
    );
    expect(screen.getByRole("button", { name: /改用 OpenAI-Compatible API/ })).toBeInTheDocument();

    // Close modal so AiAssistantTab is outside aria-modal inertness
    rerender(
      <AiAssistantTab
        legacySection={null}
        selectedIndex={0}
        isV2Doc={true}
        activeAgentTask={completedTask}
        taskDetail={{
          ok: true,
          task: completedTask,
          logs: [],
          worktree: null,
          diff_available: false,
        }}
        taskLogs={{}}
        taskTokens={{}}
        taskSseConnected={true}
        runnerOptions={agentOptions.runners ?? []}
        agentOptions={agentOptions}
        submitError={null}
        selectedSection={null}
        onPublished={async () => {}}
        onOpenSettings={() => {}}
        onAbortTask={async () => {}}
        onOpenDiffForTask={() => {}}
        onQuickStartPrompt={() => {}}
      />,
    );

    // AiAssistantTab shows provenance: selected vs transmitted
    const provRegion = screen.getByRole("region", { name: "附图输入依据" });
    expect(provRegion).toBeInTheDocument();
    expect(within(provRegion).getByText(/已直传原图/)).toBeInTheDocument();
    expect(within(provRegion).getByText(/直传 1 · 实际工具读取 0/)).toBeInTheDocument();

    expect(document.body.textContent).not.toMatch(JARGON_REGEX);
    expect(document.body.textContent).not.toMatch(EMOJI_REGEX);
  });
});
