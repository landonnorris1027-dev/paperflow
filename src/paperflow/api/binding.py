"""Server-side workspace binding and loopback request guards."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from urllib.parse import urlsplit

from paperflow.core.db import resolve_workspace

LOOPBACK_HOSTS = frozenset({"127.0.0.1", "localhost", "::1"})


def _authority(value: str) -> tuple[str, int | None] | None:
    try:
        parsed = urlsplit("//" + value)
        port = parsed.port
    except ValueError:
        return None
    if (
        parsed.netloc != value
        or parsed.hostname not in LOOPBACK_HOSTS
        or parsed.username is not None
        or value.endswith(":")
    ):
        return None
    return parsed.hostname, port


def host_header_allowed(value: str | None) -> bool:
    """Accept a well-formed loopback HTTP authority."""
    return value is not None and _authority(value) is not None


def origin_allowed(value: str | None, *, scheme: str, host: str) -> bool:
    """Match the browser origin to the request scheme, host and port."""
    if value is None:
        return True
    try:
        parsed = urlsplit(value)
    except ValueError:
        return False
    if scheme not in {"http", "https"} or parsed.scheme != scheme:
        return False
    if value != f"{parsed.scheme}://{parsed.netloc}":
        return False
    origin = _authority(parsed.netloc)
    target = _authority(host)
    if origin is None or target is None:
        return False
    default_port = 443 if scheme == "https" else 80
    origin_port = origin[1] if origin[1] is not None else default_port
    target_port = target[1] if target[1] is not None else default_port
    return origin[0] == target[0] and origin_port == target_port


@dataclass(frozen=True)
class WorkspaceBinding:
    """A workspace resolved once at server start.

    Requests can never change it: no route accepts a workspace path.
    """

    workspace: Path
    port: int = 8765

    @classmethod
    def create(
        cls, workspace: str | Path | None, *, port: int = 8765
    ) -> WorkspaceBinding:
        return cls(workspace=resolve_workspace(workspace), port=port)

    @property
    def name(self) -> str:
        return self.workspace.name or str(self.workspace)


__all__ = [
    "LOOPBACK_HOSTS",
    "WorkspaceBinding",
    "host_header_allowed",
    "origin_allowed",
]
