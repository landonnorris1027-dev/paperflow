"""Shared local MCP server for PaperFlow and Papilot agents.

The server is a thin authorization/presentation layer over the deterministic
engines:

* the workspace and slot are bound at startup (or inferred for a single-slot
  outline) and cannot be changed by a tool argument;
* the whitelist is re-read from ``prewrite/outline.yaml`` on every call;
* search filters can only narrow that whitelist;
* card and finalize calls recompute the current fenced-slot content hash;
* BibTeX writes validate the whole key batch before touching the target file.
"""

from __future__ import annotations

import asyncio
import sqlite3
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager, closing, suppress
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from mcp.server.fastmcp import FastMCP

from paperflow.core.db import (
    DEFAULT_EMBEDDING_MODEL,
    PaperFlowError,
    connect_database,
    database_path,
    resolve_workspace,
)
from paperflow.engines.assets import AssetError
from paperflow.engines.audit import finalize_slot_audit as engine_finalize_slot_audit
from paperflow.engines.bibtex import BibtexSyncError
from paperflow.engines.bibtex import sync_bibtex as engine_sync_bibtex
from paperflow.engines.outline import (
    OutlineError,
    OutlineSlot,
    SlotBody,
    load_outline,
    read_slot_body,
)
from paperflow.engines.refs import (
    PageNotFound,
    ReferenceNotFound,
    RefsError,
)
from paperflow.engines.refs import (
    read_ref_page as engine_read_ref_page,
)
from paperflow.engines.search import (
    FastEmbedBackend,
    IndexIncomplete,
    IndexModelMismatch,
    IndexNotBuilt,
    SearchError,
)
from paperflow.engines.search import (
    search_library as engine_search_library,
)
from paperflow.engines.verifier import emit_evidence_card as engine_emit_evidence_card
from paperflow.figures import (
    FigureError,
)
from paperflow.figures import (
    get_figure as engine_get_figure,
)
from paperflow.figures import (
    list_figures as engine_list_figures,
)
from paperflow.metrics import get_asset_fact_for_mcp


class McpToolError(PaperFlowError):
    def __init__(self, code: str, message: str, hint: str = "") -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.hint = hint


@dataclass
class ServerBinding:
    workspace: Path
    slot_id: str | None
    workspace_read_only: bool = False

    def __post_init__(self) -> None:
        self.workspace = resolve_workspace(self.workspace)
        if self.slot_id is None and not self.workspace_read_only:
            try:
                outline = load_outline(self.workspace)
            except OutlineError:
                return
            if len(outline.slots) == 1:
                self.slot_id = next(iter(outline.slots))

    def slot(self, *, requested: str | None = None) -> OutlineSlot:
        if self.slot_id is None:
            raise McpToolError(
                "ERR_SLOT_CONTEXT",
                "This MCP session has no bound slot.",
                "Start `pf mcp serve --slot <slot_id>` or use a single-slot outline.",
            )
        if requested is not None and requested != self.slot_id:
            raise McpToolError(
                "ERR_SLOT_CONTEXT",
                f"Requested slot {requested!r} does not match bound slot {self.slot_id!r}.",
                "Do not switch slots within a bound MCP session.",
            )
        try:
            outline = load_outline(self.workspace)
        except OutlineError as exc:
            raise McpToolError(
                "ERR_SLOT_CONTEXT",
                str(exc),
                "Fix prewrite/outline.yaml and restart or retry the MCP session.",
            ) from exc
        slot = outline.slots.get(self.slot_id)
        if slot is None:
            raise McpToolError(
                "ERR_SLOT_CONTEXT",
                f"Bound slot {self.slot_id!r} is not present in prewrite/outline.yaml.",
                "Restore the slot or restart the MCP server with a valid slot.",
            )
        return slot

    def whitelist(self) -> list[str]:
        if self.workspace_read_only:
            db_file = database_path(self.workspace)
            if not db_file.is_file():
                return []
            with closing(connect_database(db_file, load_vector=False, must_exist=True)) as conn:
                rows = conn.execute(
                    "SELECT cite_key FROM references_meta ORDER BY cite_key"
                ).fetchall()
                return [str(row[0]) for row in rows]
        return list(self.slot().allowed_refs)

    def require_ref(self, cite_key: str) -> None:
        if self.workspace_read_only:
            return
        if cite_key not in set(self.whitelist()):
            raise McpToolError(
                "ERR_REF_NOT_WHITELISTED",
                f"Reference {cite_key!r} is outside the bound slot whitelist.",
                "Use only authorized references for the current slot.",
            )

    def current_body(self, *, requested: str) -> SlotBody:
        slot = self.slot(requested=requested)
        try:
            return read_slot_body(self.workspace, slot.slot_id)
        except OutlineError as exc:
            raise McpToolError(
                "ERR_SLOT_CONTEXT",
                str(exc),
                "Fix prewrite/outline.yaml and the unique slot fences.",
            ) from exc


def create_server(
    workspace: str | Path | None = None, slot: str | None = None, *, read_only: bool = False,
) -> FastMCP:
    resolved_ws = resolve_workspace(workspace)
    binding = ServerBinding(
        workspace=resolved_ws,
        slot_id=slot,
        workspace_read_only=(read_only and slot is None),
    )
    backend: FastEmbedBackend | None = None

    def search_backend() -> FastEmbedBackend:
        nonlocal backend
        path = database_path(binding.workspace)
        if not path.is_file():
            raise IndexNotBuilt("Workspace database is not initialized.")
        with closing(connect_database(path)) as connection:
            row = connection.execute(
                "SELECT value FROM system_meta WHERE key = 'embedding_model'"
            ).fetchone()
        name = str(row[0]) if row is not None else DEFAULT_EMBEDDING_MODEL
        if backend is None or backend.model_name != name:
            if backend is not None:
                backend.close()
            backend = FastEmbedBackend(model_name=name)
        return backend

    async def unload_idle_model() -> None:
        while True:
            await asyncio.sleep(5)
            if backend is not None:
                backend.maybe_unload()

    @asynccontextmanager
    async def lifespan(_app: FastMCP) -> AsyncIterator[None]:
        task = asyncio.create_task(unload_idle_model())
        try:
            yield
        finally:
            task.cancel()
            with suppress(asyncio.CancelledError):
                await task
            if backend is not None:
                backend.close()

    app = FastMCP(
        "PaperFlow",
        lifespan=lifespan,
        instructions=(
            "Local-first literature and slot verification for PaperFlow. "
            "All references and slots are restricted to the bound workspace/slot."
        ),
    )

    @app.tool()
    def search_library(
        query: str,
        allowed_refs: list[str] | None = None,
        top_k: int = 5,
    ) -> dict[str, Any]:
        """Search the local hybrid index inside the bound slot whitelist."""

        try:
            whitelist = binding.whitelist()
            if not query.strip() or not 1 <= top_k <= 15:
                return _tool_error(
                    "ERR_SEARCH_FAILED",
                    "A non-blank query and top_k within 1..15 are required.",
                    "Supply a query and an integer top_k between 1 and 15.",
                )
            if allowed_refs is None:
                applied = whitelist
            else:
                allowed_set = set(whitelist)
                applied = [key for key in allowed_refs if key in allowed_set]
            if not applied:
                return {
                    "ok": True,
                    "applied_whitelist": [],
                    "hits": [],
                }
            response = engine_search_library(
                binding.workspace,
                query,
                allowed_refs=applied,
                top_k=top_k,
                backend=search_backend(),
            )
            return {
                "ok": True,
                "applied_whitelist": response.applied_whitelist,
                "hits": [
                    {
                        "cite_key": hit.cite_key,
                        "page_num": hit.page_num,
                        "section_hint": hit.section_hint,
                        "snippet": hit.snippet,
                        "rrf_score": hit.rrf_score,
                        "pdf_sha256": hit.pdf_sha256,
                    }
                    for hit in response.hits
                ],
            }
        except McpToolError as exc:
            return _tool_error(exc.code, exc.message, exc.hint)
        except (IndexNotBuilt, IndexIncomplete, IndexModelMismatch) as exc:
            return _tool_error("ERR_INDEX_NOT_READY", str(exc), "Run `pf refs index` first.")
        except (SearchError, PaperFlowError, sqlite3.Error) as exc:
            return _tool_error("ERR_SEARCH_FAILED", str(exc), "Run `pf doctor` and retry.")

    @app.tool()
    def read_ref_page(
        cite_key: str,
        page: int,
        render_image: bool = False,
    ) -> dict[str, Any]:
        """Read one physical PDF page, optionally rendering a 150-DPI PNG."""

        try:
            binding.require_ref(cite_key)
            content = engine_read_ref_page(
                binding.workspace,
                cite_key,
                page,
                render_image=render_image,
            )
            return {
                "ok": True,
                "cite_key": content.cite_key,
                "page_num": content.page_num,
                "total_pages": content.total_pages,
                "pdf_sha256": content.pdf_sha256,
                "normalized_text": content.normalized_text,
                "image_path": (
                    str(content.image_path) if content.image_path is not None else None
                ),
            }
        except McpToolError as exc:
            return _tool_error(exc.code, exc.message, exc.hint)
        except PageNotFound as exc:
            return _tool_error("ERR_PAGE_NOT_FOUND", str(exc), "Use a 1-based physical page.")
        except ReferenceNotFound as exc:
            return _tool_error("ERR_REF_NOT_FOUND", str(exc), "Run `pf refs import`.")
        except (RefsError, PaperFlowError, sqlite3.Error) as exc:
            return _tool_error("ERR_PAGE_READ_FAILED", str(exc), "Run `pf doctor` and retry.")

    @app.tool()
    def get_asset_fact(
        asset_id: str | None = None,
        query: str | None = None,
    ) -> dict[str, Any]:
        """Read experiment metrics (v2 SQLite truth or locked v1 manifest) by id or query."""

        try:
            if not binding.workspace_read_only:
                binding.slot()
            return get_asset_fact_for_mcp(
                binding.workspace,
                asset_id=asset_id,
                query=query,
            )
        except McpToolError as exc:
            return _tool_error(exc.code, exc.message, exc.hint)
        except AssetError as exc:
            return _tool_error(exc.code, exc.message, exc.hint)
        except (PaperFlowError, sqlite3.Error) as exc:
            return _tool_error(
                "ERR_ASSET_FAILED",
                str(exc),
                "Run `pf assets register` and `pf doctor`, then retry.",
            )

    @app.tool()
    def list_figures() -> dict[str, Any]:
        """List workspace figures with immutable keys, dynamic Fig. N numbers, and safe paths."""

        try:
            return engine_list_figures(binding.workspace)
        except FigureError as exc:
            return _tool_error(exc.code, exc.message, exc.hint)
        except (PaperFlowError, sqlite3.Error) as exc:
            return _tool_error(
                "ERR_FIGURE_INVALID",
                str(exc),
                "Check the workspace figure library and retry.",
            )

    @app.tool()
    def get_figure(fig_key: str) -> dict[str, Any]:
        """Read one figure's metadata, dynamic Fig. N number, and validated local file path."""

        try:
            return engine_get_figure(binding.workspace, fig_key)
        except FigureError as exc:
            return _tool_error(exc.code, exc.message, exc.hint)
        except (PaperFlowError, sqlite3.Error) as exc:
            return _tool_error(
                "ERR_FIGURE_INVALID",
                str(exc),
                "Check the requested fig:<slug> key and retry.",
            )

    @app.tool()
    def emit_evidence_card(card: dict[str, Any]) -> dict[str, Any]:
        """Validate and persist a literature, artifact or orange synthesis card."""

        try:
            requested_slot = str(card.get("slot_id") or "")
            body = binding.current_body(requested=requested_slot)
            if str(card.get("content_hash") or "") != body.content_hash:
                raise McpToolError(
                    "ERR_STALE_CONTENT",
                    "Card content_hash does not match the current fenced slot body.",
                    "Read the current body, re-sign cards for its hash, and retry.",
                )
            issuance = engine_emit_evidence_card(
                binding.workspace,
                card,
                allowed_refs=body.allowed_refs,
            )
            return issuance.to_dict()
        except McpToolError as exc:
            return _tool_error(exc.code, exc.message, exc.hint)
        except AssetError as exc:
            return _tool_error(exc.code, exc.message, exc.hint)
        except (PaperFlowError, sqlite3.Error) as exc:
            return _tool_error("ERR_CARD_FAILED", str(exc), "Run `pf doctor` and retry.")

    @app.tool()
    def finalize_slot_audit(slot_id: str, content_hash: str) -> dict[str, Any]:
        """Finalize the bound slot for the current content version."""

        try:
            binding.slot(requested=slot_id)
            result = engine_finalize_slot_audit(binding.workspace, slot_id, content_hash)
            return result.to_dict()
        except McpToolError as exc:
            return _tool_error(exc.code, exc.message, exc.hint)
        except (PaperFlowError, sqlite3.Error) as exc:
            return _tool_error("ERR_FINALIZE_FAILED", str(exc), "Run `pf doctor` and retry.")

    @app.tool()
    def sync_bibtex(cite_keys: list[str], target_bib: str) -> dict[str, Any]:
        """Synchronize authorized indexed entries into a separate target .bib."""

        try:
            whitelist = binding.whitelist()
            denied = [key for key in cite_keys if key not in set(whitelist)]
            if denied:
                raise McpToolError(
                    "ERR_REF_NOT_WHITELISTED",
                    f"Citation keys outside the bound whitelist: {', '.join(denied)}",
                    "Sync only authorized references for the current slot.",
                )
            result = engine_sync_bibtex(
                binding.workspace,
                cite_keys,
                target_bib,
                allowed_refs=whitelist,
            )
            return result.to_dict()
        except McpToolError as exc:
            return _tool_error(exc.code, exc.message, exc.hint)
        except BibtexSyncError as exc:
            return _tool_error(exc.code, exc.message, exc.hint)
        except (PaperFlowError, sqlite3.Error) as exc:
            return _tool_error("ERR_BIBTEX_FAILED", str(exc), "Run `pf doctor` and retry.")

    if read_only:
        for tool in ("emit_evidence_card", "finalize_slot_audit", "sync_bibtex"):
            app.remove_tool(tool)
    if not (read_only or binding.workspace_read_only or binding.slot_id is None):
        for tool in ("list_figures", "get_figure"):
            app.remove_tool(tool)
    return app


def serve(
    workspace: str | Path | None = None, slot: str | None = None, *, read_only: bool = False,
) -> None:
    create_server(workspace, slot, read_only=read_only).run(transport="stdio")


def _tool_error(code: str, message: str, hint: str) -> dict[str, Any]:
    return {
        "ok": False,
        "error_code": code,
        "message": message,
        "hint": hint,
    }


__all__ = ["McpToolError", "ServerBinding", "create_server", "serve"]
