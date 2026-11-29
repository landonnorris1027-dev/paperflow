from __future__ import annotations

import json
import os
import queue
import socket
import subprocess
import sys
from pathlib import Path

from paperflow.core.db import init_workspace


def test_desktop_cli_requires_initialization_and_releases_listener(tmp_path: Path) -> None:
    workspace = tmp_path / "论文 甲"
    workspace.mkdir()
    launch_id = "desktop-test"
    dist = tmp_path / "build"
    dist.mkdir()
    (dist / "index.html").write_text("<!doctype html><title>Fixture</title>", encoding="utf-8")
    command = [
        sys.executable,
        "-c",
        "from pathlib import Path; from paperflow.api import desktop; "
        f"desktop.default_dist_dir = lambda: Path({str(dist)!r}); "
        "from paperflow.cli import main; main()",
        "web",
        "serve",
        "--workspace",
        str(workspace),
        "--desktop-session",
        launch_id,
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
    init_workspace(workspace)
    with subprocess.Popen(
        command,
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        env=env,
        encoding="utf-8",
    ) as child:
        try:
            # Send commands only after the readiness frame has been emitted.
            import queue
            import threading
            from urllib.request import urlopen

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
            child.stdin.write("pause\n")
            child.stdin.flush()
            assert json.loads(lines.get(timeout=5)) == {"event": "paused", "active": 0}
            child.stdin.write("stop\n")
            child.stdin.flush()
            assert child.wait(timeout=10) == 0
            with socket.socket() as listener:
                listener.settimeout(2)
                assert listener.connect_ex(("127.0.0.1", ready["port"])) != 0
        finally:
            if child.poll() is None:
                child.kill()
