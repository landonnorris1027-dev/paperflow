import { cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";

import App from "../App";
import { ApiError, api } from "../api/client";
import type { RebuttalItem, WordProposal } from "../api/types";
import Rebuttal from "../Rebuttal";
import Review from "../Review";
import { LatexExportModal } from "../components/workbench/LatexExportModal";
import { SettingsModal } from "../components/workbench/SettingsModal";

const JARGON_REGEX =
  /\bslot\b|槽位|\bE1\b|\bE2\b|\bmanifest\b|ERR_MANIFEST_CHANGED|\bpf doctor\b|\bsqlite-vec\b|\bFastEmbed\b|\bMCP\b/i;

afterEach(() => {
  cleanup();
  vi.restoreAllMocks();
  window.history.replaceState(null, "", "/");
});

describe("Milestone 5 Frontend Workbench", () => {
  it("renders v2 Word proposals in unified Before/After Diff with Accept, Comment, and Conflict recovery", async () => {
    const mappedProposal: WordProposal = {
      proposal_id: "11111111-1111-4111-8111-111111111111",
      docx_path: "submissions/reviewed.docx",
      baseline_path: ".paperflow/word_baselines/paper.json",
      kind: "replace",
      mode: "v2_manuscript",
      mapping_status: "mapped",
      status: "pending",
      author: "Advisor",
      occurred_at: "2026-04-01T10:00:00Z",
      anchor_text: "original reasoning",
      original_text: "original reasoning",
      proposed_text: "biomedical multi-hop reasoning",
      context_before: "",
      context_after: "",
      mapping_reason: "bookmark overlap",
      affected_slots: [],
      file_path: "manuscript/paper.md",
      section_id: "intro",
      block_id: "manuscript/paper.md:intro:b1",
      before_markdown: "We evaluate original reasoning across benchmarks.",
      after_markdown: "We evaluate biomedical multi-hop reasoning across benchmarks.",
      comments: [],
    };
    const unmappedProposal: WordProposal = {
      ...mappedProposal,
      proposal_id: "22222222-2222-4222-8222-222222222222",
      mapping_status: "unmapped",
      mapping_reason: "bookmark missing ambiguous",
      proposed_text: "refined phrase",
      file_path: null,
      section_id: null,
      block_id: null,
      before_markdown: "ambiguous phrase",
      after_markdown: "refined phrase",
    };

    vi.spyOn(api, "wordProposals").mockResolvedValue({
      proposals: [mappedProposal, unmappedProposal],
    });
    vi.spyOn(api, "wordProposal").mockImplementation(async (id) => ({
      proposal: id === mappedProposal.proposal_id ? mappedProposal : unmappedProposal,
    }));
    const commentSpy = vi.spyOn(api, "wordComment").mockResolvedValue({
      ok: true,
      proposal: {
        ...mappedProposal,
        comments: [
          {
            comment_id: "c1",
            comment: "Keep dataset citation intact",
            created_at: "2026-04-01T11:00:00Z",
          },
        ],
      },
      task: null,
    });
    const approveSpy = vi
      .spyOn(api, "wordApprove")
      .mockRejectedValueOnce(
        new ApiError("ERR_MERGE_CONFLICT", "三方合并存在冲突，原文已修改", "请人工核对冲突", 409),
      )
      .mockResolvedValue({
        draft_changed: true,
        outline_changed: false,
        baseline_refreshed: false,
        message: "ok",
      });

    render(
      <Review
        docSha256="sha_demo"
        docSections={[
          {
            section_id: "intro",
            title: "Introduction",
            file_path: "manuscript/paper.md",
            level: 1,
            start_line: 1,
            end_line: 6,
          },
        ]}
      />,
    );

    const firstCard = await screen.findByText(/biomedical multi-hop reasoning/);
    fireEvent.click(firstCard);

    await screen.findByLabelText("Word 统一块级 Diff");
    expect(screen.getByText(/We evaluate original reasoning across benchmarks/)).toBeInTheDocument();
    expect(
      screen.getByText(/We evaluate biomedical multi-hop reasoning across benchmarks/, { selector: "pre" }),
    ).toBeInTheDocument();

    // Save Comment
    fireEvent.click(screen.getByRole("button", { name: "Comment" }));
    fireEvent.change(screen.getByPlaceholderText(/写下保留意见/), {
      target: { value: "Keep dataset citation intact" },
    });
    fireEvent.click(screen.getByRole("button", { name: "保存评论" }));
    await waitFor(() =>
      expect(commentSpy).toHaveBeenCalledWith(mappedProposal.proposal_id, {
        comment: "Keep dataset citation intact",
        action: "save_only",
      }),
    );

    // 409 Conflict surfaced clearly
    fireEvent.click(screen.getByRole("button", { name: "Accept 并写回" }));
    await screen.findByText(/三方合并存在冲突/);

    // Switch to unmapped item -> requires manual target_block_id confirmation
    fireEvent.click(screen.getByText("待人工确认"));
    const input = await screen.findByPlaceholderText("manuscript/paper.md:intro:b0");
    fireEvent.change(input, { target: { value: "manuscript/paper.md:intro:b1" } });
    fireEvent.click(screen.getByRole("button", { name: "手动定位并采纳" }));
    await waitFor(() =>
      expect(approveSpy).toHaveBeenLastCalledWith(
        unmappedProposal.proposal_id,
        expect.objectContaining({ target_block_id: "manuscript/paper.md:intro:b1" }),
      ),
    );
  });

  it("opens Papilot from Web LatexExportModal via /api/papilot/open", async () => {
    vi.spyOn(api, "migrationOptions").mockResolvedValue({
      templates: [],
      papilot_source_bound: true,
      force_confirmation: "FORCE",
      last_job: null,
    });
    vi.spyOn(api, "migrations").mockResolvedValue({
      migrations: [
        {
          migration_id: "m1",
          created_at: "2026-04-01T10:00:00Z",
          branch: "submit/elsarticle",
          handoff_commit: "abc1234",
          markdown_source_of_truth: false,
        },
      ],
      unreadable: [],
    });
    vi.spyOn(api, "migration").mockResolvedValue({
      report: {
        migration_id: "m1",
        created_at: "2026-04-01T10:00:00Z",
        branch: "submit/elsarticle",
        draft_file: "manuscript/paper.md",
        submission_dir: "submissions/submit-elsarticle",
        template_path: "templates/elsarticle.tex",
        document_class: "elsarticle",
        pandoc_version: "pandoc 3.14",
        template_sha256: "deadbeef",
        class_sha256: "cafebabe",
        class_version: "3.5",
        source: { formulas: 1, figures: 1, tables: 1, citations: 1, cross_references: 1 },
        latex: { formulas: 1, figures: 1, tables: 1, citations: 1, cross_references: 1 },
        differences: [],
        compile: { ok: true, exit_code: 0, log_path: "submissions/submit-elsarticle/migration_compile.log", pdf_path: "submissions/submit-elsarticle/main.pdf", warnings: [], undefined_references: [], undefined_citations: [], errors: [] },
        papilot: { ok: true, method: "http-open", version: "1.0.0", project_id: "p1", detail: "ok" },
        markdown_source_of_truth: false,
        latex_source_of_truth: true,
        handoff_commit: "abc1234",
        failure_reasons: [],
      },
    });
    const openSpy = vi.spyOn(api, "openPapilot").mockResolvedValue({
      ok: true,
      migration_id: "m1",
      branch: "submit/elsarticle",
      url: "http://127.0.0.1:41234",
      origin: "http://127.0.0.1:41234",
      version: "1.0.0",
      pid: 9999,
      project_id: "p1",
      main_file: "submissions/submit-elsarticle/main.tex",
      handoff_commit: "abc1234",
    });
    const winOpenSpy = vi.spyOn(window, "open").mockImplementation(() => null);

    render(<LatexExportModal open onClose={() => {}} />);
    const viewBtn = await screen.findByRole("button", { name: "查看" });
    fireEvent.click(viewBtn);

    const papilotBtn = await screen.findByRole("button", { name: "在 Papilot 中打开" });
    fireEvent.click(papilotBtn);

    await waitFor(() => expect(openSpy).toHaveBeenCalledWith("m1"));
    expect(winOpenSpy).toHaveBeenCalledWith("about:blank", "_blank");
    expect(await screen.findByRole("link", { name: "打开 Papilot 窗口" })).toHaveAttribute(
      "href", "http://127.0.0.1:41234",
    );
  });

  it("connects Rebuttal 3-pane controls and refreshes on rebuttalRefreshSeq", async () => {
    const item: RebuttalItem = {
      item_id: "item-1",
      round_id: "round-1",
      reviewer: "Reviewer 1",
      order: 1,
      comment: "Clarify precision claim in Section 2.",
      reply: "",
      treatment: "manuscript_change",
      status: "pending",
      anchors: [{
        anchor_id: "anchor-1", tex_path: "main.tex", source_quote: "Our precision was 89.5%.",
        context_before: null, context_after: null, visible_quote: null, source_line_hint: null,
      }],
      version: 1,
      created_at: "2026-04-01T10:00:00Z",
      updated_at: "2026-04-01T10:00:00Z",
    };
    const updatedItem: RebuttalItem = {
      ...item,
      reply: "AI drafted rebuttal reply citing 94.2% precision.",
      version: 2,
    };

    vi.spyOn(api, "rebuttalOptions").mockResolvedValue({
      migrations: [],
      last_diff_job: null,
      last_refresh_job: null,
    });
    vi.spyOn(api, "rebuttalRounds").mockResolvedValue({
      rounds: [{ round_id: "round-1", display_name: "Major Revision R1", created_at: "2026-04-01T10:00:00Z" }],
    });
    const itemsSpy = vi
      .spyOn(api, "rebuttalItems")
      .mockResolvedValueOnce({ items: [item] })
      .mockResolvedValue({ items: [updatedItem] });
    vi.spyOn(api, "rebuttalRuns").mockResolvedValue({ runs: [], last_diff_job: null });
    vi.spyOn(api, "rebuttalLocations").mockResolvedValue({ locations: [], last_refresh_job: null });
    vi.spyOn(api, "rebuttalExports").mockResolvedValue({ exports: [] });
    vi.spyOn(api, "rebuttalItemHistory").mockResolvedValue({ history: [] });
    const docSections = [
      { section_id: "intro", title: "Introduction", file_path: "manuscript/01.md", level: 1, start_line: 1, end_line: 2 },
      { section_id: "results", title: "Results", file_path: "manuscript/02.md", level: 1, start_line: 1, end_line: 2 },
    ];
    vi.spyOn(api, "document").mockImplementation(async (filePath) => ({
      ok: true, source_mode: "v2_manuscript", read_only: false, migration_available: false,
      file_path: filePath ?? null, files: docSections.map((s) => s.file_path),
      content: filePath === "manuscript/02.md" ? "# Results\nOur precision was 89.5%." : "# Intro\nWelcome.",
      doc_sha256: "doc-sha", head_commit: null, pending_diff_count: 0, sections: docSections,
      event_cursor: { workspace_id: "ws", server_epoch: "epoch", event_id: 0 },
    }));

    const onDraft = vi.fn();
    const onJump = vi.fn();
    const onDiff = vi.fn();
    const onEv = vi.fn();

    const { rerender } = render(
      <Rebuttal
        docSections={docSections}
        pendingDiffs={[]}
        rebuttalRefreshSeq={0}
        onDraftReplyWithAi={onDraft}
        onJumpToManuscript={onJump}
        onOpenDiff={onDiff}
        onOpenEvidence={onEv}
      />,
    );

    const jumpBtn = await screen.findByRole("button", { name: /定位正文章节/ });
    const draftBtn = screen.getByRole("button", { name: /AI 起草回复/ });
    fireEvent.click(draftBtn);
    expect(onDraft).toHaveBeenCalledWith(expect.objectContaining({ item_id: "item-1" }), docSections[1]);

    fireEvent.click(jumpBtn);
    expect(onJump).toHaveBeenCalledWith("manuscript/02.md", "results");

    expect(screen.queryByRole("button", { name: /查看 Diff/ })).toBeNull();

    fireEvent.click(screen.getByRole("button", { name: /右栏证据溯源/ }));
    expect(onEv).toHaveBeenCalledWith(docSections[1]);

    // SSE invalidation triggers reload showing persisted AI draft reply
    rerender(
      <Rebuttal
        docSections={docSections}
        pendingDiffs={[]}
        rebuttalRefreshSeq={1}
        onDraftReplyWithAi={onDraft}
        onJumpToManuscript={onJump}
        onOpenDiff={onDiff}
        onOpenEvidence={onEv}
      />,
    );

    await waitFor(() => expect(itemsSpy).toHaveBeenCalledTimes(2));
    expect(await screen.findByLabelText("作者回复正文")).toHaveValue(
      "AI drafted rebuttal reply citing 94.2% precision.",
    );
  });

  it("provides one-click Demo launch in uninitialized canvas and scoped on-demand Doctor diagnostics without jargon", async () => {
    vi.spyOn(api, "workspace").mockResolvedValue({
      ok: true,
      name: "empty",
      path: "D:/empty",
      initialized: false,
      database: {
        status: "missing",
        exists: false,
        path: "D:/empty/.paperflow/state.sqlite",
        schema_version: null,
        embedding_model: null,
        embedding_dim: null,
        journal_mode: null,
        integrity: null,
        tables: [],
        error: null,
      },
      outline: {
        status: "missing",
        exists: false,
        path: "D:/empty/prewrite/outline.yaml",
        draft_file: null,
        slot_count: 0,
        baseline: {
          status: "missing",
          exists: false,
          path: "D:/empty/.paperflow/outline_baseline.json",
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
      slots: [],
      outline_status: "missing",
      outline_error: null,
    });
    vi.spyOn(api, "wordProposals").mockResolvedValue({ proposals: [] });
    vi.spyOn(api, "references").mockResolvedValue({ references: [] });
    vi.spyOn(api, "assets").mockResolvedValue({
      manifest_path: "",
      manifest_sha256: "",
      registered_at: null,
      manifest_version: 1,
      assets: [],
    });
    vi.spyOn(api, "agentOptions").mockResolvedValue({
      agents: ["codex"],
      selection: null,
      default_runner: "codex",
      default_model: null,
      runners: [],
      openai_compat: null,
    });
    vi.spyOn(api, "rebuttalOptions").mockResolvedValue({ migrations: [], last_diff_job: null, last_refresh_job: null });
    vi.spyOn(api, "rebuttalRounds").mockResolvedValue({ rounds: [] });
    vi.spyOn(api, "metricsTables").mockResolvedValue({ ok: true, tables: [], manifest_sha256: null, event_cursor: { workspace_id: "w1", server_epoch: "e1", event_id: 1 } });
    vi.spyOn(api, "figures").mockResolvedValue({ ok: true, figures: [] });
    vi.spyOn(api, "document").mockRejectedValue(new ApiError("ERR_DOC_NOT_FOUND", "not found", "", 404));
    const demoSpy = vi.spyOn(api, "bootstrapDemo").mockResolvedValue({
      ok: true,
      mode: "demo",
      workspace: "D:/empty",
      document_path: "manuscript/paper.md",
      isolated_subdir: false,
      doc_sha256: "abc",
      demo_meta_path: ".paperflow/demo_meta.json",
      rebuttal_round_id: "r1",
    });

    render(<App />);
    const demoBtn = await screen.findByRole("button", { name: "体验示例论文" });
    expect(document.body.textContent ?? "").not.toMatch(JARGON_REGEX);
    fireEvent.click(demoBtn);
    await waitFor(() => expect(demoSpy).toHaveBeenCalledWith(false));

    // Also test SettingsModal Doctor scope & missing optional dependency guidance
    const docSpy = vi.spyOn(api, "doctor").mockResolvedValue({
      passed: true,
      strict: false,
      checks: [{ name: "SQLite", status: "ok", detail: "FTS5 ready" }],
      tools: [{ name: "latexmk", status: "missing", detail: "not installed" }],
      features: [],
    });
    render(
      <SettingsModal
        open
        initialTab="doctor"
        onClose={() => {}}
        sections={[]}
        sectionsLoading={false}
        onSearchResult={() => {}}
      />,
    );
    const dialog = await screen.findByRole("dialog", { name: "工作台设置" });
    await within(dialog).findByText("按需依赖安装提示");
    fireEvent.click(within(dialog).getByRole("button", { name: "仅核心能力" }));
    await waitFor(() => expect(docSpy).toHaveBeenCalledWith(false, "core"));
    expect(dialog.textContent ?? "").not.toMatch(JARGON_REGEX);
  });
});
