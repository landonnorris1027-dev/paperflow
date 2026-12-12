import { cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import App, { type WorkbenchInitialState } from "../App";
import { ApiError, api } from "../api/client";
import type {
  AgentOptionsResponse,
  AuditAnnotation,
  DocumentSnapshot,
  EventCursor,
} from "../api/types";
import { SettingsModal } from "../components/workbench/SettingsModal";
import { SectionAuditEvidence } from "../components/workbench/inspector/SectionAuditEvidence";
import { TypographyProvider } from "../lib/typography";

const CURSOR: EventCursor = {
  workspace_id: "0123456789abcdef",
  server_epoch: "epoch-s1-ui",
  event_id: 10,
};

function renderApp(initialOverride?: WorkbenchInitialState) {
  return render(
    <TypographyProvider>
      <App initialOverride={initialOverride} />
    </TypographyProvider>,
  );
}

function makeDoc(overrides: Partial<DocumentSnapshot> = {}): DocumentSnapshot {
  return {
    ok: true,
    source_mode: "v2_manuscript",
    read_only: false,
    migration_available: false,
    file_path: "manuscript/01.md",
    files: ["manuscript/01.md", "manuscript/02.md"],
    content: "<!-- pf:sec=sec-1 -->\n# Chapter 1\n\nFirst body text.\n",
    doc_sha256: "1".repeat(64),
    head_commit: "a".repeat(40),
    pending_diff_count: 0,
    sections: [
      {
        section_id: "sec-1",
        title: "Chapter 1",
        file_path: "manuscript/01.md",
        level: 1,
        start_line: 1,
        end_line: 4,
      },
      {
        section_id: "sec-2",
        title: "Chapter 2",
        file_path: "manuscript/02.md",
        level: 1,
        start_line: 1,
        end_line: 4,
      },
    ],
    event_cursor: CURSOR,
    ...overrides,
  };
}

function mockBaseWorkspace(agentOpts?: AgentOptionsResponse) {
  vi.spyOn(api, "workspace").mockResolvedValue({
    ok: true,
    name: "Stability Paper",
    path: "D:/tmp/paper",
    initialized: true,
    document_available: true,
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
      path: "manuscript/01.md",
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
  vi.spyOn(api, "wordProposals").mockResolvedValue({ proposals: [] });
  vi.spyOn(api, "doctor").mockResolvedValue({ passed: true, strict: false, checks: [], tools: [] });
  vi.spyOn(api, "metricsTables").mockResolvedValue({
    ok: true,
    tables: [],
    manifest_sha256: null,
    event_cursor: CURSOR,
  });
  vi.spyOn(api, "figures").mockResolvedValue({ ok: true, figures: [], event_cursor: CURSOR });
  vi.spyOn(api, "worktrees").mockResolvedValue({
    ok: true,
    tasks: [],
    pending_counts: {},
    event_cursor: CURSOR,
  });
  vi.spyOn(api, "tasks").mockResolvedValue({
    ok: true,
    tasks: [],
    total: 0,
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
  vi.spyOn(api, "documentOutline").mockResolvedValue({
    ok: true,
    sections: makeDoc().sections,
  });
  vi.spyOn(api, "documentHistory").mockResolvedValue({ ok: true, commits: [] });
  vi.spyOn(api, "rebuttalOptions").mockResolvedValue({
    migrations: [],
    last_diff_job: null,
    last_refresh_job: null,
  });
  vi.spyOn(api, "migrationOptions").mockResolvedValue({
    templates: [],
    papilot_source_bound: false,
    force_confirmation: "FORCE",
    last_job: null,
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
      chunks: 0,
      vectors: 0,
      pages: 0,
      references: 0,
      updated_at: null,
    },
    last_job: null,
  });
  vi.spyOn(api, "agentOptions").mockResolvedValue(
    agentOpts ?? {
      ok: true,
      agents: ["codex"],
      default_runner: "codex",
      default_model: "gpt-5",
      runner_models: { codex: "gpt-5" },
      selection: { runner: "codex", model: "gpt-5", executable: "codex", openai_compat: null },
      runners: [
        {
          runner: "codex",
          label: "Codex CLI",
          kind: "cli",
          available: true,
          executable: "codex",
          models: ["gpt-5"],
          detail: "codex-cli 0.175.0",
        },
        {
          runner: "cursor",
          label: "Cursor CLI",
          kind: "cli",
          available: false,
          executable: null,
          models: [],
          detail: "Cursor Agent unavailable. Grok Build (grok 1.0.106 (f5c6f2a85b5a) [stable]) · D:\\AI\\GrokBuild\\data\\bin\\agent.exe",
        },
        {
          runner: "openai_compat",
          label: "OpenAI 兼容 API",
          kind: "api",
          available: false,
          executable: null,
          models: [],
          detail: "尚未配置兼容接口地址",
        },
      ],
      openai_compat: null,
    },
  );
  vi.spyOn(api, "agentRuntime").mockResolvedValue({
    version: 1,
    timeout_seconds: 300,
    prompt_mode: "stdin",
    output_mode: "stdout",
    delivery_mode: "candidate_draft",
    output_format: "markers",
  });
}

describe("Batch 1 Stability UI Regressions (01-05)", () => {
  beforeEach(() => {
    vi.restoreAllMocks();
    window.localStorage.clear();
    window.sessionStorage.clear();
  });

  afterEach(() => {
    cleanup();
  });

  it("01: shows read-only failure protection without fake path, blocks writes, retries failed chapter, and syncs outline on explicit switch", async () => {
    mockBaseWorkspace();
    let failFirst = true;
    const saveSpy = vi.spyOn(api, "saveDocument").mockResolvedValue({
      ok: true,
      file_path: "manuscript/02.md",
      doc_sha256: "2".repeat(64),
      updated_at: "2026-12-12T10:00:00Z",
      event_cursor: { ...CURSOR, event_id: 11 },
    });
    const docSpy = vi.spyOn(api, "document").mockImplementation(async (filePath) => {
      if (!filePath) {
        return makeDoc({
          file_path: null,
          read_only: true,
          content: "Chapter 1 merged\n\nChapter 2 merged\n",
        });
      }
      if (filePath === "manuscript/01.md" && failFirst) {
        throw new ApiError("ERR_DOC_NOT_FOUND", "Chapter 01 moved", "Check path", 404);
      }
      if (filePath === "manuscript/01.md") {
        return makeDoc({
          file_path: "manuscript/01.md",
          read_only: false,
          content: "<!-- pf:sec=sec-1 -->\n# Chapter 1\n\nRecovered 01.\n",
        });
      }
      return makeDoc({
        file_path: "manuscript/02.md",
        read_only: false,
        doc_sha256: "2".repeat(64),
        content: "<!-- pf:sec=sec-2 -->\n# Chapter 2\n\nSecond chapter body.\n",
      });
    });

    renderApp({ leftOpen: true, leftTab: "outline", rightMode: "collapsed" });

    const alert = await screen.findByRole("alert", { name: "章节读取失败只读保护提示" });
    expect(alert).toHaveTextContent("manuscript/01.md");
    expect(alert).toHaveTextContent("不存在或已被移动");
    expect(screen.queryByText(/manuscript\/paper\.md/)).not.toBeInTheDocument();

    const editor = await screen.findByLabelText("论文连续正文编辑器");
    expect(editor).toHaveAttribute("contenteditable", "false");
    expect(screen.queryByRole("button", { name: "保存" })).not.toBeInTheDocument();
    expect(saveSpy).not.toHaveBeenCalled();

    const sidebarBeforeSwitch = screen.getByRole("complementary", { name: "大纲与资料侧边栏" });
    const sec1RowFail = within(sidebarBeforeSwitch)
      .getByRole("button", { name: /^1\.\s*Chapter 1$/ })
      .closest("div");
    const sec2RowFail = within(sidebarBeforeSwitch)
      .getByRole("button", { name: /^2\.\s*Chapter 2$/ })
      .closest("div");
    expect(sec1RowFail?.className).toContain("bg-error-soft");
    expect(sec2RowFail?.className).not.toContain("bg-accent-soft");

    // Retry loads manuscript/01.md once available
    failFirst = false;
    fireEvent.click(within(alert).getByRole("button", { name: "重新加载" }));
    await waitFor(() => {
      expect(docSpy).toHaveBeenCalledWith("manuscript/01.md");
      expect(editor).toHaveAttribute("contenteditable", "true");
    });

    // Explicitly switch to 02.md and verify outline sync + targeted save
    fireEvent.click(screen.getByRole("button", { name: "02.md" }));
    await waitFor(() => {
      expect(screen.getByText(/Second chapter body/)).toBeInTheDocument();
    });
    const sidebar = screen.getByRole("complementary", { name: "大纲与资料侧边栏" });
    const sec2Row = within(sidebar).getByRole("button", { name: /^2\.\s*Chapter 2$/ }).closest("div");
    expect(sec2Row?.className).toContain("bg-accent-soft");

    fireEvent.click(screen.getByRole("button", { name: "保存" }));
    await waitFor(() => {
      expect(saveSpy).toHaveBeenCalledWith(
        expect.objectContaining({ file_path: "manuscript/02.md" }),
        CURSOR.workspace_id,
      );
    });
  });

  it("02: surfaces recovery drafts across chapters, requires confirm on discard/overwrite, and invalidates stale conflict SHA", async () => {
    mockBaseWorkspace();
    const doc1 = makeDoc({
      file_path: "manuscript/01.md",
      doc_sha256: "1".repeat(64),
      content: "Chapter 1 disk",
    });
    const doc2 = makeDoc({
      file_path: "manuscript/02.md",
      doc_sha256: "2".repeat(64),
      content: "Chapter 2 disk latest",
    });

    // Seed two independent drafts in localStorage (02.md has an older base_sha256 -> conflict on restore!)
    const draft1 = {
      draft_id: "11111111-1111-4111-8111-111111111111",
      workspace_id: CURSOR.workspace_id,
      file_path: "manuscript/01.md",
      base_sha256: "1".repeat(64),
      content: "Chapter 1 draft unsaved",
      saved_at: "2026-12-12T10:00:00Z",
    };
    const draft2 = {
      draft_id: "22222222-2222-4222-8222-222222222222",
      workspace_id: CURSOR.workspace_id,
      file_path: "manuscript/02.md",
      base_sha256: "9".repeat(64),
      content: "Chapter 2 local draft",
      saved_at: "2026-12-12T10:05:00Z",
    };
    localStorage.setItem(`paperflow:draft:v1:${CURSOR.workspace_id}:${draft1.draft_id}`, JSON.stringify(draft1));
    localStorage.setItem(`paperflow:draft:v1:${CURSOR.workspace_id}:${draft2.draft_id}`, JSON.stringify(draft2));

    let currentDoc2Sha = "2".repeat(64);
    vi.spyOn(api, "document").mockImplementation(async (filePath) => {
      if (!filePath) return makeDoc({ file_path: null, read_only: true });
      if (filePath === "manuscript/02.md") {
        return { ...doc2, doc_sha256: currentDoc2Sha };
      }
      return doc1;
    });
    const saveSpy = vi
      .spyOn(api, "saveDocument")
      .mockRejectedValueOnce(new ApiError("ERR_DOC_VERSION_CONFLICT", "conflict", "", 409))
      .mockResolvedValueOnce({
        ok: true,
        file_path: "manuscript/02.md",
        doc_sha256: "4".repeat(64),
        updated_at: "2026-12-12T10:06:00Z",
        event_cursor: { ...CURSOR, event_id: 20 },
      });

    renderApp({ leftOpen: false, rightMode: "collapsed" });

    const recoveryBtn = await screen.findByRole("button", { name: /查看与恢复 \(2\)/ });
    fireEvent.click(recoveryBtn);
    const modal = await screen.findByRole("dialog", { name: "本地未保存草稿恢复" });
    expect(within(modal).getByText("Chapter 1 draft unsaved")).toBeInTheDocument();
    expect(within(modal).getByText("Chapter 2 local draft")).toBeInTheDocument();

    // Discard draft1 requires confirmation
    const draft1Card = within(modal).getByRole("region", { name: "恢复草稿 manuscript/01.md" });
    fireEvent.click(within(draft1Card).getByRole("button", { name: "丢弃" }));
    expect(localStorage.getItem(`paperflow:draft:v1:${CURSOR.workspace_id}:${draft1.draft_id}`)).not.toBeNull();
    fireEvent.click(within(draft1Card).getByRole("button", { name: "确认丢弃" }));
    expect(localStorage.getItem(`paperflow:draft:v1:${CURSOR.workspace_id}:${draft1.draft_id}`)).toBeNull();

    // Cross-file restore of draft2 switches to 02.md first and enters conflict comparison
    const draft2Card = within(modal).getByRole("region", { name: "恢复草稿 manuscript/02.md" });
    fireEvent.click(within(draft2Card).getByRole("button", { name: "切到此章并恢复" }));

    await screen.findByRole("alert", { name: "文稿版本冲突提示" });
    fireEvent.click(screen.getByRole("button", { name: "用当前编辑覆盖 / 对比版本" }));
    const conflictDialog = await screen.findByRole("dialog", { name: /版本冲突对照/ });
    expect(within(conflictDialog).getByText("Chapter 2 local draft")).toBeInTheDocument();
    expect(within(conflictDialog).getByText("Chapter 2 disk latest")).toBeInTheDocument();

    // Secondary confirm -> first overwrite sees another 409 (disk changed again to 3..3) -> resets confirm
    fireEvent.click(within(conflictDialog).getByRole("button", { name: "用当前编辑覆盖" }));
    currentDoc2Sha = "3".repeat(64);
    fireEvent.click(within(conflictDialog).getByRole("button", { name: "确认覆盖磁盘版本" }));

    await waitFor(() => {
      expect(saveSpy).toHaveBeenCalledTimes(1);
      expect(saveSpy).toHaveBeenCalledWith(
        expect.objectContaining({ expected_doc_sha256: "2".repeat(64) }),
        CURSOR.workspace_id,
      );
      expect(within(conflictDialog).getByText(/333333333333/)).toBeInTheDocument();
    });

    // Re-confirm with the newly observed conflictDocSha256 ("3".repeat(64))
    fireEvent.click(within(conflictDialog).getByRole("button", { name: "用当前编辑覆盖" }));
    fireEvent.click(within(conflictDialog).getByRole("button", { name: "确认覆盖磁盘版本" }));
    await waitFor(() => {
      expect(saveSpy).toHaveBeenCalledTimes(2);
      expect(saveSpy).toHaveBeenLastCalledWith(
        expect.objectContaining({ expected_doc_sha256: "3".repeat(64) }),
        CURSOR.workspace_id,
      );
    });
  });

  it("03: displays real Grok Build identity and unavailability reason, and blocks task dispatch and retry to unavailable Cursor", async () => {
    mockBaseWorkspace();
    vi.spyOn(api, "tasks").mockResolvedValue({
      ok: true,
      total: 1,
      event_cursor: CURSOR,
      tasks: [
        {
          task_id: "task-fail-01",
          skill: "draft-section",
          runner: "codex",
          model: "gpt-5",
          status: "failed",
          scope: { file_path: "manuscript/01.md", section_id: "sec-1" },
          instruction: "Try draft",
          ref_keys: [],
          metric_table_ids: [],
          worktree_task_id: null,
          parent_task_id: null,
          error: { error_code: "ERR_TASK_FAILED", message: "Timeout", hint: "" },
          permission_prompt: null,
          created_at: "2026-12-12T10:00:00Z",
          finished_at: "2026-12-12T10:01:00Z",
        },
      ],
    });
    vi.spyOn(api, "document").mockResolvedValue(makeDoc({ files: ["manuscript/01.md"] }));
    const createSpy = vi.spyOn(api, "createTask");
    const probeSpy = vi.spyOn(api, "probeAgent").mockResolvedValue({
      ok: true,
      runner: "cursor",
      available: false,
      executable: null,
      models: [],
      detail: "Cursor Agent unavailable. Grok Build (grok 1.0.106 (f5c6f2a85b5a) [stable]) · D:\\AI\\GrokBuild\\data\\bin\\agent.exe",
    });

    renderApp({ leftOpen: false, rightMode: "dock", rightTab: "ai", settingsOpen: true, settingsTab: "agent" });

    const dialog = await screen.findByRole("dialog", { name: "工作台设置" });
    const runnerSelect = await within(dialog).findByLabelText("默认 AI 引擎");
    fireEvent.change(runnerSelect, { target: { value: "cursor" } });

    expect(within(dialog).getByText(/grok 1\.0\.106/)).toBeInTheDocument();
    expect(within(dialog).getByText(/D:\\AI\\GrokBuild\\data\\bin\\agent\.exe/)).toBeInTheDocument();
    expect(within(dialog).getByText(/本地探测仅核验程序存在与产品身份/)).toBeInTheDocument();

    fireEvent.click(within(dialog).getByRole("button", { name: "在线探测可用性" }));
    await waitFor(() => expect(probeSpy).toHaveBeenCalled());
    // HTTP 200 with available=false must NOT show as available
    expect(within(dialog).queryByText(/探测通过/)).not.toBeInTheDocument();
    expect(within(dialog).getByText(/当前不可用/)).toBeInTheDocument();

    fireEvent.click(within(dialog).getByRole("button", { name: "关闭工作台设置" }));

    // In AiComposer and AiAssistantTab retry, selecting Cursor disables dispatch and explains why
    const inspector = screen.getByRole("complementary", { name: "证据溯源与 AI 助手" });
    fireEvent.change(within(inspector).getByLabelText("重试使用的 AI 引擎"), { target: { value: "cursor" } });
    expect(within(inspector).getByRole("button", { name: "换 Agent 重试" })).toBeDisabled();
    fireEvent.change(within(inspector).getByLabelText("选择 AI 引擎"), { target: { value: "cursor" } });
    expect(within(inspector).getByText(/Cursor CLI 当前不可用，已禁止派发/)).toBeInTheDocument();
    const sendBtn = within(inspector).getByRole("button", { name: "发送写作任务" });
    expect(sendBtn).toBeDisabled();
    fireEvent.submit(sendBtn.closest("form")!);
    expect(createSpy).not.toHaveBeenCalled();
  });

  it("04: clears credential and reuse state when changing base_url, preserves normalized same-service reuse, and sends empty key when keyless", async () => {
    const savedOptions: AgentOptionsResponse = {
      ok: true,
      agents: ["codex"],
      default_runner: "openai_compat",
      default_model: "example",
      runner_models: { openai_compat: "example" },
      selection: {
        runner: "openai_compat",
        model: "example",
        executable: null,
        openai_compat: {
          base_url: "https://one.invalid/v1",
          api_key: "***",
          model: "example",
        },
      },
      runners: [
        { runner: "codex", label: "Codex CLI", kind: "cli", available: true, models: [] },
        { runner: "openai_compat", label: "OpenAI 兼容 API", kind: "api", available: true, models: ["example"] },
      ],
      openai_compat: {
        base_url: "https://one.invalid/v1",
        api_key: "***",
        model: "example",
      },
    };
    vi.spyOn(api, "agentOptions").mockResolvedValue(savedOptions);
    vi.spyOn(api, "agentRuntime").mockResolvedValue({
      version: 1,
      timeout_seconds: 120,
      prompt_mode: "stdin",
      output_mode: "stdout",
      delivery_mode: "candidate_draft",
      output_format: "markers",
    });
    const probeSpy = vi.spyOn(api, "probeAgent").mockResolvedValue({
      ok: true,
      runner: "openai_compat",
      available: true,
      models: ["example"],
      detail: "OK",
    });
    const selectSpy = vi.spyOn(api, "selectAgent").mockResolvedValue({
      ok: true,
      selection: savedOptions.selection,
      default_runner: "openai_compat",
      default_model: "example-2",
    });

    render(<SettingsModal open initialTab="agent" onClose={() => {}} sections={[]} sectionsLoading={false} onSearchResult={() => {}} />);

    const dialog = await screen.findByRole("dialog", { name: "工作台设置" });
    await within(dialog).findByText(/沿用当前地址已保存凭据/);

    // Normalized equivalent URL retains reuse capability with updated model
    const urlInput = within(dialog).getByLabelText("OpenAI Base URL") as HTMLInputElement;
    const modelInput = within(dialog).getByLabelText("OpenAI 模型") as HTMLInputElement;
    fireEvent.change(urlInput, { target: { value: "HTTPS://ONE.invalid:443/v1/" } });
    fireEvent.change(modelInput, { target: { value: "example-2" } });
    fireEvent.click(within(dialog).getByRole("button", { name: "保存配置" }));
    await waitFor(() => {
      expect(selectSpy).toHaveBeenCalledWith(
        expect.objectContaining({
          runner: "openai_compat",
          openai_compat: expect.objectContaining({
            base_url: "HTTPS://ONE.invalid:443/v1/",
            api_key: "***",
            model: "example-2",
          }),
        }),
      );
    });

    // Switching to another service URL clears reuse & input and blocks Probe/Save until confirmed
    fireEvent.change(urlInput, { target: { value: "https://two.invalid/v1" } });
    expect(within(dialog).queryByText(/沿用当前地址已保存凭据/)).not.toBeInTheDocument();
    expect(within(dialog).getByRole("button", { name: "在线探测可用性" })).toBeDisabled();
    expect(within(dialog).getByRole("button", { name: "保存配置" })).toBeDisabled();
    expect(within(dialog).getByText(/服务地址已变化或尚未选择凭据策略/)).toBeInTheDocument();

    // Choosing explicit no-key sends api_key: "" (never "***") and handles mismatch error cleanly
    fireEvent.click(within(dialog).getByLabelText("明确不使用密钥"));
    fireEvent.click(within(dialog).getByRole("button", { name: "在线探测可用性" }));
    await waitFor(() => {
      expect(probeSpy).toHaveBeenCalledWith(
        expect.objectContaining({
          runner: "openai_compat",
          openai_compat: expect.objectContaining({
            base_url: "https://two.invalid/v1",
            api_key: "",
          }),
        }),
      );
    });
    selectSpy.mockRejectedValueOnce(
      new ApiError("ERR_AGENT_CREDENTIAL_MISMATCH", "服务地址变化，请重新输入凭据。", "重新选择策略", 422),
    );
    fireEvent.click(within(dialog).getByRole("button", { name: "保存配置" }));
    await waitFor(() => {
      expect(within(dialog).getByText(/服务地址变化，请重新输入凭据/)).toBeInTheDocument();
      expect(within(dialog).getByRole("button", { name: "在线探测可用性" })).toBeDisabled();
    });
    expect(JSON.stringify(localStorage)).not.toContain("pf-");
  });

  it("05: renders bound, mismatch, ambiguous (no fake link, no null->0), zero-value, and legacy metric annotations accurately", () => {
    const baseMeta = {
      file_path: "manuscript/01.md",
      section_id: "sec-1",
      block_id: "b1",
      doc_sha256: "1".repeat(64),
      evidence_version_key: "m1",
      context_before: "",
      context_after: "",
      char_start: 0,
      char_end: 20,
      fact_fingerprint: "2".repeat(64),
      recheck_recommended: false,
      kind: "metric" as const,
      cite_key: null,
      physical_page: null,
      pdf_sha256: null,
      matched_pdf_excerpt: null,
      match_score: null,
      page_image_url: null,
      page_image_cached: false,
      highlight_boxes: [],
      risk_detail: null,
      created_at: "2026-12-12T10:00:00Z",
      updated_at: "2026-12-12T10:00:00Z",
    };

    const annotations: AuditAnnotation[] = [
      {
        ...baseMeta,
        annotation_id: "a-verified",
        claim_key: "c1",
        target_text: "Alpha mean Accuracy = 92%.",
        status: "verified",
        summary: "指标 Accuracy=92 与已锁定实验记录一致。",
        metric_ref: {
          binding_status: "bound",
          experiment: "Alpha",
          candidate_count: 1,
          table_id: "trial",
          row_id: "row-alpha",
          metric_key: "Accuracy",
          claimed_value: 92,
          claimed_unit: "%",
          claimed_stat_method: "mean",
          table_value: 92,
          table_unit: "%",
          table_stat_method: "mean",
        },
      },
      {
        ...baseMeta,
        annotation_id: "a-mismatch",
        claim_key: "c2",
        target_text: "Beta mean Accuracy = 92%.",
        status: "mismatch",
        summary: "指标 Accuracy 正文数值 92 与实验记录 71 % 不一致。",
        metric_ref: {
          binding_status: "bound",
          experiment: "Beta",
          candidate_count: 1,
          table_id: "trial",
          row_id: "row-beta",
          metric_key: "Accuracy",
          claimed_value: 92,
          claimed_unit: "%",
          claimed_stat_method: "mean",
          table_value: 71,
          table_unit: "%",
          table_stat_method: "mean",
        },
      },
      {
        ...baseMeta,
        annotation_id: "a-ambiguous",
        claim_key: "c3",
        target_text: "Mean Accuracy = 92%.",
        status: "warning",
        summary: "指标 Accuracy 无法唯一定位实验表和对象，请复核。",
        metric_ref: {
          binding_status: "ambiguous",
          experiment: null,
          candidate_count: 2,
          table_id: "?",
          row_id: "?",
          metric_key: "Accuracy",
          claimed_value: 92,
          claimed_unit: "%",
          claimed_stat_method: "",
          table_value: null,
          table_unit: null,
          table_stat_method: null,
        },
      },
      {
        ...baseMeta,
        annotation_id: "a-method-diff",
        claim_key: "c4",
        target_text: "Alpha median Accuracy = 0%.",
        status: "warning",
        summary: "指标 Accuracy 请复核数值关系、单位和统计口径。",
        metric_ref: {
          binding_status: "bound",
          experiment: "Alpha",
          candidate_count: 1,
          table_id: "trial",
          row_id: "row-alpha",
          metric_key: "Accuracy",
          claimed_value: 0,
          claimed_unit: "mg",
          claimed_stat_method: "median",
          table_value: 0,
          table_unit: "%",
          table_stat_method: "mean",
        },
      },
      {
        ...baseMeta,
        annotation_id: "a-legacy",
        claim_key: "c5",
        target_text: "Legacy Accuracy = 88%.",
        status: "verified",
        summary: "Legacy record.",
        metric_ref: {
          table_id: "legacy_tbl",
          row_id: "r0",
          metric_key: "Accuracy",
          claimed_value: 88,
          claimed_unit: "%",
          claimed_stat_method: "",
          table_value: 88,
          table_unit: "%",
          table_stat_method: null,
        },
      },
    ];

    const onTarget = vi.fn();
    render(
      <SectionAuditEvidence
        isV2Doc
        selectedDocSection={makeDoc().sections[0]}
        auditAnnotations={annotations}
        metricsTables={[{ table_id: "trial", name: "Trial Benchmark", row_count: 2 }]}
        assets={[]}
        selectedSection={null}
        selectedIndex={0}
        onChangeEvidenceTarget={onTarget}
        onUsePrompt={() => {}}
        onChangeTab={() => {}}
      />,
    );

    expect(screen.getAllByText(/实验对象：Alpha/).length).toBeGreaterThanOrEqual(2);
    expect(screen.getAllByText(/Trial Benchmark \(trial\)/)).toHaveLength(3);
    expect(screen.getByText(/实验对象：Beta/)).toBeInTheDocument();
    expect(screen.getByText(/需人工复核 · 无法唯一定位实验对象（共 2 个候选）/)).toBeInTheDocument();
    expect(screen.getByText(/单位差异：正文「mg」 vs 来源「%」/)).toBeInTheDocument();
    expect(screen.getByText(/统计口径差异：正文「median」 vs 来源「mean」/)).toBeInTheDocument();
    expect(screen.getByText(/历史记录（兼容）/)).toBeInTheDocument();
    const methodDiffCard = screen.getByText(/Alpha median Accuracy = 0%\./).closest("div.space-y-2")!;
    expect(methodDiffCard).toHaveTextContent("来源记录：0 %");

    // Ambiguous card must NOT have a clickable 查看实验表 button (4 bound/legacy cards -> 4 buttons, not 5)
    expect(screen.getAllByRole("button", { name: "查看实验表" })).toHaveLength(4);
    // Ambiguous card must NOT render null table_value as "0"
    const ambiguousText = screen.getByText(/Mean Accuracy = 92%\./).closest("div.space-y-2")!;
    expect(ambiguousText).toHaveTextContent("未确定");
    expect(ambiguousText).not.toHaveTextContent("来源记录：0");
  });
});
