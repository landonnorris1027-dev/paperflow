"""Uvicorn entry point for the local workbench."""

from __future__ import annotations

from pathlib import Path


def serve(
    workspace: str | Path | None = None,
    *,
    port: int = 8765,
    offline: bool = False,
    papilot_source: str | Path | None = None,
) -> None:
    """Run the workbench on loopback only."""

    import uvicorn

    from paperflow.api.app import create_app

    application = create_app(workspace, port=port, offline=offline, papilot_source=papilot_source)
    uvicorn.run(application, host="127.0.0.1", port=port, log_level="info")


__all__ = ["serve"]
