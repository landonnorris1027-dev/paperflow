exec(open(__file__.replace('more.py','fix.py'),encoding='utf-8-sig').read().split("edit(root+")[0])
edit(root+'core/agent_status.py',('local_image_and_tool','local_image'),('协议模式支持 localImage 原图输入及受控只读读图工具"\n                    "（read_figure_image）。','协议模式支持 localImage 原图输入。'))
edit(root+'agents/tasks.py',('    auth_figs: list[str] = []\n',''),('        elif delivery == "readonly_tool":\n            auth_figs.append(key)\n',''),('tool_authorized=bool(auth_figs),','tool_authorized=False,'),('tool_authorized_figures=auth_figs,','tool_authorized_figures=[],'),('            raw_bytes = abs_path.read_bytes()\n            byte_size = len(raw_bytes)\n            file_sha = hashlib.sha256(raw_bytes).hexdigest()', '''            byte_size = abs_path.stat().st_size
            with abs_path.open("rb") as stream:
                file_sha = hashlib.file_digest(stream, "sha256").hexdigest()'''),('            and abs_path.is_relative_to(figures_root)','            and abs_path.is_relative_to(workspace.resolve())\n            and abs_path.is_relative_to(figures_root)'))
edit(root+'core/agent_runner.py',('    _write_text(run_dir / "stdout.txt", stdout)','    _write_text(run_dir / "stdout.txt", redact_base64_images(stdout))'),('    _write_text(run_dir / "stderr.txt", stderr)','    _write_text(run_dir / "stderr.txt", redact_base64_images(stderr))'),('        def _emit_chunk(delta: str, *, final: bool = False) -> None:\n            nonlocal line_buf, pending','''        image_reply: list[str] = []

        def _emit_chunk(delta: str, *, final: bool = False) -> None:
            nonlocal line_buf, pending
            # A data URL or echoed image can span arbitrary SSE fragments.
            if valid_images:
                if not final:
                    image_reply.append(delta)
                    return
                delta = redact_base64_images("".join(image_reply))
                for part in image_parts:
                    url = str(dict(part["image_url"])["url"])  # type: ignore[call-overload]
                    delta = delta.replace(url.partition(",")[2], "[redacted-image-data]")'''))
edit(root+'core/agent_protocol.py',('        args.extend(["--figure-auth", str(figure_auth_path)])','        args.extend(["--figure-auth", str(figure_auth_path)])\n        if restricted:\n            args.append("--figures-only")'),('    timeout_seconds: float,\n) -> tuple[Path | None, Path | None, list[AgentImageAttachment]]:', '    timeout_seconds: float,\n    direct: bool = False,\n) -> tuple[Path | None, Path | None, list[AgentImageAttachment]]:'),('    if not valid:\n        return None, None, []','    if direct or not valid:\n        return None, None, valid'),('''        run_dir, workspace, task_id, images, float(runtime.timeout_seconds)
    )
    if config.agent is ProtocolAgent.CODEX and grant_path is not None:
        grant_path.unlink()
        grant_path = audit_log_path = None''','''        run_dir, workspace, task_id, images, float(runtime.timeout_seconds),
        direct=config.agent is ProtocolAgent.CODEX,
    )'''))
edit(root+'cli.py',('    figure_auth: Annotated[','    figures_only: Annotated[bool, typer.Option("--figures-only")] = False,\n    figure_auth: Annotated['),('        serve_mcp(target, slot, read_only=read_only, figure_auth=figure_auth)','''        serve_mcp(
            target, slot, read_only=read_only, figure_auth=figure_auth, figures_only=figures_only
        )'''))
edit(root+'mcp_server/server.py',('    figure_auth: str | Path | None = None,','    figure_auth: str | Path | None = None,\n    figures_only: bool = False,'),('    read_only = read_only or grant_path is not None','    read_only = read_only or figures_only or grant_path is not None'),('    return app\n','''    if figures_only:
        for tool in (
            "search_library", "read_ref_page", "get_asset_fact", "list_figures", "get_figure"
        ):
            app.remove_tool(tool)
    return app
'''),('    create_server(workspace, slot, read_only=read_only, figure_auth=figure_auth).run(','''    create_server(
        workspace, slot, read_only=read_only, figure_auth=figure_auth, figures_only=figures_only
    ).run('''))
edit('tests/test_stability_four.py',('            srv = create_server(ws_dir, None, read_only=True, figure_auth=grant_file)','''            assert "--figures-only" in args
            srv = create_server(ws_dir, None, read_only=True,
                                figure_auth=grant_file, figures_only=True)
            assert [t.name for t in asyncio.run(srv.list_tools())] == ["read_figure_image"]'''),('        "Observed red square in [Fig:fig:png-a].','        f"Observed red square in [Fig:fig:png-a]. {secret_key} data:image/png;base64,AAAA'))
