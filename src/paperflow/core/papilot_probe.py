"""Load a candidate paper in the external Papilot app over its local HTTP API.

PaperFlow never modifies Papilot.  It starts Papilot's own launcher with isolated
data, waits for ``/api/health``, asks ``/api/projects/open`` to load the paper
folder and records the project id.  The server is stopped again afterwards.
"""

from __future__ import annotations

import json
import os
import shlex
import shutil
import socket
import subprocess
import time
import urllib.error
import urllib.request
from pathlib import Path
from uuid import uuid4

from paperflow.core.db import resolve_workspace
from paperflow.core.models import PapilotLoadCheck

DEFAULT_TIMEOUT_SECONDS = 120
_LOG_TAIL = 4000


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(
        self, req: urllib.request.Request, fp: object, code: int, msg: str,
        headers: object, newurl: str,
    ) -> None:
        return None


_LOCAL_HTTP = urllib.request.build_opener(urllib.request.ProxyHandler({}), _NoRedirect())


def probe_papilot(
    workspace: str | Path | None,
    *,
    repo_path: str | Path,
    main_file: str,
    papilot_source: str | Path | None = None,
    port: int | None = None,
    timeout_seconds: int = DEFAULT_TIMEOUT_SECONDS,
) -> PapilotLoadCheck:
    """Start Papilot, open ``repo_path`` with ``main_file``, then stop it."""

    root = resolve_workspace(workspace)
    repo = Path(repo_path).expanduser().resolve()
    if not repo.is_dir():
        return _failure("http-open", f"Paper repository not found: {repo}")
    port = port or _free_port()
    run_dir = root / ".paperflow" / "cache" / "papilot" / uuid4().hex[:12]
    try:
        run_dir.mkdir(parents=True, exist_ok=False)
    except OSError as exc:
        return _failure("http-open", f"Could not create Papilot probe folder: {exc}")
    data_dir = run_dir / "data"
    log_path = run_dir / "papilot.log"
    command, cwd = _launcher(papilot_source, port, data_dir)
    if command is None:
        return _failure(
            "unavailable",
            "Papilot launcher was not found. Install Papilot or pass --papilot-source.",
            startup_command="",
        )
    startup_command = _display_command(command)
    environment = os.environ.copy()
    environment["PAPILOT_DATA"] = str(data_dir)
    environment["PAPILOT_PORT"] = str(port)
    codex = shutil.which("codex")
    if codex:
        environment["PAPILOT_CODEX_BIN"] = codex
    log_handle = log_path.open("w", encoding="utf-8", newline="\n")
    process: subprocess.Popen[bytes] | None = None
    try:
        process = subprocess.Popen(
            command,
            cwd=str(cwd),
            env=environment,
            stdin=subprocess.DEVNULL,
            stdout=log_handle,
            stderr=subprocess.STDOUT,
            shell=False,
        )
        health = _wait_for_health(port, process, timeout_seconds)
        if health is None:
            return _failure(
                "http-open",
                "Papilot did not become healthy.\n" + _tail(log_path),
                startup_command=startup_command,
                command=command,
            )
        state = _get_json(f"http://127.0.0.1:{port}/api/state", timeout_seconds)
        csrf = state.get("csrf") if isinstance(state, dict) else None
        if not isinstance(csrf, str) or not csrf:
            return _failure(
                "http-open",
                "Papilot did not expose a CSRF token in /api/state.",
                startup_command=startup_command,
                command=command,
            )
        payload = _post_json(
            f"http://127.0.0.1:{port}/api/projects/open",
            {"path": str(repo), "main": main_file},
            timeout_seconds,
            csrf=csrf,
        )
        project = payload.get("project") if isinstance(payload, dict) else None
        if not isinstance(project, dict):
            candidates = payload.get("candidates") if isinstance(payload, dict) else None
            detail = (
                f"Papilot returned ambiguous main files: {candidates}"
                if candidates
                else f"Papilot did not return a project: {payload}"
            )
            return _failure(
                "http-open",
                detail,
                startup_command=startup_command,
                command=command,
            )
        project_id = project.get("id") or project.get("projectId")
        project_path = project.get("path")
        if (
            not isinstance(project_id, str) or not project_id
            or not isinstance(project_path, str) or Path(project_path).resolve() != repo
        ):
            return _failure(
                "http-open",
                "Papilot did not confirm a project ID for the candidate workspace.",
                startup_command=startup_command,
                command=command,
            )
        return PapilotLoadCheck(
            ok=True,
            method="http-open",
            version=str(health.get("version", "")),
            startup_command=startup_command,
            command=command,
            project_id=project_id,
            detail=(
                f"Papilot {health.get('version', '?')} loaded {project.get('name', repo.name)!r}"
            ),
        )
    except (OSError, ValueError, urllib.error.URLError) as exc:
        return _failure(
            "http-open",
            f"{exc}\n" + _tail(log_path),
            startup_command=startup_command,
            command=command,
        )
    finally:
        if process is not None:
            _stop_process(process)
        log_handle.close()


def _launcher(
    papilot_source: str | Path | None,
    port: int | None,
    data_dir: Path,
) -> tuple[list[str] | None, Path]:
    args = ["--data", str(data_dir)] if port is None else [
        "--port", str(port), "--data", str(data_dir),
    ]
    if papilot_source is not None:
        source = Path(papilot_source).expanduser().resolve()
        script = source / "bin" / "papilot.mjs"
        bundled = source.parent / "runtime" / "bin" / ("node.exe" if os.name == "nt" else "node")
        node = str(bundled) if bundled.is_file() else shutil.which("node")
        if not script.is_file() or node is None:
            return None, source
        return [node, str(script), *args], source
    installed = shutil.which("papilot")
    if installed is None:
        return None, Path.cwd()
    return [installed, *args], Path.cwd()


def _wait_for_health(
    port: int,
    process: subprocess.Popen[bytes],
    timeout_seconds: int,
) -> dict[str, object] | None:
    deadline = time.monotonic() + timeout_seconds
    url = f"http://127.0.0.1:{port}/api/health"
    while time.monotonic() < deadline:
        if process.poll() is not None:
            return None
        try:
            with _LOCAL_HTTP.open(url, timeout=2) as response:
                payload = json.loads(response.read().decode("utf-8"))
            if isinstance(payload, dict) and payload.get("ok") is True:
                return payload
        except (OSError, ValueError, urllib.error.URLError):
            time.sleep(0.5)
    return None


def _post_json(
    url: str,
    payload: dict[str, object],
    timeout_seconds: int,
    *,
    csrf: str,
) -> object:
    request = urllib.request.Request(
        url,
        data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
        headers={
            "Content-Type": "application/json",
            "x-papilot-token": csrf,
        },
        method="POST",
    )
    with _LOCAL_HTTP.open(request, timeout=timeout_seconds) as response:
        return json.loads(response.read().decode("utf-8"))


def _get_json(url: str, timeout_seconds: int) -> object:
    with _LOCAL_HTTP.open(url, timeout=timeout_seconds) as response:
        return json.loads(response.read().decode("utf-8"))


def _stop_process(process: subprocess.Popen[bytes]) -> None:
    if process.poll() is not None:
        return
    if os.name == "nt":
        taskkill = shutil.which("taskkill")
        if taskkill is not None:
            try:
                subprocess.run(
                    [taskkill, "/PID", str(process.pid), "/T", "/F"],
                    shell=False,
                    stdin=subprocess.DEVNULL,
                    capture_output=True,
                    timeout=20,
                )
                if process.poll() is not None:
                    return
            except (OSError, subprocess.SubprocessError):
                pass
    process.terminate()
    try:
        process.wait(timeout=10)
    except subprocess.TimeoutExpired:
        process.kill()
        process.wait(timeout=10)


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def _display_command(command: list[str]) -> str:
    return subprocess.list2cmdline(command) if os.name == "nt" else shlex.join(command)


def _failure(
    method: str,
    detail: str,
    *,
    startup_command: str = "",
    command: list[str] | None = None,
) -> PapilotLoadCheck:
    return PapilotLoadCheck(
        ok=False,
        method=method,
        startup_command=startup_command,
        command=command or [],
        detail=detail.strip(),
    )


def _tail(path: Path) -> str:
    try:
        text = path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return ""
    return text[-_LOG_TAIL:]


__all__ = ["probe_papilot"]
