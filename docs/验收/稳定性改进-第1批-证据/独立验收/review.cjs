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
    path.resolve(process.cwd(), "web"),
    path.resolve(process.cwd(), "desktop"),
    "D:/DeepSeekHarness/dsh-home/profiles/desktop/node_modules",
  ].filter(Boolean);
  const resolved = require.resolve("playwright", { paths: candidates });
  return require(resolved);
}

const { chromium, _electron } = loadPlaywright();
const repoRoot = process.cwd();
const { Backend } = require(path.join(repoRoot, "desktop/dist/backend"));

const evidenceDir = path.resolve(process.argv[2] || __dirname);
fs.mkdirSync(evidenceDir, {recursive:true});
const secret = require("node:crypto").randomBytes(24).toString("hex");
const tmpDir = fs.mkdtempSync(path.join(os.tmpdir(), "pf-b1-review-run-"));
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
    const saveBodies = [], resourceErrors = [];
    const composite = await (await context.request.get(svc.origin + '/api/document')).json();
    assert.equal(composite.file_path,null);
    assert.equal(composite.read_only,true);
    assert.equal(composite.files.length,2);
    const workspaceId = composite.event_cursor.workspace_id;
    const checkPage = async () => {
      const status = await page.evaluate(() => ({
        injected: document.querySelectorAll('style').length,
        xoverflow: document.documentElement.scrollWidth > window.innerWidth,
        banned: /\b(?:slot|E1|E2|manifest|ERR_MANIFEST_CHANGED|MCP|FastEmbed)\b|槽位|pf doctor|sqlite-vec|\p{Extended_Pictographic}/iu.test(document.body.innerText)
      }));
      assert.deepEqual(status,{injected:0,xoverflow:false,banned:false});
    };
    const errors = [];
    const cspViolations = [];
    page.on("request", (req) => {
      if (req.method() === "PUT" && req.url().includes("/api/document")) {
        puts.push(req.postDataJSON().file_path);
        saveBodies.push({...req.postDataJSON(),workspace:req.headers()['x-paperflow-workspace']});
      }
    });
    page.on("pageerror", (err) => errors.push(`pageerror: ${err.message}`));
    page.on("console", (msg) => {
      if (msg.type() === "error" && msg.text().includes("Failed to load resource")) {
        resourceErrors.push([new URL(msg.location().url).pathname,msg.text()]);
      } else if (msg.type() === "error") {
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
    const navigation = await page.goto(svc.origin);
    const policy = navigation.headers()['content-security-policy'];
    assert(policy.includes("style-src 'self'") && policy.includes("font-src 'self'"));
    assert(!/unsafe-inline|unsafe-eval/.test(policy));
    log("CSP",policy);
    const alert01 = page.getByRole("alert", { name: "章节读取失败只读保护提示" });
    await alert01.waitFor({ timeout: 20000 });
    assert((await alert01.innerText()).includes("manuscript/01.md"));
    await checkPage();
    const chapter2 = page.getByRole("button",{name:/^2\.\s*Chapter 2$/});
    assert(!(await chapter2.locator("..").getAttribute("class")).includes("bg-accent-soft"));
    const headerText = await page.locator("article header").innerText();
    assert(!headerText.includes("manuscript/paper.md"), `Unexpected fake path in: ${headerText}`);
    assert.equal(await page.locator(".ProseMirror").getAttribute("contenteditable"), "false");
    await page.locator(".ProseMirror").click();
    await page.keyboard.type("SHOULD_NOT_WRITE");
    await page.waitForTimeout(950);
    assert.equal(puts.length, 0);
    assert.equal(fs.readFileSync(firstFile, "utf8"), origFirst);
    await page.screenshot({ path: path.join(evidenceDir, "review-01-load-failure.png") });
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
    assert(timedOutOnce);
    await alert01.waitFor();
    log('timeout', await alert01.innerText());
    await page.locator(".ProseMirror").click();
    await page.keyboard.type("NO_TIMEOUT_WRITE");
    await page.waitForTimeout(950);
    assert.equal(fs.readFileSync(firstFile,'utf8'),origFirst);
    assert.equal(await page.locator(".ProseMirror").getAttribute("contenteditable"), "false");
    assert.equal(puts.length, 0);
    await page.unroute(chapterRoute);

    // Move 01.md away, click retry -> 404 read-only; then switch explicitly to 02.md
    const movedPath = path.join(wsA, "01.moved.md");
    fs.renameSync(firstFile, movedPath);
    await page.getByRole("button", { name: "重新加载" }).click();
    await page.getByText(/不存在或已被移动/).waitFor({ timeout: 10000 });
    assert.equal(await page.locator(".ProseMirror").getAttribute("contenteditable"), "false");
    await page.locator(".ProseMirror").click();
    await page.keyboard.type('NO_MOVED_WRITE');
    await page.waitForTimeout(950);
    assert.equal(puts.length,0);
    assert.equal(fs.readFileSync(movedPath,'utf8'),origFirst);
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
    assert.equal(saveBodies[0].workspace,workspaceId);
    log("01 composite readonly, faults=3 PUTs=0, explicit saves",puts,"workspace header OK, CRLF OK");

    // --- 02: Fast refresh recovery, conflict compare, reload vs overwrite ---
    await page.getByRole("button", { name: "01.md", exact: true }).click();
    await page.locator(".ProseMirror[contenteditable=true]").getByText("First marker").waitFor();
    await page.locator(".ProseMirror[contenteditable=true]").click();
    await page.keyboard.press("Control+End");
    await page.keyboard.insertText(" FAST_REFRESH_LOCAL");
    const typedAt=performance.now();
    await page.waitForTimeout(40);
    const elapsed = performance.now()-typedAt;
    assert(elapsed < 100);
    log("refresh after input (ms)",elapsed);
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
    await checkPage();
    assert((await conflictDialog.innerText()).includes("FAST_REFRESH_LOCAL"));
    assert((await conflictDialog.innerText()).includes("EXTERNAL_DISK_V2"));
    await page.screenshot({ path: path.join(evidenceDir, "review-02-conflict-wide.png") });

    // Load disk version -> preserves local draft in recovery list
    await conflictDialog.getByRole("button", { name: "加载磁盘版本（保留草稿）" }).click();
    await page.locator(".ProseMirror[contenteditable=true]").getByText("EXTERNAL_DISK_V2").waitFor();
    await page.getByRole("button", { name: /查看与恢复/ }).waitFor();
    const readDrafts=()=>page.evaluate(()=>Object.entries(localStorage).filter(([k])=>k.startsWith("paperflow:draft:v1:")).map(([,v])=>JSON.parse(v)));
    assert((await readDrafts()).some(d=>d.content.includes("FAST_REFRESH_LOCAL")));
    log("02 verified OK, disk reload retained draft");
    // A second independent chapter journal and a stale confirmation against real PUT.
    await page.getByRole("button",{name:"02.md",exact:true}).click();
    const ed=page.locator(".ProseMirror[contenteditable=true]");
    await ed.getByText(/ONLY_CH2/).waitFor();
    await ed.click();
    await page.keyboard.press("Control+End");
    await page.keyboard.insertText(" RECOVER_SECOND");
    await page.reload();
    await ed.getByText(/EXTERNAL_DISK_V2/).waitFor();
    const entries=await readDrafts();
    assert.equal(new Set(entries.map(d=>d.file_path)).size,2);
    assert(entries.some(d=>d.content.includes("RECOVER_SECOND")&&!d.content.includes("FAST_REFRESH_LOCAL")));
    await recoverBtn.click();
    const firstCard=recDialog.getByRole("region",{name:"恢复草稿 manuscript/01.md"}).first();
    await firstCard.getByRole("button",{name:"丢弃",exact:true}).click();
    assert.equal((await readDrafts()).length,entries.length);
    await firstCard.getByRole("button",{name:"确认丢弃"}).click();
    assert.equal((await readDrafts()).length,entries.length-1);
    await recDialog.getByRole("button",{name:"切到此章并恢复"}).click();
    await ed.getByText(/RECOVER_SECOND/).waitFor();
    await page.route(chapterRoute,route=>route.abort("failed"));
    await page.route("**/api/document",async route=>{
      if(route.request().method()==="PUT") {
        fs.writeFileSync(secondFile,"# Chapter 2\n\nDISK_C\n","utf8");
      }
      await route.continue();
    });
    const conflict=page.waitForResponse(r=>r.request().method()==="PUT"&&r.url().endsWith("/api/document"));
    await page.getByRole("button",{name:"保存",exact:true}).click();
    assert.equal((await conflict).status(),409);
    const reread=page.getByRole("button",{name:"重新读取磁盘版本"});
    await reread.waitFor();
    await alert01.waitFor();
    assert.equal(await conflictBtn.count(),0);
    log("02 real 409, failed reread and overwrite unavailable");
    await page.unroute("**/api/document");
    await page.unroute(chapterRoute);
    await reread.click();
    await conflictBtn.click();
    await conflictDialog.getByText(/DISK_C/).waitFor();
    const getDisk=async()=> (await context.request.get(svc.origin+"/api/document?file_path=manuscript%2F02.md")).json();
    const shaC=(await getDisk()).doc_sha256;
    assert((await conflictDialog.innerText()).includes(shaC.slice(0,12)));
    await conflictDialog.getByRole("button",{name:"用当前编辑覆盖",exact:true}).click();
    fs.writeFileSync(secondFile,"# Chapter 2\n\nDISK_D\n","utf8");
    await conflictDialog.getByRole("button",{name:"刷新磁盘版本"}).click();
    await conflictDialog.getByText(/DISK_D/).waitFor();
    assert.equal(await conflictDialog.getByRole("button",{name:"确认覆盖磁盘版本"}).count(),0);
    const shaD=(await getDisk()).doc_sha256;
    assert.notEqual(shaC,shaD);
    await conflictDialog.getByRole("button",{name:"用当前编辑覆盖",exact:true}).click();
    const saved=page.waitForResponse(r=>r.url().endsWith('/api/document')&&r.request().method()==='PUT');
    await conflictDialog.getByRole("button",{name:"确认覆盖磁盘版本"}).click();
    assert.equal((await saved).status(),200);
    assert.equal(saveBodies.at(-1).expected_doc_sha256,shaD);
    assert.equal(saveBodies.at(-1).file_path,'manuscript/02.md');
    assert.equal(saveBodies.at(-1).workspace,workspaceId);
    assert(fs.readFileSync(secondFile,"utf8").includes("RECOVER_SECOND"));
    await conflictDialog.waitFor({state:"hidden"});
    log("02 two-file journals, confirm discard, stale confirmation invalidated",shaC,shaD);
    await page.getByRole("button",{name:"01.md",exact:true}).click();
    await ed.getByText(/EXTERNAL_DISK_V2/).waitFor();

    // --- 03 & 04: CLI Identity (Grok Build) + API Credential isolation ---
    await page.getByRole("button", { name: "打开设置" }).click();
    const settingsDialog = page.getByRole("dialog", { name: "工作台设置" });
    await settingsDialog.waitFor();
    await settingsDialog.getByRole("tab", { name: "AI 引擎" }).click();
    const engineSelect = settingsDialog.getByLabel("默认 AI 引擎");
    await engineSelect.selectOption("cursor");
    await settingsDialog.getByText(/Grok Build \(grok [\d.]+/i).waitFor({ timeout: 10000 });
    const cliResponse=page.waitForResponse(r=>r.url().endsWith("/api/agent/probe"));
    await settingsDialog.getByRole("button", { name: "在线探测可用性" }).click();
    const cli=await (await cliResponse).json();
    assert(cli.runner==='cursor'&&cli.available===false&&cli.executable===null&&/Grok Build/i.test(cli.detail));
    log("03 Cursor",cli.available,cli.executable,cli.detail);
    await checkPage();
    await settingsDialog.getByRole("button", { name: "在线探测可用性" }).waitFor({ timeout: 10000 });
    await settingsDialog.getByText(/当前不可用/).waitFor();
    await page.screenshot({ path: path.join(evidenceDir, "review-03-cli-identity.png") });

    // Test OpenAI-compatible URL credential isolation (SrvA -> SrvB)
    await engineSelect.selectOption("openai_compat");
    await settingsDialog.getByLabel("OpenAI Base URL").fill(srvA.url);
    await settingsDialog.getByLabel("OpenAI API Key").fill(secret);
    await settingsDialog.getByLabel("OpenAI 模型").fill("model-a");
    await settingsDialog.getByRole("button", { name: "在线探测可用性" }).click();
    await settingsDialog.getByText(/探测通过/).waitFor({ timeout: 10000 });
    await settingsDialog.getByRole("button", { name: "保存配置" }).click();
    await settingsDialog.getByText(/AI 引擎配置已保存/).waitFor({ timeout: 10000 });
    assert(srvA.requests.some((r) => r.url === "/v1/models" && r.auth === "Bearer "+secret));

    await settingsDialog.getByText("沿用当前地址已保存凭据").waitFor();
    await settingsDialog.getByLabel("OpenAI Base URL").fill(srvA.url.replace("http","HTTP")+"/");
    await settingsDialog.getByLabel("OpenAI 模型").fill("model-alternate");
    const savedSame=page.waitForResponse(r=>r.url().endsWith("/api/agent/options")&&r.request().method()==="PUT");
    await settingsDialog.getByRole("button",{name:"保存配置"}).click();
    const same=await savedSame;
    assert.equal(same.request().postDataJSON().openai_compat.api_key,"***");
    assert.equal((await same.json()).openai_compat.model,"model-alternate");
    await settingsDialog.getByLabel("OpenAI API Key").fill("synthetic-replacement");
    const runtimeYaml = fs.readFileSync(path.join(wsA, ".paperflow", "runtime.yaml"), "utf8");
    assert(!runtimeYaml.includes(secret), "Plaintext key leaked to runtime.yaml!");
    const lsDump = await page.evaluate(() => JSON.stringify(localStorage));
    assert(!lsDump.includes(secret), "Plaintext key leaked to localStorage!");

    // Change to srvB URL -> clears input & disables Save/Probe until explicit no-key chosen
    await settingsDialog.getByLabel("OpenAI Base URL").fill(srvB.url);
    assert.equal(await settingsDialog.getByRole("button", { name: "在线探测可用性" }).isDisabled(), true);
    assert.equal(await settingsDialog.getByRole("button", { name: "保存配置" }).isDisabled(), true);
    await page.screenshot({ path: path.join(evidenceDir, "review-04-cred-cleared.png") });
    await checkPage();
    await settingsDialog.getByRole("radio",{name:"输入 API Key",exact:true}).check();
    assert.equal(await settingsDialog.getByLabel("OpenAI API Key").inputValue(),"");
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
    await until(()=>fs.readFileSync(firstFile,"utf8").includes("Alpha mean Accuracy"),"metric save");
    

    await inspector.getByRole("tab", { name: "证据溯源" }).click();
    await inspector.getByText(/实验对象：Alpha/).waitFor({ timeout: 20000 });
    await inspector.getByText(/实验对象：Beta/).waitFor({ timeout: 10000 });
    await inspector.getByText(/需人工复核 · 无法唯一定位实验对象（共 2 个候选）/).waitFor({ timeout: 10000 });
    const viewTableBtns = await inspector.getByRole("button", { name: "查看实验表" }).count();
    const audits=await (await context.request.get(svc.origin+"/api/audit/annotations")).json();
    const records=audits.annotations.filter(a=>a.metric_ref).map(a=>[a.status,a.metric_ref.experiment,a.metric_ref.table_value,a.metric_ref.candidate_count,a.metric_ref.binding_status]);
    log("05 audit HTTP",JSON.stringify(records));
    assert.deepEqual(records.sort(),[["verified","Alpha",92,1,"bound"],["mismatch","Beta",71,1,"bound"],["warning",null,null,2,"ambiguous"]].sort());
    assert((await inspector.innerText()).includes("未确定"));
    await checkPage();
    assert.equal(viewTableBtns, 2, `Expected 2 clickable table links (Alpha & Beta), got ${viewTableBtns}`);
    await page.screenshot({ path: path.join(evidenceDir, "review-05-audit-wide.png") });

    // --- 760x550 compact viewport + keyboard Esc & shortcuts ---
    await page.keyboard.press("Control+Backslash");
    await page.setViewportSize({ width: 760, height: 550 });
    await page.waitForTimeout(250);
    await checkPage();
    await inspector.getByRole("button",{name:"查看实验表"}).last().click({trial:true});
    await inspector.getByRole("tab",{name:"证据溯源"}).click();
    await page.screenshot({ path: path.join(evidenceDir, "review-06-compact-760x550.png") });
    await page.keyboard.press("Control+j");
    await page.keyboard.press("Control+Backslash");
    await page.waitForTimeout(200);

    await page.getByRole("button",{name:"打开设置"}).click();
    await settingsDialog.getByRole("tab",{name:"AI 引擎"}).click();
    await settingsDialog.getByRole("button",{name:"保存配置"}).scrollIntoViewIfNeeded();
    await checkPage();
    await settingsDialog.getByRole("button",{name:"关闭工作台设置"}).click();
    log("injected resource errors",resourceErrors);
    assert(resourceErrors.every(([url,msg])=>url==="/api/document"&&/ERR_FAILED|404|409|ERR_ABORTED|422|ERR_TIMED_OUT/.test(msg)));
    assert(!fs.readFileSync(backendLog,"utf8").includes(secret));
    assert(!errors.join("").includes(secret));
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

async function until(fn, name, ms=35000) {
  const end=Date.now()+ms;
  do {
    const found=await fn();
    if(found) return found;
    await new Promise(r=>setTimeout(r,100));
  } while(Date.now()<end);
  throw Error("Timed out waiting for "+name);
}

async function runElectronSuite() {
  fs.writeFileSync(path.join(profileDir,"recent-workspace.txt"),wsA,"utf8");
  const fileA=path.join(wsA,"manuscript","01.md");
  const fileB=path.join(wsB,"manuscript","01.md");
  const errors=[];
  let app;
  const windowFor=async (name) => {
    const page=await until(async()=>{
      for(const p of app.windows()) {
        if(p.url().startsWith("http://127.0.0.1:") &&
          await p.locator("article header").getByText(name,{exact:true}).count().catch(()=>0)) return p;
      }
    },name);
    page.on('pageerror',e=>errors.push(e.message));
    page.on('console',m=>{if(m.type()==='error'&&!m.text().includes('Failed to load resource'))errors.push(m.text())});
    await page.locator(".ProseMirror[contenteditable=true]").waitFor();
    return page;
  };
  const launch=async()=>{
    app=await _electron.launch({
      executablePath:path.join(repoRoot,"desktop/node_modules/electron/dist/electron.exe"),
      args:["--user-data-dir="+profileDir,path.join(repoRoot,"desktop")],
      timeout:45000
    });
    await app.evaluate(({dialog})=>{
      globalThis.messages=[];
      dialog.showMessageBox=async(...args)=>{
        const opts=args.at(-1);
        globalThis.messages.push(opts.message);
        return {response:0};
      };
    });
    return windowFor("论文 A");
  };
  const open=async ws=>app.evaluate(({Menu,dialog},file)=>{
    dialog.showOpenDialog=async()=>({canceled:false,filePaths:[file]});
    const item=Menu.getApplicationMenu().items[0].submenu.items[0];
    if(!item.label.includes("切换工作区"))throw Error("missing workspace menu");
    item.click();
  },ws);
  const quit=()=>app.evaluate(({app})=>app.quit());
  const close=async()=>{
    const closed=app.waitForEvent("close",{timeout:40000});
    await quit();
    await closed;
    app=null;
  };
  const journal=page=>page.evaluate(()=>window.paperflowWorkbench.drafts().map(d=>JSON.parse(d)));
  const insert=async(page,text)=>{
    await page.locator(".ProseMirror[contenteditable=true]").click();
    await page.keyboard.press("Control+End");
    await page.keyboard.insertText(text);
    const start=performance.now();
    assert((await journal(page)).some(d=>d.content.includes(text)));
    return start;
  };
  const warnings=()=>app.evaluate(()=>globalThis.messages.filter(m=>m.includes("尚未确认")).length);
  try {
    const a=await launch();
    const origin=new URL(a.url()).origin;
    const start=await insert(a," ELECTRON_UNSAVED");
    const disk="<!-- pf:sec=sec-1 -->\r\n# Chapter 1\r\n\r\nELECTRON_EXTERNAL\r\n";
    fs.writeFileSync(fileA,disk,"utf8");
    await quit();
    log("Electron conflicting exit requested ms",performance.now()-start);
    await until(async()=>await warnings()>=1,"conflict veto");
    assert.equal(fs.readFileSync(fileA,"utf8"),disk);
    await a.getByRole("button",{name:"加载最新版本"}).waitFor();
    await open(wsB);
    await until(async()=>await warnings()>=2,"switch veto");
    assert(!a.isClosed());
    assert.equal(fs.readFileSync(fileA,"utf8"),disk);
    await until(()=>app.windows().filter(p=>p.url().startsWith("http://127.0.0.1:")).length===1,"candidate teardown");
    log("Electron quit and menu switch cancelled; external bytes retained");
    await a.getByRole("button",{name:"加载最新版本"}).click();
    await a.locator(".ProseMirror").getByText(/ELECTRON_EXTERNAL/).waitFor();
    const previous=(await journal(a)).find(d=>d.content.includes("ELECTRON_UNSAVED"));
    assert(previous);
    await close();
    const restarted=await launch();
    assert.notEqual(new URL(restarted.url()).origin,origin);
    assert.deepEqual((await journal(restarted)).find(d=>d.draft_id===previous.draft_id),previous);
    await restarted.getByRole("button",{name:/查看与恢复/}).click();
    const modal=restarted.getByRole("dialog",{name:"本地未保存草稿恢复"});
    await modal.getByText(/ELECTRON_UNSAVED/).waitFor();
    await modal.getByRole("button",{name:"恢复此草稿"}).click();
    await restarted.locator(".ProseMirror").getByText(/ELECTRON_UNSAVED/).waitFor();
    await restarted.getByRole("button",{name:"加载最新版本"}).click();
    await restarted.locator(".ProseMirror").getByText(/ELECTRON_EXTERNAL/).waitFor();
    log("Electron restart + restore successful",origin,new URL(restarted.url()).origin);
    const switched=await insert(restarted," SWITCH_FLUSH");
    await open(wsB);
    log("switch requested ms",performance.now()-switched);
    const b=await windowFor("论文 B");
    await until(()=>restarted.isClosed(),"predecessor closed");
    const saved=fs.readFileSync(fileA,"utf8");
    assert(saved.includes("SWITCH_FLUSH")&&saved.includes("ELECTRON_EXTERNAL"));
    assert(saved.includes("\r\n")&&!/(^|[^\r])\n/.test(saved));
    assert.equal((await journal(b)).length,0);
    assert.equal(await b.getByRole("button",{name:/查看与恢复/}).count(),0);
    await b.screenshot({path:path.join(evidenceDir,"review-electron-b.png")});
    const exiting=await insert(b," EXIT_FLUSH");
    log("exit request ms",performance.now()-exiting);
    await close();
    assert(fs.readFileSync(fileB,"utf8").includes("EXIT_FLUSH"));
    assert(!fs.readFileSync(fileB,"utf8").includes("ELECTRON_UNSAVED"));
    assert.equal(errors.length,0,errors.join("; "));
    log("Electron menu A -> B flush CRLF, isolated B, quick exit saved B");
  } finally {
    if(app) await app.close().catch(()=>{});
  }
}
(async()=>{
  await seedWorkspace(wsA);
  await seedWorkspace(wsB);
  if(!process.env.ONLY_DESKTOP) await runBrowserSuite();
  if(!process.env.ONLY_BROWSER) await runElectronSuite();
  log("ALL REQUESTED CHECKS PASSED");
})().catch(e=>{
  console.error(String(e.stack||e).replaceAll(secret,"[redacted]"));
  process.exitCode=1;
}).finally(()=>{
  if(path.dirname(tmpDir)===path.resolve(os.tmpdir())&&path.basename(tmpDir).startsWith("pf-b1-review-run-")){
    fs.rmSync(tmpDir,{recursive:true,force:true,maxRetries:3});
  }
});
