"""FastAPI surface for the PaperFlow web workbench (Phase 1B).

The package is intentionally thin: routes validate input, call the existing
engine entry points and serialise their results.  Importing this package
requires the optional ``web`` dependency group.
"""

from __future__ import annotations

from paperflow.api.app import create_app
from paperflow.api.server import serve

__all__ = ["create_app", "serve"]
