"use strict";
const fs = require("node:fs");
const os = require("node:os");
const path = require("node:path");
const { Backend } = require(path.resolve("desktop/dist/backend"));
const { chromium } = require(require.resolve("playwright",{paths:[process.cwd(),path.resolve("web"),path.resolve("desktop"),"D:/DeepSeekHarness/dsh-home/profiles/desktop/node_modules"]}));
const tmp=fs.mkdtempSync(path.join(os.tmpdir(),"pf-review-"));
const ws=path.join(tmp,"synthetic");
fs.mkdirSync(ws);
process.env.PAPERFLOW_OFFLINE="1";
const backend=new Backend(ws,process.cwd(),path.join(tmp,"backend.log"),true);
(async()=>{
 let browser;
 try{
   await backend.start(AbortSignal.timeout(30000));
   fs.mkdirSync(path.join(ws,"manuscript"),{recursive:true});
   fs.writeFileSync(path.join(ws,"manuscript","paper.md"),"# Synthetic\r\n\r\nPaper.\r\n","utf8");
   browser=await chromium.launch({channel:"chrome",headless:true});
   const p=await browser.newPage({viewport:{width:1440,height:900}});
   await p.goto(backend.origin);
   await p.getByRole("button",{name:"打开设置"}).click();
   const dialog=p.getByRole("dialog",{name:"工作台设置"});
   await dialog.getByRole("tab",{name:"AI 引擎"}).click();
   const list=dialog.getByRole("listbox",{name:"受支持 AI 引擎列表"});
   await list.waitFor();
   console.log("unfiltered",await list.getByRole("option").count());
   const image=dialog.getByRole("button",{name:"图片输入",exact:true});
   const response=p.waitForResponse(r=>r.url().includes("capability=image"));
   await image.click();
   const data=await (await response).json();
   await p.waitForFunction(()=>[...document.querySelectorAll("button")].some(b=>b.textContent==="图片输入"&&!b.disabled));
   const labels=await list.getByRole("option").allTextContents();
   const empty=await dialog.getByText(/暂无符合条件的可用引擎/).count();
   console.log(JSON.stringify({API:data.runners.map(r=>r.runner),legacy:data.agents,labels,empty}));
   await image.scrollIntoViewIfNeeded();
   await p.screenshot({path:path.join(__dirname,"image-filter.png")});
   if(data.runners.length!==labels.length || !empty)throw Error("Filtered data and displayed options disagree");
 }finally{
   if(browser)await browser.close();
   await backend.stop(false);
   if(path.dirname(tmp)===path.resolve(os.tmpdir())&&path.basename(tmp).startsWith("pf-review-"))fs.rmSync(tmp,{recursive:true,maxRetries:3});
 }
})().catch(e=>{console.error(e);process.exitCode=1});
