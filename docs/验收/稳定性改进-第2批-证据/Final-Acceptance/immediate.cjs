"use strict";

const assert = require("node:assert/strict");
const fs = require("node:fs");
const http = require("node:http");
const os = require("node:os");
const path = require("node:path");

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
  process.argv[2] || path.join(repoRoot, "docs/验收/稳定性改进-第2批-证据/Gemini"),
);
fs.mkdirSync(evidenceDir, { recursive: true });

const tmpDir = fs.mkdtempSync(path.join(os.tmpdir(), "pf-b2-gemini-e2e-"));
const wsMain = path.join(tmpDir, "论文-Batch2-主测试");
const wsCorrupt = path.join(tmpDir, "论文-Batch2-损坏恢复");
const backendLog = path.join(tmpDir, "backend.log");

process.env.PAPERFLOW_OFFLINE = "1";

const logLines = [];
function log(...args) {
  const line = `${new Date().toISOString()} ${args.map((a) => (typeof a === "string" ? a : JSON.stringify(a))).join(" ")}`;
  logLines.push(line);
  console.log(line);
}

function startLoopbackServer(modelId) {
  const requests = [];
  const server = http.createServer((req, res) => {
    const chunks = [];
    req.on("data", (chunk) => chunks.push(chunk));
    req.on("end", () => {
      const rawBody = Buffer.concat(chunks).toString("utf8");
      requests.push({
        method: req.method,
        url: req.url,
        auth: req.headers.authorization || null,
        body: rawBody,
      });
      if (req.url === "/v1/models" && req.method === "GET") {
        res.writeHead(200, { "Content-Type": "application/json" });
        res.end(JSON.stringify({ object: "list", data: [{ id: modelId, object: "model" }] }));
        return;
      }
      if (req.url === "/v1/chat/completions" && req.method === "POST") {
        res.writeHead(200, { "Content-Type": "application/json" });
        res.end(
          JSON.stringify({
            id: "chatcmpl-b2-e2e",
            object: "chat.completion",
            choices: [
              {
                index: 0,
                message: {
                  role: "assistant",
                  content:
                    "<!-- pf:sec=sec-method -->\n## 2. Method\n\nVerified row 21 improvement (98.76%) in method.",
                },
                finish_reason: "stop",
              },
            ],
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

async function seedWorkspace(wsRoot) {
  fs.mkdirSync(wsRoot, { recursive: true });
  const initSvc = new Backend(wsRoot, repoRoot, backendLog, true);
  await initSvc.start(AbortSignal.timeout(30000));
  await initSvc.stop(false);
  fs.mkdirSync(path.join(wsRoot, "manuscript"), { recursive: true });
  fs.writeFileSync(
    path.join(wsRoot, "manuscript", "paper.md"),
    "<!-- pf:sec=sec-method -->\r\n## 2. Method\r\n\r\nInitial CRLF method draft for Batch 2 E2E.\r\n",
    "utf8",
  );
  // Seed a minimal valid PNG figure in figures/ and refs/ stub via real backend APIs later
}

async function until(fn, label, ms = 35000) {
  const end = Date.now() + ms;
  do {
    const val = await fn();
    if (val) return val;
    await new Promise((r) => setTimeout(r, 120));
  } while (Date.now() < end);
  throw new Error(`Timed out waiting for: ${label}`);
}

function attachPageGuards(page, tag) {
  const errors = [];
  let allowNext409 = 0;
  page.on("console", (msg) => {
    if (msg.type() === "error") {
      const text = msg.text();
      if (allowNext409 > 0 && text.includes("status of 409 (Conflict)")) {
        allowNext409 -= 1;
        return;
      }
      errors.push(`[${tag}] console.error: ${text}`);
    }
  });
  page.on("pageerror", (err) => {
    errors.push(`[${tag}] pageerror: ${err.message}`);
  });
  return {
    expectIntentional409(count = 1) {
      allowNext409 += count;
    },
    async installCspHook() {
      await page.addInitScript(() => {
        window.__pfViolations = [];
        document.addEventListener("securitypolicyviolation", (e) => {
          window.__pfViolations.push(`${e.violatedDirective}:${e.blockedURI}`);
        });
      });
    },
    async assertClean() {
      const csp = await page.evaluate(() => window.__pfViolations || []);
      const styleInfo = await page.evaluate(() =>
        Array.from(document.querySelectorAll("[style]")).map((el) => ({
          tag: el.tagName,
          cls: el.className,
          style: el.getAttribute("style"),
        })),
      );
      if (styleInfo.length > 0) {
        log(`[${tag}] [style] elements:`, styleInfo);
      }
      assert.deepEqual(csp, [], `[${tag}] CSP violations: ${JSON.stringify(csp)}`);
      assert.deepEqual(errors, [], `[${tag}] Console/Page errors: ${JSON.stringify(errors)}`);
      return styleInfo;
    },
  };
}

(async () => {
  await seedWorkspace(wsMain);
  await seedWorkspace(wsCorrupt);

  const srv = await startLoopbackServer("model-b2-e2e");
  const svcMain = new Backend(wsMain, repoRoot, backendLog, false);
  let browser;
  const summary = {
    viewports: [],
    cspViolations: 0,
    consoleErrors: 0,
    pageErrors: 0,
    inlineStyleCount: 0,
    checks: {},
  };

  try {
    await svcMain.start(AbortSignal.timeout(30000));
    log("Backend main started at", svcMain.origin);

    browser = await chromium.launch({ channel: "chrome", headless: true });
    const context = await browser.newContext({ viewport: { width: 1440, height: 900 } });
    const req = context.request;

    // Seed 23-row metrics CSV + PNG figure into main workspace via real backend endpoints
    const csvLines = ["model,f1"];
    for (let i = 1; i <= 23; i++) {
      csvLines.push(i === 21 ? `ROW21_TARGET_MODEL,98.76` : `BASELINE_${i},${(70 + i * 0.4).toFixed(2)}`);
    }
    const importRes = await req.post(`${svcMain.origin}/api/metrics/import`, {
      multipart: {
        file: {
          name: "bench.csv",
          mimeType: "text/csv",
          buffer: Buffer.from(csvLines.join("\n"), "utf8"),
        },
      },
    });
    assert.equal(importRes.status(), 200, "metrics import should succeed");
    const importJson = await importRes.json();
    const tableId = importJson.table.table_id;
    const row21Id = importJson.table.rows[20].row_id;
    log("Imported 23-row metrics table", { tableId, rowCount: importJson.table.rows.length, row21Id });

    // Minimal 1x1 valid PNG
    const tinyPng = Buffer.from(
      "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO+ip1sAAAAASUVORK5CYII=",
      "base64",
    );
    const figRes = await req.post(`${svcMain.origin}/api/figures`, {
      multipart: {
        file: {
          name: "arch.png",
          mimeType: "image/png",
          buffer: tinyPng,
        },
        caption: "E2E Architecture Diagram",
      },
    });
    assert(figRes.status() === 200 || figRes.status() === 201, `figure upload status=${figRes.status()}`);
    const figJson = await figRes.json();
    const figKey = figJson.figure.fig_key;
    log("Uploaded figure", { figKey });

    // ------------------------------------------------------------------
    // 1. 1440x900 Production E2E: Agent Center + Controlled Auth + Diagnostics + Row-21 Preview + Loopback Task + 409 Drift
    // ------------------------------------------------------------------
    const page = await context.newPage();
    let lastPreview;
    page.on("response",async r=>{
      if(!/agent\/options|tasks\/preview/.test(r.url()))return;
      const t=Date.now(), data=await r.json().catch(()=>({}));
      const {runner,receiver,model,boundary,default_runner,runner_models}=data;
      if (boundary) lastPreview = data;
      log("TRACE",{t,url:r.url(),method:r.request().method(),runner,receiver,model,boundary,default_runner,runner_models,requested:r.request().postDataJSON()?.runner,disk:fs.statSync(path.join(wsMain,".paperflow/runtime.yaml"),{throwIfNoEntry:false})?.mtimeMs});
    });
    const capResponses = [];
    page.on("request", (r) => {
      if (r.url().includes("/api/agent/") || r.url().includes("/api/doctor")) {
        log("REQ START:", r.method(), r.url());
      }
    });
    page.on("requestfailed", (r) => {
      if (r.url().includes("/api/agent/") || r.url().includes("/api/doctor")) {
        log("REQ FAILED:", r.method(), r.url(), r.failure()?.errorText);
      }
    });
    page.on("response", async (res) => {
      if (res.url().includes("/api/agent/") || res.url().includes("/api/doctor")) {
        log("RESP HEADERS:", res.status(), res.url());
        const txt = await res.text().catch((e) => `ERR:${e}`);
        if (res.url().includes("/api/agent/capabilities")) {
          capResponses.push({ status: res.status(), text: txt });
        }
      }
    });
    const guard1440 = attachPageGuards(page, "1440x900");
    await guard1440.installCspHook();

    const mainResp = await page.goto(svcMain.origin);
    assert(
      (mainResp.headers()["content-security-policy"] || "").includes("style-src 'self'"),
      "Production CSP header must enforce style-src 'self'",
    );

    await page.locator(".ProseMirror[contenteditable=true]").first().waitFor();

    // Open Settings -> Agent Management Center (06, 08, 09, 10)
    await page.getByRole("button", { name: "打开设置" }).click();
    const settingsDialog = page.getByRole("dialog", { name: "工作台设置" });
    await settingsDialog.waitFor();
    await settingsDialog.getByRole("tab", { name: "AI 引擎" }).click();

    const runnerListbox = settingsDialog.getByRole("listbox", { name: "受支持 AI 引擎列表" });
    await runnerListbox.waitFor();
    const optionCount = await runnerListbox.getByRole("option").count();
    assert.equal(optionCount, 6, "Must display all 6 approved runners");

    // Check Cursor identity if Grok Build / mismatch exists on host, capture Agent Center screenshot
    await page.screenshot({ path: path.join(evidenceDir, "agent-center-1440.png") });

    // Controlled Auth UI (07): cancel confirmation without calling real /api/agent/login (no mutation of real login)
    const loginCalls = [];
    await page.route("**/api/agent/login**", async (route) => {
      const reqUrl = new URL(route.request().url());
      loginCalls.push({ method: route.request().method(), url: reqUrl.pathname });
      if (route.request().method() === "POST" && reqUrl.pathname === "/api/agent/login") {
        await route.fulfill({
          status: 200,
          contentType: "application/json",
          body: JSON.stringify({
            state: "waiting",
            attempt: "att-controlled-e2e",
            runner: "codex",
            user_code: "CTRL-0000",
            verification_url: "http://127.0.0.1/device-demo",
          }),
        });
        return;
      }
      if (route.request().method() === "GET" && reqUrl.pathname === "/api/agent/login/att-controlled-e2e") {
        await route.fulfill({
          status: 200,
          contentType: "application/json",
          body: JSON.stringify({
            state: "waiting",
            attempt: "att-controlled-e2e",
            runner: "codex",
            user_code: "CTRL-0000",
            verification_url: "http://127.0.0.1/device-demo",
          }),
        });
        return;
      }
      if (route.request().method() === "POST" && reqUrl.pathname.endsWith("/cancel")) {
        await route.fulfill({
          status: 200,
          contentType: "application/json",
          body: JSON.stringify({
            state: "cancelled",
            attempt: "att-controlled-e2e",
            runner: "codex",
            reason: "controlled cancel test",
          }),
        });
        return;
      }
      await route.continue();
    });

    const codexOpt = runnerListbox.getByRole("option", { name: /Codex CLI/ });
    await codexOpt.click();
    const browserLoginBtn = settingsDialog.getByRole("button", { name: "浏览器授权登录" });
    if (await browserLoginBtn.isVisible().catch(() => false)) {
      await browserLoginBtn.click();
      await settingsDialog.getByRole("alertdialog", { name: "确认启动外部授权" }).waitFor();
      assert.equal(loginCalls.length, 0, "Clicking login must NOT call API before explicit confirm");
      await settingsDialog.getByRole("button", { name: "暂不登录" }).click();
      assert.equal(loginCalls.length, 0, "Cancelling login confirm must make 0 API calls");

      const deviceLoginBtn = settingsDialog.getByRole("button", { name: "设备码授权登录" });
      if (await deviceLoginBtn.isVisible().catch(() => false)) {
        await deviceLoginBtn.click();
        await settingsDialog.getByRole("button", { name: "确认开始授权" }).click();
        await settingsDialog.getByText("CTRL-0000").waitFor();
        await page.screenshot({ path: path.join(evidenceDir, "controlled-login-1440.png") });
        await settingsDialog.getByRole("button", { name: "取消登录" }).click();
        await settingsDialog.getByText(/已取消登录/).waitFor();
        const stored = await page.evaluate(() => JSON.stringify(localStorage) + JSON.stringify(sessionStorage));
        assert(!stored.includes("CTRL-0000"), "Device user_code must NEVER persist in browser storage");
      }
    }
    assert(loginCalls.some(x=>x.method==="POST") && loginCalls.some(x=>x.url.endsWith("/cancel")));
    await page.unroute("**/api/agent/login**");
    summary.checks.controlledAuthUi = "passed";

    // Configure OpenAI-compatible loopback endpoint in workspace scope cleanly via UI (10)
    await settingsDialog.getByLabel("默认 AI 引擎").selectOption("openai_compat");
    await settingsDialog.getByLabel("OpenAI Base URL").fill(srv.url);
    await settingsDialog.getByRole("radio", { name: "明确不使用密钥" }).click();
    await settingsDialog.getByLabel("OpenAI 模型").fill("model-b2-e2e");
    await settingsDialog.getByRole("button", { name: "在线探测可用性" }).click();
    await settingsDialog.getByText(/返回 1 个模型/).waitFor();
    await settingsDialog.getByRole("button", { name: "保存配置" }).click();
    await settingsDialog.getByText(/已保存至当前论文工作区/).waitFor();

    log("Workbench applied",Date.now());
    await page.keyboard.press("Escape");
    await settingsDialog.waitFor({state:"hidden"});
    // ------------------------------------------------------------------
    // 2. Outbound Preview, Row 21 Selection, 409 Drift Prevention & Real Loopback Delivery (23)
    // ------------------------------------------------------------------
    // Ensure RightInspector is docked & AI tab open
    const inspectorHeading = page.getByRole("complementary", { name: "证据溯源与 AI 助手" });
    if (!(await inspectorHeading.isVisible().catch(() => false))) {
      await page.keyboard.press("Control+j");
      await inspectorHeading.waitFor();
    }
    await inspectorHeading.getByRole("tab", { name: "AI 助手" }).click();
    await inspectorHeading.getByRole("button", { name: "附加文献或实验表" }).click();
    const attachMenu = inspectorHeading.getByRole("menu", { name: "附加参考资料菜单" });
    await attachMenu.getByText(new RegExp(`@${figKey}`)).click();
    await attachMenu.getByText(new RegExp(`@${tableId}`)).click();
    await inspectorHeading.getByRole("button", { name: "附加文献或实验表" }).click();

    const chatBox = inspectorHeading.getByLabel("AI 写作指令输入框");
    await chatBox.fill("/polish 请依据第21行实验指标润色方法部分");
    await chatBox.press("Enter");

    const previewDialog = page.getByRole("dialog", { name: "发送前外发资料预览与确认" });
    await previewDialog.waitFor();
    await previewDialog.getByText(/仅截取前 20 行（共 23 行）/).waitFor();
    await previewDialog.getByText(/metadata_only/).waitFor();
    await previewDialog.getByText(/外发边界（http_body）/).waitFor();

    // Exclude figure, uncheck context, select f1 col & row 21
    await previewDialog.getByRole("button", { name: "排除此图" }).click();
    await previewDialog.getByLabel("附带全文大纲、前文摘要与术语表").uncheck();
    await previewDialog.getByRole("checkbox", { name: "f1", exact: true }).check();
    await previewDialog.getByLabel(`选择表 ${tableId} 第 21 行 ${row21Id}`).check();

    await until(async () => {
      const txt = await previewDialog.innerText();
      return txt.includes("98.76") && txt.includes(row21Id);
    }, "Real preview prompt includes row 21 (98.76)");

    await previewDialog.locator("summary").click();
    await page.screenshot({ path: path.join(evidenceDir, "preview-row21-1440.png") });

    // Trigger genuine 409 ERR_TASK_PREVIEW_CHANGED by modifying document on disk via /api/document/save before confirming!
    const currentDoc = await (await req.get(`${svcMain.origin}/api/document?file_path=manuscript/paper.md`)).json();
    const saveDriftRes = await req.put(`${svcMain.origin}/api/document`, {
      data: {
        file_path: "manuscript/paper.md",
        content: `${currentDoc.content}\r\nEdited before preview confirm.\r\n`,
        expected_doc_sha256: currentDoc.doc_sha256,
      },
    });
    assert.equal(saveDriftRes.status(), 200);

    guard1440.expectIntentional409(1);
    await previewDialog.getByRole("button", { name: "确认发送" }).click();
    await previewDialog.getByText(/外发内容版本已变化（已阻止自动发送）/).waitFor();
    assert.equal(
      srv.requests.filter((r) => r.url === "/v1/chat/completions").length,
      0,
      "409 drift must prevent sending to OpenAI loopback server!",
    );

    // Wait for refreshed preview then confirm send
    await until(
      async () => await previewDialog.getByRole("button", { name: "确认发送" }).isEnabled(),
      "Confirm button enabled after 409 refresh",
    );
    await previewDialog.getByRole("button", { name: "确认发送" }).click();
    await until(async () => !(await previewDialog.isVisible().catch(() => false)), "Preview dialog closed on confirmed send");

    await until(
      async () => srv.requests.some((r) => r.url === "/v1/chat/completions"),
      "Loopback server received /v1/chat/completions",
    );
    const completionReq = srv.requests.find((r) => r.url === "/v1/chat/completions");
    const actual = JSON.parse(completionReq.body);
    assert.equal(lastPreview.runner,"openai_compat");
    assert.equal(lastPreview.receiver,srv.url+"/chat/completions");
    assert.equal(lastPreview.model,"model-b2-e2e");
    assert.equal(lastPreview.boundary,"http_body");
    assert.equal(actual.model,lastPreview.model);
    assert.equal(actual.messages[0].content,lastPreview.prompt);
    summary.delivery={receiver:lastPreview.receiver,model:actual.model,bytes:Buffer.byteLength(lastPreview.prompt),
      sha256:require("node:crypto").createHash("sha256").update(lastPreview.prompt).digest("hex")};
    assert(completionReq.body.includes("98.76"), "Sent http_body MUST include row 21 metric 98.76");
    assert(!completionReq.body.includes("BASELINE_1"), "Sent http_body MUST NOT include unselected rows 1-20");
    assert(!completionReq.body.includes("E2E Architecture Diagram"), "Excluded figure MUST NOT be sent");
    assert.equal(completionReq.auth, null, "Keyless loopback MUST NOT send Authorization header");

    const storageDump = await page.evaluate(() => JSON.stringify(localStorage) + JSON.stringify(sessionStorage));
    assert(!storageDump.includes("98.76") && !storageDump.includes(row21Id), "Preview payload must NOT enter browser storage");

    await page.getByRole("button", { name: "打开设置" }).click();
    await settingsDialog.waitFor();
    await page.keyboard.press("Tab");
    assert(await settingsDialog.evaluate(el=>el.contains(document.activeElement)));
    // Check Capability Diagnostics panel (27) in Backend (--desktop-session) mode & Esc keyboard close
    await settingsDialog.getByRole("tab", { name: "环境诊断" }).click();
    const capRegion = settingsDialog.getByRole("region", { name: "工作区与引擎分项能力诊断" });
    await capRegion.waitFor();
    const capStarted = Date.now();
    while (capResponses.length === 0 && Date.now() - capStarted < 10000) {
      await new Promise((r) => setTimeout(r, 150));
    }
    if (capResponses.length > 0 && capResponses[0].status === 200) {
      await capRegion.getByText("文稿读取与编辑权限").waitFor();
      await page.screenshot({ path: path.join(evidenceDir, "diagnostics-backend-1440.png") });
      summary.checks.capabilityDiagnosticsBackend = "passed";
    } else {
      log(
        "BACKEND BLOCKER REPRODUCED: GET /api/agent/capabilities did not respond within 10s under Backend (--desktop-session) mode (known hang at agent_capabilities.py:51 subprocess.run git without stdin=DEVNULL)",
      );
      await page.screenshot({ path: path.join(evidenceDir, "diagnostics-backend-blocked-1440.png") });
      summary.checks.capabilityDiagnosticsBackend = "blocked_by_agent_capabilities_line51_stdin_hang";
    }
    await page.keyboard.press("Escape");
    await until(async () => !(await settingsDialog.isVisible().catch(() => false)), "Esc closes SettingsModal");

    summary.checks.outboundPreviewAndRow21 = "passed";
    summary.viewports.push({ width: 1440, height: 900, status: "passed" });
    await guard1440.assertClean();
    await page.close();

    // ------------------------------------------------------------------
    // 3. 760x550 Narrow Viewport + Delayed/Timeout Engine Discovery Does NOT Block CRLF Editing (26)
    // ------------------------------------------------------------------
    const pageNarrow = await context.newPage();
    await pageNarrow.setViewportSize({ width: 760, height: 550 });
    const guard760 = attachPageGuards(pageNarrow, "760x550");
    await guard760.installCspHook();

    let releaseAgentDelay;
    const delayGate = new Promise((r) => {
      releaseAgentDelay = r;
    });
    let interceptedOptions = false;
    await pageNarrow.route("**/api/agent/options**", async (route) => {
      interceptedOptions = true;
      await delayGate;
      await route.continue().catch(() => {});
    });

    await pageNarrow.goto(svcMain.origin);
    const editor760 = pageNarrow.locator(".ProseMirror[contenteditable=true]").first();
    await editor760.waitFor();
    await until(() => interceptedOptions, "Narrow viewport intercepted /api/agent/options");

    // Verify footer shows loading discovery while editor stays interactive & saves CRLF
    await editor760.focus();
    await pageNarrow.keyboard.press("Control+End");
    await pageNarrow.keyboard.insertText(" NARROW_TIMEOUT_SAFE");
    const docFile = path.join(wsMain, "manuscript", "paper.md");
    await until(
      () => fs.readFileSync(docFile, "utf8").includes("NARROW_TIMEOUT_SAFE"),
      "CRLF manuscript saved during delayed/timed-out agent options",
    );
    assert(fs.readFileSync(docFile, "utf8").includes("\r\n"), "Must preserve CRLF line endings");
    await pageNarrow.screenshot({ path: path.join(evidenceDir, "delayed-edit-760.png") });
    releaseAgentDelay();
    await pageNarrow.unroute("**/api/agent/options**");

    const openLeft760 = pageNarrow.getByRole("button", { name: "展开左栏" });
    if (await openLeft760.isVisible().catch(() => false)) {
      await openLeft760.click();
    }
    await pageNarrow.getByRole("button", { name: "打开设置" }).click();
    const dlg760 = pageNarrow.getByRole("dialog", { name: "工作台设置" });
    await dlg760.waitFor();
    await dlg760.getByRole("tab", { name: "AI 引擎" }).click();
    await dlg760.getByRole("listbox", { name: "受支持 AI 引擎列表" }).waitFor();
    await pageNarrow.keyboard.press("Tab");
    await pageNarrow.screenshot({ path: path.join(evidenceDir, "agent-center-760.png") });
    await pageNarrow.keyboard.press("Escape");
    await until(async () => !(await dlg760.isVisible().catch(() => false)), "Esc closes SettingsModal on 760");
    const closeNav760 = pageNarrow.getByRole("button", { name: "关闭导航抽屉" });
    if (await closeNav760.isVisible().catch(() => false)) {
      await closeNav760.click();
    }

    // Re-open inspector & preview modal at 760x550 for narrow responsive check
    const insp760 = pageNarrow.getByRole("complementary", { name: "证据溯源与 AI 助手" });
    if (!(await insp760.isVisible().catch(() => false))) {
      await pageNarrow.getByRole("button", { name: "打开右栏" }).click().catch(async () => {
        await pageNarrow.keyboard.press("Control+j");
      });
      await insp760.waitFor();
    }
    await insp760.getByRole("tab", { name: "AI 助手" }).click();
    const box760 = insp760.getByLabel("AI 写作指令输入框");
    await box760.fill("/polish Narrow viewport preview check");
    await box760.press("Enter");
    const pv760 = pageNarrow.getByRole("dialog", { name: "发送前外发资料预览与确认" });
    await pv760.waitFor();
    await until(
      async () => await pv760.getByRole("button", { name: "确认发送" }).isEnabled(),
      "Preview ready at 760x550",
    );
    await pageNarrow.screenshot({ path: path.join(evidenceDir, "preview-760.png") });
    await pv760.getByRole("button", { name: "取消" }).click();

    summary.checks.delayedEditAnd760 = "passed";
    summary.viewports.push({ width: 760, height: 550, status: "passed" });
    await guard760.assertClean();
    await pageNarrow.close();

    // ------------------------------------------------------------------
    // 4. Corrupted YAML Config Self-Rescue in Separate Workspace (11)
    // ------------------------------------------------------------------
    const svcCorrupt = new Backend(wsCorrupt, repoRoot, backendLog, false);
    try {
      await svcCorrupt.start(AbortSignal.timeout(30000));
      fs.mkdirSync(path.join(wsCorrupt, ".paperflow"), { recursive: true });
      fs.writeFileSync(
        path.join(wsCorrupt, ".paperflow", "runtime.yaml"),
        "runner: codex\nbroken: [unclosed\n",
        "utf8",
      );

      const pageCorrupt = await context.newPage();
      const guardCorrupt = attachPageGuards(pageCorrupt, "corrupt-1440");
      await guardCorrupt.installCspHook();

      await pageCorrupt.goto(svcCorrupt.origin);
      await pageCorrupt.getByRole("button", { name: "打开设置" }).click();
      const cDlg = pageCorrupt.getByRole("dialog", { name: "工作台设置" });
      await cDlg.waitFor();
      await cDlg.getByRole("tab", { name: "AI 引擎" }).click();
      const cfgSection = cDlg.getByRole("region", { name: "配置文件状态与修复" });
      await cfgSection.getByText("检测到引擎配置异常（仍可发现其他本机程序）").waitFor();
      await cfgSection.getByText(/配置文件语法错误/).waitFor();
      const corruptList = cDlg.getByRole("listbox", { name: "受支持 AI 引擎列表" });
      await corruptList.waitFor();
      assert.equal(await corruptList.getByRole("option").count(), 6);

      // Explicit confirmation before reset -> creates DPAPI backup
      await cfgSection.getByRole("button", { name: "加密备份并重建默认配置" }).click();
      await cfgSection.getByRole("alertdialog", { name: "确认配置备份或重建" }).waitFor();
      await pageCorrupt.screenshot({ path: path.join(evidenceDir, "corrupt-config-1440.png") });

      await cfgSection.getByRole("button", { name: "确认加密备份并重建" }).click();
      await cfgSection.getByText(/已完成默认配置重建/).waitFor();
      await pageCorrupt.screenshot({ path: path.join(evidenceDir, "corrupt-recovered-1440.png") });

      const cleanRuntime = fs.readFileSync(path.join(wsCorrupt, ".paperflow", "runtime.yaml"), "utf8");
      assert(!cleanRuntime.includes("[unclosed"), "Corrupted runtime.yaml must be replaced after confirmed reset");
      summary.checks.corruptConfigRecovery = "passed";
      await guardCorrupt.assertClean();
      await pageCorrupt.close();
    } finally {
      await svcCorrupt.stop(false);
    }

    for (const key of ["capabilityDiagnosticsBackend","controlledAuthUi","outboundPreviewAndRow21","delayedEditAnd760","corruptConfigRecovery"]) assert.equal(summary.checks[key],"passed",key);
    assert.equal(summary.viewports.filter(v=>v.status==="passed").length,2);
    assert(fs.existsSync(path.join(evidenceDir,"diagnostics-backend-1440.png")));
    assert.equal(typeof await svcMain.pause(),"number");
    await svcMain.resume();
    await svcMain.stop();
    assert.equal(svcMain.alive,false);
    log("Desktop pause/resume/stop passed");
    fs.writeFileSync(
      path.join(evidenceDir, "e2e-summary.json"),
      JSON.stringify({ ok: true, summary, logs: logLines }, null, 2),
      "utf8",
    );
    fs.writeFileSync(path.join(evidenceDir, "e2e.log"), logLines.join("\n") + "\n", "utf8");
    log("ALL PRODUCTION E2E CHECKS PASSED");
  } finally {
    if (browser) await browser.close();
    await svcMain.stop(false);
    await srv.close();
    if (path.dirname(tmpDir) === path.resolve(os.tmpdir()) && path.basename(tmpDir).startsWith("pf-b2-gemini-e2e-")) {
      fs.rmSync(tmpDir, { recursive: true, force: true, maxRetries: 3 });
    }
  }
})().catch((err) => {
  console.error("E2E FAILED:", err);
  if (fs.existsSync(backendLog)) {
    console.error("--- BACKEND LOG TAIL ---\n" + fs.readFileSync(backendLog, "utf8").slice(-4000));
  }
  fs.writeFileSync(
    path.join(evidenceDir, "e2e-summary.json"),
    JSON.stringify({ ok: false, error: String(err && err.stack ? err.stack : err), logs: logLines }, null, 2),
    "utf8",
  );
  process.exitCode = 1;
});

