import { useState } from "react";
import type { ComponentProps } from "react";
import { fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { ApiError, api } from "../api/client";
import type {
  AgentOptionsResponse,
  DocumentSnapshot,
  EventCursor,
  TaskPreview,
} from "../api/types";
import { RightInspector } from "../components/workbench/RightInspector";
import { TaskPreviewModal } from "../components/workbench/TaskPreviewModal";
import type { WritingPreferences } from "../components/workbench/inspector/writingPreferences";
import {
  writeWritingPreferences,
} from "../components/workbench/inspector/writingPreferences";
import { SettingsModal } from "../components/workbench/SettingsModal";

type RightInspectorProps = ComponentProps<typeof RightInspector>;
type CreateTaskRequest = Parameters<RightInspectorProps["onCreateTask"]>[0];

const CURSOR: EventCursor = {
  workspace_id: "workspace-preferences",
  server_epoch: "epoch-1",
  event_id: 1,
};

const DOC: DocumentSnapshot = {
  ok: true,
  source_mode: "v2_manuscript",
  read_only: false,
  migration_available: false,
  file_path: "manuscript/paper.md",
  files: ["manuscript/paper.md"],
  content: "<!-- pf:sec=intro -->\n# Intro\n\nBody.",
  doc_sha256: "a".repeat(64),
  head_commit: null,
  pending_diff_count: 0,
  sections: [
    {
      section_id: "intro",
      title: "Intro",
      file_path: "manuscript/paper.md",
      level: 1,
      start_line: 1,
      end_line: 4,
    },
  ],
  event_cursor: CURSOR,
};

const OPTIONS: AgentOptionsResponse = {
  ok: true,
  agents: ["codex", "opencode"],
  default_runner: "codex",
  default_model: "gpt-5",
  runner_models: { codex: "gpt-5", opencode: "relay/a/test" },
  selection: { agent: "codex", runner: "codex", model: "gpt-5", executable: "codex" },
  config: { exists: true, revision: "rev-1", issues: [], hint: "", backup: null },
  runners: [
    {
      runner: "codex",
      label: "Codex CLI",
      kind: "cli",
      available: true,
      identity: "verified",
      discovered: true,
      models: ["gpt-5"],
    },
    {
      runner: "opencode",
      label: "OpenCode",
      kind: "cli",
      available: true,
      identity: "verified",
      discovered: true,
      models: ["relay/a/test"],
    },
  ],
};

function inspectorProps(overrides: Partial<RightInspectorProps> = {}): RightInspectorProps {
  return {
    mode: "dock",
    onChangeMode: vi.fn(),
    tab: "ai",
    onChangeTab: vi.fn(),
    evidenceTarget: { kind: "section" },
    onChangeEvidenceTarget: vi.fn(),
    docState: DOC,
    activeFilePath: "manuscript/paper.md",
    selectedDocSection: DOC.sections[0],
    editorSelection: null,
    activeAgentTask: null,
    taskLogs: {},
    onCreateTask: vi.fn().mockResolvedValue(true),
    onAbortTask: vi.fn().mockResolvedValue(undefined),
    onNewChatTask: vi.fn(),
    onOpenDiffForTask: vi.fn(),
    selectedSection: null,
    selectedIndex: -1,
    legacySectionId: null,
    references: [],
    assets: [],
    prefillPrompt: "",
    onUsePrompt: vi.fn(),
    onPublished: vi.fn().mockResolvedValue(undefined),
    onOpenSettings: vi.fn(),
    onOpenLibrarySettings: vi.fn(),
    agentOptions: OPTIONS,
    ...overrides,
  };
}

function ComposerPreviewHarness({
  workspaceKey,
  editorSelection,
  onCreateTask,
}: {
  workspaceKey: string;
  editorSelection: RightInspectorProps["editorSelection"];
  onCreateTask: (req: CreateTaskRequest) => void;
}) {
  const [pending, setPending] = useState<{
    request: CreateTaskRequest;
    resolve: (submitted: boolean) => void;
  } | null>(null);
  return (
    <>
      <RightInspector
        {...inspectorProps({
          workspaceKey,
          agentOptions: OPTIONS,
          editorSelection,
          onCreateTask: (request) => {
            onCreateTask(request);
            return new Promise<boolean>((resolve) => setPending({ request, resolve }));
          },
        })}
      />
      <TaskPreviewModal
        session={
          pending
            ? {
                mode: "create",
                input: {
                  skill: pending.request.skill,
                  instruction: pending.request.instruction,
                  scope: pending.request.scope,
                  runner: pending.request.runner,
                  model: pending.request.model ?? null,
                  ref_keys: pending.request.refKeys,
                  metric_table_ids: pending.request.metricTableIds,
                },
                onCompleted: () => {},
              }
            : null
        }
        runnerOptions={OPTIONS.runners ?? []}
        agentOptions={OPTIONS}
        onClose={() => {
          pending?.resolve(false);
          setPending(null);
        }}
      />
    </>
  );
}

function desktopBridge(
  read: () => unknown,
  write: (preferences: WritingPreferences) => boolean,
) {
  window.paperflowWorkbench = {
    openPapilot: vi.fn(async () => ({ main: "main.tex", version: "1.0" })),
    readWritingPreferences: read,
    writeWritingPreferences: write,
  };
}

function renderGeneral() {
  return render(
    <SettingsModal
      open
      initialTab="general"
      workspaceKey="D:/论文/示例"
      runnerOptions={[]}
      sections={[]}
      sectionsLoading={false}
      onClose={vi.fn()}
      onSearchResult={vi.fn()}
    />,
  );
}

describe("general writing preferences desktop feedback", () => {
  afterEach(() => {
    delete window.paperflowWorkbench;
    vi.restoreAllMocks();
    localStorage.clear();
  });

  it("saves through the desktop bridge and restores after remount without browser storage", async () => {
    let stored: WritingPreferences = { auto: false };
    const read = vi.fn(() => stored);
    const write = vi.fn((preferences: WritingPreferences) => {
      stored = preferences;
      return true;
    });
    desktopBridge(read, write);
    const first = renderGeneral();
    const dialog = within(await screen.findByRole("dialog", { name: "工作台设置" }));
    fireEvent.click(dialog.getByRole("checkbox", { name: /章节写作时参考大纲/ }));
    fireEvent.click(dialog.getByRole("button", { name: "保存偏好" }));
    expect(dialog.getByRole("status")).toHaveTextContent("已保存");
    expect(write).toHaveBeenCalledWith({ auto: true });
    expect(localStorage.length).toBe(0);
    first.unmount();

    const second = renderGeneral();
    const reopened = within(await screen.findByRole("dialog", { name: "工作台设置" }));
    expect(reopened.getByRole("checkbox", { name: /章节写作时参考大纲/ })).toBeChecked();
    second.unmount();
  });

  it("reports a desktop bridge write failure and does not announce success", async () => {
    desktopBridge(() => ({ auto: false }), () => false);
    const view = renderGeneral();
    const dialog = within(await screen.findByRole("dialog", { name: "工作台设置" }));
    fireEvent.click(dialog.getByRole("checkbox", { name: /章节写作时参考大纲/ }));
    fireEvent.click(dialog.getByRole("button", { name: "保存偏好" }));
    expect(dialog.getByRole("alert")).toHaveTextContent(/保存失败/);
    expect(dialog.queryByText(/已保存/)).toBeNull();
    expect(dialog.getByRole("checkbox", { name: /章节写作时参考大纲/ })).toBeChecked();
    expect(localStorage.length).toBe(0);
    view.unmount();
  });
});

describe("writing preferences composer regressions", () => {
  afterEach(() => {
    delete window.paperflowWorkbench;
    vi.restoreAllMocks();
    localStorage.clear();
  });

  it("applies a pinned runner, model and effort on the first frame while agent options are pending", async () => {
    const workspaceKey = "D:/论文/固定偏好";
    expect(
      writeWritingPreferences(workspaceKey, {
        auto: false,
        pinned: { runner: "opencode", model: "relay/a/test", effort: "high" },
      }),
    ).toBe(true);
    const onCreateTask = vi.fn().mockResolvedValue(true);
    render(
      <RightInspector
        {...inspectorProps({
          workspaceKey,
          agentOptions: null,
          onCreateTask,
        })}
      />,
    );
    const trigger = screen.getByRole("button", {
      name: /选择智能体与模型，当前 OpenCode relay\/a\/test，强度 High/,
    });
    expect(trigger).toBeInTheDocument();
    expect(trigger).not.toHaveTextContent("Codex");

    const box = screen.getByLabelText("AI 写作指令输入框");
    fireEvent.change(box, { target: { value: "/custom 待加载时提交" } });
    fireEvent.submit(box.closest("form")!);
    await waitFor(() =>
      expect(onCreateTask).toHaveBeenCalledWith(
        expect.objectContaining({
          skill: "custom",
          instruction: "待加载时提交",
          runner: "opencode",
          model: "relay/a/test",
          scope: expect.objectContaining({ effort: "high" }),
        }),
      ),
    );
  });

  it("blocks submitting the stale selection scope after editing clears the editor selection", async () => {
    const workspaceKey = "D:/论文/选区失效";
    const onCreateTask = vi.fn().mockResolvedValue(true);
    const selection = { text: "Body", sectionId: "intro", start: 9, end: 13 };
    const view = render(
      <RightInspector
        {...inspectorProps({
          workspaceKey,
          editorSelection: selection,
          onCreateTask,
        })}
      />,
    );
    expect(screen.getByRole("button", { name: /修改范围：选区 · 4 字/ })).toBeInTheDocument();
    const box = screen.getByLabelText("AI 写作指令输入框");
    fireEvent.change(box, { target: { value: "/custom 改写选中文字" } });

    view.rerender(
      <RightInspector
        {...inspectorProps({
          workspaceKey,
          editorSelection: null,
          onCreateTask,
        })}
      />,
    );
    expect(screen.getByText("选区已失效，请重新选中文字或切换修改范围。")).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "发送写作任务" })).toBeDisabled();
    fireEvent.submit(screen.getByLabelText("AI 写作指令输入框").closest("form")!);
    expect(await screen.findByRole("alert")).toHaveTextContent(/修改目标已失效/);
    expect(onCreateTask).not.toHaveBeenCalled();
  });

  it("keeps composer text, selection scope and extra references after cancelling the send preview", async () => {
    const selection = { text: "Body", sectionId: "intro", start: 9, end: 13 };
    const preview: TaskPreview = {
      preview_sha256: "c".repeat(64),
      runner: "codex",
      receiver: "codex",
      mode: "exec",
      model: "gpt-5",
      target_files: ["manuscript/paper.md"],
      target_section: "intro",
      doc_sha256: "a".repeat(64),
      boundary: "cli_input",
      prompt: "preview prompt",
      selected: { refs: [], figures: [], tables: [] },
      references: [],
      tables: [],
      figures: [],
      automatic: ["前后段落"],
      recommendations: [],
      omitted: [],
      scope: {
        section_id: "intro",
        selection: { start: 9, end: 13, selected_text: "Body", doc_sha256: "a".repeat(64) },
        materials: { include_context: true, context_sources: ["neighbors"] },
      },
      policy: {},
      outline: false,
      selection: [9, 13],
      prior_sections: 0,
      tail_limit: 0,
      terms_limit: 0,
    };
    vi.spyOn(api, "previewTask").mockResolvedValue(preview);
    const onCreateTask = vi.fn();
    const workspaceKey = "D:/论文/预览取消";

    render(
      <ComposerPreviewHarness
        workspaceKey={workspaceKey}
        editorSelection={selection}
        onCreateTask={onCreateTask}
      />,
    );
    const box = screen.getByLabelText("AI 写作指令输入框");
    fireEvent.change(box, { target: { value: "/polish 保留输入与参考" } });

    fireEvent.click(screen.getByRole("button", { name: "本次写作设置" }));
    const extraMenu = screen.getByRole("group", { name: "本次写作设置" });
    const neighbors = within(extraMenu).getByRole("checkbox", { name: "前后段落" });
    fireEvent.click(neighbors);
    expect(neighbors).toBeChecked();
    fireEvent.keyDown(neighbors, { key: "Escape" });

    fireEvent.click(screen.getByRole("button", { name: "添加资料、技能或预览" }));
    fireEvent.click(screen.getByRole("button", { name: "发送预览" }));
    const previewDialog = await screen.findByRole("dialog", { name: "发送前外发资料预览与确认" });
    await waitFor(() =>
      expect(within(previewDialog).getByRole("button", { name: "确认发送" })).toBeEnabled(),
    );
    expect(onCreateTask).toHaveBeenCalledWith(
      expect.objectContaining({
        scope: expect.objectContaining({
          selection: expect.objectContaining({ selected_text: "Body" }),
          materials: expect.objectContaining({
            include_context: true,
            context_sources: ["neighbors"],
          }),
        }),
      }),
    );
    fireEvent.click(within(previewDialog).getByRole("button", { name: "取消" }));
    await waitFor(() =>
      expect(screen.queryByRole("dialog", { name: "发送前外发资料预览与确认" })).toBeNull(),
    );
    expect(screen.getByLabelText("AI 写作指令输入框")).toHaveValue("/polish 保留输入与参考");
    expect(screen.getByRole("button", { name: /修改范围：选区 · 4 字/ })).toBeInTheDocument();
    expect(screen.getByText(/参考 · 前后段落/)).toBeInTheDocument();
  });

  it("keeps Ctrl+M model picker available when a default model is pinned", async () => {
    vi.spyOn(api, "agentModelCatalog").mockResolvedValue({ entries: [] });
    const workspaceKey = "D:/论文/固定快捷键";
    expect(
      writeWritingPreferences(workspaceKey, {
        auto: false,
        pinned: { runner: "opencode", model: "relay/a/test", effort: "high" },
      }),
    ).toBe(true);
    render(<RightInspector {...inspectorProps({ workspaceKey })} />);
    const box = screen.getByLabelText("AI 写作指令输入框");
    fireEvent.keyDown(box.closest("form")!, { key: "m", ctrlKey: true });
    expect(await screen.findByRole("dialog", { name: "智能体和模型" })).toBeInTheDocument();
  });

  it("clears a stale submit error when switching workspaces", async () => {
    const onCreateTask = vi.fn().mockRejectedValue(
      new ApiError("ERR_TASK_FAILED", "旧工作区派发失败", "请重试", 500),
    );
    const view = render(
      <RightInspector
        {...inspectorProps({
          workspaceKey: "D:/论文/工作区A",
          onCreateTask,
        })}
      />,
    );
    const box = screen.getByLabelText("AI 写作指令输入框");
    fireEvent.change(box, { target: { value: "/custom 触发错误" } });
    fireEvent.submit(box.closest("form")!);
    expect(await screen.findByRole("alert")).toHaveTextContent("旧工作区派发失败");

    view.rerender(
      <RightInspector
        {...inspectorProps({
          workspaceKey: "D:/论文/工作区B",
          onCreateTask: vi.fn().mockResolvedValue(true),
        })}
      />,
    );
    await waitFor(() => expect(screen.queryByRole("alert")).toBeNull());
    expect(screen.getByLabelText("AI 写作指令输入框")).toHaveValue("");
  });

  it("clears rebuttal rounds and items from the previous workspace when switching workspaces", async () => {
    const roundA = {
      round_id: "round-a",
      display_name: "第一轮审稿",
      created_at: "2026-01-01T00:00:00Z",
    };
    const roundB = {
      round_id: "round-b",
      display_name: "第二轮审稿",
      created_at: "2026-01-02T00:00:00Z",
    };
    const itemA = {
      item_id: "item-a",
      round_id: "round-a",
      reviewer: "Reviewer",
      order: 1,
      comment: "旧工作区意见",
      reply: "",
      treatment: "explain_only" as const,
      status: "pending" as const,
      anchors: [],
      version: 1,
      created_at: "2026-01-01T00:00:00Z",
      updated_at: "2026-01-01T00:00:00Z",
    };
    const itemB = {
      ...itemA,
      item_id: "item-b",
      round_id: "round-b",
      reviewer: "Reviewer",
      order: 2,
      comment: "新工作区意见",
      version: 2,
      created_at: "2026-01-02T00:00:00Z",
      updated_at: "2026-01-02T00:00:00Z",
    };
    let activeRounds = [roundA];
    const roundsSpy = vi
      .spyOn(api, "rebuttalRounds")
      .mockImplementation(() => Promise.resolve({ rounds: activeRounds }));
    const itemsSpy = vi
      .spyOn(api, "rebuttalItems")
      .mockImplementation((roundId) =>
        Promise.resolve({ items: roundId === "round-b" ? [itemB] : [itemA] }),
      );

    const view = render(
      <RightInspector {...inspectorProps({ workspaceKey: "D:/论文/工作区A" })} />,
    );
    const box = screen.getByLabelText("AI 写作指令输入框");
    fireEvent.change(box, { target: { value: "/rebuttal-draft 回复第一条意见" } });
    const roundSelect = await screen.findByLabelText("选择审稿轮次");
    await waitFor(() =>
      expect(within(roundSelect).getByRole("option", { name: "第一轮审稿" })).toBeInTheDocument(),
    );
    await waitFor(() =>
      expect(
        within(screen.getByLabelText("选择目标审稿条目")).getByRole("option", {
          name: "Reviewer #1 (v1)",
        }),
      ).toBeInTheDocument(),
    );

    activeRounds = [roundB];
    view.rerender(<RightInspector {...inspectorProps({ workspaceKey: "D:/论文/工作区B" })} />);
    await waitFor(() =>
      expect(screen.queryByRole("option", { name: "第一轮审稿" })).toBeNull(),
    );
    expect(screen.queryByRole("option", { name: "Reviewer #1 (v1)" })).toBeNull();
    expect(screen.getByLabelText("AI 写作指令输入框")).toHaveValue("");
    const roundsBeforeSwitch = roundsSpy.mock.calls.length;

    fireEvent.change(screen.getByLabelText("AI 写作指令输入框"), {
      target: { value: "/rebuttal-draft 回复新工作区意见" },
    });
    const nextRoundSelect = await screen.findByLabelText("选择审稿轮次");
    await waitFor(() =>
      expect(
        within(nextRoundSelect).getByRole("option", { name: "第二轮审稿" }),
      ).toBeInTheDocument(),
    );
    await waitFor(() =>
      expect(
        within(screen.getByLabelText("选择目标审稿条目")).getByRole("option", {
          name: "Reviewer #2 (v2)",
        }),
      ).toBeInTheDocument(),
    );
    expect(nextRoundSelect).toBeEnabled();
    expect(roundsSpy.mock.calls.length).toBeGreaterThan(roundsBeforeSwitch);
    expect(itemsSpy).toHaveBeenCalledWith("round-b");
  });
});
