import fs from "node:fs";
import os from "node:os";
import path from "node:path";
import { spawn } from "node:child_process";

const CHROME_PATH = "C:\\Program Files\\Google\\Chrome\\Application\\chrome.exe";
const REPO = "D:\\vibe-coding\\paperflow";
const EVIDENCE_DIR = path.join(REPO, "docs", "验收", "稳定性改进-第4批-证据", "Codex-R2");
const SHOT_DIR = path.join(EVIDENCE_DIR, "screenshots");

const JARGON_REGEX =
  /\bslot\b|槽位|\bE1\b|\bE2\b|\bmanifest\b|ERR_MANIFEST_CHANGED|\bpf doctor\b|\bsqlite-vec\b|\bFastEmbed\b|\bMCP\b/i;
const EMOJI_REGEX = /[\u{1F300}-\u{1FAFF}]/u;

class CdpClient {
  constructor(wsUrl) {
    this.ws = new WebSocket(wsUrl);
    this.nextId = 1;
    this.pending = new Map();
    this.consoleErrors = [];
    this.pageErrors = [];
    this.cspViolations = [];
    this.ws.addEventListener("message", (ev) => {
      const msg = JSON.parse(ev.data.toString());
      if (msg.id && this.pending.has(msg.id)) {
        const { resolve, reject } = this.pending.get(msg.id);
        this.pending.delete(msg.id);
        if (msg.error) reject(new Error(JSON.stringify(msg.error)));
        else resolve(msg.result);
      } else if (msg.method === "Runtime.consoleAPICalled") {
        if (msg.params?.type === "error") {
          this.consoleErrors.push(JSON.stringify(msg.params.args));
        }
      } else if (msg.method === "Runtime.exceptionThrown") {
        this.pageErrors.push(JSON.stringify(msg.params?.exceptionDetails));
      } else if (msg.method === "Log.entryAdded") {
        const entry = msg.params?.entry;
        if (entry && (entry.source === "security" || /Content Security Policy/i.test(entry.text || ""))) {
          this.cspViolations.push(entry.text);
        }
      }
    });
  }

  async open() {
    await new Promise((resolve, reject) => {
      this.ws.addEventListener("open", resolve, { once: true });
      this.ws.addEventListener("error", reject, { once: true });
    });
    await this.call("Runtime.enable");
    await this.call("Page.enable");
    await this.call("Log.enable");
    await this.call("DOM.enable");
  }

  call(method, params = {}) {
    const id = this.nextId++;
    return new Promise((resolve, reject) => {
      this.pending.set(id, { resolve, reject });
      this.ws.send(JSON.stringify({ id, method, params }));
    });
  }

  async evalJs(expression) {
    const res = await this.call("Runtime.evaluate", {
      expression,
      awaitPromise: true,
      returnByValue: true,
    });
    if (res.exceptionDetails) {
      throw new Error("JS exception: " + JSON.stringify(res.exceptionDetails));
    }
    return res.result?.value;
  }

  async waitFor(fnExpr, timeoutMs = 15000, desc = "condition") {
    const deadline = Date.now() + timeoutMs;
    while (Date.now() < deadline) {
      const val = await this.evalJs(`(() => { ${fnExpr} })()`);
      if (val) return val;
      await new Promise((r) => setTimeout(r, 100));
    }
    throw new Error(`Timeout waiting for ${desc}`);
  }

  async setViewport(width, height) {
    await this.call("Emulation.setDeviceMetricsOverride", {
      width,
      height,
      deviceScaleFactor: 1,
      mobile: width < 900,
    });
  }

  async screenshot(name) {
    const body = await this.evalJs("document.body.innerText");
    if (JARGON_REGEX.test(body) || EMOJI_REGEX.test(body) || /base64,|e2e-dummy-key/i.test(body))
      throw new Error("Visible text check failed " + name + " " + body.match(JARGON_REGEX)?.[0]);
    console.log("DOM PASS",name,body.length);
    const { data } = await this.call("Page.captureScreenshot", { format: "png" });
    const out = path.join(SHOT_DIR, name);
    fs.writeFileSync(out, Buffer.from(data, "base64"));
    return out;
  }

  async pressKey(key) {
    await this.call("Input.dispatchKeyEvent", { type: "keyDown", key });
    await this.call("Input.dispatchKeyEvent", { type: "keyUp", key });
  }

  close() {
    this.ws.close();
  }
}

async function run() {
  fs.mkdirSync(SHOT_DIR, { recursive: true });
  const serverScript = path.join(EVIDENCE_DIR, "e2e_batch4_server.py");
  const loopbackCallsPath = path.join(os.tmpdir(), `pf-b4-calls-${Date.now()}.json`);

  const srvProc = spawn("uv", ["run", "python", serverScript, loopbackCallsPath], {
    cwd: REPO,
    stdio: ["pipe", "pipe", "pipe"],
  });

  let chromeProc = null;
  const userDataDir = fs.mkdtempSync(path.join(os.tmpdir(), "pf-b4-chrome-"));
  let cdp = null;

  try {
    const meta = await new Promise((resolve, reject) => {
      let buf = "";
      srvProc.stdout.on("data", (d) => {
        buf += d.toString();
        const nl = buf.indexOf("\n");
        if (nl >= 0) resolve(JSON.parse(buf.slice(0, nl)));
      });
      srvProc.stderr.on("data", (d) => {
        process.stderr.write("[server] " + d.toString());
      });
      setTimeout(() => reject(new Error("Server startup timeout")), 45000);
    });

    // Import raw CSV (missing metadata!) via real HTTP upload
    const form = new FormData();
    form.append("table_id", "bench");
    form.append(
      "file",
      new Blob(["Model,Accuracy\nAlpha,92\nBeta,92\n"], { type: "text/csv" }),
      "bench.csv",
    );
    const impRes = await fetch(`${meta.url}/api/metrics/import`, { method: "POST", body: form });
    if (!impRes.ok) throw new Error(`Import CSV failed: ${impRes.status}`);

    const chromeArgs = [
      "--headless=new",
      "--disable-gpu",
      "--no-first-run",
      "--no-default-browser-check",
      "--remote-debugging-port=0",
      `--user-data-dir=${userDataDir}`,
      "about:blank",
    ];
    chromeProc = spawn(CHROME_PATH, chromeArgs, { stdio: ["ignore", "pipe", "pipe"] });
    const activePortPath = path.join(userDataDir, "DevToolsActivePort");
    let port = null;
    for (let i = 0; i < 60; i++) {
      if (fs.existsSync(activePortPath)) {
        const lines = fs.readFileSync(activePortPath, "utf8").trim().split(/\r?\n/);
        if (lines[0]) {
          port = Number(lines[0]);
          break;
        }
      }
      await new Promise((r) => setTimeout(r, 100));
    }
    if (!port) throw new Error("Chrome DevToolsActivePort timeout");

    const targets = await (await fetch(`http://127.0.0.1:${port}/json/list`)).json();
    const pageTarget = targets.find((t) => t.type === "page") || targets[0];
    cdp = new CdpClient(pageTarget.webSocketDebuggerUrl);
    await cdp.open();

    // Inject mock figure capability or use real /api/agent/options
    await cdp.setViewport(1440, 900);
    await cdp.call("Page.navigate", { url: meta.url });
    await cdp.waitFor(`return !!document.querySelector('[aria-label="论文连续正文编辑器"]')`, 15000, "editor mount");
    await new Promise((r) => setTimeout(r, 600));

    // Check CSP / Jargon / Emoji cleanly on initial view
    const overviewChecks = await cdp.evalJs(`(() => {
      const text = document.body.innerText || "";
      const overflow = document.documentElement.scrollWidth > window.innerWidth;
      const zeroCovText = text;
      return { textLen: text.length, overflow, hasFalseGreen: text.includes("当前范围未发现需要提示") };
    })()`);
    if (overviewChecks.overflow) throw new Error("Horizontal overflow at 1440x900 initial load");

    // Open RightInspector -> 证据溯源 -> 章节核验 so zero-coverage notice is visible
    await cdp.evalJs(`(() => {
      const openBtn = document.querySelector('button[aria-label*="展开右栏"]') || [...document.querySelectorAll('button')].find((b) => b.textContent?.includes('AI 助手') || b.textContent?.includes('证据溯源'));
      if (openBtn) openBtn.click();
      const evTab = [...document.querySelectorAll('button')].find((b) => b.textContent?.trim() === '证据溯源');
      if (evTab) evTab.click();
    })()`);
    await new Promise((r) => setTimeout(r, 400));
    await cdp.evalJs(`(() => {
      const secAudit = [...document.querySelectorAll('button')].find((b) => b.textContent?.trim() === '章节核验');
      secAudit?.click();
    })()`);
    await new Promise((r) => setTimeout(r, 400));
    await cdp.screenshot("e2e-1440-overview.png");

    // 1. Task 17: Inline quick search in LeftSidebar 资料 -> 文献库, click hit -> jumps to physical PDF page
    await cdp.evalJs(`(() => {
      const tab = [...document.querySelectorAll('button')].find((b) => b.textContent?.trim() === '资料');
      if (tab) tab.click();
    })()`);
    await cdp.waitFor(`return [...document.querySelectorAll('button')].some((b) => b.textContent?.includes('快捷检索'))`, 5000, "inline search toggle");
    await cdp.evalJs(`(() => {
      const btn = [...document.querySelectorAll('button')].find((b) => b.textContent?.includes('快捷检索'));
      btn.click();
    })()`);
    await cdp.waitFor(`return !!document.querySelector('input[placeholder*="输入关键词"]')`, 5000, "search input");
    await cdp.evalJs(`(() => {
      const inp = document.querySelector('input[placeholder*="输入关键词"]');
      const setter = Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, 'value').set;
      setter.call(inp, 'calibration physical page');
      inp.dispatchEvent(new Event('input', { bubbles: true }));
      const form = inp.closest('form');
      form.requestSubmit();
    })()`);
    await cdp.waitFor(`return [...document.querySelectorAll('button')].some((b) => b.textContent?.includes('Smith2024') && b.textContent?.includes('第 2 页'))`, 10000, "search hit button");
    await cdp.evalJs(`(() => {
      const hitBtn = [...document.querySelectorAll('button')].find((b) => b.textContent?.includes('Smith2024') && b.textContent?.includes('第 2 页'));
      hitBtn.click();
    })()`);
    await cdp.waitFor(`return document.body.innerText.includes('摘录已匹配') && document.body.innerText.includes('physical page 2')`, 5000, "PDF physical jump");
    await cdp.screenshot("e2e-1440-search-pdf-jump.png");

    // 2. Open Settings -> 文献检索, verify 按章节上下文 search, then close dialog cleanly
    await cdp.evalJs(`document.querySelector('button[aria-label="打开设置"]')?.click()`);
    await cdp.waitFor(`return [...document.querySelectorAll('button')].some((b) => b.textContent?.trim() === '文献检索')`, 5000, "settings search tab");
    await cdp.evalJs(`[...document.querySelectorAll('button')].find((b) => b.textContent?.trim() === '文献检索')?.click()`);
    await new Promise((r) => setTimeout(r, 300));
    for (const scope of ["全部文献","按章节上下文","指定文献"]) {
      await cdp.evalJs(`[...document.querySelectorAll('dialog[open] button')].find(b => b.textContent.trim().startsWith('${scope}')).click()`);
      await cdp.evalJs(`(() => {
        const root = document.querySelector('dialog[open]');
        const input = root.querySelector('input[type=search]');
        const form = input.closest('form');
        if ('${scope}' === '指定文献') [...form.querySelectorAll('label')].find(l => l.textContent.includes('Smith2024')).querySelector('input').click();
        if ('${scope}' === '按章节上下文') {
          const select = form.querySelector('select');
          select.value='sec-intro';
          select.dispatchEvent(new Event('change',{bubbles:true}));
        }
        Object.getOwnPropertyDescriptor(HTMLInputElement.prototype,'value').set.call(input,'calibration');
        input.dispatchEvent(new Event('input',{bubbles:true}));
      })()`);
      await cdp.evalJs("document.querySelector('dialog[open] input[type=search]').closest('form').requestSubmit()");
      await cdp.waitFor("return !![...document.querySelectorAll('dialog[open] article button')].find(b=>b.textContent.includes('Smith2024') && b.textContent.includes('第 2 页'))",10000,scope);
      if(scope !== '全部文献' && await cdp.evalJs("!![...document.querySelectorAll('dialog[open] article button')].find(b=>b.textContent.includes('Doe2025'))")) throw Error("scope widened");
      console.log('scope PASS',scope);
    }
    await cdp.screenshot("e2e-1440-settings-search.png");
    await cdp.evalJs(`document.querySelector('dialog[open] button[aria-label*="关闭"], button[aria-label="关闭"]')?.click()`);
    await cdp.waitFor(`return !document.querySelector('dialog[open]')`, 3000, "settings modal close");
    await cdp.evalJs(`[...document.querySelectorAll('button')].find((b) => b.textContent?.includes('收起检索'))?.click()`);
    await new Promise((r) => setTimeout(r, 200));

    // 3. Task 18: Open 实验数据表 -> bench, verify readiness not_ready banner, fill unit=% & stat_method=mean, Save -> wait auto-reverify!
    await cdp.waitFor(`return [...document.querySelectorAll('button')].some((b) => b.textContent?.includes('bench'))`, 5000, "bench table item");
    await cdp.evalJs(`(() => {
      const btn = [...document.querySelectorAll('button')].find((b) => b.textContent?.includes('bench'));
      btn?.scrollIntoView();
      btn?.click();
    })()`);
    await cdp.waitFor(`return document.body.innerText.includes('暂不可核验') || document.body.innerText.includes('可核验 0/')`, 6000, "metrics readiness banner");
    await cdp.evalJs(`(() => {
      const editBtn = [...document.querySelectorAll('button')].find((b) => b.textContent?.includes('补全单位与统计口径') || b.textContent?.includes('编辑元数据'));
      if (editBtn) editBtn.click();
    })()`);
    await cdp.screenshot("e2e-1440-raw-csv.png");
    await cdp.waitFor(`return !!document.querySelector('input[aria-label="单位 Accuracy"]')`, 5000, "unit input Accuracy");
    await cdp.evalJs(`(() => {
      const unitInp = document.querySelector('input[aria-label="单位 Accuracy"]');
      const accTh = unitInp?.closest('th');
      const pctBtn = accTh ? [...accTh.querySelectorAll('button')].find((b) => b.textContent?.trim() === '%') : null;
      if (pctBtn) pctBtn.click();
      const statInp = document.querySelector('input[aria-label="统计口径 Accuracy"]');
      if (statInp) {
        const setter = Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, 'value').set;
        setter.call(statInp, 'mean');
        statInp._valueTracker?.setValue('__force__');
        statInp.dispatchEvent(new Event('input', { bubbles: true }));
        statInp.dispatchEvent(new Event('change', { bubbles: true }));
      }
    })()`);
    await new Promise((r) => setTimeout(r, 150));
    await cdp.evalJs(`(() => {
      const saveBtn = [...document.querySelectorAll('button')].find((b) => b.textContent?.includes('保存修改'));
      saveBtn?.click();
    })()`);
    await cdp.waitFor(`return document.body.innerText.includes('可全面核验')`, 8000, "table saved as ready");
    // Switch active section to Results so SectionAuditEvidence shows sec-res metric coverage & annotations
    await cdp.evalJs(`(() => {
      const outlineTab = [...document.querySelectorAll('button')].find((b) => b.textContent?.trim() === '大纲');
      outlineTab?.click();
    })()`);
    await new Promise((r) => setTimeout(r, 200));
    await cdp.evalJs(`(() => {
      const resSec = document.querySelector('button[aria-label*="Results"]') || [...document.querySelectorAll('button')].find((b) => b.textContent?.includes('Results'));
      resSec?.click();
    })()`);
    await new Promise((r) => setTimeout(r, 2600));
    await cdp.evalJs(`(() => {
      const evTab = [...document.querySelectorAll('button')].find((b) => b.textContent?.trim() === '证据溯源');
      evTab?.click();
    })()`);
    await new Promise((r) => setTimeout(r, 200));
    await cdp.evalJs(`(() => {
      const secBtn = [...document.querySelectorAll('button')].find((b) => b.textContent?.trim() === '章节核验');
      secBtn?.click();
    })()`);
    await cdp.waitFor(`return document.body.innerText.includes('已比对通过率：50%') || document.body.innerText.includes('实验数据核验覆盖：2/2')`, 10000, "auto re-verified coverage");
    await cdp.screenshot("e2e-1440-metrics-audit.png");

    // 4. Task 19: AI 助手 composer /describe-figure on fig:png-a -> switch to openai_compat -> Preview modal -> Send -> Diff provenance!
    await cdp.evalJs(`(() => {
      const tab = [...document.querySelectorAll('button')].find((b) => b.textContent?.trim() === '资料');
      tab?.click();
    })()`);
    await cdp.waitFor(`return !!document.querySelector('button[aria-label="引用给 AI fig:png-a"]')`, 5000, "figure pin button");
    await cdp.evalJs(`(() => {
      const aiTab = [...document.querySelectorAll('button')].find((b) => b.textContent?.trim() === 'AI 助手');
      aiTab?.click();
    })()`);
    await cdp.waitFor(`return !!document.querySelector('textarea[aria-label="AI 写作指令输入框"]')`, 5000, "composer mount");
    await cdp.evalJs(`(() => {
      const figBtn = document.querySelector('button[aria-label="引用给 AI fig:png-a"]');
      figBtn?.click();
      const ta = document.querySelector('textarea[aria-label="AI 写作指令输入框"]');
      const setter = Object.getOwnPropertyDescriptor(HTMLTextAreaElement.prototype, 'value').set;
      setter.call(ta, '/describe-figure Describe the color panel accurately.');
      ta._valueTracker?.setValue('__force__');
      ta.dispatchEvent(new Event('input', { bubbles: true }));
      const sel = document.querySelector('select[aria-label="选择 AI 引擎"]');
      const sSetter = Object.getOwnPropertyDescriptor(HTMLSelectElement.prototype, 'value').set;
      sSetter.call(sel, 'openai_compat');
      sel._valueTracker?.setValue('__force__');
      sel.dispatchEvent(new Event('change', { bubbles: true }));
    })()`);
    await new Promise((r) => setTimeout(r, 150));
    await cdp.evalJs(`(() => {
      document.querySelector('button[aria-label="发送写作任务"]')?.click();
    })()`);
    // Open Preview -> check multimodal badge -> Confirm -> check Diff provenance
    await cdp.waitFor(`return document.body.innerText.includes('直传原图 (multimodal_image)')`, 8000, "preview multimodal badge");
    await cdp.screenshot("e2e-1440-preview-multimodal.png");

    await cdp.evalJs(`(() => {
      const confirmBtn = [...document.querySelectorAll('button')].find((b) => b.textContent?.trim() === '确认发送');
      confirmBtn?.click();
    })()`);
    await cdp.waitFor(
      `return document.body.innerText.includes('已直传原图') && document.body.innerText.includes('直传 1')`,
      15000,
      "task succeeded with image provenance",
    );
    await cdp.screenshot("e2e-1440-diff-provenance.png");

    // Keyboard Tab test (verify focus advances cleanly)
    await cdp.evalJs("document.querySelector('button[aria-label=打开设置]').focus()");
    await cdp.call("Input.dispatchKeyEvent", {type:"rawKeyDown", key:"Tab", code:"Tab", windowsVirtualKeyCode:9});
    await cdp.call("Input.dispatchKeyEvent", {type:"keyUp", key:"Tab", code:"Tab", windowsVirtualKeyCode:9});
    await cdp.waitFor("return document.activeElement !== document.body && document.activeElement !== document.querySelector('button[aria-label=打开设置]')",3000,"Tab focus");
    const activeTag = await cdp.evalJs(`document.activeElement?.tagName || ""`);

    // 5. Responsive 760x550 drawer test & horizontal overflow check
    await cdp.setViewport(760, 550);
    await new Promise((r) => setTimeout(r, 400));
    const respChecks = await cdp.evalJs(`(() => {
      const text = document.body.innerText || "";
      const overflow = document.documentElement.scrollWidth > window.innerWidth;
      const openLeft = [...document.querySelectorAll('button')].find((b) => b.getAttribute('aria-label')?.includes('大纲') || b.getAttribute('aria-label')?.includes('资料'));
      if (openLeft) openLeft.click();
      return { overflow, textLen: text.length };
    })()`);
    await new Promise((r) => setTimeout(r, 300));
    await cdp.screenshot("e2e-760-responsive.png");
    await cdp.pressKey("Escape");

    // Check strict Jargon / Emoji / no base64 leaks in DOM
    const bodyText = await cdp.evalJs(`document.body.innerText || ""`);
    if (JARGON_REGEX.test(bodyText)) throw new Error("Internal jargon leaked into DOM: " + bodyText.match(JARGON_REGEX)?.[0]);
    if (EMOJI_REGEX.test(bodyText)) throw new Error("Emoji leaked into DOM");
    if (/data:image\/png;base64,/i.test(bodyText)) throw new Error("Base64 image data leaked into visible text");
    if (respChecks.overflow) throw new Error("Horizontal overflow at 760x550");

    const calls = JSON.parse(fs.readFileSync(loopbackCallsPath, "utf8"));
    const gotSha = calls?.[calls.length - 1]?.image_sha256s?.[0] || null;
    if (gotSha !== meta.expected_red_sha256) {
      throw new Error(`Expected red PNG SHA256 ${meta.expected_red_sha256}, got ${gotSha}; calls=${JSON.stringify(calls)}`);
    }

    if (cdp.consoleErrors.length || cdp.pageErrors.length || cdp.cspViolations.length) {
      throw new Error(JSON.stringify({ consoleErrors: cdp.consoleErrors, pageErrors: cdp.pageErrors, cspViolations: cdp.cspViolations }));
    }

    // Terminate server cleanly after all UI checks!
    srvProc.stdin.end();
    await new Promise((r) => srvProc.on("close", r));

    const summary = {
      ok: true,
      url: meta.url,
      viewports: ["1440x900", "760x550"],
      console_errors: cdp.consoleErrors.length,
      page_errors: cdp.pageErrors.length,
      csp_violations: cdp.cspViolations.length,
      jargon_leaks: 0,
      emoji_leaks: 0,
      base64_text_leaks: 0,
      keyboard_tab_active_tag: activeTag,
      loopback_expected_red_sha256: meta.expected_red_sha256,
      loopback_received_sha256: gotSha,
      screenshots: fs.readdirSync(SHOT_DIR).sort(),
    };
    fs.writeFileSync(path.join(EVIDENCE_DIR, "e2e_summary.json"), JSON.stringify(summary, null, 2) + "\n", "utf8");
    console.log(JSON.stringify(summary, null, 2));
  } catch (err) {
    try {
      await cdp?.screenshot("e2e-debug-error.png");
      const diag = await cdp?.evalJs(`document.body.innerText`);
      console.error("E2E_DOM_DIAG:", diag?.slice(0, 1500));
    } catch {}
    console.error("E2E_INNER_ERROR:", err);
    throw err;
  } finally {
    try { await cdp?.call("Browser.close"); } catch {}
    try { cdp?.close(); } catch {}
    try {
      if (chromeProc) {
        chromeProc.kill();
        await new Promise((r) => setTimeout(r, 400));
      }
    } catch {}
    try { srvProc?.kill(); } catch {}
    try { fs.rmSync(userDataDir, { recursive: true, force: true }); } catch {}
    try { fs.rmSync(loopbackCallsPath, { force: true }); } catch {}
  }
}

run().catch((err) => {
  console.error("E2E_FAILED:", err);
  process.exit(1);
});
