"""Workspace-bound HTTP adapters for the experiment manifest."""

from __future__ import annotations

from dataclasses import asdict

from fastapi import APIRouter, Request
from pydantic import BaseModel, ConfigDict, Field, StrictBool

from paperflow.api.binding import WorkspaceBinding
from paperflow.api.errors import ApiError
from paperflow.engines.assets import get_asset_facts, register_results_manifest


class RegisterRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    force: StrictBool = False
    confirm: str | None = None
    expected_manifest_sha256: str | None = Field(default=None, pattern=r"^[a-f0-9]{64}$")


def assets_router(binding: WorkspaceBinding) -> APIRouter:
    router = APIRouter(prefix="/api/assets", tags=["assets"])
    root = binding.workspace

    @router.get("")
    def assets(query: str | None = None) -> dict[str, object]:
        return {"ok": True, **asdict(get_asset_facts(root, query=query))}

    @router.post("/register")
    def register(request: Request, body: RegisterRequest) -> dict[str, object]:
        media_type = request.headers.get("content-type", "").split(";", 1)[0].strip().lower()
        if media_type != "application/json":
            raise ApiError(
                "ERR_ASSET_CONTENT_TYPE", "Use application/json to register a manifest.",
                status_code=415,
            )
        if body.force and body.confirm != "RELOCK":
            raise ApiError(
                "ERR_MANIFEST_CONFIRMATION_REQUIRED",
                "Re-locking requires force: true and confirm: RELOCK.",
                "Review the manifest change and explicitly enter RELOCK.",
            )
        result = register_results_manifest(
            root,
            force=body.force,
            use_locked_path=True,
            expected_manifest_sha256=body.expected_manifest_sha256,
        )
        return {"ok": True, **asdict(result)}

    @router.get("/{asset_id:path}")
    def asset(asset_id: str) -> dict[str, object]:
        if not asset_id.strip():
            raise ApiError("ERR_ASSET_NOT_FOUND", "An asset ID is required.", status_code=404)
        facts = asdict(get_asset_facts(root, asset_id=asset_id))
        return {"ok": True, "asset": facts.pop("assets")[0], **facts}

    return router
