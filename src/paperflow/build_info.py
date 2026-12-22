"""Traceable build identity for the running PaperFlow backend.

The packaged runtime reads ``_build_info.json`` (stamped before bundling).
Development servers fall back to environment variables and local defaults.
"""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any

from paperflow.core.runtime import is_bundled

_BUILD_INFO_FILE = Path(__file__).with_name("_build_info.json")


def _running_bundled() -> bool:
    return is_bundled()


def get_build_info() -> dict[str, Any]:
    """Return the build identity visible in /api/health and the About tab."""

    from paperflow import __version__

    bundled: dict[str, Any] = {}
    source = "development"
    if _running_bundled() and _BUILD_INFO_FILE.is_file():
        try:
            raw = json.loads(_BUILD_INFO_FILE.read_text(encoding="utf-8"))
            if isinstance(raw, dict):
                bundled = raw
                source = "bundled"
        except (OSError, ValueError):
            bundled = {}
    env_build_id = os.environ.get("PAPERFLOW_BUILD_ID")
    env_commit = os.environ.get("PAPERFLOW_BUILD_COMMIT")
    env_snapshot = os.environ.get("PAPERFLOW_PRODUCT_SHA256")
    env_built_at = os.environ.get("PAPERFLOW_BUILT_AT")
    if source == "development" and any((env_build_id, env_commit, env_snapshot, env_built_at)):
        source = "environment"
    build_id = str(
        bundled.get("build_id") or env_build_id or f"dev-{__version__}"
    )
    return {
        "version": str(bundled.get("version") or __version__),
        "build_id": build_id,
        "git_commit": bundled.get("git_commit") or env_commit,
        "git_branch": bundled.get("git_branch"),
        "product_snapshot_sha256": bundled.get("product_snapshot_sha256") or env_snapshot,
        "product_file_count": bundled.get("product_file_count"),
        "built_at_utc": bundled.get("built_at_utc") or env_built_at,
        "identity_source": source,
    }


__all__ = ["get_build_info"]
