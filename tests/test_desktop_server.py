from __future__ import annotations

import json
import os
import queue
import shutil
import socket
import subprocess
import sys
import threading
from pathlib import Path
from urllib.error import HTTPError
from urllib.request import Request, urlopen

import pytest


def test_desktop_cli_requires_initialization_and_releases_listener(tmp_path: Path) -> None:
    workspace = tmp_path / "论文 甲"
    workspace.mkdir()
    launch_id = "desktop-test"
    dist = tmp_path / "build"
    dist.mkdir()
    (dist / "index.html").write_text("<!doctype html><title>Fixture</title>", encoding="utf-8")
    command = [
        sys.executable,
        "-m",
        "paperflow",
        "web",
        "serve",
        "--workspace",
        str(workspace),
        "--desktop-session",
        launch_id,
        "--dist-dir",
        str(dist),
    ]
    env = {**os.environ, "PYTHONIOENCODING": "utf-8"}
    with subprocess.Popen(
        command,
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        env=env,
        encoding="utf-8",
    ) as missing:
        assert missing.wait(timeout=30) == 0
        assert missing.stdout is not None
        assert json.loads(missing.stdout.read())["event"] == "uninitialized"
    assert not (workspace / ".paperflow").exists()
    git = shutil.which("git")
    assert git is not None
    manuscript = workspace / "manuscript"
    manuscript.mkdir()
    (manuscript / "paper.md").write_text("# Desktop manuscript\n", encoding="utf-8")
    for args in (
        ["init", "--quiet"],
        ["add", "manuscript/paper.md"],
        ["-c", "user.name=PaperFlow test", "-c", "user.email=test@example.invalid",
         "commit", "--quiet", "-m", "Initialize fixture"],
    ):
        subprocess.run([git, *args], cwd=workspace, check=True, shell=False)
    with subprocess.Popen(
        [*command, "--desktop-init"],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        env=env,
        encoding="utf-8",
    ) as child:
        try:
            # Send commands only after the readiness frame has been emitted.
            assert child.stdout is not None
            assert child.stdin is not None
            lines: queue.Queue[str] = queue.Queue()

            def read_protocol() -> None:
                assert child.stdout is not None
                for line in child.stdout:
                    lines.put(line)

            threading.Thread(target=read_protocol, daemon=True).start()
            ready = json.loads(lines.get(timeout=30))
            assert ready["event"] == "ready"
            assert ready["id"] == launch_id
            assert Path(ready["workspace"]) == workspace
            url = f"http://127.0.0.1:{ready['port']}"
            with urlopen(url + "/api/health", timeout=5) as response:
                assert Path(json.load(response)["workspace"]) == workspace
            with urlopen(url + "/api/document", timeout=5) as response:
                assert json.load(response)["content"] == "# Desktop manuscript\n"
            with urlopen(url + "/api/document/history", timeout=5) as response:
                assert json.load(response)["commits"][0]["subject"] == "Initialize fixture"
            with urlopen(url + "/rebuttal", timeout=5) as response:
                assert response.read() == b"<!doctype html><title>Fixture</title>"
            child.stdin.write("pause gate-1\n")
            child.stdin.flush()
            assert json.loads(lines.get(timeout=5)) == {
                "event": "paused",
                "request": "gate-1",
                "active": 0,
            }
            request = Request(
                url + "/api/rebuttal/rounds",
                method="POST",
                headers={"Content-Type": "application/json"},
                data=b'{"display_name":"new round"}',
            )
            with pytest.raises(HTTPError) as blocked:
                urlopen(request, timeout=5)
            assert blocked.value.code == 409
            assert json.load(blocked.value)["error_code"] == "ERR_WORKSPACE_SWITCH_PENDING"
            with urlopen(url + "/api/rebuttal/rounds", timeout=5) as response:
                assert json.load(response)["rounds"] == []
            child.stdin.write("resume gate-2\n")
            child.stdin.flush()
            assert json.loads(lines.get(timeout=5)) == {"event": "resumed", "request": "gate-2"}
            with urlopen(request, timeout=5) as response:
                assert json.load(response)["round"]["display_name"] == "new round"
            child.stdin.write("stop\n")
            child.stdin.flush()
            assert child.wait(timeout=10) == 0
            with socket.socket() as listener:
                listener.settimeout(2)
                assert listener.connect_ex(("127.0.0.1", ready["port"])) != 0
        finally:
            if child.poll() is None:
                child.kill()


def test_desktop_papilot_opened_accepts_branch_from_session() -> None:
    from paperflow.core.models import DesktopEvent, DesktopPapilotOpened

    payload = {
        "event": "papilot_opened",
        "request": "open-1",
        "origin": "http://127.0.0.1:41234",
        "version": "0.10.4",
        "pid": 12345,
        "project_id": "11111111-1111-4111-8111-111111111111",
        "main_file": "submissions/submit-demo/main.tex",
        "handoff_commit": "0123456789abcdef0123456789abcdef01234567",
        "branch": "submit/demo",
    }
    parsed = DesktopPapilotOpened.model_validate(payload)
    assert parsed.branch == "submit/demo"
    schema = json.loads(
        (Path(__file__).resolve().parents[1] / "schemas" / "desktop_event.schema.json").read_text(
            encoding="utf-8"
        )
    )
    expected_schema = DesktopEvent.model_json_schema()["$defs"]["DesktopPapilotOpened"]
    assert schema["$defs"]["DesktopPapilotOpened"] == expected_schema
