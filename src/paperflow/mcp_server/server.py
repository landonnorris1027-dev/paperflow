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
import base64
import hashlib
import json
import sqlite3
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager, closing, suppress
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import mcp.types as mcp_types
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
    validate_figure_rel_path,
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


def _load_valid_figure_grant(
    grant_path: Path,
    workspace: Path,
) -> dict[str, Any]:
    if not grant_path.is_file():
        raise McpToolError(
            "ERR_FIGURE_AUTH_EXPIRED",
            "Figure access grant does not exist or has already expired.",
            "Only access figures authorized within the active task.",
        )
    try:
        data = json.loads(grant_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise McpToolError(
            "ERR_FIGURE_AUTH_EXPIRED",
            f"Could not read figure access grant: {exc}",
            "Retry with a fresh task authorization.",
        ) from exc
    if not isinstance(data, dict) or bool(data.get("revoked", False)):
        raise McpToolError(
            "ERR_FIGURE_AUTH_EXPIRED",
            "Figure access grant has been revoked.",
            "Do not reuse expired or revoked task grants.",
        )
    grant_ws = str(data.get("workspace") or "").strip()
    if not grant_ws or Path(grant_ws).resolve() != workspace.resolve():
        raise McpToolError(
            "ERR_FIGURE_UNAUTHORIZED",
            "Figure access grant belongs to a different workspace.",
            "Only access figures inside the bound workspace.",
        )
    expires_raw = str(data.get("expires_at") or "").strip()
    try:
        expires_dt = datetime.fromisoformat(expires_raw.replace("Z", "+00:00"))
    except ValueError as exc:
        raise McpToolError(
            "ERR_FIGURE_AUTH_EXPIRED",
            "Figure access grant has an invalid expiry timestamp.",
            "Retry with a valid task authorization.",
        ) from exc
    if not str(data.get("task_id") or "").strip() or not isinstance(
        data.get("allowed_fig_keys"), list
    ):
        raise McpToolError("ERR_FIGURE_UNAUTHORIZED", "Invalid task scope.", "Retry preview.")
    if expires_dt.tzinfo is None or datetime.now(UTC) >= expires_dt:
        raise McpToolError(
            "ERR_FIGURE_AUTH_EXPIRED",
            "Figure access grant has expired.",
            "Start a new task to authorize figure inspection.",
        )
    return data


def create_server(
    workspace: str | Path | None = None,
    slot: str | None = None,
    *,
    read_only: bool = False,
    figure_auth: str | Path | None = None,
    figures_only: bool = False,
) -> FastMCP:
    resolved_ws = resolve_workspace(workspace)
    grant_path = Path(figure_auth).resolve() if figure_auth is not None else None
    pinned = grant_path.read_bytes() if grant_path and grant_path.is_file() else None

    def active_grant(path: Path) -> dict[str, Any]:
        grant = _load_valid_figure_grant(path, resolved_ws)
        if path.read_bytes() != pinned:
            raise McpToolError("ERR_FIGURE_UNAUTHORIZED", "Grant changed.", "Retry preview.")
        return grant

    read_only = read_only or figures_only or grant_path is not None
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
            res = engine_list_figures(binding.workspace)
            if grant_path is not None:
                grant = active_grant(grant_path)
                allowed = set(str(k) for k in grant.get("allowed_fig_keys", ()))
                res = {
                    **res,
                    "figures": [
                        fig for fig in res.get("figures", []) if str(fig.get("fig_key")) in allowed
                    ],
                }
            return res
        except McpToolError as exc:
            return _tool_error(exc.code, exc.message, exc.hint)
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
            if grant_path is not None:
                grant = active_grant(grant_path)
                allowed = set(str(k) for k in grant.get("allowed_fig_keys", ()))
                if fig_key not in allowed:
                    raise McpToolError(
                        "ERR_FIGURE_UNAUTHORIZED",
                        f"Figure {fig_key!r} is outside the active task's authorized scope.",
                        "Read only figures selected for the current task.",
                    )
            return engine_get_figure(binding.workspace, fig_key)
        except McpToolError as exc:
            return _tool_error(exc.code, exc.message, exc.hint)
        except FigureError as exc:
            return _tool_error(exc.code, exc.message, exc.hint)
        except (PaperFlowError, sqlite3.Error) as exc:
            return _tool_error(
                "ERR_FIGURE_INVALID",
                str(exc),
                "Check the requested fig:<slug> key and retry.",
            )

    if grant_path is not None:

        @app.tool()
        def read_figure_image(fig_key: str) -> Any:
            """Read image bytes for one task-authorized figure inside workspace figures/."""

            try:
                grant = active_grant(grant_path)
                allowed = {str(k) for k in grant.get("allowed_fig_keys", ())}
                if not fig_key or "/" in fig_key or "\\" in fig_key or ".." in fig_key:
                    raise McpToolError(
                        "ERR_FIGURE_UNAUTHORIZED",
                        f"Invalid figure key {fig_key!r}.",
                        "Provide a valid fig:<slug> key selected for this task.",
                    )
                if fig_key not in allowed:
                    raise McpToolError(
                        "ERR_FIGURE_UNAUTHORIZED",
                        f"Figure {fig_key!r} is not authorized for this task.",
                        "Only inspect figures explicitly selected in the current task.",
                    )
                figures_map = grant.get("figures")
                entry = figures_map.get(fig_key) if isinstance(figures_map, dict) else None
                if not isinstance(entry, dict):
                    raise McpToolError(
                        "ERR_FIGURE_UNAUTHORIZED",
                        f"Missing figure grant descriptor for {fig_key!r}.",
                        "Refresh task preview and retry.",
                    )
                rel_path = str(entry.get("rel_path") or "").strip()
                expected_sha = str(entry.get("sha256") or "").strip()
                mime_type = str(entry.get("mime_type") or "").strip().lower()
                if mime_type not in {"image/png", "image/jpeg", "image/webp"}:
                    raise McpToolError(
                        "ERR_FIGURE_TYPE_UNSUPPORTED",
                        f"Figure {fig_key!r} ({mime_type}) is not a raster image "
                        "supported for direct inspection.",
                        "Use caption/metadata for non-raster formats.",
                    )
                figures_root = (binding.workspace / "figures").resolve()
                from paperflow.core.agent_runner import raster_matches

                candidate = validate_figure_rel_path(binding.workspace, rel_path)
                if (
                    not rel_path
                    or not candidate.is_relative_to(binding.workspace)
                    or not candidate.is_relative_to(figures_root)
                    or candidate.is_symlink()
                    or not candidate.is_file()
                ):
                    raise McpToolError(
                        "ERR_FIGURE_UNAUTHORIZED",
                        f"Figure path for {fig_key!r} escapes figures/ or is missing.",
                        "Re-upload the figure into figures/ and retry.",
                    )
                max_bytes = 10 * 1024 * 1024
                if candidate.stat().st_size > max_bytes:
                    raise McpToolError(
                        "ERR_FIGURE_TOO_LARGE",
                        f"Figure {fig_key!r} exceeds the 10 MiB read limit.",
                        "Reduce image size and retry.",
                    )
                with candidate.open("rb") as stream:
                    raw = stream.read(max_bytes + 1)
                if len(raw) > max_bytes:
                    raise McpToolError(
                        "ERR_FIGURE_TOO_LARGE",
                        f"Figure {fig_key!r} exceeds the 10 MiB read limit.",
                        "Reduce image size and retry.",
                    )
                actual_sha = hashlib.sha256(raw).hexdigest()
                if actual_sha != expected_sha:
                    raise McpToolError(
                        "ERR_FIGURE_CHANGED",
                        f"Figure {fig_key!r} changed on disk after task authorization.",
                        "Re-run preview before inspecting updated image content.",
                    )
                if not raster_matches(raw, mime_type):
                    return _tool_error("ERR_FIGURE_TYPE_UNSUPPORTED", "Invalid pixels.", "Retry.")
                audit_log_raw = str(grant.get("audit_log_path") or "").strip()
                if audit_log_raw:
                    audit_log_file = Path(audit_log_raw)
                    if audit_log_file.resolve().parent != grant_path.parent:
                        return _tool_error("ERR_FIGURE_UNAUTHORIZED", "Bad path.", "Retry.")
                    log_record = {
                        "tool": "read_figure_image",
                        "task_id": str(grant.get("task_id") or ""),
                        "fig_key": fig_key,
                        "sha256": actual_sha,
                        "mime_type": mime_type,
                        "byte_size": len(raw),
                        "returned_image": True,
                        "at": (
                            datetime.now(UTC)
                            .isoformat(timespec="seconds")
                            .replace("+00:00", "Z")
                        ),
                    }
                    with audit_log_file.open("a", encoding="utf-8", newline="\n") as fh:
                        fh.write(json.dumps(log_record, ensure_ascii=False) + "\n")
                return [
                    mcp_types.TextContent(
                        type="text",
                        text=json.dumps(
                            {
                                "ok": True,
                                "fig_key": fig_key,
                                "mime_type": mime_type,
                                "sha256": actual_sha,
                                "byte_size": len(raw),
                            },
                            ensure_ascii=False,
                        ),
                    ),
                    mcp_types.ImageContent(
                        type="image",
                        data=base64.b64encode(raw).decode("ascii"),
                        mimeType=mime_type,
                    ),
                ]
            except McpToolError as exc:
                return _tool_error(exc.code, exc.message, exc.hint)
            except FigureError:
                return _tool_error("ERR_FIGURE_UNAUTHORIZED", "Invalid path.", "Retry.")
            except OSError as exc:
                return _tool_error(
                    "ERR_FIGURE_READ_FAILED",
                    f"Could not read figure {fig_key!r}: {exc}",
                    "Verify the figure file inside workspace figures/ and retry.",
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
    if figures_only:
        for tool in (
            "search_library", "read_ref_page", "get_asset_fact", "list_figures", "get_figure"
        ):
            app.remove_tool(tool)
    return app


def serve(
    workspace: str | Path | None = None,
    slot: str | None = None,
    *,
    read_only: bool = False,
    figure_auth: str | Path | None = None,
    figures_only: bool = False,
) -> None:
    create_server(
        workspace, slot, read_only=read_only, figure_auth=figure_auth, figures_only=figures_only
    ).run(
        transport="stdio"
    )


def _tool_error(code: str, message: str, hint: str) -> dict[str, Any]:
    return {
        "ok": False,
        "error_code": code,
        "message": message,
        "hint": hint,
    }


__all__ = ["McpToolError", "ServerBinding", "create_server", "serve"]
