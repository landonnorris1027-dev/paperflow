import { afterEach, describe, expect, it, vi } from "vitest";
import { fireEvent, render, screen, waitFor, within } from "@testing-library/react";

import App from "../App";
import { TaskPreviewModal } from "../components/workbench/TaskPreviewModal";
import { ApiError, api } from "../api/client";
import type {
  AgentOptionsResponse,
  AgentTask,
  EventCursor,
  TaskPreview,
} from "../api/types";
import { APPROVED_RUNNERS } from "../lib/agentConfig";
import { TypographyProvider } from "../lib/typography";

const JARGON_REGEX =
  /\bslot\b|槽位|\bE1\b|\bE2\b|\bmanifest\b|ERR_MANIFEST_CHANGED|\bpf doctor\b|\bsqlite-vec\b|\bFastEmbed\b|\bMCP\b/i;
const EMOJI_REGEX = /[\u{1F300}-\u{1FAFF}]/u;

const CURSOR: EventCursor = {
  workspace_id: "ws-b2",
  server_epoch: "epoch-b2-1",
  event_id: 1,
};

function makeAgentOptions(overrides: Partial<AgentOptionsResponse> = {}): AgentOptionsResponse {
  return {
    ok: true,
    agents: ["grok", "codex", "claude_code", "cursor", "opencode", "antigravity", "openai_compat"],
    default_runner: "codex",
    default_model: "gpt-5",
    runner_models: {
      codex: "gpt-5",
      claude_code: "claude-sonnet-4",
      openai_compat: "gpt-4o-mini",
    },
    selection: {
      agent: "codex",
      runner: "codex",
      model: "gpt-5",
      executable: "codex",
    },
    config: {
      exists: true,
      revision: "rev-initial-1",
      issues: [],
      hint: "",
      backup: null,
    },
    runners: [
      { runner: "grok", label: "Grok CLI", kind: "cli", available: false, models: [] },
      {
        runner: "codex",
        label: "Codex CLI",
        kind: "cli",
        discovered: true,
        identity: "verified",
        available: true,
        launcher: "C:\\Users\\demo\\AppData\\Roaming\\npm\\codex.cmd",
        executable: "C:\\Users\\demo\\AppData\\Roaming\\npm\\node_modules\\@openai\\codex\\bin\\codex.exe",
        version: "0.177.3",
        source: "path",
        configured_path: "codex",
        config_source: "workspace",
        mode: "exec",
        login: "logged_out",
        authorization: "required",
        account_type: null,
        models: ["gpt-5", "gpt-5-mini"],
        model_status: "listed",
        selected_model: "gpt-5",
        model_selection: "listed",
        capabilities: {
          text: "unverified",
          readonly: "ready",
          tools: "unverified",
          image: "supported",
        },
        last_call: null,
        login_methods: ["browser", "device"],
        login_hint: "codex login",
        detail: "Codex CLI 0.177.3 verified",
        cached: false,
      },
      {
        runner: "claude_code",
        label: "Claude Code CLI",
        kind: "cli",
        discovered: true,
        identity: "verified",
        available: true,
        launcher: "C:\\tools\\claude.exe",
        executable: "C:\\tools\\claude.exe",
        version: "2.1.0",
        source: "path",
        configured_path: null,
        config_source: "machine",
        mode: "exec",
        login: "logged_in",
        authorization: "session",
        account_type: "pro",
        models: [],
        model_status: "empty",
        selected_model: null,
        model_selection: "default",
        capabilities: {
          text: "unverified",
          readonly: "ready",
          tools: "unverified",
          image: "unsupported",
        },
        last_call: null,
        login_methods: [],
        login_hint: "claude auth login",
        detail: "Claude Code CLI ready without listed models",
        cached: false,
      },
      {
        runner: "cursor",
        label: "Cursor CLI",
        kind: "cli",
        discovered: true,
        identity: "mismatch",
        available: false,
        launcher: "C:\\Users\\demo\\AppData\\Local\\cursor.cmd",
        executable: "C:\\tools\\grok-build.exe",
        version: "0.9.0",
        source: "path",
        configured_path: null,
        config_source: "auto",
        mode: "exec",
        login: "unknown",
        authorization: "unknown",
        account_type: null,
        models: [],
        model_status: "unknown",
        selected_model: null,
        model_selection: "default",
        capabilities: {
          text: "unavailable",
          readonly: "unavailable",
          tools: "unavailable",
          image: "unavailable",
        },
        last_call: null,
        login_methods: [],
        login_hint: "agent login",
        detail: "Identity mismatch: resolved binary belongs to Grok Build instead of Cursor CLI",
        cached: false,
      },
      {
        runner: "opencode",
        label: "OpenCode",
        kind: "cli",
        discovered: true,
        identity: "verified",
        available: true,
        executable: "C:\\tools\\opencode.exe",
        version: "2.5.1",
        source: "path",
        config_source: "auto",
        mode: "acp",
        login: "unknown",
        authorization: "unknown",
        account_type: null,
        models: ["opencode/model-a", "opencode/model-b"],
        model_status: "listed",
        selected_model: null,
        model_selection: "default",
        capabilities: {
          text: "unverified",
          readonly: "ready",
          tools: "unverified",
          image: "unsupported",
        },
        last_call: null,
        login_methods: [],
        login_hint: "opencode auth login",
        detail: "OpenCode 2.5.1 ACP server",
        cached: true,
      },
      {
        runner: "antigravity",
        label: "Antigravity CLI",
        kind: "cli",
        discovered: false,
        identity: "missing",
        available: false,
        executable: null,
        version: null,
        source: "missing",
        config_source: "auto",
        mode: "acp",
        login: "unknown",
        authorization: "unknown",
        account_type: null,
        models: [],
        model_status: "unknown",
        selected_model: null,
        model_selection: "default",
        capabilities: {
          text: "unavailable",
          readonly: "unavailable",
          tools: "unavailable",
          image: "unavailable",
        },
        last_call: null,
        login_methods: [],
        login_hint: "agy auth login",
        detail: "未检测到 Antigravity 可执行文件",
        cached: false,
      },
      {
        runner: "openai_compat",
        label: "OpenAI 兼容 API",
        kind: "api",
        discovered: true,
        identity: "configured",
        available: true,
        executable: null,
        version: null,
        source: "config",
        config_source: "workspace",
        mode: "http",
        login: "logged_in",
        authorization: "accepted",
        account_type: null,
        models: ["gpt-4o-mini"],
        model_status: "listed",
        selected_model: "gpt-4o-mini",
        model_selection: "listed",
        capabilities: {
          text: "unverified",
          readonly: "readonly",
          tools: "unsupported",
          image: "metadata_only",
        },
        last_call: null,
        login_methods: [],
        login_hint: "",
        detail: "https://api.example.com/v1",
        cached: false,
      },
    ],
    openai_compat: {
      base_url: "https://api.example.com/v1",
      api_key: "***",
      model: "gpt-4o-mini",
      timeout_seconds: 120,
    },
    ...overrides,
  };
}

function mockBaseWorkspace(
  docMarkdown = "<!-- pf:sec=sec-method -->\n## 2. Method\n\nManuscript content for Batch 2 testing.\n",
) {
  vi.spyOn(api, "workspace").mockResolvedValue({
    ok: true,
    name: "Batch 2 Stability Workspace",
    path: "D:/tmp/batch2-论文",
    initialized: true,
    document_available: true,
    database: {
      status: "ok",
      exists: true,
      path: ".paperflow/state.sqlite",
      schema_version: "2",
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
  vi.spyOn(api, "document").mockResolvedValue({
    ok: true,
    source_mode: "v2_manuscript",
    read_only: false,
    migration_available: false,
    file_path: "manuscript/paper.md",
    files: ["manuscript/paper.md"],
    doc_sha256: "d".repeat(64),
    head_commit: "1".repeat(40),
    pending_diff_count: 0,
    content: docMarkdown,
    sections: [
      {
        section_id: "sec-method",
        title: "2. Method",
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
        section_id: "sec-method",
        title: "2. Method",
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
  vi.spyOn(api, "documentHistory").mockResolvedValue({
    ok: true,
    commits: [],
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
  vi.spyOn(api, "wordProposals").mockResolvedValue({ proposals: [] });
  vi.spyOn(api, "references").mockResolvedValue({
    references: [
      {
        cite_key: "private_ref",
        title: "Private Unpublished Draft Study",
        year: 2025,
        page_count: 8,
      },
    ],
  });
  vi.spyOn(api, "metricsTables").mockResolvedValue({
    ok: true,
    tables: [{ table_id: "bench", name: "Benchmark Table", row_count: 23 }],
    manifest_sha256: "b".repeat(64),
    event_cursor: CURSOR,
  });
  vi.spyOn(api, "figures").mockResolvedValue({
    ok: true,
    figures: [
      {
        fig_key: "fig:arch",
        file_path: "figures/arch.png",
        original_filename: "arch.png",
        caption: "System Architecture",
        mime_type: "image/png",
        width: 800,
        height: 400,
        dpi_x: 150,
        dpi_y: 150,
        file_size: 2048,
        gallery_order: 1,
        display_number: 1,
        ai_summary: "Encoder-decoder flow",
        created_at: "2026-12-12T00:00:00Z",
        updated_at: "2026-12-12T00:00:00Z",
      },
    ],
    event_cursor: CURSOR,
  });
  vi.spyOn(api, "doctor").mockResolvedValue({
    passed: true,
    strict: false,
    checks: [{ name: "workspace_init", status: "ok", detail: "initialized" }],
    tools: [
      { name: "git", status: "ok", detail: "git 2.47" },
      { name: "pandoc", status: "missing", detail: "not installed" },
    ],
  });
  vi.spyOn(api, "agentCapabilities").mockResolvedValue({
    checks: [
      { key: "editing", status: "ready", reason: "Writable manuscript/", hint: "" },
      { key: "worktree", status: "ready", reason: "Git repository healthy", hint: "" },
      { key: "literature", status: "empty", reason: "No indexed chunks yet", hint: "Index refs in Settings" },
      { key: "embedding", status: "cache_missing", reason: "Local FastEmbed cache missing", hint: "Download model cache" },
      { key: "word", status: "missing", reason: "Pandoc not found", hint: "Install Pandoc when exporting DOCX" },
      { key: "papilot", status: "missing", reason: "Papilot CLI not found", hint: "Optional LaTeX refinement tool" },
      { key: "codex.discovery", status: "ready", reason: "Found codex.exe", hint: "" },
      { key: "codex.identity", status: "verified", reason: "Codex CLI 0.177.3", hint: "" },
      { key: "codex.login", status: "logged_out", reason: "Not logged in", hint: "Run codex login" },
      { key: "codex.authorization", status: "required", reason: "Login required", hint: "" },
      { key: "codex.models", status: "listed", reason: "2 models", hint: "" },
      { key: "codex.text", status: "unverified", reason: "Not executed yet", hint: "" },
    ],
    runners: makeAgentOptions().runners ?? [],
  });
  vi.spyOn(api, "agentRuntime").mockResolvedValue({
    version: 2,
    timeout_seconds: 120,
    prompt_mode: "stdin",
    output_mode: "stdout",
    delivery_mode: "worktree",
    output_format: "plain_text",
  });
  vi.spyOn(api, "agentConfig").mockResolvedValue({
    exists: true,
    revision: "rev-initial-1",
    issues: [],
    hint: "",
    backup: null,
  });
  vi.spyOn(api, "tasks").mockResolvedValue({
    ok: true,
    tasks: [],
    total: 0,
    event_cursor: CURSOR,
  });
}

afterEach(() => {
  vi.restoreAllMocks();
  window.localStorage.clear();
  window.sessionStorage.clear();
});

describe("Batch 2 Stability UI Regressions (06-11, 23, 26, 27)", () => {
  it("23: latest save wins even when an earlier workbench refresh returns last", async () => {
    mockBaseWorkspace();
    const options = vi.spyOn(api, "agentOptions").mockResolvedValue(makeAgentOptions());
    const select = vi.spyOn(api, "selectAgent").mockResolvedValue({
      ok: true, selection: { runner: "codex", agent: "codex", model: "gpt-5" },
    });
    render(<TypographyProvider>
      <App initialOverride={{ leftOpen: true, rightMode: "dock", rightTab: "ai" }} />
    </TypographyProvider>);
    const open = async () => {
      fireEvent.click(await screen.findByRole("button", { name: "打开设置" }));
      const dialog = await screen.findByRole("dialog", { name: "工作台设置" });
      fireEvent.click(within(dialog).getByRole("tab", { name: "AI 引擎" }));
      await within(dialog).findByLabelText("运行协议模式");
      return within(dialog);
    };
    const first = await open();
    let release!: (value: AgentOptionsResponse) => void;
    const old = new Promise<AgentOptionsResponse>((resolve) => { release = resolve; });
    options.mockImplementationOnce(() => old);
    fireEvent.click(first.getByRole("button", { name: "保存配置" }));
    await waitFor(() => expect(options).toHaveBeenLastCalledWith({ refresh: true }));
    expect(first.queryByText(/已保存至当前论文工作区/)).toBeNull();
    fireEvent.click(first.getByRole("button", { name: "关闭工作台设置" }));
    const second = await open();
    fireEvent.change(second.getByLabelText("默认 AI 引擎"), { target: { value: "claude_code" } });
    const current = makeAgentOptions();
    current.default_runner = "claude_code";
    current.selection = { runner: "claude_code", model: "claude-sonnet-4" };
    options.mockResolvedValue(current);
    fireEvent.click(second.getByRole("button", { name: "保存配置" }));
    await second.findByText(/已保存至当前论文工作区/);
    expect(select).toHaveBeenCalledTimes(2);
    release(makeAgentOptions());
    await old;
    fireEvent.click(second.getByRole("button", { name: "关闭工作台设置" }));
    expect(screen.getByLabelText("选择 AI 引擎")).toHaveValue("claude_code");
  });

  it("23: failed activation never announces success and refresh recovers", async () => {
    mockBaseWorkspace();
    const options = vi.spyOn(api, "agentOptions").mockResolvedValue(makeAgentOptions());
    vi.spyOn(api, "selectAgent").mockResolvedValue({
      ok: true, selection: { runner: "codex", agent: "codex", model: "gpt-5" },
    });
    render(<TypographyProvider>
      <App initialOverride={{ leftOpen: true, rightMode: "dock", rightTab: "ai" }} />
    </TypographyProvider>);
    fireEvent.click(await screen.findByRole("button", { name: "打开设置" }));
    const dialog = within(await screen.findByRole("dialog", { name: "工作台设置" }));
    fireEvent.click(dialog.getByRole("tab", { name: "AI 引擎" }));
    await dialog.findByLabelText("运行协议模式");
    options.mockRejectedValueOnce(new Error("offline"));
    fireEvent.click(dialog.getByRole("button", { name: "保存配置" }));
    await dialog.findByText(/工作台未能刷新/);
    expect(dialog.queryByText(/已保存至当前论文工作区/)).toBeNull();
    const before = options.mock.calls.length;
    fireEvent.click(dialog.getByRole("button", { name: "刷新发现" }));
    await waitFor(() => expect(options.mock.calls.length).toBeGreaterThanOrEqual(before + 2));
    expect(dialog.queryByText(/工作台未能刷新/)).toBeNull();
  });

  it("10: empty filters stay empty and a narrowed form saves only the displayed runner", async () => {
    mockBaseWorkspace();
    const all = makeAgentOptions();
    const single = all.runners!.filter((r) => r.runner === "claude_code");
    vi.spyOn(api, "agentOptions").mockImplementation(async (query) => ({
      ...all, agents: ["codex", "opencode", "antigravity"],
      runners: query?.capability === "image" ? [] : query?.capability === "text" ? single : all.runners,
    }));
    const save = vi.spyOn(api, "selectAgent").mockResolvedValue({ selection: null });
    render(<TypographyProvider>
      <App initialOverride={{ leftOpen: true, rightMode: "dock", rightTab: "ai" }} />
    </TypographyProvider>);
    fireEvent.click(await screen.findByRole("button", { name: "打开设置" }));
    const dialog = within(await screen.findByRole("dialog", { name: "工作台设置" }));
    fireEvent.click(dialog.getByRole("tab", { name: "AI 引擎" }));
    await dialog.findByLabelText("默认 AI 引擎");
    fireEvent.click(dialog.getByRole("button", { name: "图片输入" }));
    await dialog.findByText(/暂无符合条件的可用引擎/);
    expect(dialog.queryByLabelText("默认 AI 引擎")).toBeNull();
    expect(dialog.queryByRole("button", { name: "保存配置" })).toBeNull();
    expect(dialog.queryByText(/本机程序身份已确认/)).toBeNull();
    fireEvent.click(dialog.getByRole("button", { name: "文本生成" }));
    expect(await dialog.findByLabelText("默认 AI 引擎")).toHaveValue("claude_code");
    fireEvent.click(dialog.getByRole("button", { name: "保存配置" }));
    await waitFor(() => expect(save).toHaveBeenCalledWith(expect.objectContaining({runner: "claude_code"})));
    await waitFor(() => expect(dialog.getByRole("button", { name: "全部引擎" })).toBeEnabled());
    fireEvent.click(dialog.getByRole("button", { name: "全部引擎" }));
    const cards = await dialog.findByRole("listbox", { name: "受支持 AI 引擎列表" });
    fireEvent.click(await within(cards).findByRole("option", { name: /OpenAI/ }));
    expect(dialog.getByLabelText("引擎程序身份与状态详情")).not.toHaveTextContent("本机程序身份已确认");
  });

  it("08/23: a pending probe locks both engine selectors until its model has settled", async () => {
    mockBaseWorkspace();
    vi.spyOn(api, "agentOptions").mockResolvedValue(makeAgentOptions());
    let release!: (result: Awaited<ReturnType<typeof api.probeAgent>>) => void;
    vi.spyOn(api, "probeAgent").mockImplementation(() => new Promise(resolve => { release = resolve; }));
    render(<TypographyProvider>
      <App initialOverride={{ leftOpen: true, rightMode: "dock", rightTab: "ai" }} />
    </TypographyProvider>);
    fireEvent.click(await screen.findByRole("button", { name: "打开设置" }));
    const dialog = within(await screen.findByRole("dialog", { name: "工作台设置" }));
    fireEvent.click(dialog.getByRole("tab", { name: "AI 引擎" }));
    const selector = await dialog.findByLabelText("默认 AI 引擎");
    await waitFor(() => expect(selector).toBeEnabled());
    const cards = within(dialog.getByRole("listbox", { name: "受支持 AI 引擎列表" }));
    const next = cards.getByRole("option", { name: /OpenCode/ });
    fireEvent.click(next);
    function modelField() {
      const manual = dialog.queryByRole("button", { name: "手动填写模型" });
      if (manual) fireEvent.click(manual);
      return dialog.getByLabelText("模型名称") as HTMLInputElement;
    }
    const original = (modelField() as HTMLInputElement).value;
    fireEvent.click(cards.getByRole("option", { name: /Codex/ }));
    fireEvent.change(modelField(), { target: { value: "" } });
    fireEvent.click(dialog.getByRole("button", { name: "在线探测可用性" }));
    expect(selector).toBeDisabled();
    expect(next).toBeDisabled();
    fireEvent.click(next);
    expect(selector).toHaveValue("codex");
    release({ ok: true, runner: "codex", available: true, models: ["codex-only"],
      login: "logged_in", authorization: "session", model_status: "listed", detail: "ok" });
    await waitFor(() => expect(next).toBeEnabled());
    expect(modelField()).toHaveValue("codex-only");
    fireEvent.click(next);
    expect(selector).toHaveValue("opencode");
    expect(modelField()).toHaveValue(original);
    expect(dialog.queryByText(/在线探测完成/)).toBeNull();
  });
  it("06/08: separates program identity, login, empty models, unverified inference, Grok conflict, and approved runners", async () => {
    mockBaseWorkspace();
    vi.spyOn(api, "agentOptions").mockResolvedValue(makeAgentOptions());

    const { container } = render(
      <TypographyProvider>
        <App initialOverride={{ leftOpen: true, rightMode: "dock", rightTab: "ai" }} />
      </TypographyProvider>,
    );

    const sidebar = await screen.findByRole("complementary", { name: "大纲与资料侧边栏" });
    await within(sidebar).findByText("引擎待登录授权");

    fireEvent.click(within(sidebar).getByRole("button", { name: "打开设置" }));
    const dialog = await screen.findByRole("dialog", { name: "工作台设置" });
    fireEvent.click(within(dialog).getByRole("tab", { name: "AI 引擎" }));

    const listbox = await within(dialog).findByRole("listbox", { name: "受支持 AI 引擎列表" });
    const options = within(listbox).getAllByRole("option");
    expect(options).toHaveLength(APPROVED_RUNNERS.length);

    // 1. Codex: installed & logged_out, models listed but not authorized
    const details = within(dialog).getByRole("region", { name: "引擎程序身份与状态详情" });
    expect(details).toHaveTextContent("本机程序身份已确认（不代表已登录或调用成功）");
    expect(details).toHaveTextContent("未登录");
    expect(details).toHaveTextContent("需要登录授权");
    expect(details).toHaveTextContent("已获取 2 个模型（仅目录，未验证权限）");
    expect(details).toHaveTextContent("启动脚本入口（不同于最终执行程序）");
    expect(details).toHaveTextContent("codex.cmd");
    expect(details).toHaveTextContent("codex.exe");
    expect(details).toHaveTextContent("尚未实际调用（未验证）");
    expect(details).toHaveTextContent("文本生成：未验证");

    // 2. Claude Code: logged_in with 0 models & unverified inference
    fireEvent.click(within(listbox).getByRole("option", { name: /Claude Code CLI/ }));
    expect(details).toHaveTextContent("已登录");
    expect(details).toHaveTextContent("目录为空 (0 个模型)");
    expect(details).toHaveTextContent("尚未实际调用（未验证）");

    // 3. Cursor hitting Grok Build: explicit conflict & real binary path
    fireEvent.click(within(listbox).getByRole("option", { name: /Cursor CLI/ }));
    expect(details).toHaveTextContent("身份冲突");
    expect(details).toHaveTextContent("grok-build.exe");
    expect(details).toHaveTextContent("Grok Build");

    // Capability filter calls backend capability query
    fireEvent.click(within(dialog).getByRole("button", { name: "只读核验" }));
    await waitFor(() => {
      expect(api.agentOptions).toHaveBeenCalledWith(
        expect.objectContaining({ capability: "readonly" }),
      );
    });

    expect(container.querySelectorAll("[style]").length).toBe(0);
    expect(dialog.textContent ?? "").not.toMatch(JARGON_REGEX);
    expect(document.body.textContent ?? "").not.toMatch(EMOJI_REGEX);
  });

  it("07: gates login behind confirmation, guards double-click, polls device/browser completion & cancel/timeout, prevents stale switch pollution, and shows native login_hint", async () => {
    mockBaseWorkspace();
    vi.spyOn(api, "agentOptions").mockResolvedValue(makeAgentOptions());
    const probeSpy = vi.spyOn(api, "probeAgent").mockResolvedValue({
      ok: true,
      runner: "codex",
      available: true,
      login: "logged_in",
      authorization: "session",
      models: ["gpt-5"],
      model_status: "listed",
      detail: "Online session verified",
    });

    let resolveStart: ((val: Awaited<ReturnType<typeof api.startAgentLogin>>) => void) | null = null;
    const startSpy = vi
      .spyOn(api, "startAgentLogin")
      .mockImplementation(
        () =>
          new Promise((resolve) => {
            resolveStart = resolve;
          }),
      );
    let pollStep = 0;
    const pollSpy = vi.spyOn(api, "agentLogin").mockImplementation(async (attempt) => {
      pollStep += 1;
      if (attempt === "att-browser-1") {
        return {
          state: "completed",
          attempt,
          runner: "codex",
          reused: true,
        };
      }
      if (attempt === "att-device-2") {
        if (pollStep === 1) {
          return {
            state: "waiting",
            attempt,
            runner: "codex",
            user_code: "WXYZ-9876",
            verification_url: "https://auth.openai.com/device",
          };
        }
        return { state: "cancelled", attempt, runner: "codex", reason: "用户取消" };
      }
      return { state: "timeout", attempt, runner: "codex", reason: "授权等待超时" };
    });
    const cancelSpy = vi.spyOn(api, "cancelAgentLogin").mockResolvedValue({
      state: "cancelled",
      attempt: "att-device-2",
      runner: "codex",
    });

    render(
      <TypographyProvider>
        <App initialOverride={{ leftOpen: true, rightMode: "collapsed" }} />
      </TypographyProvider>,
    );

    const sidebar = await screen.findByRole("complementary", { name: "大纲与资料侧边栏" });
    fireEvent.click(within(sidebar).getByRole("button", { name: "打开设置" }));
    const dialog = await screen.findByRole("dialog", { name: "工作台设置" });
    fireEvent.click(within(dialog).getByRole("tab", { name: "AI 引擎" }));

    const authSection = await within(dialog).findByRole("region", { name: "账号授权与探测操作" });

    // Clicking browser login requires confirmation first (does not fire startAgentLogin yet)
    fireEvent.click(within(authSection).getByRole("button", { name: "浏览器授权登录" }));
    expect(startSpy).not.toHaveBeenCalled();
    const confirmBox = within(authSection).getByRole("alertdialog", { name: "确认启动外部授权" });

    // Rapid clicks on confirm start only ONE login attempt
    const confirmBtn = within(confirmBox).getByRole("button", { name: "确认开始授权" });
    fireEvent.click(confirmBtn);
    fireEvent.click(confirmBtn);
    expect(startSpy).toHaveBeenCalledTimes(1);
    expect(startSpy).toHaveBeenCalledWith("browser", true);

    (resolveStart as ((val: Awaited<ReturnType<typeof api.startAgentLogin>>) => void) | null)?.({
      state: "starting",
      attempt: "att-browser-1",
      runner: "codex",
    });
    await waitFor(
      () => {
        expect(pollSpy).toHaveBeenCalledWith("att-browser-1");
        expect(
          within(authSection).getByText(/登录已完成（已复用本机现有会话）/),
        ).toBeInTheDocument();
        expect(probeSpy).toHaveBeenCalledWith(
          expect.objectContaining({ runner: "codex", online: true }),
        );
      },
      { timeout: 3000 },
    );

    // Now test device code + waiting + zero storage persistence + cancel
    pollStep = 0;
    startSpy.mockResolvedValueOnce({
      state: "waiting",
      attempt: "att-device-2",
      runner: "codex",
      user_code: "WXYZ-9876",
      verification_url: "https://auth.openai.com/device",
    });
    fireEvent.click(within(authSection).getByRole("button", { name: "设备码授权登录" }));
    fireEvent.click(within(authSection).getByRole("button", { name: "确认开始授权" }));

    expect(await within(authSection).findByText("WXYZ-9876")).toBeInTheDocument();
    expect(JSON.stringify(window.localStorage)).not.toContain("WXYZ-9876");
    expect(JSON.stringify(window.sessionStorage)).not.toContain("WXYZ-9876");

    fireEvent.click(within(authSection).getByRole("button", { name: "取消登录" }));
    await waitFor(() => {
      expect(cancelSpy).toHaveBeenCalledWith("att-device-2");
      expect(within(authSection).getByText(/已取消登录/)).toBeInTheDocument();
    });

    // Switching to OpenCode (no login_methods) renders native login_hint + recheck
    fireEvent.change(within(dialog).getByLabelText("默认 AI 引擎"), { target: { value: "opencode" } });
    expect(within(authSection).getByText("opencode auth login")).toBeInTheDocument();
    expect(within(authSection).getByRole("button", { name: "重新检测" })).toBeInTheDocument();
  });

  it("08/09/10: edits path, mode, model, machine scope, inherit independently without runner leakage and clears OpenAI secret on URL change", async () => {
    mockBaseWorkspace();
    vi.spyOn(api, "agentOptions").mockResolvedValue(makeAgentOptions());
    const selectSpy = vi.spyOn(api, "selectAgent").mockResolvedValue({
      ok: true,
      selection: {
        agent: "codex",
        runner: "codex",
        model: "gpt-5",
        executable: "D:\\我的工具\\codex.exe",
      },
      default_runner: "codex",
      default_model: "gpt-5",
    });
    const probeSpy = vi.spyOn(api, "probeAgent").mockResolvedValue({
      ok: true,
      runner: "openai_compat",
      available: true,
      models: ["qwen2.5"],
    });

    render(
      <TypographyProvider>
        <App initialOverride={{ leftOpen: true, rightMode: "collapsed" }} />
      </TypographyProvider>,
    );

    const sidebar = await screen.findByRole("complementary", { name: "大纲与资料侧边栏" });
    fireEvent.click(within(sidebar).getByRole("button", { name: "打开设置" }));
    const dialog = await screen.findByRole("dialog", { name: "工作台设置" });
    fireEvent.click(within(dialog).getByRole("tab", { name: "AI 引擎" }));

    // 1. Edit only mode to app_server -> does NOT pass executable, keeps path untouched
    const modeSelect = await within(dialog).findByLabelText("运行协议模式");
    fireEvent.change(modeSelect, { target: { value: "app_server" } });
    fireEvent.click(within(dialog).getByRole("button", { name: "保存配置" }));
    await waitFor(() => {
      expect(selectSpy).toHaveBeenCalledWith(
        expect.objectContaining({
          runner: "codex",
          scope: "workspace",
          mode: "app_server",
        }),
      );
      const lastArg = selectSpy.mock.calls.at(-1)?.[0];
      expect(lastArg && "executable" in lastArg).toBe(false);
    });

    // 2. Edit absolute path with Chinese folder, save, then clear -> executable: null
    const exeInput = within(dialog).getByLabelText("可执行文件路径");
    fireEvent.change(exeInput, { target: { value: "D:\\我的工具\\codex.exe" } });
    fireEvent.click(within(dialog).getByRole("button", { name: "保存配置" }));
    await waitFor(() => {
      expect(selectSpy).toHaveBeenCalledWith(
        expect.objectContaining({
          runner: "codex",
          executable: "D:\\我的工具\\codex.exe",
        }),
      );
    });

    fireEvent.click(within(dialog).getByRole("button", { name: "清除手填路径并恢复自动" }));
    await waitFor(() => {
      expect(selectSpy).toHaveBeenCalledWith(
        expect.objectContaining({
          runner: "codex",
          executable: null,
        }),
      );
    });

    // 3. Switching to Claude Code does NOT carry over Codex's path or gpt-5 model
    fireEvent.change(within(dialog).getByLabelText("默认 AI 引擎"), {
      target: { value: "claude_code" },
    });
    expect((within(dialog).getByLabelText("可执行文件路径") as HTMLInputElement).value).toBe("");
    expect((within(dialog).getByLabelText("模型名称") as HTMLInputElement).value).toBe("claude-sonnet-4");

    // 4. Machine scope allowed for built-in CLI, blocked for openai_compat; inherit clears workspace override
    fireEvent.change(within(dialog).getByLabelText("保存作用域"), { target: { value: "machine" } });
    fireEvent.click(within(dialog).getByRole("button", { name: "保存配置" }));
    await waitFor(() => {
      expect(selectSpy).toHaveBeenCalledWith(
        expect.objectContaining({ runner: "claude_code", scope: "machine", mode: "exec" }),
      );
    });

    fireEvent.change(within(dialog).getByLabelText("默认 AI 引擎"), { target: { value: "codex" } });
    fireEvent.change(within(dialog).getByLabelText("保存作用域"), { target: { value: "workspace" } });
    fireEvent.click(within(dialog).getByRole("button", { name: "撤销当前论文覆盖" }));
    await waitFor(() => {
      expect(selectSpy).toHaveBeenCalledWith(
        expect.objectContaining({ runner: "codex", inherit: true }),
      );
    });

    // 5. OpenAI URL change resets saved "***" reuse and blocks probe/save until explicit choice
    fireEvent.change(within(dialog).getByLabelText("默认 AI 引擎"), {
      target: { value: "openai_compat" },
    });
    expect((within(dialog).getByLabelText("保存作用域") as HTMLSelectElement).disabled).toBe(true);
    fireEvent.change(within(dialog).getByLabelText("OpenAI Base URL"), {
      target: { value: "http://127.0.0.1:11434/v1" },
    });
    expect(within(dialog).getByText(/已清除旧输入与占位状态/)).toBeInTheDocument();
    expect(within(dialog).getByRole("button", { name: "保存配置" })).toBeDisabled();
    expect(probeSpy).not.toHaveBeenCalled();

    fireEvent.click(within(dialog).getByRole("radio", { name: "明确不使用密钥" }));
    expect(within(dialog).getByRole("button", { name: "保存配置" })).toBeEnabled();
    expect(JSON.stringify(window.localStorage)).not.toContain("sk-");
    expect(JSON.stringify(window.sessionStorage)).not.toContain("sk-");
    expect(JSON.stringify(window.localStorage)).not.toContain("api_key");
  });

  it("11: keeps Agent center accessible on corrupted YAML config and requires explicit confirm + handles 409 revision conflict on backup/reset", async () => {
    mockBaseWorkspace();
    vi.spyOn(api, "agentRuntime").mockRejectedValue(
      new ApiError("ERR_AGENT_CONFIG_INVALID", "YAML parse failed", "Reset config", 422),
    );
    const corruptedOpts = makeAgentOptions({
      config: {
        exists: true,
        revision: "rev-corrupt-1",
        issues: ["yaml", "legacy_secret", "cursor:mismatch"],
        hint: "建议先生成当前 Windows 用户加密备份再重建默认配置。",
        backup: null,
      },
    });
    vi.spyOn(api, "agentOptions").mockResolvedValue(corruptedOpts);
    const configSpy = vi
      .spyOn(api, "agentConfig")
      .mockResolvedValueOnce({
        exists: true,
        revision: "rev-corrupt-1",
        issues: ["yaml", "legacy_secret", "cursor:mismatch"],
        hint: "建议先生成当前 Windows 用户加密备份再重建默认配置。",
        backup: null,
      })
      .mockRejectedValueOnce(
        new ApiError("ERR_AGENT_CONFIG_CONFLICT", "Revision mismatch", "Reload", 409),
      )
      .mockResolvedValueOnce({
        exists: true,
        revision: "rev-corrupt-2",
        issues: ["yaml"],
        hint: "Updated revision",
        backup: null,
      })
      .mockResolvedValueOnce({
        exists: true,
        revision: "rev-clean-3",
        issues: [],
        hint: "Reset completed",
        backup: ".paperflow/backups/runtime.20261213.dpapi.bak",
      });

    render(
      <TypographyProvider>
        <App initialOverride={{ leftOpen: true, rightMode: "collapsed" }} />
      </TypographyProvider>,
    );

    const sidebar = await screen.findByRole("complementary", { name: "大纲与资料侧边栏" });
    fireEvent.click(within(sidebar).getByRole("button", { name: "打开设置" }));
    const dialog = await screen.findByRole("dialog", { name: "工作台设置" });
    fireEvent.click(within(dialog).getByRole("tab", { name: "AI 引擎" }));

    const cfgSection = await within(dialog).findByRole("region", { name: "配置文件状态与修复" });
    expect(cfgSection).toHaveTextContent("检测到引擎配置异常（仍可发现其他本机程序）");
    expect(cfgSection).toHaveTextContent("配置文件语法错误（YAML 解析失败）");
    expect(cfgSection).toHaveTextContent("配置文件中存在明文密钥，请迁移或重建");
    // Discovery grid still visible
    expect(within(dialog).getByRole("listbox", { name: "受支持 AI 引擎列表" })).toBeInTheDocument();

    // Never auto-resets on mount
    expect(configSpy).not.toHaveBeenCalledWith(expect.objectContaining({ action: "reset" }));

    // Request reset -> shows DPAPI confirmation first
    fireEvent.click(within(cfgSection).getByRole("button", { name: "加密备份并重建默认配置" }));
    const confirmAlert = within(cfgSection).getByRole("alertdialog", { name: "确认配置备份或重建" });
    expect(confirmAlert).toHaveTextContent("仅限当前 Windows 用户解密的加密备份");

    // 409 conflict triggers validate reload of rev-corrupt-2 instead of silent overwrite
    fireEvent.click(within(confirmAlert).getByRole("button", { name: "确认加密备份并重建" }));
    await waitFor(() => {
      expect(configSpy).toHaveBeenCalledWith({
        action: "reset",
        scope: "workspace",
        revision: "rev-corrupt-1",
        confirmed: true,
      });
      expect(within(cfgSection).getByText("配置检查或恢复失败")).toBeInTheDocument();
      expect(within(cfgSection).getByText(/Revision mismatch/)).toBeInTheDocument();
      expect(configSpy).toHaveBeenCalledWith({
        action: "validate",
        scope: "workspace",
      });
    });

    // Confirm again using refreshed revision rev-corrupt-2
    fireEvent.click(within(cfgSection).getByRole("button", { name: "加密备份并重建默认配置" }));
    fireEvent.click(within(cfgSection).getByRole("button", { name: "确认加密备份并重建" }));
    await waitFor(() => {
      expect(configSpy).toHaveBeenCalledWith({
        action: "reset",
        scope: "workspace",
        revision: "rev-corrupt-2",
        confirmed: true,
      });
      expect(
        within(cfgSection).getByText(/runtime\.20261213\.dpapi\.bak/),
      ).toBeInTheDocument();
    });
  });

  it("23: previews real outbound payload, selects row 21 + column f1, enforces 409 drift re-confirm, routes retry & Rebuttal, and keeps preview out of storage", async () => {
    mockBaseWorkspace();
    vi.spyOn(api, "agentOptions").mockResolvedValue(makeAgentOptions());
    const table23Rows = Array.from({ length: 23 }, (_, idx) => ({
      row_id: idx === 20 ? "row-21-target" : `row-${idx + 1}`,
      values: { model: `M-${idx + 1}`, f1: Number((80 + idx * 0.5).toFixed(2)) },
    }));
    vi.spyOn(api, "metricsTable").mockResolvedValue({
      ok: true,
      table: {
        table_id: "bench",
        name: "Benchmark Table",
        columns: [
          { key: "model", unit: "", stat_method: "categorical" },
          { key: "f1", unit: "%", stat_method: "mean" },
        ],
        rows: table23Rows,
      },
      manifest_sha256: "b".repeat(64),
      projection_pending: false,
      affected_references: [],
    });

    const previewSpy = vi.spyOn(api, "previewTask").mockImplementation(async (body): Promise<TaskPreview> => {
      const mat = body.scope?.materials ?? {};
      const selectedRows = mat.rows?.bench ?? [];
      const selectedCols = mat.columns?.bench ?? ["model", "f1"];
      const rowList =
        selectedRows.length > 0 ? selectedRows : table23Rows.slice(0, 20).map((r) => r.row_id);
      const excludedRefs = new Set(mat.excluded_refs ?? []);
      const excludedFigs = new Set(mat.excluded_figures ?? []);
      const sha =
        selectedRows.includes("row-21-target") && excludedRefs.has("private_ref")
          ? "1".repeat(64)
          : "0".repeat(64);
      const runner = body.runner ?? "codex";
      return {
        preview_sha256: sha,
        runner,
        receiver: runner === "openai_compat" ? "https://api.example.com/v1" : runner,
        identity: runner === "openai_compat" ? "configured" : "verified",
        mode: runner === "openai_compat" ? "http" : "exec",
        model: body.model ?? null,
        target_files: ["manuscript/paper.md"],
        target_section: body.scope?.section_id ?? "sec-method",
        doc_sha256: "d".repeat(64),
        boundary: runner === "openai_compat" ? "http_body" : "cli_input",
        prompt: `TARGET_PROMPT rows=[${rowList.join(",")}] cols=[${selectedCols.join(",")}] ctx=${String(
          mat.include_context ?? true,
        )}`,
        selected: {
          refs: (body.ref_keys ?? []).filter((r) => !excludedRefs.has(r)),
          tables: body.metric_table_ids ?? [],
          figures: (body.scope?.figure_keys ?? []).filter((f) => !excludedFigs.has(f)),
        },
        references: excludedRefs.has("private_ref")
          ? []
          : [{ cite_key: "private_ref", title: "Private Study", year: 2025, page_count: 8 }],
        tables: [
          {
            id: "bench",
            name: "Benchmark Table",
            total: 23,
            rows: rowList,
            columns: selectedCols,
            truncated: selectedRows.length === 0,
          },
        ],
        figures: excludedFigs.has("fig:arch")
          ? []
          : [{ key: "fig:arch", delivery: "metadata_only", content: "Encoder-decoder flow" }],
        automatic: mat.include_context === false ? [] : ["outline", "prior_sections"],
        recommendations: [],
        omitted: selectedRows.length === 0 ? ["bench:truncated(20/23)"] : [],
        scope: body.scope ?? {},
        policy: mat,
        outline: mat.include_context !== false,
        selection: null,
        prior_sections: mat.include_context === false ? 0 : 1,
        tail_limit: 2000,
        terms_limit: 20,
      };
    });

    const createdTask: AgentTask = {
      task_id: "task-b2-1",
      skill: "polish",
      instruction: "润色方法部分",
      runner: "codex",
      model: "gpt-5",
      status: "failed",
      permission_prompt: null,
      scope: {
        file_path: "manuscript/paper.md",
        section_id: "sec-method",
        figure_keys: ["fig:arch"],
        materials: {
          excluded_refs: ["private_ref"],
          excluded_tables: [],
          excluded_figures: ["fig:arch"],
          rows: { bench: ["row-21-target"] },
          columns: { bench: ["f1"] },
          include_context: false,
          include_reviews: false,
        },
      },
      ref_keys: ["private_ref"],
      metric_table_ids: ["bench"],
      worktree_task_id: null,
      parent_task_id: null,
      error: { error_code: "ERR_AGENT_EXIT", message: "Stopped", hint: "Retry" },
      created_at: "2026-12-12T00:00:00Z",
      finished_at: "2026-12-12T00:01:00Z",
    };

    const createSpy = vi
      .spyOn(api, "createTask")
      .mockRejectedValueOnce(
        new ApiError(
          "ERR_TASK_PREVIEW_CHANGED",
          "Outbound payload changed before submission",
          "Review refreshed preview",
          409,
        ),
      )
      .mockResolvedValueOnce({ ok: true, task: createdTask });

    const retrySpy = vi.spyOn(api, "retryTask").mockResolvedValue({
      ok: true,
      task: { ...createdTask, task_id: "task-b2-retry", runner: "openai_compat", model: null },
    });

    vi.spyOn(api, "rebuttalOptions").mockResolvedValue({
      migrations: [],
      last_diff_job: null,
      last_refresh_job: null,
    });
    vi.spyOn(api, "rebuttalRounds").mockResolvedValue({
      rounds: [{ round_id: "round-1", display_name: "Round 1", created_at: "2026-12-12T00:00:00Z" }],
    });
    vi.spyOn(api, "rebuttalRuns").mockResolvedValue({
      runs: [],
      last_diff_job: null,
    });
    vi.spyOn(api, "rebuttalExports").mockResolvedValue({ exports: [] });
    vi.spyOn(api, "rebuttalItemHistory").mockResolvedValue({ history: [] });
    vi.spyOn(api, "rebuttalItems").mockResolvedValue({
      items: [
        {
          item_id: "rev-item-1",
          round_id: "round-1",
          reviewer: "Reviewer #1",
          order: 1,
          comment: "Clarify ablation setting.",
          reply: "",
          treatment: "explain_only",
          status: "pending",
          anchors: [],
          version: 1,
          created_at: "2026-12-12T00:00:00Z",
          updated_at: "2026-12-12T00:00:00Z",
        },
      ],
    });
    vi.spyOn(api, "rebuttalLocations").mockResolvedValue({ locations: [], last_refresh_job: null });

    render(
      <TypographyProvider>
        <App initialOverride={{ leftOpen: true, rightMode: "dock", rightTab: "ai" }} />
      </TypographyProvider>,
    );

    const inspector = await screen.findByRole("complementary", { name: "证据溯源与 AI 助手" });
    fireEvent.click(within(inspector).getByRole("button", { name: "添加资料、技能或预览" }));
    fireEvent.click(within(inspector).getByRole("button", { name: "附加文献或实验表" }));
    const attachMenu = await within(inspector).findByRole("menu", { name: "附加参考资料菜单" });
    fireEvent.click(within(attachMenu).getByText(/@fig:arch/));
    fireEvent.click(within(attachMenu).getByText(/@bench/));
    fireEvent.click(within(attachMenu).getByText(/@private_ref/));
    fireEvent.click(within(inspector).getByRole("button", { name: "关闭技能或资料菜单" }));

    const chatBox = within(inspector).getByLabelText("AI 写作指令输入框");
    fireEvent.change(chatBox, { target: { value: "/polish 润色方法部分" } });
    fireEvent.submit(chatBox.closest("form")!);

    const summary = await screen.findByRole("dialog", { name: "确认本次发送" });
    fireEvent.click(await within(summary).findByRole("button", { name: "发送预览" }));
    const previewDialog = await screen.findByRole("dialog", { name: "发送前外发资料预览与确认" });
    expect(await within(previewDialog).findByText(/仅截取前 20 行（共 23 行）/)).toBeInTheDocument();
    expect(within(previewDialog).getByText(/仅文字元信息 \(metadata_only\)/)).toBeInTheDocument();
    expect(within(previewDialog).getByText(/外发边界（cli_input）/)).toBeInTheDocument();

    // Exclude ref & figure, disable context, select col f1 & row 21
    fireEvent.click(within(previewDialog).getByRole("button", { name: "排除此文献" }));
    fireEvent.click(within(previewDialog).getByRole("button", { name: "排除此图" }));
    const context = within(previewDialog).getByLabelText("附带全文大纲、前文摘要与术语表");
    expect(context).not.toBeChecked();
    fireEvent.click(context);
    expect(context).toBeChecked();
    fireEvent.click(context);
    fireEvent.click(within(previewDialog).getByLabelText("f1"));
    const row21Checkbox = await within(previewDialog).findByLabelText(
      "选择表 bench 第 21 行 row-21-target",
    );
    fireEvent.click(row21Checkbox);

    await waitFor(() => {
      expect(within(previewDialog).getAllByText(/row-21-target/).length).toBeGreaterThan(0);
      expect(
        within(previewDialog).getByText(/TARGET_PROMPT rows=\[row-21-target\] cols=\[f1\] ctx=false/),
      ).toBeInTheDocument();
    });

    // Zero preview prompt persisted in browser storage
    expect(JSON.stringify(window.localStorage)).not.toContain("TARGET_PROMPT");
    expect(JSON.stringify(window.sessionStorage)).not.toContain("TARGET_PROMPT");

    // First send hits 409 ERR_TASK_PREVIEW_CHANGED -> blocks silent send & refreshes preview
    fireEvent.click(within(previewDialog).getByRole("button", { name: "确认发送" }));
    await waitFor(() => {
      expect(within(previewDialog).getByText(/外发内容版本已变化（已阻止自动发送）/)).toBeInTheDocument();
    });

    // User explicitly confirms again -> sends with preview_sha256
    fireEvent.click(within(previewDialog).getByRole("button", { name: "确认发送" }));
    await waitFor(() => {
      expect(createSpy).toHaveBeenLastCalledWith(
        expect.objectContaining({
          skill: "polish",
          preview_sha256: "1".repeat(64),
          scope: expect.objectContaining({
            materials: expect.objectContaining({
              excluded_refs: ["private_ref"],
              excluded_figures: ["fig:arch"],
              rows: { bench: ["row-21-target"] },
              columns: { bench: ["f1"] },
              include_context: false,
            }),
          }),
        }),
      );
      expect(screen.queryByRole("dialog", { name: "发送前外发资料预览与确认" })).not.toBeInTheDocument();
    });

    // Retry with openai_compat: switches model away from codex's gpt-5 and previews http_body boundary
    fireEvent.change(within(inspector).getByLabelText("重试使用的 AI 引擎"), {
      target: { value: "openai_compat" },
    });
    fireEvent.click(within(inspector).getByRole("button", { name: "换 Agent 重试" }));

    const retryDialog = await screen.findByRole("dialog", { name: "重试任务外发资料确认" });
    expect(await within(retryDialog).findByText(/外发边界（http_body）/)).toBeInTheDocument();
    expect(within(retryDialog).getAllByText(/已排除，不会外发/).length).toBe(2);
    fireEvent.click(within(retryDialog).getByRole("button", { name: "确认发送" }));
    await waitFor(() => {
      expect(retrySpy).toHaveBeenCalledWith(
        "task-b2-1",
        expect.objectContaining({
          runner: "openai_compat",
          preview_sha256: "1".repeat(64),
        }),
      );
    });

    // Rebuttal "AI 起草回复" ALSO passes through outbound preview modal (no bypass)
    fireEvent.click(screen.getByRole("tab", { name: /审稿回复/ }));
    const draftReplyBtn = await screen.findByRole("button", { name: "AI 起草回复" });
    fireEvent.click(draftReplyBtn);
    const rebuttalDialog = await screen.findByRole("dialog", { name: "发送前外发资料预览与确认" });
    expect(within(rebuttalDialog).getByLabelText("附带同轮次其他审稿意见")).toBeInTheDocument();
    expect(previewSpy).toHaveBeenCalledWith(
      expect.objectContaining({ skill: "rebuttal-draft", ref_keys: [], metric_table_ids: [] }),
    );
    fireEvent.click(within(rebuttalDialog).getByRole("button", { name: "取消" }));
  });

  it("26/27: isolates editor & materials from pending/failed agentOptions and surfaces non-blocking capability diagnostics", async () => {
    mockBaseWorkspace();
    let rejectOptions: ((reason?: unknown) => void) | null = null;
    const optsSpy = vi
      .spyOn(api, "agentOptions")
      .mockImplementationOnce(
        () =>
          new Promise((_, reject) => {
            rejectOptions = reject;
          }),
      )
      .mockResolvedValue(makeAgentOptions());

    const saveSpy = vi.spyOn(api, "saveDocument").mockResolvedValue({
      ok: true,
      file_path: "manuscript/paper.md",
      doc_sha256: "e".repeat(64),
      updated_at: "2026-12-12T00:05:00Z",
      event_cursor: CURSOR,
    });

    render(
      <TypographyProvider>
        <App initialOverride={{ leftOpen: true, rightMode: "collapsed" }} />
      </TypographyProvider>,
    );

    const sidebar = await screen.findByRole("complementary", { name: "大纲与资料侧边栏" });
    // Editor & materials render independently while agentOptions is still pending
    expect(await screen.findByLabelText("论文连续正文编辑器")).toBeInTheDocument();
    expect(within(sidebar).getByText("引擎发现中…")).toBeInTheDocument();

    // Reject agentOptions -> footer shows agent error without blocking manual save
    (rejectOptions as ((reason?: unknown) => void) | null)?.(
      new ApiError("ERR_AGENT_PROBE", "Agent probe timeout", "Check CLI", 500),
    );
    await waitFor(() => {
      expect(within(sidebar).getByText("引擎状态异常")).toBeInTheDocument();
    });
    const saveBtn = screen.getByRole("button", { name: "保存" });
    expect(saveBtn).toBeInTheDocument();
    expect(saveBtn).toBeEnabled();
    fireEvent.click(saveBtn);
    await waitFor(() => {
      expect(saveSpy).toHaveBeenCalled();
    });

    // Open Agent center via footer error indicator & click "刷新发现" to recover status
    fireEvent.click(within(sidebar).getByRole("button", { name: /引擎状态异常/ }));
    const dialog = await screen.findByRole("dialog", { name: "工作台设置" });
    fireEvent.click(within(dialog).getByRole("button", { name: "刷新发现" }));
    await waitFor(() => {
      expect(optsSpy.mock.calls.length).toBeGreaterThanOrEqual(2);
      expect(within(sidebar).getByText("引擎待登录授权")).toBeInTheDocument();
    });

    // Switch to Diagnostics tab -> verify local capability matrix + optional missing non-blocking + explicit online trigger
    fireEvent.click(within(dialog).getByRole("tab", { name: "环境诊断" }));

    const capRegion = await within(dialog).findByRole("region", { name: "工作区与引擎分项能力诊断" });
    expect(capRegion).toHaveTextContent("仅本地检测（未联网）");
    expect(capRegion).toHaveTextContent("文稿读取与编辑权限");
    expect(capRegion).toHaveTextContent("本地嵌入模型缓存");
    expect(capRegion).toHaveTextContent("缺少本地模型缓存");
    expect(dialog).toHaveTextContent("缺失可选依赖不会阻断正文编辑");

    fireEvent.click(within(dialog).getByRole("button", { name: "深入联网诊断" }));
    await waitFor(() => {
      expect(api.agentCapabilities).toHaveBeenCalledWith({
        runner: undefined,
        online: true,
        refresh: true,
      });
    });

    expect(dialog.textContent ?? "").not.toMatch(JARGON_REGEX);
    expect(document.body.textContent ?? "").not.toMatch(EMOJI_REGEX);
  });

  it.each([false, true])("shows the exact selection and only attached reference details (%s)", async (extra) => {
    const selection = { start: 7, end: 10, selected_text: "𠮷中文" };
    const scope = { section_id: "intro", selection };
    vi.spyOn(api, "previewTask").mockResolvedValue({
      preview_sha256: "b".repeat(64), runner: "codex", receiver: "codex", mode: "exec", model: null,
      target_files: ["manuscript/paper.md"], target_section: "intro", doc_sha256: "d".repeat(64),
      boundary: "cli_input", prompt: "test", selected: { refs: [], figures: [], tables: [] },
      references: [], tables: [], figures: [], automatic: extra ? ["前后段落"] : [],
      recommendations: [], omitted: [], scope, policy: {}, outline: false,
      selection: [7, 10], prior_sections: 0, tail_limit: 0, terms_limit: 0,
    });
    const opts = makeAgentOptions();
    render(<TaskPreviewModal session={{ compact: true, mode: "create",
      input: { skill: "polish", scope, runner: "codex" }, onCompleted: vi.fn() }}
      runnerOptions={opts.runners ?? []} agentOptions={opts} onClose={vi.fn()} />);
    const dialog = await screen.findByRole("dialog", { name: "确认本次发送" });
    await waitFor(() => expect(dialog).toHaveTextContent(/选中文字.*3 字/));
    expect(dialog).toHaveTextContent("𠮷中文");
    expect(dialog).not.toHaveTextContent("只读参考");
    if (extra) {
      expect(dialog).toHaveTextContent("前后段落");
      expect(dialog).toHaveTextContent("仅供 AI 参考");
    } else {
      expect(dialog).not.toHaveTextContent("参考资料");
    }
  });

  it("keeps one compact scope control and clears temporary context without changing the draft", async () => {
    mockBaseWorkspace();
    vi.spyOn(api, "agentOptions").mockResolvedValue(makeAgentOptions());
    render(<TypographyProvider>
      <App initialOverride={{ leftOpen: true, rightMode: "dock", rightTab: "ai" }} />
    </TypographyProvider>);
    const panel = within(await screen.findByRole("complementary", { name: "证据溯源与 AI 助手" }));
    const box = await panel.findByLabelText("AI 写作指令输入框");
    const click = (name: string) => fireEvent.click(panel.getByRole("button", { name }));
    fireEvent.change(box, { target: { value: "调整语气" } });
    expect(panel.queryByText("发送预览")).toBeNull();
    click("本次写作设置");
    fireEvent.click(panel.getByRole("checkbox", { name: "大纲、前文与术语" }));
    fireEvent.keyDown(panel.getByRole("checkbox", { name: "大纲、前文与术语" }), { key: "Escape" });
    expect(panel.getByText(/参考 · 大纲/)).toBeVisible();
    click("修改范围：当前章节");
    click("全文");
    expect(panel.queryByText(/参考 · 大纲/)).toBeNull();
    expect(box).toHaveValue("调整语气");
    click("新建对话");
    expect(panel.getByRole("button", { name: "修改范围：当前章节" })).toBeVisible();
    click("本次写作设置");
    expect(panel.queryByRole("button", { name: "常规设置" })).toBeNull();
    click("本次写作设置");
    fireEvent.click(screen.getByRole("button", { name: "打开设置" }));
    const settings = within(await screen.findByRole("dialog", { name: "工作台设置" }));
    fireEvent.click(settings.getByRole("tab", { name: "常规设置" }));
    await waitFor(() => expect(settings.getByRole("tab", { name: "常规设置" })).toHaveAttribute("aria-selected", "true"));
    fireEvent.click(settings.getByRole("checkbox", { name: /章节写作时参考大纲/ }));
    fireEvent.click(settings.getByRole("button", { name: "保存偏好" }));
    expect(settings.getByRole("status")).toHaveTextContent("已保存");
    expect(panel.queryByText(/参考 · 大纲/)).toBeNull();
    fireEvent.click(settings.getByRole("button", { name: /关闭/ }));
    click("新建对话");
    expect(panel.getByText(/参考 · 大纲/)).toBeVisible();
  });

  it("auth confirmation: modal 409 drift then cancel clears shared approval and requires manual reconfirm", async () => {
    mockBaseWorkspace();
    vi.spyOn(api, "agentOptions").mockResolvedValue(makeAgentOptions());
    vi.spyOn(api, "previewTask").mockImplementation(async (body): Promise<TaskPreview> => ({
      preview_sha256: "a".repeat(64),
      runner: body.runner ?? "codex",
      receiver: "codex",
      receiver_revision: "rev-stable-1",
      identity: "verified",
      mode: "exec",
      model: body.model ?? "gpt-5",
      target_files: ["manuscript/paper.md"],
      target_section: "sec-method",
      doc_sha256: "d".repeat(64),
      boundary: "cli_input",
      prompt: "Compact preview prompt",
      selected: { refs: [], tables: [], figures: [] },
      references: [],
      tables: [],
      figures: [],
      automatic: [],
      recommendations: [],
      omitted: [],
      scope: body.scope ?? {},
      policy: body.scope?.materials ?? {},
      outline: false,
      selection: null,
      prior_sections: 0,
      tail_limit: 0,
      terms_limit: 0,
    }));
    const makeTask = (id: string): AgentTask => ({
      task_id: id,
      skill: "polish",
      instruction: "polish",
      runner: "codex",
      model: "gpt-5",
      status: "succeeded",
      permission_prompt: null,
      scope: { section_id: "sec-method" },
      ref_keys: [],
      metric_table_ids: [],
      worktree_task_id: null,
      parent_task_id: null,
      error: null,
      created_at: "2026-12-19T00:00:00Z",
      finished_at: "2026-12-19T00:00:01Z",
    });
    let calls = 0;
    const createSpy = vi.spyOn(api, "createTask").mockImplementation(async () => {
      calls += 1;
      if (calls === 2) {
        throw new ApiError(
          "ERR_TASK_PREVIEW_CHANGED",
          "Outbound payload changed before submission",
          "Review refreshed preview",
          409,
        );
      }
      return { ok: true, task: makeTask(`task-auth-${calls}`) };
    });

    render(
      <TypographyProvider>
        <App initialOverride={{ leftOpen: true, rightMode: "dock", rightTab: "ai" }} />
      </TypographyProvider>,
    );
    const inspector = await screen.findByRole("complementary", { name: "证据溯源与 AI 助手" });
    const chatBox = await within(inspector).findByLabelText("AI 写作指令输入框");
    fireEvent.change(chatBox, { target: { value: "/polish first approved send" } });
    fireEvent.submit(chatBox.closest("form")!);
    const firstDialog = await screen.findByRole("dialog", { name: "确认本次发送" });
    await waitFor(() =>
      expect(within(firstDialog).getByRole("button", { name: "确认发送" })).toBeEnabled(),
    );
    fireEvent.click(within(firstDialog).getByRole("button", { name: "确认发送" }));
    await waitFor(() => expect(createSpy).toHaveBeenCalledTimes(1));
    await waitFor(() =>
      expect(screen.queryByRole("dialog", { name: "确认本次发送" })).not.toBeInTheDocument(),
    );

    // Actively inspect the full outbound content, then hit 409 drift and cancel.
    fireEvent.change(chatBox, { target: { value: "/polish inspect outbound content" } });
    fireEvent.click(within(inspector).getByRole("button", { name: "添加资料、技能或预览" }));
    fireEvent.click(within(inspector).getByRole("button", { name: "发送预览" }));
    const fullDialog = await screen.findByRole("dialog", { name: "发送前外发资料预览与确认" });
    await waitFor(() =>
      expect(within(fullDialog).getByRole("button", { name: "确认发送" })).toBeEnabled(),
    );
    fireEvent.click(within(fullDialog).getByRole("button", { name: "确认发送" }));
    await within(fullDialog).findByText(/外发内容版本已变化（已阻止自动发送）/);
    await waitFor(() => expect(createSpy).toHaveBeenCalledTimes(2));
    fireEvent.click(within(fullDialog).getByRole("button", { name: "取消" }));
    await waitFor(() =>
      expect(screen.queryByRole("dialog", { name: "发送前外发资料预览与确认" })).not.toBeInTheDocument(),
    );

    // Same-scope ordinary send must NOT auto-create a task now; manual confirm needed.
    fireEvent.change(chatBox, { target: { value: "/polish send again after cancel" } });
    fireEvent.submit(chatBox.closest("form")!);
    const reconfirm = await screen.findByRole("dialog", { name: "确认本次发送" });
    expect(createSpy).toHaveBeenCalledTimes(2);
    await waitFor(() =>
      expect(within(reconfirm).getByRole("button", { name: "确认发送" })).toBeEnabled(),
    );
    fireEvent.click(within(reconfirm).getByRole("button", { name: "确认发送" }));
    await waitFor(() => expect(createSpy).toHaveBeenCalledTimes(3));
    expect(createSpy).toHaveBeenLastCalledWith(
      expect.objectContaining({ skill: "polish", preview_sha256: "a".repeat(64) }),
    );
    await waitFor(() =>
      expect(screen.queryByRole("dialog", { name: "确认本次发送" })).not.toBeInTheDocument(),
    );

    // A successful manual reconfirm restores same-session auto-send for the same boundary.
    fireEvent.change(chatBox, { target: { value: "/polish follow-up ordinary send" } });
    fireEvent.submit(chatBox.closest("form")!);
    await waitFor(() => expect(createSpy).toHaveBeenCalledTimes(4));
  });

  it("receiver preview: brief confirmation shows safe openai_compat endpoint and distinguishes same-model address changes", async () => {
    mockBaseWorkspace();
    const options = makeAgentOptions();
    options.default_runner = "openai_compat";
    options.default_model = "gpt-4o-mini";
    options.selection = {
      agent: "codex",
      runner: "openai_compat",
      model: "gpt-4o-mini",
      executable: null,
    };
    options.runner_models = { ...options.runner_models, openai_compat: "gpt-4o-mini" };
    vi.spyOn(api, "agentOptions").mockResolvedValue(options);
    let current = {
      receiver: "https://one.example/v1/chat/completions",
      revision: "rev-one",
    };
    vi.spyOn(api, "previewTask").mockImplementation(async (body): Promise<TaskPreview> => ({
      preview_sha256: "b".repeat(64),
      runner: "openai_compat",
      receiver: current.receiver,
      receiver_revision: current.revision,
      identity: "configured",
      mode: "http",
      model: body.model ?? "gpt-4o-mini",
      target_files: ["manuscript/paper.md"],
      target_section: "sec-method",
      doc_sha256: "d".repeat(64),
      boundary: "http_body",
      prompt: "Compat preview prompt",
      selected: { refs: [], tables: [], figures: [] },
      references: [],
      tables: [],
      figures: [],
      automatic: [],
      recommendations: [],
      omitted: [],
      scope: body.scope ?? {},
      policy: body.scope?.materials ?? {},
      outline: false,
      selection: null,
      prior_sections: 0,
      tail_limit: 0,
      terms_limit: 0,
    }));
    const created: AgentTask = {
      task_id: "task-compat-1",
      skill: "polish",
      instruction: "polish",
      runner: "openai_compat",
      model: "gpt-4o-mini",
      status: "succeeded",
      permission_prompt: null,
      scope: { section_id: "sec-method" },
      ref_keys: [],
      metric_table_ids: [],
      worktree_task_id: null,
      parent_task_id: null,
      error: null,
      created_at: "2026-12-19T00:00:00Z",
      finished_at: "2026-12-19T00:00:01Z",
    };
    const createSpy = vi.spyOn(api, "createTask").mockResolvedValue({ ok: true, task: created });

    render(
      <TypographyProvider>
        <App initialOverride={{ leftOpen: true, rightMode: "dock", rightTab: "ai" }} />
      </TypographyProvider>,
    );
    const inspector = await screen.findByRole("complementary", { name: "证据溯源与 AI 助手" });
    const chatBox = await within(inspector).findByLabelText("AI 写作指令输入框");
    fireEvent.change(chatBox, { target: { value: "/polish check endpoint one" } });
    fireEvent.submit(chatBox.closest("form")!);
    const first = await screen.findByRole("dialog", { name: "确认本次发送" });
    await waitFor(() =>
      expect(within(first).getByRole("button", { name: "确认发送" })).toBeEnabled(),
    );
    expect(within(first).getByText("https://one.example/v1/chat/completions")).toBeInTheDocument();
    expect(within(first).getByText(/gpt-4o-mini/)).toBeInTheDocument();
    fireEvent.click(within(first).getByRole("button", { name: "确认发送" }));
    await waitFor(() => expect(createSpy).toHaveBeenCalledTimes(1));
    await waitFor(() =>
      expect(screen.queryByRole("dialog", { name: "确认本次发送" })).not.toBeInTheDocument(),
    );

    // Same model, different address (with synthetic credentials/query/fragment) must require
    // re-confirmation and display only the safe identifiable receiver endpoint.
    current = {
      receiver: "https://demo-user:demo-password-123@two.example:9443/v1/chat/completions?api_key=demo-token-456",
      revision: "rev-two",
    };
    fireEvent.change(chatBox, { target: { value: "/polish check endpoint two" } });
    fireEvent.submit(chatBox.closest("form")!);
    const second = await screen.findByRole("dialog", { name: "确认本次发送" });
    await waitFor(() =>
      expect(within(second).getByRole("button", { name: "确认发送" })).toBeEnabled(),
    );
    expect(createSpy).toHaveBeenCalledTimes(1);
    expect(within(second).getByText("https://two.example:9443/v1/chat/completions")).toBeInTheDocument();
    expect(within(second).getByText(/gpt-4o-mini/)).toBeInTheDocument();
    const secondText = second.textContent ?? "";
    expect(secondText).not.toContain("demo-user");
    expect(secondText).not.toContain("demo-password-123");
    expect(secondText).not.toContain("api_key");
    expect(secondText).not.toContain("demo-token-456");
    fireEvent.click(within(second).getByRole("button", { name: "确认发送" }));
    await waitFor(() => expect(createSpy).toHaveBeenCalledTimes(2));
  });
});
