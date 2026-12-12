"use strict";

const assert = require("node:assert/strict");
const { execFileSync } = require("node:child_process");
const fs = require("node:fs");
const http = require("node:http");
const os = require("node:os");
const path = require("node:path");

function loadPlaywright() {
  const candidates = [
    process.env.PLAYWRIGHT_PATH,
    process.cwd(),
    path.resolve(__dirname, "../../../web"),
    path.resolve(__dirname, "../../../desktop"),
    "D:/DeepSeekHarness/dsh-home/profiles/desktop/node_modules",
  ].filter(Boolean);
  const resolved = require.resolve("playwright", { paths: candidates });
  return require(resolved);
}

const { chromium, _electron } = loadPlaywright();
const repoRoot = path.resolve(__dirname, "../../..");
const { Backend } = require(path.join(repoRoot, "desktop/dist/backend"));

const evidenceDir = __dirname;
const tmpDir = fs.mkdtempSync(path.join(os.tmpdir(), "pf-b1-gemini-"));
const wsA = path.join(tmpDir, "论文 A");
const wsB = path.join(tmpDir, "论文 B");
const profileDir = path.join(tmpDir, "electron-profile");
const backendLog = path.join(tmpDir, "backend.log");
fs.mkdirSync(profileDir, { recursive: true });

process.env.PAPERFLOW_OFFLINE = "1";

const log = (...args) => console.log(new Date().toISOString(), ...args);

function startLoopbackServer(name, modelId) {
  const requests = [];
  const server = http.createServer((req, res) => {
    const auth = req.headers.authorization || null;
    requests.push({ method: req.method, url: req.url, auth });
    if (req.url === "/v1/models" && req.method === "GET") {
      res.writeHead(200, { "Content-Type": "application/json" });
      res.end(JSON.stringify({ object: "list", data: [{ id: modelId, object: "model" }] }));
      return;
    }
    if (req.url === "/v1/chat/completions" && req.method === "POST") {
      res.writeHead(200, { "Content-Type": "application/json" });
      res.end(
        JSON.stringify({
          id: "chatcmpl-test",
          object: "chat.completion",
          choices: [{ index: 0, message: { role: "assistant", content: "OK" }, finish_reason: "stop" }],
        }),
      );
      return;
    }
    res.writeHead(404);
    res.end();
  });
  return new Promise((resolve) => {
    server.listen(0, "127.0.0.1", () => {
      const addr = server.address();
      resolve({
        name,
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
  await initSvc.stop();
  fs.mkdirSync(path.join(wsRoot, "manuscript"), { recursive: true });
  fs.writeFileSync(
    path.join(wsRoot, "manuscript", "01.md"),
    "<!-- pf:sec=sec-1 -->\r\n# Chapter 1\r\n\r\nFirst marker\r\n",
    "utf8",
  );
  fs.writeFileSync(
    path.join(wsRoot, "manuscript", "02.md"),
    "<!-- pf:sec=sec-2 -->\n# Chapter 2\n\nSecond marker\n",
    "utf8",
  );
}

function cleanupCredential(wsRoot) {
  try {
    execFileSync(
      "uv",
      [
        "run",
        "python",
        "-c",
        `from pathlib import Path; from paperflow.core.agent_runner import load_runtime_config; from paperflow.core.credentials import forget; root = Path(r'${wsRoot}'); _, cfg = load_runtime_config(root); cfg.openai_compat and forget(root, cfg.openai_compat)`,
      ],
      { cwd: repoRoot, stdio: "ignore" },
    );
  } catch {
    // Ignore if no credential was stored
  }
}

async function runBrowserSuite() {
  const svc = new Backend(wsA, repoRoot, backendLog, false);
  const srvA = await startLoopbackServer("serverA", "model-a");
  const srvB = await startLoopbackServer("serverB", "model-b");
  let browser;
  const firstFile = path.join(wsA, "manuscript", "01.md");
  const secondFile = path.join(wsA, "manuscript", "02.md");

  try {
    await svc.start(AbortSignal.timeout(30000));
    log("Backend started at", svc.origin);

    browser = await chromium.launch({ channel: "chrome", headless: true });
    const context = await browser.newContext({ viewport: { width: 1440, height: 900 } });
    const page = await context.newPage();

    const puts = [];
    const errors = [];
    const cspViolations = [];
    page.on("request", (req) => {
      if (req.method() === "PUT" && req.url().includes("/api/document")) {
        puts.push(req.postDataJSON().file_path);
      }
    });
    page.on("pageerror", (err) => errors.push(`pageerror: ${err.message}`));
    page.on("console", (msg) => {
      if (msg.type() === "error" && !msg.text().includes("Failed to load resource")) {
        errors.push(`console.error: ${msg.text()}`);
      }
    });
    await page.exposeFunction("recordCspViolation", (d) => cspViolations.push(d));
    await page.addInitScript(() => {
      document.addEventListener("securitypolicyviolation", (ev) => {
        window.recordCspViolation(ev.violatedDirective);
      });
    });

    // --- 01: Failure protection (network abort, >15s timeout, file moved) ---
    const origFirst = fs.readFileSync(firstFile, "utf8");
    const chapterRoute = "**/api/document?file_path=*";
    await page.route(chapterRoute, (route) => route.abort("failed"));
    await page.goto(svc.origin);
    const alert01 = page.getByRole("alert", { name: "章节读取失败只读保护提示" });
    await alert01.waitFor({ timeout: 20000 });
    assert((await alert01.innerText()).includes("manuscript/01.md"));
    const headerText = await page.locator("article header").innerText();
    assert(!headerText.includes("manuscript/paper.md"), `Unexpected fake path in: ${headerText}`);
    assert.equal(await page.locator(".ProseMirror").getAttribute("contenteditable"), "false");
    await page.locator(".ProseMirror").click();
    await page.keyboard.type("SHOULD_NOT_WRITE");
    await page.waitForTimeout(950);
    assert.equal(puts.length, 0);
    assert.equal(fs.readFileSync(firstFile, "utf8"), origFirst);
    await page.screenshot({ path: path.join(evidenceDir, "gemini-01-load-failure.png") });
    await page.unroute(chapterRoute);

    // Timeout (>15s client AbortSignal) + moved chapter test
    let timedOutOnce = false;
    await page.route(chapterRoute, async (route) => {
      if (!timedOutOnce) {
        timedOutOnce = true;
        await new Promise((r) => setTimeout(r, 16000));
        await route.abort().catch(() => {});
        return;
      }
      await route.continue();
    });
    await page.getByRole("button", { name: "重新加载" }).click();
    await page.waitForTimeout(16500);
    assert.equal(await page.locator(".ProseMirror").getAttribute("contenteditable"), "false");
    assert.equal(puts.length, 0);
    await page.unroute(chapterRoute);

    // Move 01.md away, click retry -> 404 read-only; then switch explicitly to 02.md
    const movedPath = path.join(wsA, "01.moved.md");
    fs.renameSync(firstFile, movedPath);
    await page.getByRole("button", { name: "重新加载" }).click();
    await page.getByText(/不存在或已被移动/).waitFor({ timeout: 10000 });
    assert.equal(await page.locator(".ProseMirror").getAttribute("contenteditable"), "false");
    fs.renameSync(movedPath, firstFile);

    // Explicitly choose 02.md -> editable, outline synced to Chapter 2, save targets only 02.md
    await page.getByRole("button", { name: "02.md", exact: true }).click();
    await page.locator(".ProseMirror[contenteditable=true]").waitFor({ timeout: 10000 });
    const sidebar = page.getByRole("complementary", { name: "大纲与资料侧边栏" });
    const ch2Btn = sidebar.getByRole("button", { name: /^2\.\s*Chapter 2$/ });
    assert((await ch2Btn.locator("..").getAttribute("class")).includes("bg-accent-soft"));
    await page.locator(".ProseMirror[contenteditable=true]").click();
    await page.keyboard.press("Control+End");
    await page.keyboard.insertText(" ONLY_CH2");
    await page.waitForTimeout(1100);
    assert.deepEqual(puts, ["manuscript/02.md"]);
    assert.equal(fs.readFileSync(firstFile, "utf8"), origFirst);
    assert(fs.readFileSync(secondFile, "utf8").includes("ONLY_CH2"));
    log("01 verified OK");

    // --- 02: Fast refresh recovery, conflict compare, reload vs overwrite ---
    await page.getByRole("button", { name: "01.md", exact: true }).click();
    await page.locator(".ProseMirror[contenteditable=true]").getByText("First marker").waitFor();
    await page.locator(".ProseMirror[contenteditable=true]").click();
    await page.keyboard.press("Control+End");
    await page.keyboard.insertText(" FAST_REFRESH_LOCAL");
    await page.waitForTimeout(60);
    await page.reload();
    await page.locator(".ProseMirror[contenteditable=true]").waitFor();
    const recoverBtn = page.getByRole("button", { name: /查看与恢复/ });
    await recoverBtn.waitFor({ timeout: 10000 });
    await recoverBtn.click();
    const recDialog = page.getByRole("dialog", { name: "本地未保存草稿恢复" });
    await recDialog.waitFor();
    assert((await recDialog.innerText()).includes("FAST_REFRESH_LOCAL"));
    await recDialog.getByRole("button", { name: "恢复此草稿" }).click();
    await page.locator(".ProseMirror[contenteditable=true]").getByText("FAST_REFRESH_LOCAL").waitFor();

    // External modification triggers conflict banner & comparison dialog
    fs.writeFileSync(
      firstFile,
      "<!-- pf:sec=sec-1 -->\r\n# Chapter 1\r\n\r\nEXTERNAL_DISK_V2\r\n",
      "utf8",
    );
    const conflictBtn = page.getByRole("button", { name: "用当前编辑覆盖 / 对比版本" });
    await conflictBtn.waitFor({ timeout: 15000 });
    await conflictBtn.click();
    const conflictDialog = page.getByRole("dialog", { name: /版本冲突对照/ });
    await conflictDialog.waitFor();
    assert((await conflictDialog.innerText()).includes("FAST_REFRESH_LOCAL"));
    assert((await conflictDialog.innerText()).includes("EXTERNAL_DISK_V2"));
    await page.screenshot({ path: path.join(evidenceDir, "gemini-02-conflict-wide.png") });

    // Load disk version -> preserves local draft in recovery list
    await conflictDialog.getByRole("button", { name: "加载磁盘版本（保留草稿）" }).click();
    await page.locator(".ProseMirror[contenteditable=true]").getByText("EXTERNAL_DISK_V2").waitFor();
    await page.getByRole("button", { name: /查看与恢复/ }).waitFor();
    log("02 verified OK");

    // --- 03 & 04: CLI Identity (Grok Build) + API Credential isolation ---
    await page.getByRole("button", { name: "打开设置" }).click();
    const settingsDialog = page.getByRole("dialog", { name: "工作台设置" });
    await settingsDialog.waitFor();
    await settingsDialog.getByRole("tab", { name: "AI 引擎" }).click();
    const engineSelect = settingsDialog.getByLabel("默认 AI 引擎");
    await engineSelect.selectOption("cursor");
    await settingsDialog.getByText(/grok 1\.0\.106/i).waitFor({ timeout: 10000 });
    await settingsDialog.getByRole("button", { name: "在线探测可用性" }).click();
    await settingsDialog.getByRole("button", { name: "在线探测可用性" }).waitFor({ timeout: 10000 });
    await settingsDialog.getByText(/当前不可用/).waitFor();
    await page.screenshot({ path: path.join(evidenceDir, "gemini-03-cli-identity.png") });

    // Test OpenAI-compatible URL credential isolation (SrvA -> SrvB)
    await engineSelect.selectOption("openai_compat");
    await settingsDialog.getByLabel("OpenAI Base URL").fill(srvA.url);
    await settingsDialog.getByLabel("OpenAI API Key").fill("pf-fictional-batch1-key");
    await settingsDialog.getByLabel("OpenAI 模型").fill("model-a");
    await settingsDialog.getByRole("button", { name: "在线探测可用性" }).click();
    await settingsDialog.getByText(/探测通过/).waitFor({ timeout: 10000 });
    await settingsDialog.getByRole("button", { name: "保存配置" }).click();
    await settingsDialog.getByText(/AI 引擎配置已保存/).waitFor({ timeout: 10000 });
    assert(srvA.requests.some((r) => r.url === "/v1/models" && r.auth === "Bearer pf-fictional-batch1-key"));

    const runtimeYaml = fs.readFileSync(path.join(wsA, ".paperflow", "runtime.yaml"), "utf8");
    assert(!runtimeYaml.includes("pf-fictional-batch1-key"), "Plaintext key leaked to runtime.yaml!");
    const lsDump = await page.evaluate(() => JSON.stringify(localStorage));
    assert(!lsDump.includes("pf-fictional-batch1-key"), "Plaintext key leaked to localStorage!");

    // Change to srvB URL -> clears input & disables Save/Probe until explicit no-key chosen
    await settingsDialog.getByLabel("OpenAI Base URL").fill(srvB.url);
    assert.equal(await settingsDialog.getByRole("button", { name: "在线探测可用性" }).isDisabled(), true);
    assert.equal(await settingsDialog.getByRole("button", { name: "保存配置" }).isDisabled(), true);
    await page.screenshot({ path: path.join(evidenceDir, "gemini-04-cred-cleared.png") });
    await settingsDialog.getByLabel("明确不使用密钥").check();
    await settingsDialog.getByRole("button", { name: "在线探测可用性" }).click();
    await settingsDialog.getByText(/探测通过/).waitFor({ timeout: 10000 });
    assert(srvB.requests.some((r) => r.url === "/v1/models" && r.auth === null));
    await settingsDialog.getByRole("button", { name: "关闭工作台设置" }).click();

    // Verify Cursor is blocked in RightInspector AiComposer
    await page.keyboard.press("Control+j");
    const inspector = page.getByRole("complementary", { name: "证据溯源与 AI 助手" });
    await inspector.getByRole("tab", { name: "AI 助手" }).click();
    await inspector.getByLabel("选择 AI 引擎").selectOption("cursor");
    await inspector.getByText(/Cursor CLI 当前不可用，已禁止派发/).waitFor();
    assert.equal(await inspector.getByRole("button", { name: "发送写作任务" }).isDisabled(), true);
    log("03 & 04 verified OK");

    // --- 05: Real CSV import + metric verification display ---
    const csvContent = "Model,Accuracy\nAlpha,92\nBeta,71\n";
    const importResp = await page.evaluate(
      async ({ csvText }) => {
        const form = new FormData();
        form.append("file", new File([csvText], "trial.csv", { type: "text/csv" }));
        form.append("column_metadata", JSON.stringify({ Accuracy: { unit: "%", stat_method: "mean" } }));
        const r = await fetch("/api/metrics/import", { method: "POST", body: form });
        return { status: r.status, body: await r.json() };
      },
      { csvText: csvContent },
    );
    assert.equal(importResp.status, 200);

    // Write claims to 01.md (keeping Chapter 1 heading intact) and wait for background audit annotations
    const editor01 = page.locator(".ProseMirror[contenteditable=true]");
    await editor01.click();
    await page.keyboard.press("Control+End");
    await page.keyboard.press("Enter");
    await page.keyboard.press("Enter");
    await page.keyboard.insertText(
      "Alpha mean Accuracy = 92%. Beta mean Accuracy = 92%. mean Accuracy = 92%.",
    );
    await page.getByText(/已保存/).waitFor({ timeout: 10000 });
    await page.waitForTimeout(3500);

    await inspector.getByRole("tab", { name: "证据溯源" }).click();
    await inspector.getByText(/实验对象：Alpha/).waitFor({ timeout: 20000 });
    await inspector.getByText(/实验对象：Beta/).waitFor({ timeout: 10000 });
    await inspector.getByText(/需人工复核 · 无法唯一定位实验对象（共 2 个候选）/).waitFor({ timeout: 10000 });
    const viewTableBtns = await inspector.getByRole("button", { name: "查看实验表" }).count();
    assert.equal(viewTableBtns, 2, `Expected 2 clickable table links (Alpha & Beta), got ${viewTableBtns}`);
    await page.screenshot({ path: path.join(evidenceDir, "gemini-05-audit-wide.png") });

    // --- 760x550 compact viewport + keyboard Esc & shortcuts ---
    await page.keyboard.press("Control+Backslash");
    await page.setViewportSize({ width: 760, height: 550 });
    await page.waitForTimeout(250);
    await page.screenshot({ path: path.join(evidenceDir, "gemini-06-compact-760x550.png") });
    await page.keyboard.press("Control+j");
    await page.keyboard.press("Control+Backslash");
    await page.waitForTimeout(200);

    assert.equal(errors.length, 0, `Browser errors: ${errors.join("; ")}`);
    assert.equal(cspViolations.length, 0, `CSP violations: ${cspViolations.join("; ")}`);
    log("05 & 760x550 compact verified OK; errors=0, CSP=0");
  } finally {
    if (browser) await browser.close().catch(() => {});
    await srvA.close().catch(() => {});
    await srvB.close().catch(() => {});
    await svc.stop(false).catch(() => {});
    cleanupCredential(wsA);
  }
}

async function runElectronSuite() {
  fs.writeFileSync(path.join(profileDir, "recent-workspace.txt"), wsA, "utf8");
  const app = await _electron.launch({
    executablePath: path.join(repoRoot, "desktop/node_modules/electron/dist/electron.exe"),
    args: [`--user-data-dir=${profileDir}`, path.join(repoRoot, "desktop")],
    timeout: 30000,
  });
  let page;
  try {
    for (let i = 0; i < 220; i++) {
      page = app.windows().find((p) => p.url().startsWith("http://127.0.0.1:"));
      if (page) break;
      await new Promise((r) => setTimeout(r, 100));
    }
    assert(page, "Electron workbench did not open");
    await page.locator(".ProseMirror[contenteditable=true]").waitFor({ timeout: 20000 });
    await page.locator(".ProseMirror[contenteditable=true]").click();
    await page.keyboard.press("Control+End");
    await page.keyboard.insertText(" ELECTRON_DRAFT_CHECK");
    await app.evaluate(({ dialog }) => {
      globalThis.quitWarnings = [];
      dialog.showMessageBox = async (...args) => {
        globalThis.quitWarnings.push(args[args.length - 1].message);
        return { response: 0 };
      };
    });

    // External disk edit creates conflict; attempt quit -> cancelled -> user resolves via conflict UI
    const diskText = "<!-- pf:sec=sec-1 -->\r\n# Chapter 1\r\n\r\nELECTRON_EXTERNAL\r\n";
    fs.writeFileSync(path.join(wsA, "manuscript", "01.md"), diskText, "utf8");
    await app.evaluate(({ app: eApp }) => eApp.quit());
    await page.getByRole("button", { name: "加载最新版本" }).waitFor({ timeout: 15000 });
    for (let i = 0; i < 60; i++) {
      const msgs = await app.evaluate(() => globalThis.quitWarnings);
      if (msgs.length > 0) break;
      await page.waitForTimeout(100);
    }
    const msgs = await app.evaluate(() => globalThis.quitWarnings);
    assert(msgs.length > 0 && msgs[0].includes("尚未确认"), `Unexpected quit message: ${msgs}`);
    await page.getByRole("button", { name: "加载最新版本" }).click();
    await page.locator(".ProseMirror[contenteditable=true]").getByText("ELECTRON_EXTERNAL").waitFor();

    const closed = app.waitForEvent("close", { timeout: 30000 });
    await app.evaluate(({ app: eApp }) => eApp.quit());
    await closed;
    log("Electron conflict cancel + reload verified OK");
  } finally {
    await app.close().catch(() => {});
  }
}

(async () => {
  log("Temp workspace root:", tmpDir);
  await seedWorkspace(wsA);
  await seedWorkspace(wsB);
  await runBrowserSuite();
  await runElectronSuite();
  log("ALL E2E CHECKS PASSED");
})().catch((err) => {
  console.error(err);
  process.exitCode = 1;
}).finally(() => {
  try {
    fs.rmSync(tmpDir, { recursive: true, force: true });
  } catch {
    // Best-effort cleanup of temp dir
  }
});
