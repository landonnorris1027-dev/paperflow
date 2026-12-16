"""Real backend + production web/dist + real Papilot server for Batch 5 Chrome E2E."""

from __future__ import annotations

import io
import json
import os
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import uvicorn
from PIL import Image

from paperflow.api.app import create_app
from paperflow.core.db import init_workspace
from paperflow.core.models import (
    RebuttalItemInput,
    RebuttalRoundInput,
    RebuttalTreatment,
)
from paperflow.engines import rebuttal as rebuttal_engine
from paperflow.figures import upload_figure

REPO = Path(__file__).resolve().parents[4]
FIXTURE_F1 = REPO / "tests" / "fixtures" / "f1"
PAPILOT_SOURCE = Path(r"D:\vibe-coding\papilot")


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


def _png_bytes(color: tuple[int, int, int], size: tuple[int, int]) -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", size, color).save(buf, format="PNG")
    return buf.getvalue()


def main() -> None:
    os.environ.setdefault("FASTEMBED_CACHE_PATH", r"D:\AppTemp\T3Code\fastembed_cache")
    tmp = Path(tempfile.mkdtemp(prefix="pf-b5-e2e-"))
    ws = tmp / "paper"
    ws.mkdir(parents=True, exist_ok=True)
    backup_dir = tmp / "backup"
    backup_dir.mkdir(parents=True, exist_ok=True)

    init_workspace(ws)
    arch_png = _png_bytes((37, 99, 235), (80, 60))
    ablation_png = _png_bytes((16, 185, 129), (90, 60))
    relink_png_bytes = _png_bytes((220, 38, 38), (96, 64))
    relink_png = backup_dir / "arch_relinked.png"
    relink_png.write_bytes(relink_png_bytes)

    rec_arch = upload_figure(ws, filename="arch.png", data=arch_png, caption="Architecture")
    rec_abl = upload_figure(ws, filename="ablation.png", data=ablation_png, caption="Ablation")

    refs_dir = ws / "refs"
    refs_dir.mkdir(parents=True, exist_ok=True)
    (refs_dir / "references.bib").write_text(
        "@article{smith2024,\n"
        "  author = {Smith, Jane},\n"
        "  title = {Deterministic Verification for Scientific Manuscripts},\n"
        "  journal = {Journal of Reproducible Computing},\n"
        "  year = {2024},\n"
        "  volume = {12},\n"
        "  pages = {1--10}\n"
        "}\n",
        encoding="utf-8",
    )

    templates = ws / "templates"
    templates.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(FIXTURE_F1 / "elsarticle-pandoc.tex", templates / "elsarticle-pandoc.tex")

    ms = ws / "manuscript"
    ms.mkdir(parents=True, exist_ok=True)
    (ms / "paper.md").write_text(
        "<!-- pf:sec=sec-intro -->\n"
        "# Introduction\n\n"
        f"Deterministic guards improve accuracy [@smith2024] in [Fig:{rec_arch.fig_key}] "
        f"and [Fig:{rec_abl.fig_key}].\n\n"
        f"![Repeated Arch](../{rec_arch.file_path})\n\n"
        f"![Repeated Arch Duplicate](../{rec_arch.file_path})\n\n"
        "$$E = mc^2$$\n\n"
        "<!-- pf:sec=sec-results -->\n"
        "# Results\n\n"
        "| Method | Score |\n"
        "| --- | --- |\n"
        "| PaperFlow | 0.94 |\n\n"
        "Baseline sentence MARKER_BASE_15.\n",
        encoding="utf-8",
    )

    rnd = rebuttal_engine.create_round(ws, RebuttalRoundInput(display_name="Major Revision 1"))
    it1 = rebuttal_engine.add_item(
        ws,
        RebuttalItemInput(
            round_id=rnd.round_id,
            reviewer="Reviewer 1",
            order=1,
            comment="Clarify dataset split hygiene.",
            treatment=RebuttalTreatment.EXPLAIN_ONLY,
        ),
    )
    it2 = rebuttal_engine.add_item(
        ws,
        RebuttalItemInput(
            round_id=rnd.round_id,
            reviewer="Reviewer 2",
            order=1,
            comment="Explain ablation variance.",
            treatment=RebuttalTreatment.EXPLAIN_ONLY,
        ),
    )

    tail_token = "E2E_LONG_TAIL_5566"
    long_reply = ("Comprehensive evidence-grounded methodological explanation. " * 260) + tail_token
    reply_payload = f"<<<PAPERFLOW_REBUTTAL_REPLY>>>\n{long_reply}\n<<<PAPERFLOW_END_REBUTTAL_REPLY>>>"

    class _MockOpenAIHandler(BaseHTTPRequestHandler):
        def log_message(self, format: str, *args: object) -> None:
            return

        def do_GET(self) -> None:
            if self.path.rstrip("/").endswith("/models"):
                body = json.dumps({"data": [{"id": "local-e2e-model"}]}).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
                return
            self.send_response(404)
            self.end_headers()

        def do_POST(self) -> None:
            length = int(self.headers.get("Content-Length") or "0")
            _ = self.rfile.read(length) if length > 0 else b""
            body = json.dumps(
                {"choices": [{"message": {"role": "assistant", "content": reply_payload}}]}
            ).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

    llm_port = _free_port()
    llm_srv = ThreadingHTTPServer(("127.0.0.1", llm_port), _MockOpenAIHandler)
    llm_thread = threading.Thread(target=llm_srv.serve_forever, daemon=True)
    llm_thread.start()

    (ws / ".paperflow" / "runtime.yaml").write_text(
        "default_runner: openai_compat\n"
        "openai_compat:\n"
        f'  base_url: "http://127.0.0.1:{llm_port}/v1"\n'
        '  model: "local-e2e-model"\n',
        encoding="utf-8",
    )

    git = shutil.which("git")
    assert git is not None
    (ws / ".gitignore").write_text(".paperflow/\nsubmissions/*.docx\n", encoding="utf-8")
    subprocess.run([git, "init", "-b", "main"], cwd=ws, check=True, capture_output=True)
    subprocess.run([git, "config", "user.email", "pf@example.com"], cwd=ws, check=True, capture_output=True)
    subprocess.run([git, "config", "user.name", "PaperFlow"], cwd=ws, check=True, capture_output=True)
    subprocess.run([git, "add", "."], cwd=ws, check=True, capture_output=True)
    subprocess.run([git, "commit", "-m", "initial e2e paper"], cwd=ws, check=True, capture_output=True)

    port = _free_port()
    dist_dir = REPO / "web" / "dist"
    app = create_app(
        ws,
        port=port,
        dist_dir=dist_dir,
        papilot_source=PAPILOT_SOURCE if PAPILOT_SOURCE.exists() else None,
        offline=True,
    )

    import asyncio
    from starlette.responses import JSONResponse
    attempts = 0
    @app.middleware("http")
    async def delay_first_saves(request, call_next):
        nonlocal attempts
        if request.method == "PUT" and request.url.path == "/api/document":
            attempts += 1
            if attempts <= 2:
                await asyncio.sleep(1.2)
            if attempts == 1:
                return JSONResponse({"ok":False,"error_code":"ERR_SAVE_TEST","message":"测试保存失败","hint":"重试保存"}, status_code=422)
        return await call_next(request)

    config = uvicorn.Config(app, host="127.0.0.1", port=port, log_level="warning")
    server = uvicorn.Server(config)
    t = threading.Thread(target=server.run, daemon=True)
    t.start()

    deadline = time.monotonic() + 25.0
    while not server.started and time.monotonic() < deadline:
        time.sleep(0.05)

    print(
        json.dumps(
            {
                "url": f"http://127.0.0.1:{port}",
                "workspace": str(ws),
                "round_id": str(rnd.round_id),
                "item1_id": str(it1.item_id),
                "item2_id": str(it2.item_id),
                "fig_arch_path": str(ws / rec_arch.file_path),
                "relink_png": str(relink_png),
                "tail_token": tail_token,
            }
        ),
        flush=True,
    )
    try:
        sys.stdin.read()
    finally:
        server.should_exit = True
        t.join(timeout=5)
        llm_srv.shutdown()
        llm_srv.server_close()
        shutil.rmtree(tmp, ignore_errors=True)


if __name__ == "__main__":
    main()
