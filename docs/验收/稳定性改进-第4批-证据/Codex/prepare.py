exec(open(__file__.replace('prepare.py','fix.py'),encoding='utf-8-sig').read().split("edit(root+")[0])
for f in ('core/agent_runner.py','core/agent_protocol.py'):
 p=Path(root+f)
 s=p.read_text('utf8')
 if f.endswith('runner.py'):
  a=s.index('        figures_root = ',s.index('class CodexCliRunner'))
  b=s.index('        if not valid:',a)
  edit(p,(s[a:b],'''        valid = [img for img in images if img.mime_type.lower() in RASTER_IMAGE_MIMES]
        for img in valid:
            checked_image_bytes(workspace, img)
'''),(s[s.index('                resolved = img.file_path.resolve()',b):s.index('                b64 = base64',b)],'                raw = checked_image_bytes(workspace, img)\n'),('        figures_root = (workspace / "figures").resolve()\n        valid_images:', '        valid_images:'))
 else:
  a=s.index('    figures_root = ',s.index('def _write_figure_grant'))
  b=s.index('    if direct or not valid:',a)
  edit(p,(s[a:b],'''    valid = [img for img in images if img.mime_type.lower() in RASTER_IMAGE_MIMES]
    for img in valid:
        checked_image_bytes(workspace, img)
'''))
edit('tests/test_stability_four.py',('    # Revoked or expired grant MUST reject','''    grant_path.write_text(json.dumps(grant_payload), encoding="utf-8")
    srv_scoped = create_server(tmp_path, None, read_only=True, figure_auth=grant_path)
    with (tmp_path / "figures" / "arch.png").open("wb") as handle:
        handle.truncate(10 * 1024 * 1024 + 1)
    too_large = asyncio.run(_call("read_figure_image", {"fig_key": "fig:arch"}))
    assert "ERR_FIGURE_TOO_LARGE" in str(too_large)
    (tmp_path / "figures" / "arch.png").write_bytes(png_forbidden)
    changed = asyncio.run(_call("read_figure_image", {"fig_key": "fig:arch"}))
    assert "ERR_FIGURE_CHANGED" in str(changed)
    # Revoked or expired grant MUST reject'''))
c=Path(__file__).parent
g=c.parent/'Gemini'
for p in g.glob('e2e_batch4*'):
 s=p.read_text('utf8').replace('"Gemini"','"Codex"').replace('path.dirname(new URL(import.meta.url).pathname.slice(1))','EVIDENCE_DIR').replace('  async screenshot(name) {','''  async screenshot(name) {
    const body = await this.evalJs("document.body.innerText");
    if (JARGON_REGEX.test(body) || EMOJI_REGEX.test(body) || /base64,|e2e-dummy-key/i.test(body))
      throw new Error("Visible text check failed " + name + " " + body.match(JARGON_REGEX)?.[0]);
    console.log("DOM PASS",name,body.length);''')
 (c/p.name).write_text(s,'utf8')
