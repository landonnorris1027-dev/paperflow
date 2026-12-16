from pathlib import Path
p=Path("tests/test_stability_four.py")
s=p.read_bytes().decode().replace('def test_missing_metadata_cannot_hide_competing_table(tmp_path: Path) -> None:', '''@pytest.mark.parametrize("other", ["71", "N/A", ""])
def test_missing_metadata_cannot_hide_competing_table(tmp_path: Path, other: str) -> None:''').replace('("Second", 71)', '("Second", other)').replace('assert cov["skipped_items"][0]["reason"] == "missing_metadata"', '''assert cov["skipped_items"][0]["reason"] == (
            "missing_metadata" if other == "71" else "invalid_value"
        )''')
p.write_bytes(s.encode())
c=Path(__file__).parent
old=c.parent/'Codex'
for f in ['freeze.py','final.py','probe.py','e2e_batch4_cdp.mjs','e2e_batch4_server.py']:
 s=(old/f).read_text('utf-8-sig').replace('"Codex"','"Codex-R2"')
 if f.endswith('mjs'):
  s=s.replace('    await cdp.pressKey("Tab");','''    await cdp.evalJs("document.querySelector('button[aria-label=打开设置]').focus()");
    await cdp.call("Input.dispatchKeyEvent", {type:"rawKeyDown", key:"Tab", code:"Tab", windowsVirtualKeyCode:9});
    await cdp.call("Input.dispatchKeyEvent", {type:"keyUp", key:"Tab", code:"Tab", windowsVirtualKeyCode:9});
    await cdp.waitFor("return document.activeElement !== document.body && document.activeElement !== document.querySelector('button[aria-label=打开设置]')",3000,"Tab focus");''')
 (c/f).write_text(s,'utf8')
