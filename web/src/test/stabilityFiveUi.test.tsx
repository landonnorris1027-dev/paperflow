import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";

import { ApiError, api } from "../api/client";
import type { RebuttalDraftRecord, RebuttalItem, RebuttalRound, TaskDetailResponse } from "../api/types";
import { LatexExportModal } from "../components/workbench/LatexExportModal";
import { RightInspector } from "../components/workbench/RightInspector";
import { TaskPreviewModal, type TaskPreviewSession } from "../components/workbench/TaskPreviewModal";
import { WordExportModal } from "../components/workbench/WordExportModal";

afterEach(() => {
  vi.restoreAllMocks();
});

describe("Batch 5 Stability UI Regressions (15, 16, 20)", () => {
  it("15: flushes save before Word and LaTeX export and surfaces save/conflict recovery", async () => {
    const onPrepareExport = vi.fn().mockResolvedValue({
      ready: false,
      docSha256: null,
      reason: "存在未解决的磁盘版本冲突",
      conflictDiskSha256: "b".repeat(64),
    });
    const onForceOverwriteSave = vi.fn().mockResolvedValue(true);
    const wordSpy = vi.spyOn(api, "wordExport").mockResolvedValue({
      ok: true,
      mode: "v2_manuscript",
      export_status: "complete",
      docx_path: "submissions/paper.docx",
      baseline_path: ".paperflow/word_baselines/paper.json",
      doc_sha256: "a".repeat(64),
    });

    render(
      <WordExportModal
        open
        onClose={() => {}}
        onImportedToDiff={async () => {}}
        docSha256={"a".repeat(64)}
        onPrepareExport={onPrepareExport}
        onForceOverwriteSave={onForceOverwriteSave}
      />,
    );

    fireEvent.click(screen.getByRole("button", { name: "导出 Word" }));
    expect(await screen.findByText(/存在未解决的磁盘版本冲突/)).toBeInTheDocument();
    expect(wordSpy).not.toHaveBeenCalled();

    onPrepareExport.mockResolvedValueOnce({ ready: true, docSha256: "c".repeat(64) });
    fireEvent.click(screen.getByRole("button", { name: "保留本地修改覆盖并导出" }));

    await waitFor(() => expect(onForceOverwriteSave).toHaveBeenCalledWith("b".repeat(64)));
    await waitFor(() =>
      expect(wordSpy).toHaveBeenCalledWith({ expected_doc_sha256: "c".repeat(64) }),
    );
    expect(await screen.findByText(/已完整导出/)).toBeInTheDocument();

    // LaTeX migration also prepares and sends expected_doc_sha256
    vi.spyOn(api, "migrationOptions").mockResolvedValue({
      templates: ["elsarticle.tex"],
      papilot_source_bound: false,
      force_confirmation: "FORCE",
      last_job: null,
    });
    vi.spyOn(api, "migrations").mockResolvedValue({ migrations: [], unreadable: [] });
    const startMigSpy = vi.spyOn(api, "startMigration").mockResolvedValue({
      source_doc_sha256: "d".repeat(64),
      job: {
        job_id: "j1",
        kind: "migration",
        status: "succeeded",
        created_at: "2026-12-16T00:00:00Z",
        started_at: "2026-12-16T00:00:00Z",
        finished_at: "2026-12-16T00:00:01Z",
        elapsed_seconds: 1,
        logs: [],
        error: null,
        result: null,
      },
    });
    const prepLatex = vi.fn().mockResolvedValue({ ready: true, docSha256: "d".repeat(64) });

    render(
      <LatexExportModal
        open
        onClose={() => {}}
        docSha256={"d".repeat(64)}
        onPrepareExport={prepLatex}
      />,
    );
    await screen.findByDisplayValue("elsarticle.tex");
    fireEvent.click(screen.getByRole("button", { name: "生成期刊 LaTeX 分支" }));
    await waitFor(() =>
      expect(startMigSpy).toHaveBeenCalledWith(
        expect.objectContaining({ expected_doc_sha256: "d".repeat(64) }),
      ),
    );
  });

  it("15: refuses a stale hash when preparation cannot verify the version", async () => {
    const word = vi.spyOn(api, "wordExport");
    render(
      <WordExportModal open onClose={() => {}} onImportedToDiff={async () => {}}
        docSha256={"d".repeat(64)}
        onPrepareExport={async () => ({ ready: true, docSha256: null })}
      />,
    );
    fireEvent.click(screen.getByRole("button", { name: "导出 Word" }));
    expect(await screen.findByText(/未能确认文稿版本/)).toBeInTheDocument();
    expect(word).not.toHaveBeenCalled();
  });

  it("16: surfaces missing-figure diagnostics, allows relinking and explicit placeholder export", async () => {
    const relinkSpy = vi.spyOn(api, "relinkFigure").mockResolvedValue({
      ok: true,
      figure: {
        fig_key: "fig:arch",
        file_path: "figures/arch.png",
        original_filename: "arch_fixed.png",
        caption: "Pipeline overview",
        mime_type: "image/png",
        width: 100,
        height: 80,
        dpi_x: 96,
        dpi_y: 96,
        file_size: 256,
        gallery_order: 0,
        display_number: 1,
        ai_summary: "",
        created_at: "2026-12-16T00:00:00Z",
        updated_at: "2026-12-16T00:01:00Z",
      },
    });
    const wordSpy = vi
      .spyOn(api, "wordExport")
      .mockRejectedValueOnce(
        new ApiError(
          "ERR_WORD_MISSING_FIGURES",
          "检测到 1 张引用图片缺失或异常。",
          "请重新关联图片或导出带占位符版本。",
          422,
          {
            missing_figures: [
              {
                fig_key: "fig:arch",
                figure_name: "arch.png",
                file_path: "figures/arch.png",
                display_number: 1,
                reason: "missing_file",
                message: "图片文件缺失或已被移动：figures/arch.png",
                locations: [{ file_path: "manuscript/paper.md", section_id: "intro", line: 7 }],
                has_record: true,
                placeholder_inserted: false,
              },
            ],
          },
        ),
      )
      .mockResolvedValueOnce({
        ok: true,
        mode: "v2_manuscript",
        export_status: "partial_with_placeholders",
        docx_path: "submissions/paper.docx",
        baseline_path: ".paperflow/word_baselines/paper.json",
        doc_sha256: "e".repeat(64),
        has_missing_figures: true,
        missing_figures: [
          {
            fig_key: "fig:arch",
            figure_name: "arch.png",
            file_path: "figures/arch.png",
            display_number: 1,
            reason: "missing_file",
            message: "图片文件缺失",
            locations: [{ file_path: "manuscript/paper.md", section_id: "intro", line: 7 }],
            has_record: true,
            placeholder_inserted: true,
          },
        ],
      });

    render(<WordExportModal open onClose={() => {}} onImportedToDiff={async () => {}} />);
    fireEvent.click(screen.getByRole("button", { name: "导出 Word" }));

    expect(await screen.findByText("arch.png")).toBeInTheDocument();
    expect(screen.getByText(/manuscript\/paper.md:7/)).toBeInTheDocument();

    fireEvent.click(screen.getByRole("button", { name: "继续导出（带可见缺图占位符）" }));
    await waitFor(() =>
      expect(wordSpy).toHaveBeenLastCalledWith({ allow_missing_figures: true }),
    );
    expect(await screen.findByText("已导出带缺图占位符的版本（非完整版）")).toBeInTheDocument();

    // Also test relinking flow
    wordSpy.mockRejectedValueOnce(
      new ApiError("ERR_WORD_MISSING_FIGURES", "missing", "", 422, {
        missing_figures: [
          {
            fig_key: "fig:arch",
            figure_name: "arch.png",
            file_path: "figures/arch.png",
            display_number: 1,
            reason: "missing_file",
            message: "missing",
            locations: [{ file_path: "manuscript/paper.md", line: 7 }],
            has_record: true,
            placeholder_inserted: false,
          },
        ],
      }),
    );
    fireEvent.click(screen.getByRole("button", { name: "导出 Word" }));
    const fileInput = await screen.findByLabelText("重新关联 fig:arch");
    fireEvent.change(fileInput, {
      target: { files: [new File(["png"], "arch_fixed.png", { type: "image/png" })] },
    });
    await waitFor(() => expect(relinkSpy).toHaveBeenCalledWith("fig:arch", expect.any(File)));
    expect(await screen.findByText(/已为 fig:arch.*重新关联文件/)).toBeInTheDocument();
  });

  it("20: binds rebuttal targets in composer & preview, invalidates stale preview, and assigns standalone draft", async () => {
    const round1: RebuttalRound = {
      round_id: "r1",
      display_name: "Major Revision 1",
      created_at: "2026-12-16T00:00:00Z",
    };
    const item1: RebuttalItem = {
      item_id: "i1",
      round_id: "r1",
      reviewer: "Reviewer 1",
      order: 1,
      comment: "Clarify statistical power.",
      reply: "",
      treatment: "explain_only",
      status: "pending",
      anchors: [],
      version: 1,
      created_at: "2026-12-16T00:00:00Z",
      updated_at: "2026-12-16T00:00:00Z",
    };
    const draft1: RebuttalDraftRecord = {
      draft_id: "d1",
      task_id: "t1",
      round_id: "r1",
      item_id: null,
      mode: "standalone",
      status: "unlinked",
      draft_path: "rebuttal/drafts/t1.md",
      content: "Complete independent response ending with FINAL_TAIL_XYZ.",
      content_sha256: "f".repeat(64),
      created_at: "2026-12-16T00:00:00Z",
      updated_at: "2026-12-16T00:00:00Z",
    };
    vi.spyOn(api, "rebuttalRounds").mockResolvedValue({ rounds: [round1] });
    vi.spyOn(api, "rebuttalItems").mockResolvedValue({ items: [item1] });
    const assignSpy = vi.spyOn(api, "assignRebuttalDraft").mockResolvedValue({
      draft: { ...draft1, status: "linked", item_id: "i1" },
      item: { ...item1, reply: draft1.content, version: 2 },
    });

    const onCreateTask = vi.fn().mockResolvedValue(true);
    const activeDetail: TaskDetailResponse = {
      ok: true,
      task: {
        task_id: "t1",
        skill: "rebuttal-draft",
        instruction: "/rebuttal-draft standalone",
        runner: "codex",
        model: null,
        status: "succeeded",
        summary: "已生成独立审稿回复草稿",
        permission_prompt: null,
        scope: { rebuttal_mode: "standalone" },
        ref_keys: [],
        metric_table_ids: [],
        worktree_task_id: null,
        parent_task_id: null,
        error: null,
        created_at: "2026-12-16T00:00:00Z",
        finished_at: "2026-12-16T00:01:00Z",
      },
      full_reply: draft1.content,
      rebuttal_draft: draft1,
    };

    render(
      <RightInspector
        mode="dock"
        onChangeMode={() => {}}
        tab="ai"
        onChangeTab={() => {}}
        evidenceTarget={{ kind: "section" }}
        onChangeEvidenceTarget={() => {}}
        docState={{
          ok: true,
          source_mode: "v2_manuscript",
          read_only: false,
          migration_available: false,
          file_path: "manuscript/paper.md",
          files: ["manuscript/paper.md"],
          content: "# Intro\n\nBody.",
          doc_sha256: "a".repeat(64),
          head_commit: null,
          pending_diff_count: 0,
          sections: [{ section_id: "intro", title: "Intro", file_path: "manuscript/paper.md", level: 1, start_line: 1, end_line: 3 }],
          event_cursor: { workspace_id: "ws1", server_epoch: "ep1", event_id: 1 },
        }}
        activeFilePath="manuscript/paper.md"
        selectedDocSection={{ section_id: "intro", title: "Intro", file_path: "manuscript/paper.md", level: 1, start_line: 1, end_line: 3 }}
        editorSelection={null}
        activeAgentTask={activeDetail.task}
        taskDetail={activeDetail}
        taskLogs={{}}
        onCreateTask={onCreateTask}
        onAbortTask={async () => {}}
        onNewChatTask={() => {}}
        onOpenDiffForTask={() => {}}
        selectedSection={null}
        selectedIndex={-1}
        legacySectionId={null}
        references={[]}
        assets={[]}
        prefillPrompt="/rebuttal-draft Answer concern"
        onUsePrompt={() => {}}
        onPublished={async () => {}}
        onOpenSettings={() => {}}
        onOpenLibrarySettings={() => {}}
      />,
    );

    expect(await screen.findByText(/FINAL_TAIL_XYZ/)).toBeInTheDocument();
    expect(screen.queryByText(/rebuttal\/drafts\/t1\.md/)).not.toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: /技术详情（排障用）/ }));
    expect(await screen.findByText(/rebuttal\/drafts\/t1\.md/)).toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: /技术详情（排障用）/ }));
    const roundSelect = await screen.findByLabelText("选择审稿轮次");
    await waitFor(() => expect(roundSelect).toHaveValue("r1"));
    const itemSelect = await screen.findByLabelText("选择目标审稿条目");
    await waitFor(() => expect(itemSelect).toHaveValue("i1"));

    fireEvent.click(screen.getByRole("button", { name: "写回所选条目" }));
    await waitFor(() =>
      expect(assignSpy).toHaveBeenCalledWith("d1", {
        item_id: "i1",
        expected_version: 1,
        mode: "replace",
      }),
    );

    // Preview invalidates sha when switching rebuttal mode
    const previewSpy = vi
      .spyOn(api, "previewTask")
      .mockResolvedValueOnce({
        preview_sha256: "sha-item",
        runner: "codex",
        receiver: "codex",
        mode: "exec",
        model: null,
        target_files: ["manuscript/paper.md"],
        doc_sha256: "a".repeat(64),
        boundary: "cli_input",
        prompt: "prompt-item",
        selected: { refs: [], figures: [], tables: [] },
        references: [],
        tables: [],
        figures: [],
        automatic: [],
        recommendations: [],
        omitted: [],
        scope: { rebuttal_mode: "item", rebuttal_round_id: "r1", rebuttal_item_id: "i1" },
        policy: {},
        outline: true,
        selection: null,
        prior_sections: 0,
        tail_limit: 0,
        terms_limit: 0,
        rebuttal_target: {
          mode: "item",
          round_id: "r1",
          round_name: "Major Revision 1",
          item_id: "i1",
          reviewer: "Reviewer 1",
          order: 1,
          comment: "Clarify statistical power.",
          expected_version: 1,
        },
      })
      .mockResolvedValueOnce({
        preview_sha256: "sha-standalone",
        runner: "codex",
        receiver: "codex",
        mode: "exec",
        model: null,
        target_files: ["manuscript/paper.md"],
        doc_sha256: "a".repeat(64),
        boundary: "cli_input",
        prompt: "prompt-standalone",
        selected: { refs: [], figures: [], tables: [] },
        references: [],
        tables: [],
        figures: [],
        automatic: [],
        recommendations: [],
        omitted: [],
        scope: { rebuttal_mode: "standalone", rebuttal_round_id: "r1", rebuttal_item_id: null },
        policy: {},
        outline: true,
        selection: null,
        prior_sections: 0,
        tail_limit: 0,
        terms_limit: 0,
        rebuttal_target: {
          mode: "standalone",
          round_id: "r1",
          round_name: "Major Revision 1",
          item_id: null,
        },
      });
    const session: TaskPreviewSession = {
      mode: "create",
      input: {
        skill: "rebuttal-draft",
        instruction: "Draft reply",
        scope: { rebuttal_mode: "item", rebuttal_round_id: "r1", rebuttal_item_id: "i1", rebuttal_expected_version: 1 },
      },
      onCompleted: () => {},
    };
    render(
      <TaskPreviewModal
        session={session}
        runnerOptions={[{ runner: "codex", label: "Codex", available: true, models: [] }]}
        agentOptions={null}
        onClose={() => {}}
      />,
    );
    expect(await screen.findByText(/Clarify statistical power/)).toBeInTheDocument();
    fireEvent.change(screen.getByLabelText("预览审稿回复模式"), { target: { value: "standalone" } });
    await waitFor(() => expect(previewSpy).toHaveBeenCalledTimes(2));
    expect(await screen.findByText(/sha-standalo/)).toBeInTheDocument();
  });
});
