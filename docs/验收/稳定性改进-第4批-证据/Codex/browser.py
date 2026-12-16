from pathlib import Path
c=Path(__file__).parent
p=c/'e2e_batch4_server.py'
p.write_text(p.read_text('utf8').replace('["Smith et al. retrieval calibration evidence on physical page 1."]','["Front matter only.", "Smith et al. retrieval calibration evidence on physical page 2."]'),'utf8')
p=c/'e2e_batch4_cdp.mjs'
s=p.read_text('utf8').replace('第 1 页','第 2 页').replace("return document.body.innerText.includes('Smith2024') && document.body.innerText.includes('第 2 页')","return document.body.innerText.includes('摘录已匹配') && document.body.innerText.includes('physical page 2')").replace('    await cdp.screenshot("e2e-1440-settings-search.png");','''    for (const scope of ["全部文献","按章节上下文","指定文献"]) {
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
    await cdp.screenshot("e2e-1440-settings-search.png");''').replace('    // 3. Task 18','    // 3. Task 18').replace('    await cdp.waitFor(`return !!document.querySelector(\'input[aria-label="单位 Accuracy"]\')','    await cdp.screenshot("e2e-1440-raw-csv.png");\n    await cdp.waitFor(`return !!document.querySelector(\'input[aria-label="单位 Accuracy"]\')')
p.write_text(s,'utf8')
