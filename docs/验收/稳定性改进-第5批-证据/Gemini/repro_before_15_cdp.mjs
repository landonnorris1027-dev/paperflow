import fs from "node:fs";
import os from "node:os";
import path from "node:path";
import { spawn, execFileSync } from "node:child_process";

const CHROME_PATH = "C:\\Program Files\\Google\\Chrome\\Application\\chrome.exe";
const REPO = "D:\\vibe-coding\\paperflow";
const EVIDENCE_DIR = path.join(REPO, "docs", "验收", "稳定性改进-第5批-证据", "Gemini");

class CdpClient {
  constructor(wsUrl) {
    this.ws = new WebSocket(wsUrl);
    this.nextId = 1;
    this.pending = new Map();
    this.requests = [];
    this.ws.addEventListener("message", (ev) => {
      const msg = JSON.parse(ev.data.toString());
      if (msg.id && this.pending.has(msg.id)) {
        const { resolve, reject } = this.pending.get(msg.id);
        this.pending.delete(msg.id);
        if (msg.error) reject(new Error(JSON.stringify(msg.error)));
        else resolve(msg.result);
      } else if (msg.method === "Network.requestWillBeSent") {
        const req = msg.params?.request;
        if (req && (/\/api\/document/.test(req.url) || /\/api\/word\/export/.test(req.url) || /\/api\/migrations/.test(req.url))) {
          this.requests.push({ t: Date.now(), method: req.method, url: req.url });
        }
      }
    });
  }
  async open() {
    await new Promise((res, rej) => {
      this.ws.addEventListener("open", res, { once: true });
      this.ws.addEventListener("error", rej, { once: true });
    });
    await this.call("Runtime.enable");
    await this.call("Page.enable");
    await this.call("Network.enable");
  }
  call(method, params = {}) {
    const id = this.nextId++;
    return new Promise((resolve, reject) => {
      this.pending.set(id, { resolve, reject });
      this.ws.send(JSON.stringify({ id, method, params }));
    });
  }
  async evalJs(expr) {
    const res = await this.call("Runtime.evaluate", { expression: `(() => {\n${expr}\n})()`, awaitPromise: true, returnByValue: true });
    if (res.exceptionDetails) throw new Error(JSON.stringify(res.exceptionDetails));
    return res.result?.value;
  }
  async waitFor(fnExpr, timeoutMs = 15000) {
    const deadline = Date.now() + timeoutMs;
    while (Date.now() < deadline) {
      const val = await this.evalJs(fnExpr);
      if (val) return val;
      await new Promise((r) => setTimeout(r, 80));
    }
    throw new Error("Timeout waiting for: " + fnExpr);
  }
  close() { this.ws.close(); }
}

async function run() {
  const srvScript = path.join(EVIDENCE_DIR, "repro_before_15_server.py");
  const srv = spawn("uv", ["run", "python", srvScript], { cwd: REPO, stdio: ["pipe", "pipe", "pipe"] });
  const userDataDir = fs.mkdtempSync(path.join(os.tmpdir(), "pf-b5-repro15-chrome-"));
  let chrome = null;
  let cdp = null;
  const logs = ["=== ITEM 15 PRE-FIX REPRODUCTION ==="];
  try {
    const meta = await new Promise((resolve, reject) => {
      let buf = "";
      srv.stdout.on("data", (d) => {
        buf += d.toString();
        const nl = buf.indexOf("\n");
        if (nl >= 0) resolve(JSON.parse(buf.slice(0, nl)));
      });
      srv.stderr.on("data", (d) => process.stderr.write(d.toString()));
      setTimeout(() => reject(new Error("server timeout")), 30000);
    });

    const cdpPort = 9325;
    chrome = spawn(CHROME_PATH, [
      `--remote-debugging-port=${cdpPort}`,
      `--user-data-dir=${userDataDir}`,
      "--headless=new",
      "--disable-gpu",
      "--no-first-run",
      meta.url,
    ], { stdio: "ignore" });

    let wsUrl = null;
    for (let i = 0; i < 60; i++) {
      try {
        const list = await (await fetch(`http://127.0.0.1:${cdpPort}/json`)).json();
        const page = list.find((t) => t.type === "page");
        if (page?.webSocketDebuggerUrl) { wsUrl = page.webSocketDebuggerUrl; break; }
      } catch {}
      await new Promise((r) => setTimeout(r, 150));
    }
    if (!wsUrl) throw new Error("No Chrome CDP websocket");

    cdp = new CdpClient(wsUrl);
    await cdp.open();
    await cdp.waitFor(`return document.querySelector('.ProseMirror') !== null;`);

    // 1. Focus ProseMirror, insert MARKER_ONE and wait for save
    await cdp.evalJs(`
      const pm = document.querySelector('.ProseMirror');
      pm.focus();
      const range = document.createRange();
      range.selectNodeContents(pm);
      range.collapse(false);
      const sel = window.getSelection();
      sel.removeAllRanges();
      sel.addRange(range);
      document.execCommand('insertText', false, ' MARKER_ONE_SAVED');
    `);
    await cdp.waitFor(`return document.body.innerText.includes('已保存') && !document.body.innerText.includes('未保存');`, 8000);
    await new Promise((r) => setTimeout(r, 300));
    cdp.requests = [];

    // 2. Immediately type MARKER_TWO_LATEST and click Word Export!
    await cdp.evalJs(`
      const pm = document.querySelector('.ProseMirror');
      pm.focus();
      document.execCommand('insertText', false, ' MARKER_TWO_LATEST');
      const wordBtn = Array.from(document.querySelectorAll('button')).find(b => b.textContent.includes('Word'));
      wordBtn.click();
    `);
    await cdp.waitFor(`return Array.from(document.querySelectorAll('button')).some(b => b.textContent.trim() === '导出 Word');`);
    await cdp.evalJs(`
      const expBtn = Array.from(document.querySelectorAll('button')).find(b => b.textContent.trim() === '导出 Word');
      expBtn.click();
    `);
    await cdp.waitFor(`return document.body.innerText.includes('已导出：');`);
    // Wait a little for the delayed PUT /api/document to also complete
    await new Promise((r) => setTimeout(r, 1200));

    const reqOrderWord = cdp.requests.map((r) => `${r.method} ${new URL(r.url).pathname}`);
    const diskTextAfterWord = fs.readFileSync(path.join(meta.workspace, "manuscript", "paper.md"), "utf-8");
    const docxPath = path.join(meta.workspace, "submissions", "paper.docx");
    const docxXml = execFileSync("uv", [
      "run", "python", "-c",
      `import zipfile, sys; z=zipfile.ZipFile(sys.argv[1]); print(z.read('word/document.xml').decode('utf-8'))`,
      docxPath,
    ], { cwd: REPO, encoding: "utf-8" });

    logs.push(`[15-word] request_order=${JSON.stringify(reqOrderWord)}`);
    logs.push(`[15-word] disk_has_MARKER_TWO=${diskTextAfterWord.includes("MARKER_TWO_LATEST")}`);
    logs.push(`[15-word] docx_has_MARKER_ONE=${docxXml.includes("MARKER_ONE_SAVED")} docx_has_MARKER_TWO=${docxXml.includes("MARKER_TWO_LATEST")}`);

    // Close modal & test LaTeX entry
    await cdp.evalJs(`
      const closeBtn = Array.from(document.querySelectorAll('button')).find(b => b.getAttribute('aria-label') === '关闭' || b.textContent.includes('关闭'));
      if (closeBtn) closeBtn.click();
    `);
    await new Promise((r) => setTimeout(r, 300));
    cdp.requests = [];

    await cdp.evalJs(`
      const pm = document.querySelector('.ProseMirror');
      pm.focus();
      document.execCommand('insertText', false, ' MARKER_THREE_LATEX');
      const texBtn = Array.from(document.querySelectorAll('button')).find(b => b.textContent.includes('LaTeX'));
      texBtn.click();
    `);
    await cdp.waitFor(`return Array.from(document.querySelectorAll('button')).some(b => b.textContent.includes('生成期刊 LaTeX 分支'));`);
    await cdp.evalJs(`
      const genBtn = Array.from(document.querySelectorAll('button')).find(b => b.textContent.includes('生成期刊 LaTeX 分支'));
      genBtn.click();
    `);
    await new Promise((r) => setTimeout(r, 1500));
    const reqOrderLatex = cdp.requests.map((r) => `${r.method} ${new URL(r.url).pathname}`);
    logs.push(`[15-latex] request_order=${JSON.stringify(reqOrderLatex)}`);

    const out = logs.join("\n");
    console.log(out);
    fs.writeFileSync(path.join(EVIDENCE_DIR, "before_15.log"), out + "\n", "utf-8");
  } finally {
    if (cdp) cdp.close();
    if (chrome) {
      chrome.kill();
      await new Promise((r) => setTimeout(r, 400));
    }
    srv.stdin.end();
    srv.kill();
    try { fs.rmSync(userDataDir, { recursive: true, force: true }); } catch {}
  }
}

run().catch((e) => { console.error(e); process.exit(1); });
