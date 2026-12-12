import { act, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { Editor } from "@tiptap/core";
import StarterKit from "@tiptap/starter-kit";
import { beforeEach, describe, expect, it, vi } from "vitest";

import App from "../App";
import { ApiError, api } from "../api/client";
import type {
  AgentOptionsResponse,
  AgentTask,
  EventCursor,
  MetricsTableDetailResponse,
} from "../api/types";
import { MetricsTablePreview } from "../components/workbench/EvidencePreviews";
import { getMarkdownCodePointIndex, markdownRangeToPm, markdownSelection, updateMarkdown } from "../lib/editorMarkdownSource";
import { markdownToTiptapHtml, maskInlineDelimiters } from "../lib/markdownDoc";
import { WorkspaceSseController, type SseEventMessage } from "../lib/sse";
import { TypographyProvider } from "../lib/typography";

const CURSOR: EventCursor = {
  workspace_id: "0123456789abcdef",
  server_epoch: "epoch-closure-1",
  event_id: 20,
};

function makeAgentOptions(): AgentOptionsResponse {
  return {
    ok: true,
    agents: ["codex"],
    default_runner: "codex",
    default_model: "gpt-5",
    runner_models: { codex: "gpt-5" },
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
        models: ["gpt-5"],
        detail: "本地 Codex CLI 就绪",
      },
    ],
    openai_compat: null,
  };
}

function makeMetricsDetail(
  manifestSha: string,
  f1Value = 0.94,
): MetricsTableDetailResponse {
  return {
    ok: true,
    table: {
      table_id: "benchmark_results",
      name: "benchmark_results",
      columns: [
        { key: "f1", unit: "ratio", stat_method: "macro" },
      ],
      rows: [{ row_id: "Ours", values: { f1: f1Value } }],
      source_filename: "results.csv",
      created_at: "2026-12-06T01:00:00Z",
      updated_at: "2026-12-06T01:00:00Z",
    },
    manifest_sha256: manifestSha,
    projection_pending: false,
    affected_references: [],
  };
}

function makeTask(taskId: string): AgentTask {
  return {
    task_id: taskId,
    skill: "polish",
    instruction: "Unique task instruction xyz",
    runner: "codex",
    model: "gpt-5",
    status: "succeeded",
    permission_prompt: null,
    scope: { file_path: "manuscript/paper.md", section_id: "sec-intro" },
    ref_keys: [],
    metric_table_ids: [],
    worktree_task_id: null,
    parent_task_id: null,
    error: null,
    created_at: "2026-12-06T01:00:00Z",
    finished_at: "2026-12-06T01:00:10Z",
  };
}

describe("M4 closure regressions", () => {
  beforeEach(() => {
    vi.restoreAllMocks();
    window.localStorage.clear();
    window.sessionStorage.clear();
  });

  it("streams real ReadableStream SSE chunks, keeps un-snapshotted /api/figures invalidation, and recovers from failed onSyncRequired", async () => {
    const encoder = new TextEncoder();
    const received: SseEventMessage[] = [];
    let syncAttempt = 0;

    let controller!: WorkspaceSseController;
    const stream = new ReadableStream<Uint8Array>({
      start(ctrl) {
        const frame1 =
          `event: stream.connected\ndata: ${JSON.stringify({
            workspace_id: "0123456789abcdef",
            server_epoch: "epoch-closure-1",
            event_id: 20,
            latest_event_id: 20,
          })}\n\n`;
        const frame2 =
          `event: resource.invalidated\nid: 0123456789abcdef:epoch-closure-1:9\ndata: ${JSON.stringify({
            workspace_id: "0123456789abcdef",
            server_epoch: "epoch-closure-1",
            event_id: 9,
            timestamp: "2026-12-07T01:00:00Z",
            task_id: null,
            payload: { paths: ["/api/figures"] },
          })}\n\n` +
          `event: metrics.drift_detected\nid: 0123456789abcdef:epoch-closure-1:12\ndata: ${JSON.stringify({
            ...CURSOR, event_id: 12, task_id: null, payload: { affected_count: 1 },
          })}\n\n` +
          `event: resource.invalidated\nid: 0123456789abcdef:epoch-closure-1:19\ndata: ${JSON.stringify({
            workspace_id: "0123456789abcdef",
            server_epoch: "epoch-closure-1",
            event_id: 19,
            timestamp: "2026-12-07T01:00:01Z",
            task_id: null,
            payload: { paths: ["/api/document"] },
          })}\n\n`;

        const splitAt = Math.floor(frame2.length / 2);
        ctrl.enqueue(encoder.encode(frame1));
        ctrl.enqueue(encoder.encode(frame2.slice(0, splitAt)));
        ctrl.enqueue(encoder.encode(frame2.slice(splitAt)));
        ctrl.close();
      },
    });

    const fetchMock = vi.spyOn(globalThis, "fetch").mockImplementation(async () => {
      return new Response(stream, {
        status: 200,
        headers: { "Content-Type": "text/event-stream" },
      });
    });

    controller = new WorkspaceSseController("/api/events", {
      onSyncRequired: async () => {
        syncAttempt += 1;
        if (syncAttempt === 1) {
          throw new Error("transient sync failure");
        }
        controller.completeSnapshotHandoff([
          {
            workspace_id: "0123456789abcdef",
            server_epoch: "epoch-closure-1",
            event_id: 20,
            resource: "/api/document",
          },
          { ...CURSOR, resource: "/api/metrics/tables" },
        ]);
      },
      onEvent: (event) => received.push(event),
    });

    controller.start();
    try {
      await waitFor(() => {
        expect(fetchMock).toHaveBeenCalledTimes(1);
        expect(syncAttempt).toBe(1);
      });

      await waitFor(() => {
        expect(syncAttempt).toBe(2);
      }, { timeout: 2500 });

      expect(received.map((m) => (m.data.payload as { paths?: string[] }).paths)).toEqual([
        ["/api/figures"],
        undefined,
      ]);
      expect(received[1].event).toBe("metrics.drift_detected");
    } finally {
      controller.stop();
    }
  });

  it("round-trips literal inline punctuation and maps the following text through Tiptap", () => {
    const source = "😀 \\*stars\\*, \\\\ and \\`ticks\\` target.";
    const editor = new Editor({ extensions: [StarterKit], content: markdownToTiptapHtml(source) });
    try {
      const prev = editor.state.doc;
      const start = Array.from(source.slice(0, source.indexOf("target"))).length;
      const range = markdownRangeToPm(source, prev, start, start + 6);
      expect(range).not.toBeNull();
      if (!range) return;
      expect(markdownSelection(source, prev, range.from, range.to)).toEqual({
        start, end: start + 6, text: "target",
      });
      editor.commands.insertContentAt(range, "changed");
      const updated = updateMarkdown(source, prev, editor.state.doc);
      editor.commands.setContent(markdownToTiptapHtml(updated));
      expect(editor.state.doc.textContent).toBe("😀 *stars*, \\ and `ticks` changed.");
      expect(editor.getHTML()).not.toMatch(/<(em|code)>/);
    } finally {
      editor.destroy();
    }
  });

  it("keeps edited metrics draft across refreshSeq and preserves error/draft on ERR_METRICS_VERSION_CONFLICT", async () => {
    const tables = [
      {
        table_id: "benchmark_results",
        name: "benchmark_results",
        row_count: 1,
        source_filename: "results.csv",
        updated_at: "2026-12-06T01:00:00Z",
      },
    ];
    let currentDetail = makeMetricsDetail("sha-v1", 0.94);
    const getSpy = vi.spyOn(api, "metricsTable").mockImplementation(async () => currentDetail);
    let resolveInFlight!: (detail: MetricsTableDetailResponse) => void;
    const patchSpy = vi
      .spyOn(api, "patchMetricsTable")
      .mockRejectedValueOnce(
        new ApiError(
          "ERR_METRICS_VERSION_CONFLICT",
          "数据表已由外部更新，请刷新后重试。",
          "请刷新后重试。",
          409,
        ),
      );

    const { rerender } = render(
      <MetricsTablePreview
        tableId="benchmark_results"
        tables={tables}
        refreshSeq={0}
        onSelectTable={() => {}}
        onUsePrompt={() => {}}
      />,
    );

    const editBtn = await screen.findByRole("button", { name: "编辑数值" });
    getSpy.mockImplementationOnce(() => new Promise((resolve) => { resolveInFlight = resolve; }));
    rerender(
      <MetricsTablePreview tableId="benchmark_results" tables={tables} refreshSeq={1}
        onSelectTable={() => {}} onUsePrompt={() => {}} />,
    );
    fireEvent.click(editBtn);

    const cellInput = screen.getByLabelText("编辑 Ours f1");
    fireEvent.change(cellInput, { target: { value: "0.97" } });
    expect((cellInput as HTMLInputElement).value).toBe("0.97");

    currentDetail = makeMetricsDetail("sha-v2", 0.88);
    await act(async () => { resolveInFlight(currentDetail); });
    expect((screen.getByLabelText("编辑 Ours f1") as HTMLInputElement).value).toBe("0.97");
    rerender(
      <MetricsTablePreview
        tableId="benchmark_results"
        tables={tables}
        refreshSeq={2}
        onSelectTable={() => {}}
        onUsePrompt={() => {}}
      />,
    );

    expect(getSpy).toHaveBeenCalledTimes(2);
    expect((screen.getByLabelText("编辑 Ours f1") as HTMLInputElement).value).toBe("0.97");
    expect(screen.getByText(/后台实验表已更新/)).toBeInTheDocument();

    fireEvent.click(screen.getByRole("button", { name: "保存修改" }));
    await waitFor(() => {
      expect(patchSpy).toHaveBeenCalledWith("benchmark_results", {
        expected_manifest_sha256: "sha-v1",
        updates: [{ row_id: "Ours", column: "f1", value: 0.97 }],
      });
    });

    expect(await screen.findByText(/数据表已由外部更新/)).toBeInTheDocument();
    expect((screen.getByLabelText("编辑 Ours f1") as HTMLInputElement).value).toBe("0.97");
  });

  it("protects backslash escapes in markdownToTiptapHtml & maskInlineDelimiters and maps non-BMP code points", () => {
    const html = markdownToTiptapHtml(
      "Escaped \\*not italic\\*, \\`not code\\`, and *a \\* b* plus \\\\*bold*.",
    );
    expect(html).not.toContain("<em>not italic</em>");
    expect(html).not.toContain("<code>not code</code>");
    expect(html).toContain("*not italic*");
    expect(html).toContain("`not code`");
    expect(html).toContain("<em>a * b</em>");
    expect(html).toContain("\\<em>bold</em>");

    const masked = maskInlineDelimiters("*a \\* b*");
    expect(masked.replace(/\0/g, "")).toBe("a * b");
    expect(masked.length).toBe("*a \\* b*".length);

    const text = "Vector \u{1D44E} achieves \\*95%\\* accuracy.";
    const idx1 = getMarkdownCodePointIndex(text);
    const idx2 = getMarkdownCodePointIndex(text);
    expect(idx1).toBe(idx2);
    const cpOfAchieves = Array.from(text.slice(0, text.indexOf("achieves"))).length;
    expect(idx1.utf16ToCp[text.indexOf("achieves")]).toBe(cpOfAchieves);
    expect(idx1.cpToUtf16[cpOfAchieves]).toBe(text.indexOf("achieves"));
  });

  it("returns to empty Composer on 新建对话 and does not snap back to agentTasks[0]", async () => {
    const task = makeTask("task-prev-1");
    const streamedTask = makeTask("task-streamed");
    const taskDetail = vi.spyOn(api, "task").mockResolvedValue({ ok: true, task: streamedTask });
    const frame = (event: string, data: object) => `event: ${event}\ndata: ${JSON.stringify(data)}\n\n`;
    const wire = new TextEncoder().encode(
      frame("stream.connected", { ...CURSOR, latest_event_id: 20 }) +
      frame("task.started", {
        ...CURSOR, event_id: 21, task_id: streamedTask.task_id,
        timestamp: "2026-12-06T01:00:00Z", payload: {},
      }),
    );
    vi.spyOn(globalThis, "fetch").mockImplementation(async (url) => new Response(new ReadableStream({
      start(stream) {
        if (String(url) === "/api/events") stream.enqueue(wire);
        stream.close();
      },
    }), { status: 200 }));
    vi.spyOn(api, "workspace").mockResolvedValue({
      ok: true,
      name: "Test Workspace",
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
    vi.spyOn(api, "references").mockResolvedValue({ references: [] });
    vi.spyOn(api, "assets").mockResolvedValue({
      manifest_path: "artifacts/results_manifest.json",
      manifest_sha256: "0".repeat(64),
      registered_at: null,
      manifest_version: 1,
      assets: [],
    });
    vi.spyOn(api, "wordProposals").mockResolvedValue({ proposals: [] });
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
    vi.spyOn(api, "metricsTables").mockResolvedValue({
      ok: true,
      tables: [],
      manifest_sha256: null,
      event_cursor: CURSOR,
    });
    vi.spyOn(api, "figures").mockRejectedValue(new Error("Temporary gallery failure"));
    vi.spyOn(api, "doctor").mockResolvedValue({
      passed: true,
      strict: false,
      checks: [],
      tools: [],
    });
    vi.spyOn(api, "document").mockResolvedValue({
      ok: true,
      source_mode: "v2_manuscript",
      read_only: false,
      migration_available: false,
      file_path: "manuscript/paper.md",
      files: ["manuscript/paper.md"],
      content: "<!-- pf:sec=sec-intro -->\n## 1. Introduction\n\nBody text.\n",
      doc_sha256: "1".repeat(64),
      head_commit: "1".repeat(40),
      pending_diff_count: 0,
      sections: [
        {
          section_id: "sec-intro",
          title: "1. Introduction",
          level: 2,
          file_path: "manuscript/paper.md",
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
          section_id: "sec-intro",
          title: "1. Introduction",
          level: 2,
          file_path: "manuscript/paper.md",
          start_line: 1,
          end_line: 4,
        },
      ],
    });
    vi.spyOn(api, "worktrees").mockResolvedValue({
      ok: true,
      tasks: [],
      pending_counts: {},
      event_cursor: CURSOR,
    });
    vi.spyOn(api, "tasks").mockResolvedValue({
      ok: true,
      tasks: [task],
      total: 1,
      event_cursor: CURSOR,
    });
    vi.spyOn(api, "annotations").mockResolvedValue({
      ok: true,
      annotations: [
        {
          annotation_id: "ann-kbd-1",
          file_path: "manuscript/paper.md",
          doc_sha256: "1".repeat(64),
          char_start: 40,
          char_end: 49,
          selected_text: "Body text",
          context_before: "",
          context_after: ".",
          comment: "Clarify scope",
          color: "blue",
          status: "open",
          linked_task_id: null,
          created_at: "2026-12-06T01:00:00Z",
          updated_at: "2026-12-06T01:00:00Z",
        },
      ],
      event_cursor: CURSOR,
    });
    vi.spyOn(api, "auditAnnotations").mockResolvedValue({
      ok: true,
      annotations: [],
      counts: { verified: 0, warning: 0, mismatch: 0, risk: 0 },
      event_cursor: CURSOR,
    });
    vi.spyOn(api, "agentOptions").mockResolvedValue(makeAgentOptions());

    const app = () => (
      <TypographyProvider>
        <App initialOverride={{ leftOpen: false, rightMode: "dock", rightTab: "ai" }} />
      </TypographyProvider>
    );
    const mounted = render(app());

    const inspector = await screen.findByRole("complementary", { name: "证据溯源与 AI 助手" });
    await within(inspector).findByText("Unique task instruction xyz");
    await waitFor(() => expect(taskDetail).toHaveBeenCalledWith(streamedTask.task_id));

    fireEvent.click(within(inspector).getByRole("button", { name: "新建对话" }));
    await waitFor(() => {
      expect(within(inspector).queryByText("Unique task instruction xyz")).not.toBeInTheDocument();
      expect(within(inspector).getByLabelText("AI 写作指令输入框")).toBeInTheDocument();
    });

    fireEvent.click(within(inspector).getByRole("tab", { name: /批注/ }));
    const annText = await within(inspector).findByText("Clarify scope");
    const focusButton = annText.closest("button");
    expect(focusButton).not.toBeNull();
    expect(focusButton?.tagName).toBe("BUTTON");
    expect(focusButton?.querySelector("button")).toBeNull();

    mounted.unmount();
    render(app());
    const reopened = await screen.findByRole("complementary", { name: "证据溯源与 AI 助手" });
    await within(reopened).findByLabelText("AI 写作指令输入框");
    await waitFor(() => expect(api.tasks).toHaveBeenCalledTimes(4));
    expect(within(reopened).queryByText("Unique task instruction xyz")).not.toBeInTheDocument();
  });
});
