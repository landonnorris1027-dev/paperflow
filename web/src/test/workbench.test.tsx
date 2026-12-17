import { fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";

import App, { resolveInitialState, type WorkbenchInitialState } from "../App";
import { api } from "../api/client";
import { TypographyProvider } from "../lib/typography";

function renderApp(initialOverride?: WorkbenchInitialState) {
  return render(
    <TypographyProvider>
      <App initialOverride={initialOverride} />
    </TypographyProvider>,
  );
}

const JARGON_REGEX =
  /\bslot\b|槽位|\bE1\b|\bE2\b|\bmanifest\b|ERR_MANIFEST_CHANGED|\bpf doctor\b|\bsqlite-vec\b|\bFastEmbed\b|\bMCP\b/i;

// Match common Unicode emoji ranges so only monochrome lucide-react icons are used.
const EMOJI_REGEX = /[\u{1F300}-\u{1FAFF}\u{2600}-\u{26FF}\u{2700}-\u{27BF}]/u;

describe("PaperFlow v2.0 Milestone 1 Workbench", () => {
  beforeEach(() => {
    vi.restoreAllMocks();
    window.localStorage.clear();

    vi.spyOn(api, "workspace").mockResolvedValue({
      ok: true,
      name: "Climate Benchmark Study",
      path: "D:/tmp/paper",
      initialized: true,
      database: {
        status: "ok",
        exists: true,
        path: ".paperflow/state.sqlite",
        schema_version: "1",
        embedding_model: "BAAI/bge-small-en-v1.5",
        embedding_dim: 384,
        journal_mode: "wal",
        integrity: "ok",
        tables: ["references_meta"],
        error: null,
      },
      outline: {
        status: "ok",
        exists: true,
        path: "prewrite/outline.yaml",
        draft_file: "draft_md/draft.md",
        slot_count: 2,
        baseline: {
          status: "match",
          exists: true,
          path: ".paperflow/outline_baseline.json",
          protected_text_sha256: "abc123",
          approved_protected_text_sha256: "abc123",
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
      slots: [
        {
          slot_id: "english_slot",
          language: "en",
          unit: "words",
          count: 42,
          budget: 280,
          limit: 280,
          content_hash: "hash-en-1",
          topic_sentence: "Recent measurements confirm stable seasonal trends across sites.",
          closing_bridge: "These findings motivate a multi-scale temporal model.",
          allowed_refs: ["Hulse2009"],
          citations: ["Hulse2009"],
          citations_outside_allowed_refs: [],
          body: "Across twelve coastal stations, accuracy reached 94.2% [@Hulse2009].",
          fence_ok: true,
          error: null,
        },
        {
          slot_id: "chinese_slot",
          language: "zh",
          unit: "characters",
          count: 38,
          budget: 450,
          limit: 450,
          content_hash: "hash-zh-1",
          topic_sentence: "综合对比表明所提方法在极端天气样本下保持稳健。",
          closing_bridge: "下一节将讨论消融实验与误差来源。",
          allowed_refs: ["Hulse2009"],
          citations: [],
          citations_outside_allowed_refs: [],
          body: "实验误差方差下降 18.4%，且在跨站迁移场景下无需额外微调。",
          fence_ok: true,
          error: null,
        },
      ],
    });

    vi.spyOn(api, "references").mockResolvedValue({
      references: [
        {
          cite_key: "Hulse2009",
          title: "Coastal Wind Extremes and Station Variance",
          year: 2009,
          page_count: 12,
        },
      ],
    });

    vi.spyOn(api, "referencePage").mockResolvedValue({
      cite_key: "Hulse2009",
      page_num: 1,
      total_pages: 12,
      pdf_sha256: "pdfsha",
      raw_text: "Across 12 coastal stations accuracy reached 94.2% under gust regimes.",
      normalized_text: "across 12 coastal stations accuracy reached 94.2% under gust regimes.",
      image_cached: false,
    });

    vi.spyOn(api, "assets").mockResolvedValue({
      manifest_path: "artifacts/results_manifest.json",
      manifest_sha256: "sha256-assets",
      registered_at: "2026-12-01T00:00:00Z",
      manifest_version: 1,
      assets: [
        {
          asset_id: "table-main",
          source_file: "artifacts/threshold_summary.csv",
          description: "主基准测试结果表",
          metrics: [
            { metric_key: "accuracy", value: 94.2, unit: "%", stat_method: "mean" },
          ],
        },
      ],
    });

    vi.spyOn(api, "asset").mockResolvedValue({
      manifest_path: "artifacts/results_manifest.json",
      manifest_sha256: "sha256-assets-0123456789",
      registered_at: "2026-12-01T00:00:00Z",
      manifest_version: 1,
      asset: {
        asset_id: "table-main",
        source_file: "artifacts/threshold_summary.csv",
        description: "主基准测试结果表",
        metrics: [
          { metric_key: "accuracy", value: 94.2, unit: "%", stat_method: "mean" },
        ],
      },
    });

    vi.spyOn(api, "wordProposals").mockResolvedValue({
      proposals: [
        {
          proposal_id: "prop-1",
          docx_path: "submissions/reviewed.docx",
          baseline_path: ".paperflow/word_baselines/b.json",
          kind: "replace",
          mapping_status: "mapped",
          status: "pending",
          author: "Advisor",
          occurred_at: "2026-12-01T10:00:00Z",
          anchor_text: "stable seasonal trends",
          original_text: "stable seasonal trends",
          proposed_text: "consistent seasonal trends",
          context_before: "Recent measurements confirm ",
          context_after: " across sites.",
          mapping_reason: "Exact bookmark match",
          affected_slots: ["english_slot"],
        },
      ],
    });

    vi.spyOn(api, "wordProposal").mockResolvedValue({
      proposal: {
        proposal_id: "prop-1",
        docx_path: "submissions/reviewed.docx",
        baseline_path: ".paperflow/word_baselines/b.json",
        kind: "replace",
        mapping_status: "mapped",
        status: "pending",
        author: "Advisor",
        occurred_at: "2026-12-01T10:00:00Z",
        anchor_text: "stable seasonal trends",
        original_text: "stable seasonal trends",
        proposed_text: "consistent seasonal trends",
        context_before: "Recent measurements confirm ",
        context_after: " across sites.",
        mapping_reason: "Exact bookmark match",
        affected_slots: ["english_slot"],
      },
    });

    vi.spyOn(api, "audits").mockResolvedValue({
      current_content_hash: "hash-en-1",
      body_error: null,
      audits: [
        {
          audit_id: "audit-1",
          content_hash: "hash-en-1",
          status: "passed",
          stale: false,
          total_cards: 1,
          green_count: 1,
          yellow_count: 0,
          red_count: 0,
          orange_count: 0,
          missing_citations: [],
          unauthorized_citations: [],
          failure_reasons: [],
          created_at: "2026-12-01T10:00:00Z",
          finalized_at: "2026-12-01T10:01:00Z",
        },
      ],
    });

    vi.spyOn(api, "auditCards").mockResolvedValue({
      current_content_hash: "hash-en-1",
      body_error: null,
      audit: {
        audit_id: "audit-1",
        content_hash: "hash-en-1",
        status: "passed",
        stale: false,
        total_cards: 1,
        green_count: 1,
        yellow_count: 0,
        red_count: 0,
        orange_count: 0,
        missing_citations: [],
        unauthorized_citations: [],
        failure_reasons: [],
        created_at: "2026-12-01T10:00:00Z",
        finalized_at: "2026-12-01T10:01:00Z",
      },
      cards: [
        {
          card_id: "card-1",
          basis_type: "literature",
          status: "green",
          error_category: "none",
          claim_text: "accuracy reached 94.2%",
          claim_judgment: { supports_claim: true, reasoning: "Matched primary benchmark table." },
          quote_match: {
            verified: true,
            cite_key: "Hulse2009",
            physical_page: 4,
            pdf_sha256: "pdfsha",
            matched_pdf_excerpt: "Across 12 coastal stations accuracy reached 94.2%.",
            match_score: 96,
            numeric_tokens_verified: ["94.2%"],
            soft_warnings: [],
            raw_start: 10,
            raw_end: 64,
          },
          artifact_ref: null,
          synthesis_target: null,
        },
      ],
    });

    vi.spyOn(api, "agentRuntime").mockResolvedValue({
      version: 1,
      timeout_seconds: 120,
      prompt_mode: "stdin",
      output_mode: "file",
      delivery_mode: "candidate",
      output_format: "markdown",
      protocol: "codex",
    });
    vi.spyOn(api, "agentOptions").mockResolvedValue({
      agents: ["codex"],
      selection: { agent: "codex", model: "gpt-5", executable: null },
    });
    vi.spyOn(api, "latestExpansion").mockResolvedValue({ job: null });
    vi.spyOn(api, "migrationOptions").mockResolvedValue({
      templates: ["elsarticle.tex"],
      papilot_source_bound: false,
      force_confirmation: "FORCE",
      last_job: null,
    });
    vi.spyOn(api, "migrations").mockResolvedValue({ migrations: [], unreadable: [] });
    vi.spyOn(api, "searchStatus").mockResolvedValue({
      ok: true,
      offline: true,
      model_loaded: false,
      loaded_model: null,
      idle_unload_seconds: 300,
      last_job: null,
      index: {
        state: "ready",
        ready: true,
        model_name: "bge-small",
        dimension: 384,
        table_dimension: 384,
        chunk_target_chars: 800,
        chunk_overlap_chars: 120,
        chunk_config_version: "1",
        chunks: 24,
        vectors: 24,
        pages: 12,
        references: 1,
        updated_at: "2026-12-01T10:00:00Z",
      },
    });
    vi.spyOn(api, "doctor").mockResolvedValue({
      passed: true,
      strict: false,
      checks: [{ name: "SQLite", detail: "WAL enabled", status: "ok" }],
      tools: [{ name: "Pandoc", detail: "3.1", status: "ok" }],
    });
    vi.spyOn(api, "rebuttalOptions").mockResolvedValue({
      migrations: [],
      last_diff_job: null,
      last_refresh_job: null,
    });
    vi.spyOn(api, "rebuttalRounds").mockResolvedValue({ rounds: [] });
  });

  it("does not request absent documents or legacy assets during onboarding", async () => {
    const workspace = await api.workspace();
    vi.mocked(api.workspace).mockResolvedValue({ ...workspace, outline: { ...workspace.outline, status: "missing", exists: false }, document_available: false });
    const documentRequest = vi.spyOn(api, "document");
    renderApp();
    await screen.findByRole("button", { name: "新建空白论文" });
    expect(api.assets).not.toHaveBeenCalled();
    expect(documentRequest).not.toHaveBeenCalled();
  });

  it("renders 44px topbar, left sidebar 3 tabs (大纲/资料/任务), continuous serif canvas, and collapsed right inspector", async () => {
    const { container } = renderApp({ leftOpen: true, rightMode: "collapsed" });

    await screen.findByText(/Recent measurements confirm stable seasonal trends/);

    // 44px topbar (h-11)
    const header = document.querySelector("header");
    expect(header?.className).toContain("h-11");

    // Left sidebar has single-layer 3 tabs: 大纲 | 资料 | 任务
    const leftTabs = screen.getByRole("tablist", { name: "左栏视图切换" });
    expect(within(leftTabs).getByRole("tab", { name: "大纲" })).toBeInTheDocument();
    expect(within(leftTabs).getByRole("tab", { name: "资料" })).toBeInTheDocument();
    expect(within(leftTabs).getByRole("tab", { name: "任务" })).toBeInTheDocument();

    // Default paper font is serif (paper-prose-serif)
    expect(container.querySelector(".paper-prose-serif")).toBeInTheDocument();

    // Right inspector collapsed by default
    expect(screen.queryByRole("complementary", { name: "证据溯源与 AI 助手" })).not.toBeInTheDocument();

    // Zero inline style attributes (CSP style-src 'self')
    expect(container.querySelectorAll("[style]").length).toBe(0);

    // Zero engineering jargon & zero emoji on main screen
    const bodyText = document.body.textContent ?? "";
    expect(bodyText).not.toMatch(JARGON_REGEX);
    expect(bodyText).not.toMatch(EMOJI_REGEX);
  });

  it("supports collapsing left sidebar, opening/docking/floating right inspector, and keyboard shortcuts", async () => {
    renderApp({ leftOpen: true, rightMode: "collapsed" });
    await screen.findByText(/Recent measurements confirm stable seasonal trends/);

    fireEvent.click(screen.getByRole("button", { name: "收起左栏" }));
    expect(screen.queryByRole("complementary", { name: "大纲与资料侧边栏" })).not.toBeInTheDocument();

    fireEvent.keyDown(window, { key: "\\", ctrlKey: true });
    expect(screen.getByRole("complementary", { name: "大纲与资料侧边栏" })).toBeInTheDocument();

    fireEvent.keyDown(window, { key: "j", ctrlKey: true });
    const inspector = await screen.findByRole("complementary", { name: "证据溯源与 AI 助手" });
    expect(inspector.className).toContain("lg:static");
    expect(inspector.className).toContain("w-[364px]");

    // M2 compat presents the upgrade guidance and links to the current settings.
    const expandSlot = vi.spyOn(api, "expandSlot");
    fireEvent.click(within(inspector).getByRole("tab", { name: "AI 助手" }));
    await screen.findByText(/当前工作区处于旧稿只读兼容模式/);
    expect(within(inspector).getByRole("button", { name: "AI 引擎设置" })).toBeInTheDocument();
    expect(within(inspector).queryByText("OpenAI API")).not.toBeInTheDocument();
    expect(expandSlot).not.toHaveBeenCalled();

    fireEvent.click(screen.getByRole("button", { name: "切换为浮动窗口" }));
    expect(screen.getByRole("complementary", { name: "证据溯源与 AI 助手" }).className).toContain("fixed top-[54px]");

    fireEvent.click(screen.getByRole("button", { name: "停靠到右侧" }));
    expect(screen.getByRole("complementary", { name: "证据溯源与 AI 助手" }).className).toContain("lg:static");

    fireEvent.click(screen.getByRole("button", { name: "关闭右栏" }));
    expect(screen.queryByRole("complementary", { name: "证据溯源与 AI 助手" })).not.toBeInTheDocument();
  });

  it("distinguishes PDF, CSV, and Figure preview headers in RightInspector and keeps honest empty state for Figures and Tasks", async () => {
    vi.spyOn(api, "job").mockResolvedValue({
      job: {
        job_id: "job-12345678",
        kind: "expand",
        status: "succeeded",
        created_at: "2026-12-01T10:00:00Z",
        started_at: "2026-12-01T10:00:01Z",
        finished_at: "2026-12-01T10:00:05Z",
        elapsed_seconds: 4,
        result: null,
        error: null,
        logs: [],
      },
    });

    renderApp({ leftOpen: true, rightMode: "collapsed" });
    await screen.findByText(/Recent measurements confirm stable seasonal trends/);

    // Switch left tab to 资料 -> PDF / CSV / Figure empty state
    fireEvent.click(screen.getByRole("tab", { name: "资料" }));
    await screen.findByText("Coastal Wind Extremes and Station Variance");
    await screen.findByText("主基准测试结果表");
    await screen.findByText("论文图片库 (0)");

    // Click PDF ref -> RightInspector opens with PDF preview header
    fireEvent.click(screen.getByRole("button", { name: /Coastal Wind Extremes/ }));
    await screen.findByText("150 DPI PDF 物理页原文预览");
    await screen.findByText(/Across 12 coastal stations accuracy reached 94\.2%/);

    // Click CSV asset -> RightInspector switches to CSV preview header
    fireEvent.click(screen.getByRole("button", { name: /主基准测试结果表/ }));
    await screen.findByText("CSV 结构化指标行 · SHA-256 只读校验");
    await screen.findByText("94.2");

    // Click Figure empty state -> RightInspector switches to Figure preview header
    fireEvent.click(screen.getByRole("button", { name: /当前工作区暂无论文插图/ }));
    await screen.findByText("论文图片原图预览 · 稳定键与动态 Fig. N");
    await screen.findByText("工作区暂无论文插图");

    // Switch left tab to 任务 -> honest empty state + real job ID lookup
    fireEvent.click(screen.getByRole("tab", { name: "任务" }));
    await screen.findByText(/暂无后台任务/);
    const lookupInput = screen.getByLabelText("按作业 ID 查询后台任务");
    fireEvent.change(lookupInput, { target: { value: "job-12345678" } });
    fireEvent.submit(lookupInput.closest("form")!);
    await screen.findByText("AI 章节起草");

    expect(document.body.textContent ?? "").not.toMatch(JARGON_REGEX);
  });

  it("supports Word/LaTeX modals, Diff 审阅, 审稿回复, and legacy route mapping without 404 or jargon", async () => {
    expect(resolveInitialState("/review")).toEqual({ view: "diff" });
    expect(resolveInitialState("/rebuttal")).toEqual({ view: "rebuttal" });
    expect(resolveInitialState("/submission")).toEqual({ view: "write", latexModalOpen: true });
    expect(resolveInitialState("/search")).toEqual({ view: "write", settingsOpen: true, settingsTab: "search" });
    expect(resolveInitialState("/library")).toEqual({ view: "write", leftOpen: true, leftTab: "sources" });
    expect(resolveInitialState("/library", "?ref=Hulse2009&page=2").evidenceTarget)
      .toEqual({ kind: "pdf", citeKey: "Hulse2009", page: 2 });
    expect(resolveInitialState("/assets").evidenceTarget).toEqual({ kind: "csv", assetId: "" });
    expect(resolveInitialState("/slots/sec1")).toEqual({
      view: "write",
      selectedSectionId: "sec1",
      rightMode: "dock",
      rightTab: "ai",
    });

    renderApp({ leftOpen: true, rightMode: "collapsed" });
    await screen.findByText(/Recent measurements confirm stable seasonal trends/);

    fireEvent.click(screen.getByRole("button", { name: "导师审阅 (Word)" }));
    const wordDialog = await screen.findByRole("dialog", { name: "导师审阅 (Word)" });
    expect(wordDialog.textContent ?? "").not.toMatch(JARGON_REGEX);
    fireEvent.click(within(wordDialog).getByRole("button", { name: "关闭导师审阅 (Word)" }));

    fireEvent.click(screen.getByRole("button", { name: "Papilot / LaTeX" }));
    const latexDialog = await screen.findByRole("dialog", { name: "导出 LaTeX / 在 Papilot 中打开" });
    expect(latexDialog.textContent ?? "").not.toMatch(JARGON_REGEX);
    fireEvent.click(within(latexDialog).getByRole("button", { name: "关闭导出 LaTeX / 在 Papilot 中打开" }));

    fireEvent.click(screen.getByRole("tab", { name: /Diff 审阅/ }));
    await screen.findByText("consistent seasonal trends");
    expect(document.body.textContent ?? "").not.toMatch(JARGON_REGEX);

    fireEvent.click(screen.getByRole("tab", { name: "审稿回复" }));
    await screen.findByText("1. 返修批次管理");
    expect(document.body.textContent ?? "").not.toMatch(JARGON_REGEX);
  });

  it("does not turn a valid chapter into verified evidence when no signed round is current", async () => {
    vi.spyOn(api, "audits").mockResolvedValue({
      audits: [],
      current_content_hash: null,
      body_error: null,
    });

    renderApp({ leftOpen: true, rightMode: "collapsed" });
    await screen.findByText(/旧稿已核验 0 节/);
    const article = screen.getByRole("article", { name: "论文正文画布" });
    expect(article.querySelector(".bg-ok")).not.toBeInTheDocument();
  });

  it("shows a failed bibliography read separately from a successful empty library", async () => {
    vi.spyOn(api, "references").mockRejectedValue(new Error("文献库暂时无法读取"));

    renderApp({ leftOpen: true, leftTab: "sources" });
    const problem = await screen.findByRole("alert");
    expect(problem).toHaveTextContent("文献库暂时无法读取");
    expect(screen.queryByText(/暂无已导入文献/)).not.toBeInTheDocument();
  });

  it("opens the legacy assets entry while the asset list is still loading", async () => {
    renderApp(resolveInitialState("/assets"));
    await screen.findByText("CSV 结构化指标行 · SHA-256 只读校验");
    await screen.findByRole("cell", { name: "94.2" });
  });

  it("moves typography, AI engine, library index, and doctor diagnostics into Settings modal", async () => {
    renderApp({ leftOpen: true, rightMode: "collapsed" });
    await screen.findByText(/Recent measurements confirm stable seasonal trends/);

    fireEvent.click(screen.getByRole("button", { name: "打开设置" }));
    const dialog = await screen.findByRole("dialog", { name: "工作台设置" });

    // No dark mode option in settings
    expect(within(dialog).queryByText(/深色|暗色/)).not.toBeInTheDocument();

    // Switch typography to sans and persist
    fireEvent.click(within(dialog).getByRole("button", { name: /系统无衬线/ }));
    expect(window.localStorage.getItem("paperflow.typography.font")).toBe("sans");

    // Check AI 引擎 tab calls runtime & options
    fireEvent.click(within(dialog).getByRole("tab", { name: "AI 引擎" }));
    await waitFor(() => expect(api.agentRuntime).toHaveBeenCalled());

    // Check 索引与资料库 tab calls searchStatus
    fireEvent.click(within(dialog).getByRole("tab", { name: "索引与资料库" }));
    await waitFor(() => expect(api.searchStatus).toHaveBeenCalled());

    // Check 环境诊断 tab calls doctor
    fireEvent.click(within(dialog).getByRole("tab", { name: "环境诊断" }));
    await waitFor(() => expect(api.doctor).toHaveBeenCalled());

    expect(dialog.textContent ?? "").not.toMatch(JARGON_REGEX);
  });
});
