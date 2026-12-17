from pathlib import Path
import threading,os,uvicorn,socket,time,re,sys,traceback
from playwright.sync_api import sync_playwright
from paperflow.api.app import create_app
from paperflow.core.db import init_workspace
out=Path(__file__).parent
with sync_playwright() as pw:
 b=pw.chromium.launch(channel='chrome')
 original=os.environ['PATH']
 for width in (1440,760):
  for mode in sys.argv[1:]:
   os.environ['PATH']='' if mode=='demo' else original
   ws=out/f'临时 论文 {width} {mode} {time.time_ns()}'
   ws.mkdir()
   init_workspace(ws)
   with socket.socket() as s:
    s.bind(('127.0.0.1',0));port=s.getsockname()[1]
   server=uvicorn.Server(uvicorn.Config(create_app(ws,port=port,dist_dir=Path('web/dist').resolve(),offline=True),host='127.0.0.1',port=port,log_level='error'))
   threading.Thread(target=server.run,daemon=True).start()
   while not server.started:time.sleep(.1)
   p=b.new_page(viewport={'width':width,'height':900 if width==1440 else 550})
   p.set_default_timeout(6000)
   p.on('response',lambda r:print(r.status,r.url) if r.status>=400 else None)
   p.on('pageerror',lambda e:print('pageerror',e))
   p.on('console',lambda e:print(e.type,e.text[:180]) if e.type in ('error','warning') else None)
   p.add_init_script("window.csp=[];document.addEventListener('securitypolicyviolation',e=>window.csp.push(e.violatedDirective))")
   def snap(label):
    p.wait_for_timeout(450)
    storage=p.evaluate("""()=>JSON.stringify([localStorage,sessionStorage,document.cookie])""")
    assert not p.evaluate('()=>window.csp.length')
    assert not p.evaluate('()=>document.body.scrollWidth>window.innerWidth')
    assert not p.evaluate("async()=> (await indexedDB.databases()).length || (await caches.keys()).length")
    print('focus',p.evaluate("()=>[document.activeElement.tagName,document.activeElement.getAttribute('aria-label'),document.activeElement.innerText.slice(0,35),document.activeElement.matches(':focus-visible')]"),'storage',storage[:180])
    assert not re.search('Save-B6|Imported-B6|on CPU hardware|PaperFlow-v2|Bearer|api_key|Preserved-1217',storage,re.I)
    body=p.locator('body').inner_text()
    print(width,mode,label,re.findall(r'\b(?:slot|E1|E2|manifest|MCP|FastEmbed)\b|槽位|ERR_MANIFEST_CHANGED|pf doctor|sqlite-vec',body),p.evaluate("()=>[window.csp,Object.keys(localStorage),Object.keys(sessionStorage),document.body.scrollWidth]"))
    (out/f'{width}-{label}.txt').write_text(body,encoding='utf8')
    p.screenshot(path=out/f'{width}-{label}.png')
   def btn(n):return p.get_by_role('button',name=n,exact=True)
   try:
    resp=p.goto(f'http://127.0.0.1:{port}')
    print(resp.status,resp.headers.get('content-security-policy'))
    btn('新建空白论文').wait_for()
    print([btn(n).is_enabled() for n in ('新建空白论文','导入 Markdown 文件','打开已有论文','体验示例论文')])
    for n in ('新建空白论文','导入 Markdown 文件','打开已有论文','体验示例论文'):
     btn(n).focus();p.keyboard.press('Shift+Tab');p.keyboard.press('Tab')
     assert btn(n).evaluate('e=>e===document.activeElement'),n
    snap('welcome-'+mode)
    if mode=='open':
     (ws/'manuscript').mkdir(exist_ok=True)
     (ws/'manuscript'/'paper.md').write_text('# Opened\n\nExisting-B6',encoding='utf8')
     btn('打开已有论文').click()
     p.get_by_text('Existing-B6',exact=False).first.wait_for()
     snap('existing')
    elif mode=='git':
     btn('体验示例论文').click()
     p.locator('.pf-audit-dot').first.wait_for(timeout=30000)
     p.get_by_text('Diff 审阅',exact=True).first.click()
     p.wait_for_timeout(900);snap('git')
     print('git tasks',len(p.request.get(f'http://127.0.0.1:{port}/api/worktrees').json()['tasks']))
    elif mode=='demo':
     btn('体验示例论文').click()
     p.locator('.pf-audit-dot').first.wait_for(timeout=30000)
     snap('demo')
     print(p.locator('[contenteditable] [class*="audit"],[contenteditable] [data-annotation-id]').evaluate_all('els=>els.map(e=>e.outerHTML.slice(0,180))'))
     for i in range(p.locator('.pf-audit-dot').count()):
      dot=p.locator('.pf-audit-dot').nth(i);dot.focus();p.keyboard.press('Enter');snap('dot'+str(i));p.keyboard.press('Escape')
     p.get_by_text('Diff 审阅',exact=True).first.click()
     p.wait_for_timeout(650);snap('diff');print('disabled',[btn(x+'（只读示例不可操作）').is_disabled() for x in ['接受','拒绝','撤销']])
    elif mode=='blank':
     btn('新建空白论文').focus();p.keyboard.press('Enter')
     p.wait_for_timeout(800);snap('blank')
     ed=p.locator('[contenteditable=true]').first
     ed.press('Control+End');p.keyboard.insert_text('Save-B6');p.wait_for_timeout(2200)
     print('disk', (ws/'manuscript/paper.md').read_text(encoding='utf8'))
     p.reload();ed.wait_for();print('reopen',ed.inner_text());snap('saved')
     print(p.locator('textarea,[contenteditable=true]').evaluate_all('els=>els.map(e=>e.outerHTML.slice(0,200))'))
     p.get_by_text('导师审阅 (Word)',exact=True).first.click()
     snap('word')
     btn('导出 Word').click()
     for _ in range(80):
      if list(ws.rglob('*.docx')):break
      p.wait_for_timeout(200)
     snap('export')
     from zipfile import ZipFile
     files=list(ws.rglob('*.docx'))
     print('Word',files)
     assert any(b'Save-B6' in ZipFile(f).read('word/document.xml') for f in files)
     p.keyboard.press('Escape')
     if width==760:p.keyboard.press('Control+Backslash')
     p.get_by_text('设置',exact=True).first.click()
     p.get_by_text('关于',exact=True).first.click();snap('about');p.keyboard.press('Escape');snap('return')
    else:
     with p.expect_file_chooser() as fc:btn('导入 Markdown 文件').click()
     fc.value.set_files({'name':'bad.md','mimeType':'text/markdown','buffer':bytes([255,254,255])})
     p.get_by_text('所选文件不是有效的 UTF-8 文本。',exact=False).first.wait_for()
     assert not list((ws/'manuscript').glob('*.md'))
     snap('invalid')
     with p.expect_file_chooser() as fc:btn('导入 Markdown 文件').click()
     fc.value.set_files({'name':'导入 样例.md','mimeType':'text/markdown','buffer':'# 研究\r\n\r\nImported-B6'.encode()})
     p.get_by_text('Imported-B6',exact=False).first.wait_for();p.reload();p.wait_for_timeout(700);snap('import')
   except Exception:traceback.print_exc();p.screenshot(path=out/f'{width}-fail{mode}.png')
   finally:p.close();server.should_exit=True
 b.close()


