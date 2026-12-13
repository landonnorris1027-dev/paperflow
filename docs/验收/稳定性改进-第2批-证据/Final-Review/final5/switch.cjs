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
   let signal,release;
   const submitted = new Promise(resolve=>signal=resolve);
   const switched = new Promise(resolve=>release=resolve);
   let result;
   await p.route('**/api/agent/probe',async route=>{
      const response=await route.fetch();
      result=await response.json();
      signal();
      await switched;
      await route.fulfill({response});
   });
   const field=dialog.getByLabel("模型名称",{exact:true});
   await list.getByRole("option",{name:/Codex CLI/}).click();
   await field.fill("");
   await dialog.getByRole("button",{name:"在线探测可用性"}).click();
   await submitted;
   console.log("probe",{runner:result.runner,count:result.models?.length,available:result.available});
   const next=list.getByRole("option",{name:/OpenCode/i});
   if(!await next.isEnabled()){
      release();
      console.log("PASS: switch prevented");return;
   }
   await next.click();
   const before=await field.inputValue();
   release();
   await dialog.getByRole('button',{name:'在线探测可用性'}).waitFor();
   const after=await field.inputValue();
   console.log(JSON.stringify({selected:await dialog.getByLabel("默认 AI 引擎").inputValue(),before,after,overwrittenByCodex:result.models.includes(after)&&before!==after}));
   await field.scrollIntoViewIfNeeded();
   await p.screenshot({path:path.join(__dirname,'switched.png')});
   if(before!==after)throw Error('Late probe overwrites the model of a different engine');
 }finally{
   if(browser)await browser.close();
   await backend.stop(false);
   if(path.dirname(tmp)===path.resolve(os.tmpdir())&&path.basename(tmp).startsWith("pf-review-"))fs.rmSync(tmp,{recursive:true,maxRetries:3});
 }
})().catch(e=>{console.error(e);process.exitCode=1});

