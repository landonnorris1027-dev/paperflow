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
const tmpDir = fs.mkdtempSync(path.join(os.tmpdir(), "pf-b2-run-"));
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

async function until(fn, name, ms=35000) {
  const end=Date.now()+ms;
  do {
    const found=await fn();
    if(found) return found;
    await new Promise(r=>setTimeout(r,100));
  } while(Date.now()<end);
  throw Error("Timed out waiting for "+name);
}

(async()=>{
  await seedWorkspace(wsA);
  const svc=new Backend(wsA,repoRoot,backendLog,false);
  const srv=await startLoopbackServer("retry","model-test");
  let browser;
  try{
    await svc.start(AbortSignal.timeout(30000));
    browser=await chromium.launch({channel:"chrome",headless:true});
    const context=await browser.newContext({viewport:{width:1440,height:900}});
    const api=context.request;
    const config=await api.put(svc.origin+"/api/agent/options",{data:{runner:"openai_compat",openai_compat:{base_url:srv.url,model:"model-test",api_key:""}}});
    assert.equal(config.status(),200);
    const doc=path.join(wsA,"manuscript","01.md");
    const before=fs.readFileSync(doc);
    const request=await api.post(svc.origin+"/api/tasks",{data:{runner:"openai_compat",skill:"fact-check",scope:{file_path:"manuscript/01.md",section_id:"sec-1"}}});
    assert.equal(request.status(),202);
    const id=(await request.json()).task.task_id;
    const task=await until(async()=>{
      const t=(await (await api.get(svc.origin+"/api/tasks/"+id)).json()).task;
      return ["failed","succeeded","aborted"].includes(t.status)&&t;
    },"terminal");
    log("task",id,task.status,srv.requests.map(r=>r.url));
    assert.equal(task.status,"succeeded");
    assert(srv.requests.some(r=>r.url==="/v1/chat/completions")&&srv.requests.every(r=>r.auth===null));
    assert.deepEqual(fs.readFileSync(doc),before);
    for (const size of [{width:1440,height:900},{width:760,height:550}]) {
      const view=await browser.newPage({viewport:size});
      const issues=[];
      view.on("console",m=>{if(m.type()==="error")issues.push(m.text())});
      view.on("pageerror",e=>issues.push(e.message));
      await view.addInitScript(()=>{
        window.violations=[];
        document.addEventListener("securitypolicyviolation",e=>window.violations.push(e.violatedDirective));
      });
      let resume;
      const barrier=new Promise(resolve=>{resume=resolve});
      let pending=false;
      await view.route("**/api/agent/options",async route=>{
        pending=true;
        await barrier;
        await route.continue().catch(()=>{});
      });
      try {
        const response=await view.goto(svc.origin);
        assert(response.headers()["content-security-policy"].includes("style-src 'self'"));
        const editor=view.locator(".ProseMirror[contenteditable=true]").first();
        await editor.waitFor();
        await until(()=>pending,"agent discovery");
        await editor.focus();
        await view.keyboard.press("Control+End");
        const text=" TEST"+size.width;
        await view.keyboard.insertText(text);
        await until(()=>fs.readFileSync(doc,"utf8").includes(text),"write during pending discovery");
        assert(!fs.readFileSync(doc,"utf8").includes("Second marker"));
        assert(fs.readFileSync(doc,"utf8").includes("\r\n"));
        await view.keyboard.press("Tab");
        await view.screenshot({path:path.join(evidenceDir,"delayed-"+size.width+".png")});
        const violations=await view.evaluate(()=>window.violations);
        log("delayed agent, keyboard and disk",size,issues,violations);
        assert.deepEqual(issues,[]);
        assert.deepEqual(violations,[]);
      } finally {resume();await view.close()}
    }
    const page=await context.newPage();
    const sends=[], errors=[];
    page.on("request",r=>{if(r.method()==="POST"&&r.url().includes("/api/tasks"))sends.push(r.url())});
    page.on("console",m=>{if(m.type()==="error")errors.push(m.text())});
    page.on("pageerror",e=>errors.push(e.message));
    await page.goto(svc.origin);
    await page.getByText("任务",{exact:true}).first().click();
    await page.getByRole("button",{name:new RegExp(id.slice(0,8))}).click();
    const retry=page.getByLabel("重试使用的 AI 引擎");
    await retry.locator("option[value=cursor]").filter({hasText:/不可用/}).waitFor({state:"attached"});
    await retry.selectOption("cursor");
    const btn=page.getByRole("button",{name:"换 Agent 重试"});
    await page.getByText(/所选重试引擎不可用：.*Grok Build/).waitFor();
    assert(await btn.isDisabled());
    await btn.evaluate(el=>el.click());
    await page.screenshot({path:path.join(evidenceDir,"review-retry.png")});
    assert.deepEqual(sends,[]);
    assert.deepEqual(errors,[]);
    assert.equal((await (await api.get(svc.origin+"/api/tasks")).json()).tasks.length,1);
    log("03 retry disabled for Grok, no POST, one task, unchanged CRLF, errors=0");
  }finally{
    if(browser)await browser.close();
    await svc.stop(false);
    await srv.close();
  }
})().catch(e=>{console.error(e);process.exitCode=1}).finally(()=>{
  if(path.dirname(tmpDir)===path.resolve(os.tmpdir())&&path.basename(tmpDir).startsWith("pf-b2-run-")){
    fs.rmSync(tmpDir,{recursive:true,force:true,maxRetries:3});
  }
});
