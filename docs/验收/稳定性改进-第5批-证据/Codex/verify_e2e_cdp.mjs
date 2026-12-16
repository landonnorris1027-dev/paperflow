import fs from "node:fs";
import os from "node:os";
import path from "node:path";
import { spawn, execFileSync } from "node:child_process";

const CHROME_PATH = "C:\\Program Files\\Google\\Chrome\\Application\\chrome.exe";
const REPO = "D:\\vibe-coding\\paperflow";
const EVIDENCE_DIR = path.join(REPO, "docs", "验收", "稳定性改进-第5批-证据", "Codex");
const PROGRESS_LOG = path.join(EVIDENCE_DIR, "e2e_progress.log");
function step(name) {
  try {
    fs.appendFileSync(PROGRESS_LOG, `${new Date().toISOString()} ${name}\n`, "utf-8");
  } catch {}
}

class CdpClient {
  constructor(wsUrl) {
    this.ws = new WebSocket(wsUrl);
    this.nextId = 1;
    this.pending = new Map();
    this.requests = [];
    this.consoleErrors = [];
    this.pageErrors = [];
    this.serverErrors = [];
    this.ws.addEventListener("message", (ev) => {
      const msg = JSON.parse(ev.data.toString());
      if (msg.id && this.pending.has(msg.id)) {
        const { resolve, reject } = this.pending.get(msg.id);
        this.pending.delete(msg.id);
        if (msg.error) reject(new Error(JSON.stringify(msg.error)));
        else resolve(msg.result);
      } else if (msg.method === "Network.requestWillBeSent") {
        const req = msg.params?.request;
        if (req && req.url.startsWith("http://127.0.0.1")) {
          this.requests.push({ t: Date.now(), method: req.method, url: req.url, postData: req.postData?.slice(0, 120) });
        }
      } else if (msg.method === "Network.responseReceived") {
        const resp = msg.params?.response;
        if (resp && resp.url.startsWith("http://127.0.0.1") && resp.status >= 500) {
          this.serverErrors.push(`${resp.status} ${resp.url}`);
        }
      } else if (msg.method === "Runtime.consoleAPICalled" && msg.params?.type === "error") {
        this.consoleErrors.push(JSON.stringify(msg.params.args));
      } else if (msg.method === "Runtime.exceptionThrown") {
        this.pageErrors.push(JSON.stringify(msg.params.exceptionDetails));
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
    await this.call("DOM.enable");
    await this.call("Network.enable");
    await this.call("Emulation.setDeviceMetricsOverride", {
      width: 1440, height: 900, deviceScaleFactor: 1, mobile: false,
    });
  }
  call(method, params = {}, timeoutMs = 30000) {
    const id = this.nextId++;
    return new Promise((resolve, reject) => {
      const timer = setTimeout(() => {
        if (this.pending.has(id)) {
          this.pending.delete(id);
          reject(new Error(`CDP timeout: ${method} after ${timeoutMs}ms`));
        }
      }, timeoutMs);
      this.pending.set(id, {
        resolve: (v) => { clearTimeout(timer); resolve(v); },
        reject: (e) => { clearTimeout(timer); reject(e); },
      });
      this.ws.send(JSON.stringify({ id, method, params }));
    });
  }
  async armCspProbe() {
    return this.evalJs(`
      window.__cspViolations = 0;
      document.addEventListener('securitypolicyviolation', () => { window.__cspViolations++; });
      return true;
    `);
  }
  async evalJs(expr) {
    const res = await this.call("Runtime.evaluate", {
      expression: `(() => {\n${expr}\n})()`,
      awaitPromise: true,
      returnByValue: true,
    });
    if (res.exceptionDetails) throw new Error(JSON.stringify(res.exceptionDetails));
    return res.result?.value;
  }
  async waitFor(fnExpr, timeoutMs = 30000) {
    const deadline = Date.now() + timeoutMs;
    let lastError = null;
    while (Date.now() < deadline) {
      try {
        const val = await this.evalJs(fnExpr);
        if (val) return val;
      } catch (err) {
        lastError = err;
      }
      await new Promise((r) => setTimeout(r, 100));
    }
    let tail = lastError ? `\nLAST_ERROR: ${lastError.message || lastError}` : "";
    try {
      tail += await this.evalJs(`const d = Array.from(document.querySelectorAll('dialog, [role="dialog"]')).find(x => x.open || x.offsetParent !== null); return d ? ('DIALOG: ' + d.innerText) : ('BODY: ' + document.body.innerText.slice(0, 600));`);
    } catch {}
    tail += "\nREQS: " + JSON.stringify(this.requests.slice(-45).map(r => `${r.method} ${new URL(r.url).pathname} ${r.postData || ""}`));
    throw new Error("Timeout waiting for: " + fnExpr + "\n" + tail);
  }
  async screenshot(name) {
    const { data } = await this.call("Page.captureScreenshot", { format: "png" });
    fs.writeFileSync(path.join(EVIDENCE_DIR, name), Buffer.from(data, "base64"));
  }
  async pressKey(key, code, vk, modifiers = 0, text = undefined) {
    const base = { key, code, windowsVirtualKeyCode: vk, nativeVirtualKeyCode: vk, modifiers };
    await this.call("Input.dispatchKeyEvent", {
      type: text ? "keyDown" : "rawKeyDown",
      ...base,
      ...(text ? { text } : {}),
    });
    await this.call("Input.dispatchKeyEvent", { type: "keyUp", ...base });
  }
  async setFileOnInput(selector, filePath) {
    const doc = await this.call("DOM.getDocument");
    const node = await this.call("DOM.querySelector", { nodeId: doc.root.nodeId, selector });
    if (!node.nodeId) throw new Error("Missing input element: " + selector);
    await this.call("DOM.setFileInputFiles", { nodeId: node.nodeId, files: [filePath] });
  }
  close() { this.ws.close(); }
}

function pyEval(code, ...args) {
  return execFileSync("uv", ["run", "python", "-c", code, ...args], {
    cwd: REPO,
    encoding: "utf-8",
  }).trim();
}

async function run() {
  fs.writeFileSync(PROGRESS_LOG, "", "utf-8");
  step("start");
  const srvScript = path.join(EVIDENCE_DIR, "verify_e2e_server.py");
  const srv = spawn("uv", ["run", "python", srvScript], { cwd: REPO, stdio: ["pipe", "pipe", "pipe"] });
  const userDataDir = fs.mkdtempSync(path.join(os.tmpdir(), "pf-b5-e2e-chrome-"));
  let chrome = null;
  let cdp = null;
  const audit = { checks: {}, console_errors: [], page_errors: [], csp_violations: 0 };
  let cspTotal = 0;

  try {
    const meta = await new Promise((resolve, reject) => {
      let buf = "";
      srv.stdout.on("data", (d) => {
        buf += d.toString();
        const nl = buf.indexOf("\n");
        if (nl >= 0) resolve(JSON.parse(buf.slice(0, nl)));
      });
      srv.stderr.on("data", (d) => process.stderr.write(d.toString()));
      setTimeout(() => reject(new Error("server timeout")), 35000);
    });

    const cdpPort = 9335;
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
    await cdp.armCspProbe();
    await cdp.waitFor(`return document.querySelector('.ProseMirror') !== null;`);
    step("page ready");

    // ------------------------------------------------------------------
    // CHECK 1 (#15): Rapid edit -> immediate Word Export flushes save first
    // ------------------------------------------------------------------
    cdp.requests = [];
    await cdp.evalJs(`
      const pm = document.querySelector('.ProseMirror');
      pm.focus();
      const range = document.createRange();
      range.selectNodeContents(pm);
      range.collapse(false);
      const sel = window.getSelection();
      sel.removeAllRanges();
      sel.addRange(range);
      document.execCommand('insertText', false, ' MARKER_LAST_INPUT_15');
      const wordBtn = document.querySelector('button[aria-label="导师审阅 (Word)"]');
      wordBtn.click();
    `);
    await cdp.waitFor(`return Array.from(document.querySelectorAll('dialog button')).some(b => b.textContent.trim() === '导出 Word');`);
    await cdp.evalJs(`
      const pathIn = document.querySelector('dialog input[name="path"]');
      const nativeSet = Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, 'value').set;
      nativeSet.call(pathIn, 'submissions/e2e_15.docx');
      pathIn.dispatchEvent(new Event('input', { bubbles: true }));
      const expBtn = Array.from(document.querySelectorAll('dialog button')).find(b => b.textContent.trim() === '导出 Word');
      expBtn.click(); expBtn.click();
    `);
    await cdp.waitFor("return document.body.innerText.includes('重试保存并导出');");
    if (cdp.requests.some(r=>r.url.endsWith('/api/word/export'))) throw Error('stale export after save failure');
    await cdp.screenshot("shot_15_save_failure.png");
    await cdp.evalJs("Array.from(document.querySelectorAll('dialog button')).find(b=>b.textContent.includes('重试保存并导出')).click();");
    await cdp.waitFor(`return document.body.innerText.includes('已完整导出');`);
    if (cdp.requests.filter(r=>r.url.endsWith('/api/word/export')).length !== 1) throw Error('duplicate export');
    await cdp.screenshot("shot_15_word_exported.png");

    const req15 = cdp.requests.map((r) => `${r.method} ${new URL(r.url).pathname}`);
    const putIdx = req15.indexOf("PUT /api/document");
    const postIdx = req15.indexOf("POST /api/word/export");
    if (!(putIdx >= 0 && postIdx > putIdx)) {
      throw new Error("Expected PUT /api/document before POST /api/word/export, got " + JSON.stringify(req15));
    }

    const docx15 = path.join(meta.workspace, "submissions", "e2e_15.docx");
    fs.copyFileSync(docx15, path.join(EVIDENCE_DIR, "e2e_15_latest.docx"));
    const docx15Check = JSON.parse(pyEval(`
import json, zipfile, sys
from lxml import etree
A_NS = "http://schemas.openxmlformats.org/drawingml/2006/main"
with zipfile.ZipFile(sys.argv[1]) as zf:
    media = sorted(n for n in zf.namelist() if n.startswith("word/media/"))
    xml_bytes = zf.read("word/document.xml")
    root = etree.fromstring(xml_bytes)
    blips = len(list(root.iter(f"{{{A_NS}}}blip")))
    text = "".join(root.itertext())
    print(json.dumps({"media": media, "blips": blips, "has_last_marker": "MARKER_LAST_INPUT_15" in text}))
`, docx15));
    if (!docx15Check.has_last_marker || docx15Check.blips !== 3 || docx15Check.media.length !== 2) {
      throw new Error("Invalid e2e_15 DOCX: " + JSON.stringify(docx15Check));
    }
    const puts = cdp.requests.filter(r=>r.method==="PUT" && r.url.endsWith("/api/document"));
    const lag = cdp.requests[postIdx].t - puts.at(-1).t;
    if (puts.length !== 2 || lag < 1100) throw Error("Did not await delayed retry " + lag);
    audit.checks.save_failure_retry = {attempts:puts.length,delay_ms:lag,export_count:1};
    audit.checks.item15_immediate_word = { request_order: req15, docx: docx15Check };
    step("check1 word immediate export passed");

    // Close modal + test external conflict + refresh & retry
    await cdp.evalJs(`document.querySelector('button[aria-label="关闭导师审阅 (Word)"]').click();`);
    const paperPath = path.join(meta.workspace, "manuscript", "paper.md");
    const curPaper = fs.readFileSync(paperPath, "utf-8");
    fs.writeFileSync(paperPath, curPaper.replace("MARKER_LAST_INPUT_15", "MARKER_EXTERNAL_CONFLICT_15"), "utf-8");

    await cdp.evalJs(`document.querySelector('button[aria-label="导师审阅 (Word)"]').click();`);
    await cdp.waitFor(`return Array.from(document.querySelectorAll('dialog button')).some(b => b.textContent.trim() === '导出 Word');`);
    await cdp.evalJs(`
      const pathIn = document.querySelector('dialog input[name="path"]');
      const nativeSet = Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, 'value').set;
      nativeSet.call(pathIn, 'submissions/e2e_conflict_retry.docx');
      pathIn.dispatchEvent(new Event('input', { bubbles: true }));
      Array.from(document.querySelectorAll('dialog button')).find(b => b.textContent.trim() === '导出 Word').click();
    `);
    await cdp.waitFor(`return document.body.innerText.includes('检测到文稿版本冲突') && Array.from(document.querySelectorAll('dialog button')).some(b => b.textContent.includes('刷新文稿并以最新版本重导'));`);
    await cdp.evalJs(`Array.from(document.querySelectorAll('dialog button')).find(b => b.textContent.includes('刷新文稿并以最新版本重导')).click();`);
    await cdp.waitFor(`return document.body.innerText.includes('已完整导出');`);
    audit.checks.item15_conflict_recovery = true;
    step("check1 conflict recovery passed");

    // Advisor Word import -> unified Diff -> Accept -> Undo
    const revDocx = path.join(meta.workspace, "submissions", "reviewed_advisor.docx");
    pyEval(`
import zipfile, sys
from lxml import etree
W_NS = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
XML_NS = "http://www.w3.org/XML/1998/namespace"
W = f"{{{W_NS}}}"
with zipfile.ZipFile(sys.argv[1], "r") as zin:
    items = {n: zin.read(n) for n in zin.namelist()}
root = etree.fromstring(items["word/document.xml"])
for t in root.iter(f"{W}t"):
    txt = t.text or ""
    idx = txt.find("INITIAL_TEXT")
    if idx < 0:
        # fallback to MARKER_EXTERNAL_CONFLICT_15
        idx = txt.find("MARKER_EXTERNAL_CONFLICT_15")
        old = "MARKER_EXTERNAL_CONFLICT_15"
    else:
        old = "INITIAL_TEXT"
    if idx < 0: continue
    run = t.getparent(); parent = run.getparent(); pos = list(parent).index(run)
    t.text = txt[:idx]
    del_el = etree.Element(f"{W}del"); del_el.set(f"{W}id", "901"); del_el.set(f"{W}author", "Advisor")
    dt = etree.SubElement(etree.SubElement(del_el, f"{W}r"), f"{W}delText"); dt.text = old
    ins_el = etree.Element(f"{W}ins"); ins_el.set(f"{W}id", "902"); ins_el.set(f"{W}author", "Advisor")
    it = etree.SubElement(etree.SubElement(ins_el, f"{W}r"), f"{W}t"); it.text = "ADVISOR_ACCEPTED_15"
    parent.insert(pos + 1, del_el); parent.insert(pos + 2, ins_el)
    if txt[idx + len(old):]:
        st = etree.SubElement(etree.Element(f"{W}r"), f"{W}t"); st.text = txt[idx + len(old):]
        parent.insert(pos + 3, st.getparent())
    break
items["word/document.xml"] = etree.tostring(root, xml_declaration=True, encoding="UTF-8")
with zipfile.ZipFile(sys.argv[2], "w", compression=zipfile.ZIP_DEFLATED) as zout:
    for k, v in items.items(): zout.writestr(k, v)
`, path.join(meta.workspace, "submissions", "e2e_conflict_retry.docx"), revDocx);

    await cdp.evalJs(`
      const impIn = document.querySelector('dialog input[placeholder="submissions/reviewed.docx"]');
      const srcIn = document.querySelector('dialog input[name="source"]');
      const nativeSet = Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, 'value').set;
      nativeSet.call(impIn, 'submissions/reviewed_advisor.docx');
      impIn.dispatchEvent(new Event('input', { bubbles: true }));
      if (srcIn) {
        nativeSet.call(srcIn, 'submissions/e2e_conflict_retry.docx');
        srcIn.dispatchEvent(new Event('input', { bubbles: true }));
      }
      Array.from(document.querySelectorAll('dialog button')).find(b => b.textContent.trim() === '导入并进入 Diff 审阅').click();
    `);
    await cdp.waitFor(`return document.body.innerText.includes('ADVISOR_ACCEPTED_15');`);
    await cdp.evalJs(`
      const propBtn = Array.from(document.querySelectorAll('button')).find(b => b.textContent.includes('ADVISOR_ACCEPTED_15'));
      if (propBtn) propBtn.click();
    `);
    await cdp.waitFor(`return Array.from(document.querySelectorAll('button')).some(b => b.textContent.trim() === 'Accept 并写回');`);
    await cdp.evalJs(`Array.from(document.querySelectorAll('button')).find(b => b.textContent.trim() === 'Accept 并写回').click();`);
    await cdp.waitFor(`return document.body.innerText.includes('已采纳修订') || document.body.innerText.includes('安全撤销');`);
    const afterApprove = fs.readFileSync(paperPath, "utf-8");
    if (!afterApprove.includes("ADVISOR_ACCEPTED_15")) throw new Error("Advisor approval did not write disk");
    await cdp.waitFor(`return Array.from(document.querySelectorAll('button')).some(b => b.textContent.includes('安全撤销'));`);
    await cdp.evalJs(`Array.from(document.querySelectorAll('button')).find(b => b.textContent.includes('安全撤销')).click();`);
    for (let i = 0; i < 40; i++) {
      if (fs.readFileSync(paperPath, "utf-8").includes("MARKER_EXTERNAL_CONFLICT_15")) break;
      await new Promise((r) => setTimeout(r, 150));
    }
    await cdp.waitFor(`return !Array.from(document.querySelectorAll('button')).some(b => b.textContent.includes('安全撤销'));`);
    const afterUndo = fs.readFileSync(paperPath, "utf-8");
    if (!afterUndo.includes("MARKER_EXTERNAL_CONFLICT_15")) throw new Error("Undo did not restore prior marker");
    audit.checks.item15_roundtrip_accept_undo = true;
    step("check1 roundtrip accept/undo passed");

    // ------------------------------------------------------------------
    // CHECK 2 (#16): Delete image -> missing diagnostics -> placeholder -> relink -> clean export
    // ------------------------------------------------------------------
    fs.unlinkSync(meta.fig_arch_path);
    await cdp.evalJs(`
      const writeTab = Array.from(document.querySelectorAll('nav[aria-label="主工作区视图"] [role="tab"]')).find(b => b.textContent.includes('写作'));
      if (writeTab) writeTab.click();
    `);
    await cdp.waitFor(`return Boolean(document.querySelector('.ProseMirror')?.innerText.includes('MARKER_EXTERNAL_CONFLICT_15'));`);
    await cdp.evalJs(`document.querySelector('button[aria-label="导师审阅 (Word)"]').click();`);
    await cdp.waitFor(`return Array.from(document.querySelectorAll('dialog button')).some(b => b.textContent.trim() === '导出 Word');`);
    await cdp.evalJs(`
      const pathIn = document.querySelector('dialog input[name="path"]');
      const nativeSet = Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, 'value').set;
      nativeSet.call(pathIn, 'submissions/e2e_16_blocked.docx');
      pathIn.dispatchEvent(new Event('input', { bubbles: true }));
      Array.from(document.querySelectorAll('dialog button')).find(b => b.textContent.trim() === '导出 Word').click();
    `);
    await cdp.waitFor(`return document.body.innerText.includes('检测到 1 张引用图片缺失或异常');`);
    await cdp.screenshot("shot_16_missing_dialog.png");

    // Placeholder export
    await cdp.evalJs(`
      const pathIn = document.querySelector('dialog input[name="path"]');
      const nativeSet = Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, 'value').set;
      nativeSet.call(pathIn, 'submissions/e2e_16_placeholder.docx');
      pathIn.dispatchEvent(new Event('input', { bubbles: true }));
      Array.from(document.querySelectorAll('dialog button')).find(b => b.textContent.includes('继续导出（带可见缺图占位符）')).click();
    `);
    await cdp.waitFor(`return document.body.innerText.includes('已导出带缺图占位符的版本（非完整版）');`);
    const phDocx = path.join(meta.workspace, "submissions", "e2e_16_placeholder.docx");
    fs.copyFileSync(phDocx, path.join(EVIDENCE_DIR, "e2e_16_placeholder.docx"));
    const phHasPlaceholder = pyEval(`
import zipfile, sys
with zipfile.ZipFile(sys.argv[1]) as zf:
    print("MISSING FIGURE PLACEHOLDER" in zf.read("word/document.xml").decode("utf-8"))
`, phDocx);
    if (phHasPlaceholder !== "True") throw new Error("Placeholder missing inside placeholder DOCX");

    // Trigger blocked modal again so we exercise UI relink input directly!
    await cdp.evalJs(`
      const pathIn = document.querySelector('dialog input[name="path"]');
      const nativeSet = Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, 'value').set;
      nativeSet.call(pathIn, 'submissions/e2e_16_relinked.docx');
      pathIn.dispatchEvent(new Event('input', { bubbles: true }));
      Array.from(document.querySelectorAll('dialog button')).find(b => b.textContent.trim() === '导出 Word').click();
    `);
    await cdp.waitFor(`return document.querySelector('dialog input[aria-label="重新关联 fig:arch"]') !== null;`);
    await cdp.setFileOnInput('dialog input[aria-label="重新关联 fig:arch"]', meta.relink_png);
    await cdp.waitFor(`return document.body.innerText.includes('重新关联文件 arch_relinked.png');`);
    await cdp.evalJs(`Array.from(document.querySelectorAll('dialog button')).find(b => b.textContent.trim() === '导出 Word').click();`);
    await cdp.waitFor(`return document.body.innerText.includes('已完整导出');`);
    const relinkDocx = path.join(meta.workspace, "submissions", "e2e_16_relinked.docx");
    fs.copyFileSync(relinkDocx, path.join(EVIDENCE_DIR, "e2e_16_relinked.docx"));
    const relinkCheck = JSON.parse(pyEval(`
import json, hashlib, zipfile, sys
from lxml import etree
A_NS = "http://schemas.openxmlformats.org/drawingml/2006/main"
expected_sha = hashlib.sha256(open(sys.argv[2], "rb").read()).hexdigest()
with zipfile.ZipFile(sys.argv[1]) as zf:
    hashes = [hashlib.sha256(zf.read(n)).hexdigest() for n in zf.namelist() if n.startswith("word/media/")]
    blips = len(list(etree.fromstring(zf.read("word/document.xml")).iter(f"{{{A_NS}}}blip")))
print(json.dumps({"has_relinked_sha": expected_sha in hashes, "blips": blips}))
`, relinkDocx, meta.relink_png));
    if (!relinkCheck.has_relinked_sha || relinkCheck.blips !== 3) {
      throw new Error("Relinked DOCX invalid: " + JSON.stringify(relinkCheck));
    }
    audit.checks.item16_diagnostics_placeholder_relink = relinkCheck;
    step("check2 figure diagnostics/placeholder/relink passed");
    await cdp.evalJs(`document.querySelector('button[aria-label="关闭导师审阅 (Word)"]').click();`);

    // ------------------------------------------------------------------
    // CHECK 3 (#15): Real LaTeX Migration + Real Papilot Handoff
    // ------------------------------------------------------------------
    execFileSync("git", ["add", "manuscript/paper.md", "figures/"], { cwd: meta.workspace });
    execFileSync("git", ["commit", "-m", "sync manuscript for migration"], { cwd: meta.workspace });
    await cdp.evalJs(`document.querySelector('button[aria-label="Papilot / LaTeX"]').click();`);
    await cdp.waitFor(`
      const btn = Array.from(document.querySelectorAll('dialog button')).find(b => b.textContent.includes('生成期刊 LaTeX 分支'));
      return Boolean(btn && !btn.disabled);
    `);
    cdp.requests = [];
    await cdp.evalJs(`
      Array.from(document.querySelectorAll('dialog button')).find(b => b.textContent.includes('生成期刊 LaTeX 分支')).click();
    `);
    await cdp.waitFor(`return document.body.innerText.includes('导出结果：submission/journal · 编译通过') || document.body.innerText.includes('LaTeX 生成任务失败');`, 120000);
    await cdp.evalJs(`
      const det = Array.from(document.querySelectorAll('dialog details')).find(d => d.textContent.includes('迁徙校验详情'));
      if (det) det.open = true;
    `);
    await cdp.waitFor(`return document.body.innerText.includes('Papilot 验证') && document.body.innerText.includes('真源：LaTeX');`);
    await cdp.screenshot("shot_15_latex_papilot.png");

    const migRes = await (await fetch(`${meta.url}/api/migrations`)).json();
    const latestMigId = migRes.migrations[0].migration_id;
    const migReport = (await (await fetch(`${meta.url}/api/migrations/${latestMigId}`)).json()).report;
    fs.writeFileSync(path.join(EVIDENCE_DIR, "e2e_migration_report.json"), JSON.stringify(migReport, null, 2), "utf-8");
    const subDir = path.join(meta.workspace, migReport.submission_dir);
    fs.copyFileSync(path.join(subDir, "main.tex"), path.join(EVIDENCE_DIR, "e2e_migration_main.tex"));
    fs.copyFileSync(path.join(meta.workspace, migReport.compile.log_path), path.join(EVIDENCE_DIR, "e2e_migration_compile.log"));
    if (!migReport.compile.ok || !migReport.papilot.ok || migReport.markdown_source_of_truth || !migReport.handoff_commit) {
      throw new Error("Real LaTeX migration / Papilot failed: " + JSON.stringify(migReport));
    }
    audit.checks.item15_latex_papilot = {
      branch: migReport.branch,
      handoff_commit: migReport.handoff_commit,
      source_doc_sha256: migReport.source_doc_sha256,
      pandoc_version: migReport.pandoc_version,
      template_sha256: migReport.template_sha256,
      papilot: migReport.papilot,
    };
    await cdp.evalJs(`document.querySelector('button[aria-label="关闭导出 LaTeX / 在 Papilot 中打开"]').click();`);
    step("check3 latex migration + papilot passed");

    // ------------------------------------------------------------------
    // CHECK 4 (#20): General AI /rebuttal-draft, Preview invalidation, Long Reply, Assign, Reload, 760x550
    // ------------------------------------------------------------------
    await cdp.evalJs(`
      const openRight = document.querySelector('button[aria-label="打开右栏"]');
      if (openRight) openRight.click();
    `);
    await cdp.waitFor(`return Array.from(document.querySelectorAll('[role="tab"]')).some(t => t.textContent.includes('AI 助手'));`);
    await cdp.evalJs(`
      const aiTab = Array.from(document.querySelectorAll('[role="tab"]')).find(t => t.textContent.includes('AI 助手'));
      if (aiTab) aiTab.click();
    `);
    await cdp.waitFor(`return document.querySelector('button[aria-label="调出技能菜单"]') !== null;`);
    await cdp.evalJs(`
      document.querySelector('button[aria-label="调出技能菜单"]').click();
    `);
    await cdp.waitFor(`return Array.from(document.querySelectorAll('[role="menuitem"]')).some(m => m.textContent.includes('/rebuttal-draft'));`);
    await cdp.evalJs(`
      Array.from(document.querySelectorAll('[role="menuitem"]')).find(m => m.textContent.includes('/rebuttal-draft')).click();
    `);
    await cdp.waitFor(`return document.body.innerText.includes('审稿回复写回目标');`);
    // Choose standalone mode -> type instruction -> open preview -> confirm -> wait for full_reply -> assign to Reviewer 1 #1
    await cdp.evalJs(`
      Array.from(document.querySelectorAll('button')).find(b => b.textContent.trim() === '独立回复草稿').click();
    `);
    await cdp.waitFor(`return document.body.innerText.includes('生成后保存为独立草稿');`);
    await cdp.evalJs(`
      const ta = document.querySelector('textarea[aria-label="AI 写作指令输入框"]');
      const setter = Object.getOwnPropertyDescriptor(HTMLTextAreaElement.prototype, 'value').set;
      setter.call(ta, '/rebuttal-draft Generate detailed methodology rebuttal');
      ta.dispatchEvent(new Event('input', { bubbles: true }));
    `);
    await cdp.waitFor(`
      const btn = document.querySelector('button[aria-label="发送写作任务"]');
      return Boolean(btn && !btn.disabled);
    `);
    await cdp.evalJs(`document.querySelector('button[aria-label="发送写作任务"]').click();`);
    await cdp.waitFor(`
      const btn = Array.from(document.querySelectorAll('dialog button')).find(b => b.textContent.includes('确认发送'));
      return Boolean(btn && !btn.disabled && document.body.innerText.includes('独立草稿（不自动写回条目）') && document.body.innerText.includes('校验摘要：'));
    `);
    await cdp.evalJs(`Array.from(document.querySelectorAll('dialog button')).find(b => b.textContent.includes('确认发送')).click();`);
    await cdp.waitFor(`return document.body.innerText.includes('${meta.tail_token}');`, 30000);
    step("check4 standalone rebuttal generated");

    // Assign standalone draft to Reviewer 1 #1
    await cdp.waitFor(`
      const btn = Array.from(document.querySelectorAll('button')).find(b => b.textContent.trim() === '写回所选条目');
      return Boolean(btn && !btn.disabled);
    `);
    await cdp.evalJs(`Array.from(document.querySelectorAll('button')).find(b => b.textContent.trim() === '写回所选条目').click();`);
    await cdp.waitFor(`return document.body.innerText.includes('已将完整草稿写回 Reviewer 1 #1');`);
    step("check4 standalone draft assigned");

    // Navigate to Rebuttal view, reload browser cleanly, verify tail token persists!
    await cdp.evalJs(`Array.from(document.querySelectorAll('nav[aria-label="主工作区视图"] [role="tab"]')).find(b => b.textContent.includes('审稿回复')).click();`);
    await cdp.waitFor(`return document.body.innerText.includes('返修批次管理');`);
    cspTotal += await cdp.evalJs(`return window.__cspViolations || 0;`);
    await cdp.evalJs(`window.__pfReloadPending = true; return true;`);
    step("reload #1 start");
    await cdp.call("Page.reload", {});
    await cdp.waitFor(`return !window.__pfReloadPending && document.body.innerText.includes('${meta.tail_token}');`, 20000);
    await cdp.armCspProbe();
    step("reload #1 done");
    await cdp.screenshot("shot_20_rebuttal_1440x900.png");

    // Responsive 760x550 layout check
    await cdp.call("Emulation.setDeviceMetricsOverride", {
      width: 760, height: 550, deviceScaleFactor: 1, mobile: false,
    });
    await new Promise((r) => setTimeout(r, 300));
    await cdp.screenshot("shot_20_rebuttal_760x550.png");
    const layoutInfo = await cdp.evalJs(`
      return {
        overflowX: document.documentElement.scrollWidth > window.innerWidth + 2,
        scrollWidth: document.documentElement.scrollWidth,
        innerWidth: window.innerWidth,
        cspViolations: window.__cspViolations || 0,
      };
    `);
    step("check4 760 layout done");

    // Restore 1440x900 and verify #20 item-page entry: "AI 起草回复" binds target item, preflight, persists full reply
    await cdp.call("Emulation.setDeviceMetricsOverride", {
      width: 1440, height: 900, deviceScaleFactor: 1, mobile: false,
    });
    await new Promise((r) => setTimeout(r, 300));
    const beforeItem1 = await (await fetch(`${meta.url}/api/rebuttal/items/${meta.item1_id}`)).json();
    const item1ReplyBefore = beforeItem1.item.reply;
    const beforeItem2 = await (await fetch(`${meta.url}/api/rebuttal/items/${meta.item2_id}`)).json();
    const item2VersionBefore = beforeItem2.item.version;
    if (item1ReplyBefore === "" || beforeItem2.item.reply !== "") {
      throw new Error("Unexpected preconditions before item-page entry check");
    }
    await cdp.evalJs(`
      const tab = Array.from(document.querySelectorAll('[aria-label="审稿条目列表"] [role="tab"]'))
        .find((b) => b.textContent.includes('Reviewer 2 #1'));
      if (tab) tab.click();
    `);
    await cdp.waitFor(`return Array.from(document.querySelectorAll('button')).some((b) => b.textContent.trim() === 'AI 起草回复');`);
    step("item-entry open preview");
    await cdp.evalJs(`
      Array.from(document.querySelectorAll('button')).find((b) => b.textContent.trim() === 'AI 起草回复').click();
    `);
    await cdp.waitFor(`
      const dlg = document.querySelector('dialog[open]');
      if (!dlg) return false;
      const txt = dlg.innerText;
      return txt.includes('写回指定审稿条目') &&
        txt.includes('Major Revision 1') &&
        txt.includes('Reviewer 2 #1') &&
        txt.includes('Explain ablation variance.') &&
        txt.includes('当前版本 v');
    `);
    const itemEntryPreview = await cdp.evalJs(`
      const dlg = document.querySelector('dialog[open]');
      const txt = dlg ? dlg.innerText : '';
      return {
        target_bound: txt.includes('写回指定审稿条目') && txt.includes('Reviewer 2 #1') && txt.includes('Explain ablation variance.'),
        version_locked: /当前版本 v\\d+/.test(txt),
      };
    `);
    await cdp.waitFor(`return Array.from(document.querySelectorAll('dialog[open] button')).some((b) => b.textContent.includes('确认发送') && !b.disabled);`);
    step("item-entry confirm");
    await cdp.evalJs(`
      Array.from(document.querySelectorAll('dialog[open] button')).find((b) => b.textContent.includes('确认发送')).click();
    `);
    let item2After = null;
    const itemDeadline = Date.now() + 30000;
    while (Date.now() < itemDeadline) {
      const j = await (await fetch(`${meta.url}/api/rebuttal/items/${meta.item2_id}`)).json();
      if (j.item && j.item.version > item2VersionBefore && j.item.reply.includes(meta.tail_token)) {
        item2After = j.item;
        break;
      }
      await new Promise((r) => setTimeout(r, 200));
    }
    if (!item2After) throw new Error("Item-page AI rebuttal entry did not persist the full reply into Reviewer 2 #1");
    const item1After = await (await fetch(`${meta.url}/api/rebuttal/items/${meta.item1_id}`)).json();
    if (item1After.item.reply !== item1ReplyBefore) throw new Error("Item-page AI rebuttal entry overwrote another reviewer item");
    audit.checks.item20_item_entry_chrome = {
      preview: itemEntryPreview,
      version_before: item2VersionBefore,
      version_after: item2After.version,
      tail_persisted: true,
      other_item_untouched: true,
    };
    step("item-entry persisted");
    cspTotal += await cdp.evalJs(`return window.__cspViolations || 0;`);
    await cdp.evalJs(`window.__pfReloadPending = true; return true;`);
    await cdp.call("Page.reload", {});
    await cdp.waitFor(`return !window.__pfReloadPending && document.body.innerText.includes('${meta.tail_token}');`, 20000);
    await cdp.armCspProbe();
    step("reload #2 done");
    await cdp.screenshot("shot_20_item_entry_1440x900.png");

    // Verify rebuttal draft file + exported draft letter on disk
    const draftsRes = await (await fetch(`${meta.url}/api/rebuttal/drafts`)).json();
    const draftPath = path.join(meta.workspace, draftsRes.drafts[0].draft_path);
    fs.copyFileSync(draftPath, path.join(EVIDENCE_DIR, "e2e_rebuttal_draft.md"));
    const expResp = await fetch(`${meta.url}/api/rebuttal/rounds/${meta.round_id}/exports`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ mode: "draft" }),
    });
    const expJson = await expResp.json();
    const letterPath = path.join(meta.workspace, expJson.export.output_path);
    fs.copyFileSync(letterPath, path.join(EVIDENCE_DIR, "e2e_rebuttal_letter.md"));
    step("draft and letter exported");
    audit.checks.disk_audit = JSON.parse(execFileSync("uv",["run","python",path.join(EVIDENCE_DIR,"check_outputs.py"),meta.workspace,meta.tail_token],{cwd:REPO,encoding:"utf8"}));

    // Keyboard operation: Enter opens modal, Tab/Shift+Tab stay trapped, Escape closes
    await cdp.evalJs(`
      const btn = document.querySelector('button[aria-label="导师审阅 (Word)"]');
      btn.focus();
      return document.activeElement === btn;
    `);
    await cdp.pressKey("Enter", "Enter", 13, 0, "\r");
    await cdp.waitFor(`return Boolean(document.querySelector('dialog[open]')) && document.body.innerText.includes('导出 Word');`);
    step("keyboard enter opened dialog");
    const trapInfo = await cdp.evalJs(`
      const dlg = document.querySelector('dialog[open]');
      const controls = Array.from(dlg.querySelectorAll('button, input, textarea, select, a[href], summary, [tabindex]'))
        .filter((el) => el.tabIndex >= 0 && !el.matches(':disabled') && el.getClientRects().length);
      window.__pfTrapControls = controls;
      controls[controls.length - 1].focus();
      return { count: controls.length, lastFocused: document.activeElement === controls[controls.length - 1] };
    `);
    await cdp.pressKey("Tab", "Tab", 9);
    const forwardWrap = await cdp.evalJs(`return document.activeElement === window.__pfTrapControls[0];`);
    await cdp.evalJs(`window.__pfTrapControls[0].focus();`);
    await cdp.pressKey("Tab", "Tab", 9, 8);
    const backwardWrap = await cdp.evalJs(`return document.activeElement === window.__pfTrapControls[window.__pfTrapControls.length - 1];`);
    await cdp.pressKey("Escape", "Escape", 27);
    await cdp.waitFor(`return document.querySelector('dialog[open]') === null;`);
    step("keyboard trap/escape done");
    audit.checks.keyboard_modal_access = {
      enter_opens_dialog: true,
      focus_trap_forward: Boolean(forwardWrap),
      focus_trap_backward: Boolean(backwardWrap),
      escape_closes_dialog: true,
      control_count: trapInfo.count,
    };
    if (!forwardWrap || !backwardWrap) {
      throw new Error("Modal focus trap did not wrap: " + JSON.stringify(audit.checks.keyboard_modal_access));
    }

    // Check 0 forbidden jargon / emoji and no credential / image data leak in UI or web storage
    const uiCheck = await cdp.evalJs(`
      const txt = document.body.innerText;
      const storage = [
        ...Object.entries(localStorage).map(([k, v]) => k + '=' + v),
        ...Object.entries(sessionStorage).map(([k, v]) => k + '=' + v),
      ].join('\\n');
      const combined = txt + '\\n' + storage;
      const jargon = /\\b(slot|E1|E2|manifest|ERR_MANIFEST_CHANGED|pf doctor|MCP|sqlite-vec|FastEmbed)\\b/.exec(txt);
      const emoji = /[\\u{1F300}-\\u{1FAFF}]/u.exec(txt);
      const imageDataLeak = /data:image\\//.test(combined);
      const apiKeyLeak = /\\bsk-[A-Za-z0-9_-]{8,}/.test(combined);
      return {
        jargon: jargon ? jargon[0] : null,
        emoji: emoji ? emoji[0] : null,
        image_data_leak: imageDataLeak,
        api_key_leak: apiKeyLeak,
      };
    `);

    audit.console_errors = cdp.consoleErrors;
    audit.page_errors = cdp.pageErrors;
    audit.server_errors = cdp.serverErrors;
    cspTotal += await cdp.evalJs(`return window.__cspViolations || 0;`);
    audit.csp_violations = cspTotal;
    audit.checks.item20_rebuttal_760 = {
      draft_len: draftsRes.drafts[0].content.length,
      tail_in_draft: fs.readFileSync(draftPath, "utf-8").includes(meta.tail_token),
      tail_in_letter: fs.readFileSync(letterPath, "utf-8").includes(meta.tail_token),
      layout_760: layoutInfo,
      ui_hygiene: uiCheck,
    };

    if (
      audit.console_errors.length ||
      audit.page_errors.length ||
      audit.server_errors.length ||
      audit.csp_violations ||
      uiCheck.jargon ||
      uiCheck.emoji ||
      uiCheck.image_data_leak ||
      uiCheck.api_key_leak
    ) {
      throw new Error("Audit hygiene failure: " + JSON.stringify(audit));
    }
    fs.writeFileSync(path.join(EVIDENCE_DIR, "e2e_audit.json"), JSON.stringify(audit, null, 2), "utf-8");
    console.log("CHROME E2E AUDIT PASSED:\n" + JSON.stringify(audit, null, 2));
  } finally {
    step("cleanup start");
    if (cdp) cdp.close();
    if (chrome) {
      chrome.kill();
      await new Promise((r) => setTimeout(r, 400));
    }
    srv.stdin.end();
    if (srv.exitCode === null) await new Promise(resolve => {
      const t = setTimeout(()=>{srv.kill(); resolve();},15000);
      srv.once("exit",()=>{clearTimeout(t);resolve();});
    });
    try { fs.rmSync(userDataDir, { recursive: true, force: true }); } catch {}
    step("cleanup done");
  }
}

run().catch((err) => {
  console.error("CHROME E2E FAILED:", err);
  process.exit(1);
});
