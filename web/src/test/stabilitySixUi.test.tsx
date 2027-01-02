import { cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";

import App from "../App";
import { ApiError, api } from "../api/client";
import Review from "../Review";
import { SettingsModal } from "../components/workbench/SettingsModal";

const JARGON_REGEX =
  /\bslot\b|槽位|\bE1\b|\bE2\b|\bmanifest\b|ERR_MANIFEST_CHANGED|\bpf doctor\b|\bsqlite-vec\b|\bFastEmbed\b|\bMCP\b/i;

afterEach(() => {
  cleanup();
  vi.restoreAllMocks();
  window.history.replaceState(null, "", "/");
});

function mockEmptyWorkspace() {
  vi.spyOn(api, "workspace").mockResolvedValue({
    ok: true,
    name: "empty",
    path: "D:/empty",
    initialized: false,
    document_available: false,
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
  vi.spyOn(api, "metricsTables").mockResolvedValue({
    ok: true,
    tables: [],
    manifest_sha256: null,
    event_cursor: { workspace_id: "w1", server_epoch: "e1", event_id: 1 },
  });
  vi.spyOn(api, "figures").mockResolvedValue({ ok: true, figures: [] });
  vi.spyOn(api, "document").mockRejectedValue(new ApiError("ERR_DOC_NOT_FOUND", "not found", "", 404));
  vi.spyOn(api, "health").mockResolvedValue({
    ok: true,
    version: "0.1.0",
    workspace: "D:/empty",
    uptime_seconds: 1,
    degraded: false,
    warnings: [],
    mode: "workbench",
  });
}

describe("Batch 6 onboarding, readonly demo diff and build identity UI", () => {
  it("offers new blank paper, Markdown import, open existing and offline demo from an empty workspace", async () => {
    mockEmptyWorkspace();
    const createSpy = vi.spyOn(api, "createBlankPaper").mockResolvedValue({
      ok: true,
      file_path: "manuscript/paper.md",
      files: ["manuscript/paper.md"],
      doc_sha256: "a".repeat(64),
      source_mode: "v2_manuscript",
    });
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
    const panel = await screen.findByRole("region", { name: "开始一篇新论文" });
    expect(within(panel).getByRole("button", { name: "新建空白论文" })).toBeEnabled();
    expect(within(panel).getByRole("button", { name: "导入 Markdown 文件" })).toBeEnabled();
    expect(within(panel).getByRole("button", { name: "打开已有论文" })).toBeEnabled();
    expect(within(panel).getByRole("button", { name: "体验示例论文" })).toBeEnabled();
    expect(within(panel).getByText(/真实工作区也不会自动写入演示数据/)).toBeInTheDocument();
    expect(screen.queryByText(/城市公园可达性/)).not.toBeInTheDocument();
    expect(screen.queryByRole("article", { name: "论文正文画布" })).not.toBeInTheDocument();
    expect(screen.getByText("空工作区 · 未加载文稿")).toBeInTheDocument();
    expect(demoSpy).not.toHaveBeenCalled();
    expect(document.body.textContent ?? "").not.toMatch(JARGON_REGEX);

    const titleInput = within(panel).getByLabelText("论文标题（可选）");
    fireEvent.change(titleInput, { target: { value: "我的第一篇论文" } });
    fireEvent.click(within(panel).getByRole("button", { name: "新建空白论文" }));
    await waitFor(() => expect(createSpy).toHaveBeenCalledWith("我的第一篇论文"));

    fireEvent.click(within(panel).getByRole("button", { name: "体验示例论文" }));
    await waitFor(() => expect(demoSpy).toHaveBeenCalledWith(false));
  });

  it("explains and renders the read-only demo Diff without fake Accept/Undo", async () => {
    vi.spyOn(api, "wordProposals").mockResolvedValue({ proposals: [] });
    vi.spyOn(api, "demoReadonlyDiff").mockResolvedValue({
      ok: true,
      readonly: true,
      mode: "demo_readonly_example",
      task_label: "离线只读示例 · 同步实验表数值",
      explanation: "这是随示例论文附带的只读修改前后对照，不来自真实 Agent 调用或 Git Worktree，也不生成审批记录。",
      unavailable_reason: "当前环境未检测到 Git，无法创建真实 Worktree 候选修订与审批记录。",
      sections: [
        {
          section_id: "results",
          title: "2 Experimental Results",
          file_path: "manuscript/paper.md",
          summary: "同步实验表数值：将 89.5% precision 更新为 94.2% accuracy 并补充 38.6 ms 延迟。",
          before: "Before paragraph with 89.5% precision in our table comparison across BioVeriBench.",
          after: "After paragraph with 94.2% accuracy at 38.6 ms lookup latency.",
          removed: ["89.5% precision in our table comparison"],
          added: ["94.2% accuracy at 38.6 ms lookup latency"],
        },
      ],
    });

    render(<Review demoMode />);
    const panel = await screen.findByRole("region", { name: "只读示例修改前后对照" });
    expect(within(panel).getByText("2 Experimental Results")).toBeInTheDocument();
    expect(within(panel).getByText(/Before paragraph with 89\.5%/)).toBeInTheDocument();
    expect(within(panel).getByText(/After paragraph with 94\.2%/)).toBeInTheDocument();
    expect(within(panel).getByText(/删除：89\.5% precision/)).toBeInTheDocument();
    expect(within(panel).getByText(/新增：94\.2% accuracy/)).toBeInTheDocument();
    const accept = within(panel).getByRole("button", { name: /接受（只读示例不可操作）/ });
    const reject = within(panel).getByRole("button", { name: /拒绝（只读示例不可操作）/ });
    const undo = within(panel).getByRole("button", { name: /撤销（只读示例不可操作）/ });
    expect(accept).toBeDisabled();
    expect(reject).toBeDisabled();
    expect(undo).toBeDisabled();
    expect(within(panel).getByText(/当前环境未检测到 Git/)).toBeInTheDocument();
    expect(document.body.textContent ?? "").not.toMatch(JARGON_REGEX);
  });

  it("shows version, build id, commit and product snapshot in the About settings tab", async () => {
    vi.spyOn(api, "health").mockResolvedValue({
      ok: true,
      version: "0.1.0",
      workspace: "D:/p",
      uptime_seconds: 2,
      degraded: false,
      warnings: [],
      build_id: "b6-20261216-test",
      git_commit: "beb64f16b7c24693f2ec46b068c4d3ca5ed9c7cf",
      git_branch: "feat/v2-m5",
      product_snapshot_sha256: "c".repeat(64),
      product_file_count: 400,
      built_at_utc: "2026-12-16T00:00:00Z",
      identity_source: "bundled",
    });
    render(
      <SettingsModal
        open
        initialTab="about"
        onClose={() => {}}
        sections={[]}
        sectionsLoading={false}
        onSearchResult={() => {}}
      />,
    );
    const dialog = await screen.findByRole("dialog", { name: "工作台设置" });
    const region = await within(dialog).findByRole("region", { name: "关于 PaperFlow 与构建身份" });
    await waitFor(() => expect(within(region).getByText("b6-20261216-test")).toBeInTheDocument());
    expect(within(region).getByText("0.1.0")).toBeInTheDocument();
    expect(within(region).getByText(/beb64f16b7c24693f2ec46b068c4d3ca5ed9c7cf/)).toBeInTheDocument();
    expect(within(region).getByText("c".repeat(64))).toBeInTheDocument();
    expect(within(region).getByText("随安装包固化写入")).toBeInTheDocument();
    expect(region.textContent ?? "").not.toMatch(JARGON_REGEX);
  });
});
