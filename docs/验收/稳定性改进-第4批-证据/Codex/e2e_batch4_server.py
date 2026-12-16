"""Real PaperFlow + loopback OpenAI-compatible server for Batch 4 Chrome E2E."""

from __future__ import annotations

import base64
import hashlib
import json
import os
import shutil
import socket
import struct
import sys
import tempfile
import threading
import time
import zlib
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

import pymupdf
import uvicorn

from paperflow.api.app import create_app
from paperflow.core.db import init_workspace
from paperflow.core.db_migrate import ensure_v2_m4_schema
from paperflow.engines.refs import import_library
from paperflow.engines.search import index_library
from paperflow.figures import upload_figure
from paperflow.worktree import ensure_git_workspace


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


def _make_png(width: int, height: int, rgba: tuple[int, int, int, int]) -> bytes:
    def chunk(tag: bytes, data: bytes) -> bytes:
        crc = zlib.crc32(tag + data) & 0xFFFFFFFF
        return struct.pack("!I", len(data)) + tag + data + struct.pack("!I", crc)

    raw_row = b"\x00" + bytes(rgba) * width
    raw = raw_row * height
    ihdr = struct.pack("!IIBBBBB", width, height, 8, 6, 0, 0, 0)
    return (
        b"\x89PNG\r\n\x1a\n"
        + chunk(b"IHDR", ihdr)
        + chunk(b"IDAT", zlib.compress(raw))
        + chunk(b"IEND", b"")
    )


def _create_pdf(path: Path, pages: list[str]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with pymupdf.open() as doc:  # type: ignore[no-untyped-call]
        for text in pages:
            page = doc.new_page()
            page.insert_text((72, 72), text)
        path.write_bytes(doc.tobytes())


class LoopbackOpenAI:
    def __init__(self, expected_red_sha: str, calls_path: Path | None = None) -> None:
        self.expected_red_sha = expected_red_sha
        self.calls_path = calls_path
        self.calls: list[dict[str, Any]] = []
        self._server: ThreadingHTTPServer | None = None
        self._thread: threading.Thread | None = None
        self.base_url = ""

    def __enter__(self) -> LoopbackOpenAI:
        parent = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, format: str, *args: object) -> None:
                return

            def do_GET(self) -> None:
                if self.path.endswith("/models"):
                    body = json.dumps({"object": "list", "data": [{"id": "gpt-4o-mini"}]}).encode("utf-8")
                    self.send_response(200)
                    self.send_header("Content-Type", "application/json")
                    self.send_header("Content-Length", str(len(body)))
                    self.end_headers()
                    self.wfile.write(body)
                    return
                self.send_response(404)
                self.end_headers()

            def do_POST(self) -> None:
                length = int(self.headers.get("Content-Length", "0"))
                payload = json.loads(self.rfile.read(length).decode("utf-8"))
                img_shas: list[str] = []
                for msg in payload.get("messages", []):
                    content = msg.get("content")
                    if isinstance(content, list):
                        for part in content:
                            if isinstance(part, dict) and part.get("type") == "image_url":
                                url = str((part.get("image_url") or {}).get("url") or "")
                                if "," in url:
                                    b64 = url.split(",", 1)[1]
                                    img_shas.append(hashlib.sha256(base64.b64decode(b64)).hexdigest())
                parent.calls.append({"model": payload.get("model"), "image_sha256s": img_shas})
                if parent.calls_path is not None:
                    parent.calls_path.write_text(json.dumps(parent.calls, indent=2), encoding="utf-8")
                answer = (
                    "<<<PAPERFLOW_BODY>>>\n"
                    "<!-- pf:sec=sec-res -->\n"
                    "# Results\n"
                    "Alpha Accuracy (mean) 为92%。\n"
                    "Beta Accuracy (mean) 为 0.92。\n"
                    f"Red panel verified [Fig:fig:png-a] (pixels_sha={img_shas[0][:8] if img_shas else 'none'}).\n"
                    "<<<END_PAPERFLOW_BODY>>>"
                )
                resp = json.dumps({"choices": [{"message": {"content": answer}}]}).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(resp)))
                self.end_headers()
                self.wfile.write(resp)

        port = _free_port()
        self._server = ThreadingHTTPServer(("127.0.0.1", port), Handler)
        self.base_url = f"http://127.0.0.1:{port}/v1"
        self._thread = threading.Thread(target=self._server.serve_forever, daemon=True)
        self._thread.start()
        return self

    def __exit__(self, *args: object) -> None:
        if self._server is not None:
            self._server.shutdown()
            self._server.server_close()


def main() -> None:
    os.environ.setdefault("FASTEMBED_CACHE_PATH", r"D:\AppTemp\T3Code\fastembed_cache")
    tmp_root = Path(tempfile.mkdtemp(prefix="pf-b4-e2e-"))
    png_a = _make_png(24, 24, (220, 40, 40, 255))
    png_b = _make_png(24, 24, (30, 80, 220, 255))
    sha_a = hashlib.sha256(png_a).hexdigest()

    init_workspace(tmp_root)
    ms = tmp_root / "manuscript"
    ms.mkdir(parents=True, exist_ok=True)
    (ms / "paper.md").write_text(
        "<!-- pf:sec=sec-intro -->\n"
        "# Introduction\n"
        "Calibration retrieval [@Smith2024].\n\n"
        "<!-- pf:sec=sec-res -->\n"
        "# Results\n"
        "Alpha Accuracy (mean) 为92%。\n"
        "Beta Accuracy (mean) 为 0.92。\n"
        "Architecture overview [Fig:fig:png-a].\n",
        encoding="utf-8",
        newline="\n",
    )
    ensure_git_workspace(tmp_root)
    ensure_v2_m4_schema(tmp_root)

    pdfs = tmp_root / "refs" / "pdfs"
    _create_pdf(pdfs / "Smith2024.pdf", ["Front matter only.", "Smith et al. retrieval calibration evidence on physical page 2."])
    _create_pdf(pdfs / "Doe2025.pdf", ["Doe et al. transformer throughput scaling baseline."])
    (tmp_root / "refs" / "references.bib").write_text(
        "@article{Smith2024,\n"
        "  author = {Alice Smith},\n"
        "  title = {Calibration Retrieval Study},\n"
        "  year = {2024},\n"
        "  journal = {ACL}\n"
        "}\n"
        "@article{Doe2025,\n"
        "  author = {Bob Doe},\n"
        "  title = {Throughput Scaling Baseline},\n"
        "  year = {2025},\n"
        "  journal = {NeurIPS}\n"
        "}\n",
        encoding="utf-8",
        newline="\n",
    )
    import_library(tmp_root, source="dir", bib_path=str(tmp_root / "refs" / "references.bib"), pdf_dir=str(pdfs))
    index_library(tmp_root)

    upload_figure(tmp_root, filename="fig-a.png", data=png_a, caption="Ablation chart", fig_key="fig:png-a")
    upload_figure(tmp_root, filename="fig-b.png", data=png_b, caption="Ablation chart", fig_key="fig:png-b")

    app_port = _free_port()
    calls_file = Path(sys.argv[1]) if len(sys.argv) > 1 else (tmp_root / "loopback_calls.json")
    with LoopbackOpenAI(sha_a, calls_file) as openai_mock:
        (tmp_root / ".paperflow" / "runtime.yaml").write_text(
            "version: 1\n"
            "default_runner: claude_code\n"
            "openai_compat:\n"
            f"  base_url: {openai_mock.base_url}\n"
            "  model: gpt-4o-mini\n"
            "  api_key: e2e-dummy-key\n",
            encoding="utf-8",
            newline="\n",
        )
        # Import raw CSV via API helper once app starts, or pre-import? Import via live HTTP during E2E test!
        app = create_app(tmp_root, offline=True)
        config = uvicorn.Config(app, host="127.0.0.1", port=app_port, log_level="warning")
        server = uvicorn.Server(config)
        thread = threading.Thread(target=server.run, daemon=True)
        thread.start()
        for _ in range(100):
            if server.started:
                break
            time.sleep(0.05)

        meta = {
            "url": f"http://127.0.0.1:{app_port}",
            "workspace": str(tmp_root),
            "expected_red_sha256": sha_a,
            "openai_base_url": openai_mock.base_url,
        }
        sys.stdout.write(json.dumps(meta) + "\n")
        sys.stdout.flush()

        # Stay alive until EOF on stdin, then emit loopback calls and tear down cleanly
        try:
            sys.stdin.read()
        finally:
            calls_file = Path(sys.argv[1]) if len(sys.argv) > 1 else (tmp_root / "loopback_calls.json")
            calls_file.write_text(json.dumps(openai_mock.calls, indent=2), encoding="utf-8")
            server.should_exit = True
            thread.join(timeout=5)
            shutil.rmtree(tmp_root, ignore_errors=True)


if __name__ == "__main__":
    main()
