"""Real server for Item 15 pre-fix Chrome reproduction."""

from __future__ import annotations

import json
import os
import shutil
import socket
import subprocess
import sys
import tempfile
import time
from pathlib import Path

import uvicorn

from paperflow.api.app import create_app
from paperflow.core.db import init_workspace

FIXTURE_F1 = Path(__file__).resolve().parents[4] / "tests" / "fixtures" / "f1"


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


def main() -> None:
    os.environ.setdefault("FASTEMBED_CACHE_PATH", r"D:\AppTemp\T3Code\fastembed_cache")
    tmp = Path(tempfile.mkdtemp(prefix="pf-b5-repro15-"))
    init_workspace(tmp)
    ms = tmp / "manuscript"
    ms.mkdir(parents=True, exist_ok=True)
    (ms / "paper.md").write_text(
        "<!-- pf:sec=sec-intro -->\n# Introduction\n\nInitial baseline text.\n",
        encoding="utf-8",
    )
    templates = tmp / "templates"
    templates.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(FIXTURE_F1 / "elsarticle-pandoc.tex", templates / "elsarticle-pandoc.tex")

    port = _free_port()
    dist_dir = Path(__file__).resolve().parents[4] / "web" / "dist"
    app = create_app(tmp, port=port, dist_dir=dist_dir, offline=True)

    config = uvicorn.Config(app, host="127.0.0.1", port=port, log_level="warning")
    server = uvicorn.Server(config)

    import threading
    t = threading.Thread(target=server.run, daemon=True)
    t.start()

    deadline = time.monotonic() + 20.0
    while not server.started and time.monotonic() < deadline:
        time.sleep(0.05)

    print(json.dumps({"url": f"http://127.0.0.1:{port}", "workspace": str(tmp)}), flush=True)
    try:
        sys.stdin.read()
    finally:
        server.should_exit = True
        t.join(timeout=5)
        shutil.rmtree(tmp, ignore_errors=True)


if __name__ == "__main__":
    main()
