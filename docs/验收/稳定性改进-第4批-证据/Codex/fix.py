from pathlib import Path
def edit(file,*pairs):
 p=Path(file); b=p.read_bytes(); s=b.decode().replace('\r\n','\n')
 for a,z in pairs:
  assert a in s,a
  s=s.replace(a,z)
 p.write_bytes(s.replace('\n','\r\n' if b.count(b'\r\n')>b.count(b'\n')/2 else '\n').encode())
root='src/paperflow/'
edit(root+'engines/search.py',('datetime.now(UTC).isoformat(timespec="seconds"),','datetime.now(UTC).isoformat(timespec="microseconds"),'),
('int(r[2]), str(r[3]))\n        for r in connection.execute(\n            "SELECT id, cite_key, page_num, pdf_sha256 FROM ref_pages ORDER BY id"\n        ).fetchall()', '''int(r[2]), str(r[3]), hash(r[4]), hash(r[5]))
        for r in connection.execute(
            "SELECT id, cite_key, page_num, pdf_sha256, raw_text, normalized_text "
            "FROM ref_pages ORDER BY id"
        )'''))
edit(root+'core/agent_runner.py',('class AgentRunError(PaperFlowError):','''def checked_image_bytes(workspace: Path, img: AgentImageAttachment) -> bytes:
    from paperflow.figures import FigureError, validate_figure_rel_path

    try:
        path = validate_figure_rel_path(workspace, img.rel_path)
        if path != img.file_path.resolve() or not path.is_relative_to(workspace.resolve()):
            raise AgentRunError("ERR_FIGURE_INVALID", "Image path outside workspace.")
        with path.open("rb") as stream:
            raw = stream.read(MAX_MULTIMODAL_IMAGE_BYTES + 1)
    except (OSError, FigureError) as exc:
        raise AgentRunError("ERR_FIGURE_INVALID", "Invalid image path.") from exc
    if len(raw) > MAX_MULTIMODAL_IMAGE_BYTES:
        raise AgentRunError("ERR_FIGURE_TOO_LARGE", "Image exceeds 10 MiB.")
    if hashlib.sha256(raw).hexdigest() != img.sha256:
        raise AgentRunError("ERR_FIGURE_CHANGED", "Image changed since preview.")
    if not raster_matches(raw, img.mime_type):
        raise AgentRunError("ERR_FIGURE_TYPE_UNSUPPORTED", "Image type mismatch.")
    return raw


def raster_matches(raw: bytes, mime: str) -> bool:
    from io import BytesIO

    from PIL import Image

    try:
        with Image.open(BytesIO(raw), formats=["PNG", "JPEG", "WEBP"]) as image:
            if Image.MIME.get(image.format or "") != mime:
                return False
            image.verify()
            return True
    except (OSError, ValueError, SyntaxError, Image.DecompressionBombError):
        return False


class AgentRunError(PaperFlowError):'''),('                valid.append(img)','                checked_image_bytes(workspace, img)\n                valid.append(img)'),('                raw = resolved.read_bytes()','                raw = checked_image_bytes(workspace, img)'))
edit(root+'core/agent_protocol.py',('    _stop_process_tree,','    _stop_process_tree,\n    checked_image_bytes,'),('            valid.append(img)','            checked_image_bytes(workspace, img)\n            valid.append(img)'),('    started = time.monotonic()\n    client: _Stdio','''    if config.agent is ProtocolAgent.CODEX and grant_path is not None:
        grant_path.unlink()
        grant_path = audit_log_path = None
    started = time.monotonic()
    client: _Stdio'''),('if config.agent is ProtocolAgent.CODEX and valid_images:', 'if config.agent is ProtocolAgent.CODEX and valid_images and client and client.turn_id:'))
edit(root+'mcp_server/server.py',('    FigureError,','    FigureError,\n    validate_figure_rel_path,'),('    if datetime.now(UTC) >= expires_dt:', '''    if not str(data.get("task_id") or "").strip() or not isinstance(
        data.get("allowed_fig_keys"), list
    ):
        raise McpToolError("ERR_FIGURE_UNAUTHORIZED", "Invalid task scope.", "Retry preview.")
    if expires_dt.tzinfo is None or datetime.now(UTC) >= expires_dt:'''),('    binding = ServerBinding(','''    pinned = grant_path.read_bytes() if grant_path and grant_path.is_file() else None

    def active_grant(path: Path) -> dict[str, Any]:
        grant = _load_valid_figure_grant(path, resolved_ws)
        if path.read_bytes() != pinned:
            raise McpToolError("ERR_FIGURE_UNAUTHORIZED", "Grant changed.", "Retry preview.")
        return grant

    read_only = read_only or grant_path is not None
    binding = ServerBinding('''),('_load_valid_figure_grant(grant_path, binding.workspace)','active_grant(grant_path)'),('                candidate = (binding.workspace / rel_path).resolve()', '''                from paperflow.core.agent_runner import raster_matches

                candidate = validate_figure_rel_path(binding.workspace, rel_path)'''),('                    or not candidate.is_relative_to(figures_root)','                    or not candidate.is_relative_to(binding.workspace)\n                    or not candidate.is_relative_to(figures_root)'),('                raw = candidate.read_bytes()', '                with candidate.open("rb") as stream:\n                    raw = stream.read(max_bytes + 1)'),('if expected_sha and actual_sha != expected_sha:', 'if actual_sha != expected_sha:'),('                audit_log_raw =', '''                if not raster_matches(raw, mime_type):
                    return _tool_error("ERR_FIGURE_TYPE_UNSUPPORTED", "Invalid pixels.", "Retry.")
                audit_log_raw ='''),('                    audit_log_file.parent.mkdir(parents=True, exist_ok=True)','''                    if audit_log_file.resolve().parent != grant_path.parent:
                        return _tool_error("ERR_FIGURE_UNAUTHORIZED", "Invalid audit path.", "Retry.")'''),('            except OSError as exc:\n                return _tool_error(\n                    "ERR_FIGURE_READ_FAILED"', '''            except FigureError:
                return _tool_error("ERR_FIGURE_UNAUTHORIZED", "Invalid path.", "Retry.")
            except OSError as exc:
                return _tool_error(
                    "ERR_FIGURE_READ_FAILED"'''))
edit('tests/test_stability_four.py',('def test_task19_acp_opencode_protocol_figure_tool_provenance_truthfulness(\n    tmp_path: Path, monkeypatch: pytest.MonkeyPatch','''@pytest.mark.parametrize("agent", ["opencode", "antigravity"])
def test_task19_acp_opencode_protocol_figure_tool_provenance_truthfulness(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, agent: str'''),('        "default_runner: opencode','        f"default_runner: {agent}'),('        "  agent: opencode','        f"  agent: {agent}'),('            "runner": "opencode",','            "runner": agent,'),('    # Revoked or expired grant MUST reject','''    for patch in (
        {"workspace": str(tmp_path.parent)}, {"task_id": ""}, {"task_id": "other"},
        {"expires_at": "2000-01-01T00:00:00Z"}, {"expires_at": "2099-01-01"},
    ):
        grant_path.write_text(json.dumps({**grant_payload, **patch}), encoding="utf-8")
        assert "ERR_FIGURE" in str(asyncio.run(_call("read_figure_image", {"fig_key":"fig:arch"})))
    for override in ({"sha256": ""}, {"mime_type":"image/jpeg"}, {"rel_path":"../arch.png"}):
        entry = {**grant_payload["figures"]["fig:arch"], **override}
        payload = {**grant_payload, "figures": {"fig:arch": entry}}
        grant_path.write_text(json.dumps(payload), encoding="utf-8")
        srv_scoped = create_server(tmp_path, None, read_only=True, figure_auth=grant_path)
        assert "ERR_FIGURE" in str(asyncio.run(_call("read_figure_image", {"fig_key":"fig:arch"})))
    # Revoked or expired grant MUST reject'''))
