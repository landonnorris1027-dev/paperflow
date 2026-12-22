"""Static hosting for the built workbench, with an SPA fallback."""

# ruff: noqa: RUF001

from __future__ import annotations

import sys
from pathlib import Path

from fastapi import FastAPI
from fastapi.responses import FileResponse, HTMLResponse
from starlette.concurrency import run_in_threadpool
from starlette.responses import Response
from starlette.types import Receive, Scope, Send

from paperflow.api.errors import ApiError
from paperflow.core.runtime import is_bundled

_BUILD_HINT = """<!doctype html>
<html lang="zh-CN">
<head><meta charset="utf-8"><title>PaperFlow</title></head>
<body>
<h1>PaperFlow Web 尚未构建</h1>
<p>在仓库的 <code>web/</code> 目录执行
<code>npm ci &amp;&amp; npm run build</code>，然后重启服务。</p>
<p>API 仍可使用：<a href="/api/health">/api/health</a></p>
</body>
</html>
"""


def default_dist_dir() -> Path:
    if is_bundled():
        return Path(sys.executable).resolve().parent.parent / "web"
    return Path(__file__).resolve().parents[3] / "web" / "dist"


def install_spa(app: FastAPI, dist_dir: Path | None = None) -> None:
    """Serve ``web/dist`` when present and answer unknown API paths as JSON."""

    dist = (dist_dir or default_dist_dir()).resolve()
    index = dist / "index.html"

    def spa(full_path: str, method: str) -> Response:
        if full_path == "api" or full_path.startswith("api/"):
            raise ApiError(
                "ERR_NOT_FOUND",
                f"Unknown API path: /{full_path}",
                "See /api/openapi.json for the available endpoints.",
                status_code=404,
            )
        if method not in {"GET", "HEAD"}:
            raise ApiError("ERR_NOT_FOUND", "Page not found.", status_code=404)
        candidate = (dist / full_path).resolve() if full_path else index
        if candidate != index and candidate.is_relative_to(dist) and candidate.is_file():
            return FileResponse(candidate, headers={"Cache-Control": "no-cache"})
        slot_path = full_path.rstrip("/").split("/")
        slot_link = len(slot_path) == 2 and slot_path[0] == "slots"
        if (full_path.startswith("assets/") and full_path != "assets/") or (
            Path(full_path).suffix and not slot_link and full_path != "index.html"
        ):
            raise ApiError(
                "ERR_NOT_FOUND",
                f"Static asset not found: /{full_path}",
                "Rebuild the web app with `npm run build`.",
                status_code=404,
            )
        if index.resolve() != index or not index.is_file():
            return HTMLResponse(_BUILD_HINT)
        return FileResponse(index)

    default = app.router.default

    async def fallback(scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await default(scope, receive, send)
            return
        response = await run_in_threadpool(spa, scope["path"].lstrip("/"), scope["method"])
        await response(scope, receive, send)

    app.router.default = fallback


__all__ = ["default_dist_dir", "install_spa"]
