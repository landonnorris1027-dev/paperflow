"use strict";

const assert = require("node:assert/strict");
const crypto = require("node:crypto");
const fs = require("node:fs");
const http = require("node:http");
const os = require("node:os");
const path = require("node:path");
const { execFileSync, spawn } = require("node:child_process");

function loadPlaywright() {
  const candidates = [
    process.env.PLAYWRIGHT_PATH,
    process.cwd(),
    path.resolve(process.cwd(), "web"),
    path.resolve(process.cwd(), "desktop"),
    "D:/DeepSeekHarness/dsh-home/profiles/desktop/node_modules",
  ].filter(Boolean);
  const resolved = require.resolve("playwright", { paths: candidates });
  return require(resolved);
}

const { chromium } = loadPlaywright();
const repoRoot = process.cwd();
const { Backend } = require(path.join(repoRoot, "desktop/dist/backend"));

const evidenceDir = path.resolve(
  process.argv[2] || path.join(repoRoot, "docs/验收/稳定性改进-第3批-证据/Codex"),
);
fs.mkdirSync(evidenceDir, { recursive: true });

const tmpDir = fs.mkdtempSync(path.join(os.tmpdir(), "pf-b3-codex-e2e-"));
const wsMain = path.join(tmpDir, "论文-Batch3-主测试");
const backendLog1 = path.join(tmpDir, "backend1.log");
const backendLog2 = path.join(tmpDir, "backend2.log");

process.env.PAPERFLOW_OFFLINE = "1";

const logLines = [];
function log(...args) {
  const line = `${new Date().toISOString()} ${args.map((a) => (typeof a === "string" ? a : JSON.stringify(a))).join(" ")}`;
  logLines.push(line);
  console.log(line);
}

function sha256File(filePath) {
  return crypto.createHash("sha256").update(fs.readFileSync(filePath)).digest("hex");
}

function runPython(pyCode, envExtra = {}) {
  return execFileSync("uv", ["run", "python", "-c", pyCode], {
    cwd: repoRoot,
    env: { ...process.env, ...envExtra },
    encoding: "utf8",
  });
}

function startLoopbackOpenAI(modelId) {
  const requests = [];
  const server = http.createServer((req, res) => {
    const chunks = [];
    req.on("data", (c) => chunks.push(c));
    req.on("end", () => {
      const rawBody = Buffer.concat(chunks).toString("utf8");
      const entry = { method: req.method, url: req.url, auth: req.headers.authorization || null, body: rawBody };
      requests.push(entry);
      if (req.url === "/v1/models" && req.method === "GET") {
        res.writeHead(200, { "Content-Type": "application/json" });
        res.end(JSON.stringify({ object: "list", data: [{ id: modelId, object: "model" }] }));
        return;
      }
      if (req.url === "/v1/chat/completions" && req.method === "POST") {
        const parsed = JSON.parse(rawBody);
        const promptText = parsed.messages[parsed.messages.length - 1].content;
        let outContent;
        if (promptText.includes("## Selected Text Span")) {
          outContent = "<<<PAPERFLOW_BODY>>>\nOmegaTarget\n<<<END_PAPERFLOW_BODY>>>";
        } else {
          // Return complete full-doc candidate preserving all anchors
          const bodyMatch = promptText.split("````markdown\n")[1];
          const srcMd = bodyMatch ? bodyMatch.split("\n````")[0] : "";
          const polished = (srcMd || promptText)
            .replace("START_E2E_ALPHA", "START_E2E_ALPHA [polished]")
            .replace("END_E2E_GAMMA", "END_E2E_GAMMA [polished]");
          outContent = `<<<PAPERFLOW_BODY>>>\n${polished}\n<<<END_PAPERFLOW_BODY>>>`;
        }
        res.writeHead(200, { "Content-Type": "application/json" });
        res.end(
          JSON.stringify({
            id: "chatcmpl-b3-e2e",
            object: "chat.completion",
            choices: [{ index: 0, message: { role: "assistant", content: outContent }, finish_reason: "stop" }],
          }),
        );
        return;
      }
      res.writeHead(404);
      res.end();
    });
  });
  return new Promise((resolve) => {
    server.listen(0, "127.0.0.1", () => {
      const addr = server.address();
      resolve({
        url: `http://127.0.0.1:${addr.port}/v1`,
        requests,
        close: () => new Promise((r) => server.close(r)),
      });
    });
  });
}

function attachPageGuards(page, tag) {
  const errors = [];
  const allCsp = [];
  page.on("console", (msg) => {
    if (msg.type() === "error") {
      const text = msg.text();

      errors.push(`[${tag}] console.error: ${text}`);
    }
  });
  page.on("pageerror", (err) => errors.push(`[${tag}] pageerror: ${err.message}`));
  return {

    async installCspHook() {
      await page.exposeFunction("recordPolicyFailure", msg => allCsp.push(msg));
      await page.addInitScript(() => {
        window.__pfViolations = [];
        document.addEventListener("securitypolicyviolation", (e) => {
          window.recordPolicyFailure(e.violatedDirective);
          window.__pfViolations.push(`${e.violatedDirective}:${e.blockedURI}`);
        });
      });
    },
    async assertClean() {
      const csp = await page.evaluate(() => window.__pfViolations || []);
      const styleInfo = await page.evaluate(() =>
        Array.from(document.querySelectorAll("[style]")).map((el) => ({
          tag: el.tagName,
          cls: String(el.className || ""),
          style: el.getAttribute("style"),
        })),
      );
      if (styleInfo.length > 0) {
        log(`[${tag}] [style] elements (${styleInfo.length}):`, styleInfo);
      }
      assert.deepEqual(allCsp, []);
      assert.deepEqual(csp, [], `CSP violations on ${tag}: ${JSON.stringify(csp)}`);
      assert.deepEqual(errors, [], `Console/Page errors on ${tag}: ${JSON.stringify(errors)}`);
      return styleInfo;
    },
  };
}

(async () => {
  fs.mkdirSync(wsMain, { recursive: true });
  const initSvc = new Backend(wsMain, repoRoot, backendLog1, true);
  await initSvc.start(AbortSignal.timeout(30000));
  await initSvc.stop(false);

  const filler = "Empirical scientific analysis and benchmark validation paragraph for PaperFlow. ".repeat(18);
  const longDocLf = [
    "<!-- pf:sec=sec-intro -->",
    "# 1. Introduction",
    "",
    "START_E2E_ALPHA opens the study cleanly.",
    "We test Alpha now in section one.",
    "",
    filler,
    "",
    "<!-- pf:sec=sec-method -->",
    "# 2. Method",
    "",
    "MID_E2E_BETA explains the solver formulation.",
    "",
    filler,
    "",
    "<!-- pf:sec=sec-results -->",
    "# 3. Results",
    "",
    "END_E2E_GAMMA summarizes quantitative metrics.",
    "",
  ].join("\n");
  const paperPath = path.join(wsMain, "manuscript", "paper.md");
  fs.mkdirSync(path.dirname(paperPath), { recursive: true });
  fs.writeFileSync(paperPath, longDocLf.replace(/\n/g, "\r\n"), "utf8");
  const initialHash = sha256File(paperPath);

  runPython(
    `from pathlib import Path; from paperflow.worktree import ensure_git_workspace; ensure_git_workspace(Path(${JSON.stringify(wsMain)}))`,
  );

  const openaiSrv = await startLoopbackOpenAI("gpt-b3-e2e");

  // Seed 52 historical tasks across ALL 6 runners + NeedleEarliestE2E + redacted secret in logs
  runPython(`
import json
from contextlib import closing
from pathlib import Path
from paperflow.agents.tasks import TaskManager
from paperflow.core.events import WorkspaceEventBus
ws = Path(${JSON.stringify(wsMain)})
mgr = TaskManager(ws, WorkspaceEventBus(ws))
runners = ["codex", "claude_code", "cursor", "opencode", "antigravity", "openai_compat"]
statuses = ["succeeded", "failed", "aborted"]
with closing(mgr._open_db()) as conn:
    conn.execute("BEGIN IMMEDIATE")
    for i in range(52):
        tid = f"e2ehist{i:04d}" + "0" * 21
        r = runners[i % len(runners)]
        st = statuses[i % len(statuses)]
        ts = f"2026-02-{(i // 24) + 1:02d}T{(i % 24):02d}:00:00Z"
        instr = "NeedleEarliestE2E special earliest query" if i == 0 else f"Seeded task #{i}"
        logs = json.dumps([{"stream": "stdout", "line": f"Log #{i} token sk-1234567890abcdef1234567890", "truncated": False, "timestamp": ts}])
        conn.execute(
            "INSERT INTO agent_tasks (task_id, skill, instruction, runner, model, status, scope_json, ref_keys_json, metric_table_ids_json, logs_json, summary, result_preview, created_at, finished_at) "
            "VALUES (?, 'polish', ?, ?, 'gpt-b3-e2e', ?, '{}', '[]', '[]', ?, ?, ?, ?, ?)",
            (tid, instr, r, st, logs, f"E2E Summary {r} #{i}", f"E2E Result Body #{i} sk-1234567890abcdef1234567890", ts, ts),
        )
    conn.execute("COMMIT")
mgr.shutdown()
`);

  const svc1 = new Backend(wsMain, repoRoot, backendLog1, false);
  let svc2;
  let browser;
  const summary = {
    viewports: [],
    checks: {},
    requestCount: 0,
    initialHash,
  };

  try {
    await svc1.start(AbortSignal.timeout(30000));
    log("svc1 started cleanly at", svc1.origin);

    // Concurrent second instance starts on the SAME workspace (Task 14 live co-existence)
    svc2 = new Backend(wsMain, repoRoot, backendLog2, true);
    await svc2.start(AbortSignal.timeout(30000));
    log("svc2 started cleanly at", svc2.origin);

    browser = await chromium.launch({ channel: "chrome", headless: true });
    const context = await browser.newContext({ viewport: { width: 1440, height: 900 } });
    const page = await context.newPage();
    const guards = attachPageGuards(page, "1440x900");
    await guards.installCspHook();

    await page.goto(svc1.origin, { waitUntil: "domcontentloaded" });
    await page.getByLabel("论文连续正文编辑器").waitFor({ state: "visible", timeout: 20000 });
    summary.viewports.push("1440x900");

    // 1. Check LeftSidebar 任务 tab: multi-instance banner, 6 runners, pagination, earliest search, detail redaction
    await page.getByRole("tab", { name: "任务" }).click();
    await page.getByText(/另有 1 个应用实例正在访问同一论文工作区/).waitFor({ timeout: 10000 });
    summary.checks.multiInstanceBannerVisible = true;

    const runnerSelect = page.getByLabel("按 AI 引擎筛选任务");
    const optionValues = await runnerSelect.locator("option").evaluateAll((opts) => opts.map((o) => o.value));
    for (const expectedRunner of ["codex", "claude_code", "cursor", "opencode", "antigravity", "openai_compat"]) {
      assert(optionValues.includes(expectedRunner), `Missing runner option: ${expectedRunner}`);
    }
    summary.checks.allSixRunnersInFilter = true;

    await page.getByLabel("筛选写作任务").fill("Seeded");
    await page.getByLabel("筛选写作任务").fill("NeedleEarliestE2E");
    await page.getByText("E2E Summary codex #0").waitFor({ timeout: 10000 });
    await page.getByText("E2E Summary codex #0").click();
    await page.getByText("E2E Result Body #0 [redacted]").waitFor({ timeout: 10000 });
    summary.checks.earliestTaskFoundAndRedacted = true;

    // Clear filter and test pagination ("加载更多历史任务")
    await page.getByRole("button", { name: "清除筛选" }).click();
    try {
      await page.getByText(/共 52 条（当前展示 50 条）/).waitFor({ timeout: 10000 });
    } catch (err) {
      const sideText = await page.getByLabel("左侧导航与资源面板").innerText().catch(() => "<no-left-panel>");
      log("DEBUG left panel after clear:", sideText.slice(0, 500));
      throw err;
    }
    await page.screenshot({ path: path.join(evidenceDir, "e2e-1440-tasks.png") });
    await page.getByRole("button", { name: "加载更多历史任务" }).click();
    await page.getByText(/共 52 条（当前展示 52 条）/).waitFor({ timeout: 10000 });
    summary.checks.paginationLoadedAll52 = true;

    // 2. Batch 2 regression: configure OpenAI-compatible & verify 6 engines via Settings UI -> Task 12 Full-doc polish + Diff + Accept + CRLF + Undo
    const inspector = page.getByRole("complementary", { name: "证据溯源与 AI 助手" });
    await page.getByRole("button", { name: "打开设置" }).click();
    const settingsDlg = page.getByRole("dialog", { name: "工作台设置" });
    await settingsDlg.waitFor({ state: "visible", timeout: 10000 });
    await settingsDlg.getByRole("tab", { name: "AI 引擎" }).click();
    const runnerListbox = settingsDlg.getByRole("listbox", { name: "受支持 AI 引擎列表" });
    await runnerListbox.waitFor({ state: "visible", timeout: 10000 });
    assert.equal(await runnerListbox.getByRole("option").count(), 6);
    await settingsDlg.getByLabel("默认 AI 引擎").selectOption("openai_compat");
    await settingsDlg.getByLabel("OpenAI Base URL").fill(openaiSrv.url);
    await settingsDlg.getByRole("radio", { name: "明确不使用密钥" }).click();
    await settingsDlg.getByLabel("OpenAI 模型").fill("gpt-b3-e2e");
    await settingsDlg.getByRole("button", { name: "在线探测可用性" }).click();
    await settingsDlg.getByText(/返回 1 个模型/).waitFor({ timeout: 10000 });
    await settingsDlg.getByRole("button", { name: "保存配置" }).click();
    await settingsDlg.getByText(/已保存至当前论文工作区/).waitFor({ timeout: 10000 });
    summary.checks.batch2SettingsSavedAndProbed = true;
    await page.keyboard.press("Escape");
    await settingsDlg.waitFor({ state: "hidden", timeout: 5000 });

    await page.getByRole("button", { name: "新建对话" }).click();
    await inspector.getByRole("button", { name: "全文", exact: true }).click();
    await inspector.getByLabel("选择 AI 引擎").selectOption("openai_compat");
    await inspector.getByLabel("AI 写作指令输入框").fill("/polish Refine full manuscript carefully");
    await inspector.getByRole("button", { name: "发送写作任务" }).click();

    const previewDialog = page.getByRole("dialog");
    await previewDialog.waitFor({ state: "visible", timeout: 10000 });
    const promptToggle = previewDialog.locator("summary").filter({ hasText: /展开查看完整外发文本/ });
    await promptToggle.waitFor({ state: "visible", timeout: 10000 });
    const modalText = await previewDialog.innerText();
    assert(
      modalText.includes("OpenAI 兼容 API") || modalText.includes("openai_compat") || modalText.includes(openaiSrv.url),
      `Unexpected modal text: ${modalText.slice(0, 300)}`,
    );
    await promptToggle.click();
    const fullPromptText = await previewDialog.innerText();
    assert(fullPromptText.includes("START_E2E_ALPHA"), "Full prompt missing START");
    assert(fullPromptText.includes("MID_E2E_BETA"), "Full prompt missing MID");
    assert(fullPromptText.includes("END_E2E_GAMMA"), "Full prompt missing END");

    await previewDialog.getByRole("button", { name: "确认发送" }).click();
    await previewDialog.waitFor({ state: "hidden", timeout: 10000 });
    const openDiffBtn = inspector.getByRole("button", { name: "进入 Diff 审阅" });
    await openDiffBtn.waitFor({ state: "visible", timeout: 25000 });
    await openDiffBtn.click();
    await page.getByRole("heading", { name: /候选修订批次/ }).waitFor({ timeout: 10000 });
    await page.screenshot({ path: path.join(evidenceDir, "e2e-1440-diff.png") });
    assert(openaiSrv.requests.some((r) => r.body.includes("START_E2E_ALPHA") && r.body.includes("MID_E2E_BETA") && r.body.includes("END_E2E_GAMMA")));
    summary.checks.fullDocOutboundAndDiffReady = true;

    // Accept full-doc Diff & verify CRLF preserved
    const reqLog = [];
    let undoRespInfo = "not-called";
    page.on("request", (req) => {
      if (req.url().includes("/api/")) reqLog.push(`${req.method()} ${new URL(req.url()).pathname}`);
    });
    page.on("response", async (res) => {
      if (res.url().includes("/api/worktrees/undo") || res.url().includes("/api/document")) {
        log("NET RESP:", res.status(), res.url());
      }
      if (res.url().includes("/api/worktrees/undo")) {
        undoRespInfo = `${res.url()} -> ${res.status()} ${await res.text().catch(() => "")}`;
      }
    });
    await page.getByRole("button", { name: "全部采纳" }).click();
    await page.getByText(/暂无待处理的修订或批注/).waitFor({ timeout: 15000 });
    const mergedRaw = fs.readFileSync(paperPath);
    assert(mergedRaw.includes(Buffer.from("\r\n")), "CRLF must be preserved after full-doc Accept");
    assert(
      mergedRaw.includes(Buffer.from("START_E2E_ALPHA [polished]")),
      `Expected polished text in merged paper: ${mergedRaw.toString("utf8").slice(0, 260)}`,
    );
    summary.checks.fullDocAcceptedWithCrlf = true;

    // Undo via 修订历史 -> 安全撤销 -> confirm hash returns cleanly, then re-verify Write canvas
    await page.getByRole("tab", { name: "写作" }).click();
    await page.getByLabel("论文连续正文编辑器").waitFor({ state: "visible" });
    await page.waitForTimeout(300);
    const footerTexts = await page.locator("footer").allInnerTexts();
    const bannerAlerts = await page.locator("[role=alert]").allInnerTexts();
    reqLog.length = 0;
    const histRespPromise = page.waitForResponse((r) => r.url().includes("/api/document/history"));
    await page.getByRole("button", { name: "修订历史", exact: true }).click();
    await histRespPromise;
    const histDialog = page.getByRole("dialog", { name: "文稿提交历史与安全撤销" });
    await histDialog.waitFor({ state: "visible", timeout: 10000 });
    const undoBtn = histDialog.getByRole("button", { name: "安全撤销", exact: true }).first();
    await undoBtn.waitFor({ state: "visible", timeout: 10000 });
    const undoRespPromise = page.waitForResponse((r) => r.url().includes("/api/worktrees/undo"), { timeout: 10000 });
    await undoBtn.click();
    const undoResp = await undoRespPromise;
    assert.equal(undoResp.status(), 200, `Unexpected undo response: ${undoResp.status()} ${await undoResp.text()}`);
    await histDialog.waitFor({ state: "hidden", timeout: 15000 });
    await page.waitForTimeout(400);
    const revertedRaw = fs.readFileSync(paperPath);
    assert(!revertedRaw.includes(Buffer.from("[polished]")), "Undo must revert polished suffix");
    assert(revertedRaw.includes(Buffer.from("\r\n")), "CRLF must survive Undo");
    summary.checks.fullDocUndoVerified = true;

    // 3. Task 13: Create selection task on Alpha -> shift file on disk -> retry via preview modal -> confirm reanchored
    const alphaStart = longDocLf.indexOf("Alpha");
    const alphaEnd = alphaStart + "Alpha".length;
    const reqCtx = context.request;
    const selScope = {
      file_path: "manuscript/paper.md",
      section_id: "sec-intro",
      selection: { start: alphaStart, end: alphaEnd },
    };
    const selPrevRes = await reqCtx.post(`${svc1.origin}/api/tasks/preview`, {
      data: {
        skill: "custom",
        instruction: "Replace target",
        scope: selScope,
        runner: "openai_compat",
      },
    });
    assert.equal(selPrevRes.status(), 200);
    const selPrev = await selPrevRes.json();
    const selTaskRes = await reqCtx.post(`${svc1.origin}/api/tasks`, {
      data: {
        skill: "custom",
        instruction: "Replace target",
        scope: selScope,
        runner: "openai_compat",
        preview_sha256: selPrev.preview_sha256,
      },
    });
    assert.equal(selTaskRes.status(), 202, `selTaskRes=${selTaskRes.status()} ${await selTaskRes.text()}`);
    const selTaskId = (await selTaskRes.json()).task.task_id;
    // Wait terminal
    for (let i = 0; i < 60; i++) {
      const td = await (await reqCtx.get(`${svc1.origin}/api/tasks/${selTaskId}`)).json();
      if (["succeeded", "failed", "aborted"].includes(td.task.status)) break;
      await new Promise((r) => setTimeout(r, 100));
    }
    const rejection=await reqCtx.post(`${svc1.origin}/api/worktrees/${selTaskId}/reject`, { data: { scope: "task" } });
    assert.equal(rejection.status(),200);

    await guards.assertClean();
    await page.reload({ waitUntil: "domcontentloaded" });
    await page.getByLabel("论文连续正文编辑器").waitFor({ state: "visible", timeout: 20000 });
    await page.getByRole("tab", { name: "任务" }).click();
    const rejectedRow=page.getByRole("button").filter({hasText:selTaskId.slice(0,8)}).filter({hasText:"已拒绝"});
    await rejectedRow.click({timeout:10000});
    assert.equal(await rejectedRow.locator("..").getByRole("button",{name:"查看 Diff"}).count(),0);
    await page.getByText(/候选已拒绝（工作区已清理）/).waitFor({timeout:10000});
    await inspector.getByText(/OmegaTarget/).first().waitFor({timeout:10000});
    summary.checks.rejectedHistoryWithoutDiff=true;
    await page.getByLabel("重试使用的 AI 引擎").selectOption("openai_compat");
    const editor = page.getByLabel("论文连续正文编辑器");
    const order = [];
    page.on("request", req => {
      if(req.method()==="PUT" && req.url().includes("/api/document")) order.push("save");
      if(req.url().includes("/api/tasks/preview")) order.push("preview");
    });
    await editor.focus();
    await editor.evaluate(el => {
      const walker=document.createTreeWalker(el,NodeFilter.SHOW_TEXT);
      for(let n; (n=walker.nextNode());) {
        const offset=n.data.indexOf("Alpha now");
        if(offset<0) continue;
        window.getSelection().collapse(n,offset);
        document.dispatchEvent(new Event("selectionchange"));
        return;
      }
      throw Error("Missing Alpha in active editor");
    });
    await page.keyboard.insertText("Bravo and ");
    assert(!fs.readFileSync(paperPath,"utf8").includes("Bravo and Alpha"));
    await page.getByRole("button", { name: "换 Agent 重试" }).click();

    const retryDialog = page.getByRole("dialog");
    await retryDialog.waitFor({ state: "visible", timeout: 10000 });
    await retryDialog.getByText(/已根据原文与上下文自动重新定位选区/).waitFor({ timeout: 10000 });
    assert(fs.readFileSync(paperPath,"utf8").includes("Bravo and Alpha"));
    assert.deepEqual(order.slice(0,2),["save","preview"]);
    summary.checks.dirtySaveBeforeRetry = order.slice(0,2);
    const selectionScope = "选区 (字符 104..109)";
    await retryDialog.getByText(selectionScope, { exact: true }).waitFor();
    const originalScope = await page.getByText(/· 选区 \(字符 \d+\.\.\d+\)/).first().innerText();
    summary.checks.selectionLabels = { originalScope, selectionScope };
    await page.screenshot({ path: path.join(evidenceDir, "e2e-1440-reanchored.png") });
    const beforeRetryCount = openaiSrv.requests.filter((r) => r.url === "/v1/chat/completions").length;
    const retryRespPromise = page.waitForResponse(
      (r) => r.url().includes(`/api/tasks/${selTaskId}/retry`) && r.request().method() === "POST",
      { timeout: 10000 },
    );
    await retryDialog.getByRole("button", { name: "确认发送" }).click();
    const retryHttpResp = await retryRespPromise;
    assert.equal(retryHttpResp.status(), 202, `Retry HTTP ${retryHttpResp.status()} ${await retryHttpResp.text()}`);
    const retriedTaskId = (await retryHttpResp.json()).task.task_id;
    await retryDialog.waitFor({ state: "hidden", timeout: 10000 });
    let retryTerminalStatus = "";
    let retryDetail = null;
    for (let i = 0; i < 120; i++) {
      retryDetail = await (await reqCtx.get(`${svc1.origin}/api/tasks/${retriedTaskId}`)).json();
      retryTerminalStatus = retryDetail.task.status;
      if (["succeeded", "failed", "aborted"].includes(retryTerminalStatus)) break;
      await new Promise((r) => setTimeout(r, 200));
    }
    assert.equal(retryTerminalStatus, "succeeded", `Retried task failed: ${JSON.stringify(retryDetail?.task)}`);
    const curCompletions = openaiSrv.requests.filter((r) => r.url === "/v1/chat/completions");
    assert(curCompletions.length > beforeRetryCount, "Retry must dispatch to OpenAI loopback server");
    const retryCompletion = curCompletions[curCompletions.length - 1];
    const retryPrompt = JSON.parse(retryCompletion.body).messages.slice(-1)[0].content;
    const spanBlock = retryPrompt.split("## Selected Text Span")[1]?.split("\n## ")[0] || "";
    assert(spanBlock.includes("Alpha"), `Retried selection span must contain Alpha: ${spanBlock}`);
    assert(!retryPrompt.includes("Bravo"));
    assert(!spanBlock.includes("Bravo and"), `Retried selection span must NOT contain Bravo and: ${spanBlock}`);
    assert.equal(retryDetail.task.scope.selection.selected_text, "Alpha");
    assert.equal(retryDetail.task.parent_task_id, selTaskId);
    summary.checks.selectionReanchoredInUiAndDispatched = true;

    await guards.assertClean();

    // 4. Narrow viewport 760x550 + keyboard navigation (Tab + Ctrl+J) + graceful svc2 exit keeps svc1 healthy
    await page.setViewportSize({ width: 760, height: 550 });
    summary.viewports.push("760x550");
    const nav=page.getByRole("tablist",{name:"主工作区视图切换"});
    await nav.locator('[aria-selected="true"]').focus();
    await page.keyboard.press("Home");
    await nav.getByRole("tab",{name:"写作",exact:true}).evaluate(el=>{
      if(document.activeElement!==el) throw Error("Home did not focus Write");
    });
    await page.keyboard.press("Tab");
    summary.focusedControl = await page.evaluate(()=>document.activeElement.getAttribute("aria-label"));
    assert.equal(summary.focusedControl,"导师审阅 (Word)");
    const focusedTag = await page.evaluate(() => document.activeElement?.tagName || "");
    assert(focusedTag && focusedTag !== "BODY", "Tab focus must land on an active element");
    summary.checks.keyboardNavAndFocus = true;
    await page.keyboard.press("Shift+Tab");
    assert(await nav.evaluate(el=>el.contains(document.activeElement)));
    await page.keyboard.press("Control+KeyJ");
    await page.waitForTimeout(300);
    await page.screenshot({ path: path.join(evidenceDir, "e2e-760-narrow.png") });
    await guards.assertClean();

    await svc2.stop(true);
    const svc1Health = await (await fetch(`${svc1.origin}/api/health`)).json();
    assert.equal(svc1Health.ok, true);
    summary.checks.svc2GracefulStopKeepsSvc1Healthy = true;

    assert(await page.evaluate(()=>document.documentElement.scrollWidth <= innerWidth));
    summary.browser = browser.version();
    summary.guards = {csp:0,consoleErrors:0,pageErrors:0};
    summary.requests = openaiSrv.requests.filter(r=>r.url==="/v1/chat/completions").map(r=>{
      const p=JSON.parse(r.body).messages.at(-1).content;
      return {sha256:crypto.createHash("sha256").update(p).digest("hex"),chars:p.length,alpha:p.includes("Alpha"),bravo:p.includes("Bravo"),span:p.split("## Selected Text Span")[1]||null};
    });
    summary.requestCount = openaiSrv.requests.length;
    fs.writeFileSync(
      path.join(evidenceDir, "e2e_summary.json"),
      JSON.stringify(summary, null, 2),
      "utf8",
    );
    log("Batch 3 E2E PASSED", summary);
  } finally {
    if (browser) await browser.close();
    if (svc2) await svc2.stop(false).catch(() => {});
    await svc1.stop(false).catch(() => {});
    await openaiSrv.close().catch(() => {});
    fs.writeFileSync(path.join(evidenceDir, "e2e_chrome.log"), logLines.join("\n") + "\n", "utf8");
  }
})();

