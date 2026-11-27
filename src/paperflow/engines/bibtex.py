"""Idempotent BibTeX export from the local indexed literature store."""

from __future__ import annotations

import sqlite3
from collections.abc import Sequence
from contextlib import closing
from dataclasses import dataclass
from pathlib import Path
from tempfile import NamedTemporaryFile

from pyparsing import ParseBaseException

from paperflow.core.db import (
    PaperFlowError,
    connect_database,
    database_path,
    resolve_workspace,
)
from paperflow.engines.refs import BIB_SOURCE_META_PREFIX, split_bibtex_entries


class BibtexSyncError(PaperFlowError):
    """A BibTeX target or authorization check failed."""

    def __init__(self, code: str, message: str, hint: str = "") -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.hint = hint


@dataclass(frozen=True)
class SyncResult:
    added_keys: list[str]
    skipped_existing_keys: list[str]
    target_bib_path: str

    def to_dict(self) -> dict[str, object]:
        return {
            "ok": True,
            "added_keys": self.added_keys,
            "skipped_existing_keys": self.skipped_existing_keys,
            "target_bib_path": self.target_bib_path,
        }


def sync_bibtex(
    workspace: str | Path | None,
    cite_keys: Sequence[str],
    target_bib: str | Path,
    *,
    allowed_refs: Sequence[str] | None = None,
) -> SyncResult:
    root = resolve_workspace(workspace)
    keys = list(dict.fromkeys(key.strip() for key in cite_keys if key.strip()))
    if not keys:
        raise BibtexSyncError(
            "ERR_INVALID_CARD",
            "No citation keys were supplied.",
            "Pass at least one cite_key from the indexed library.",
        )
    if allowed_refs is not None:
        whitelist = set(allowed_refs)
        denied = [key for key in keys if key not in whitelist]
        if denied:
            raise BibtexSyncError(
                "ERR_REF_NOT_WHITELISTED",
                f"Citation keys outside the bound whitelist: {', '.join(denied)}",
                "Sync only references authorized for the bound slot.",
            )

    target = Path(target_bib)
    if not target.is_absolute():
        target = root / target
    try:
        target = target.resolve()
        display_path = target.relative_to(root).as_posix()
    except (OSError, ValueError, RuntimeError) as exc:
        raise BibtexSyncError(
            "ERR_TARGET_BIB_OUTSIDE",
            f"Target .bib must be inside the workspace: {target}",
            "Use a target such as draft_md/references.bib.",
        ) from exc
    if target.suffix.lower() != ".bib":
        raise BibtexSyncError(
            "ERR_TARGET_BIB",
            f"Target must be a .bib file: {target}",
            "Pass a path ending in .bib.",
        )

    path = database_path(root)
    if not path.is_file():
        raise BibtexSyncError("ERR_DB", "Workspace is not initialized.", "Run `pf init`.")
    try:
        with closing(connect_database(path)) as connection, connection:
            connection.execute("BEGIN IMMEDIATE")
            sources = {
                (root / "refs" / "references.bib").resolve(),
                (root / "refs" / "library.json").resolve(),
                *(
                    Path(row[0]).resolve()
                    for row in connection.execute(
                        "SELECT value FROM system_meta WHERE key GLOB ?",
                        (f"{BIB_SOURCE_META_PREFIX}*",),
                    )
                ),
            }
            if target in sources:
                raise BibtexSyncError(
                    "ERR_TARGET_BIB_READONLY",
                    f"Refusing to overwrite the read-only source library: {target}",
                    "Choose a separate target such as draft_md/references.bib.",
                )
            rows = connection.execute(
                "SELECT cite_key, bibtex_raw FROM references_meta "
                f"WHERE cite_key IN ({','.join('?' for _ in keys)})",
                keys,
            ).fetchall()
            available = {str(row["cite_key"]): str(row["bibtex_raw"]) for row in rows}
            missing = [key for key in keys if key not in available]
            if missing:
                raise BibtexSyncError(
                    "ERR_REF_NOT_FOUND",
                    f"Citation keys not found in the indexed library: {', '.join(missing)}",
                    "Run `pf refs import` or choose keys from `pf refs list`.",
                )
            return _update_bib(target, display_path, keys, available)
    except BibtexSyncError:
        raise
    except (PaperFlowError, sqlite3.Error) as exc:
        raise BibtexSyncError("ERR_DB", str(exc), "Run `pf doctor` and retry.") from exc
    except (OSError, UnicodeError, ValueError, RuntimeError, ParseBaseException) as exc:
        raise BibtexSyncError(
            "ERR_TARGET_BIB", str(exc), "Choose a writable UTF-8 .bib within the workspace."
        ) from exc


def _update_bib(
    target: Path, display_path: str, keys: list[str], available: dict[str, str]
) -> SyncResult:
    try:
        with target.open(encoding="utf-8", newline="") as stream:
            existing_text = stream.read()
    except FileNotFoundError:
        existing_text = ""

    existing_keys = split_bibtex_entries(existing_text)
    added_keys = [key for key in keys if key not in existing_keys]
    skipped_keys = [key for key in keys if key in existing_keys]
    if added_keys:
        additions = "\n\n".join(available[key] for key in added_keys) + "\n"
        prefix = existing_text
        if prefix and not prefix.endswith(("\r", "\n")):
            prefix += "\n"
        if prefix and not prefix.endswith("\n\n"):
            prefix += "\n"
        target.parent.mkdir(parents=True, exist_ok=True)
        temporary = None
        try:
            with NamedTemporaryFile(
                mode="w", dir=target.parent, encoding="utf-8", newline="", delete=False
            ) as stream:
                temporary = Path(stream.name)
                stream.write(prefix + additions)
            temporary.replace(target)
        finally:
            if temporary is not None:
                temporary.unlink(missing_ok=True)
    return SyncResult(added_keys, skipped_keys, display_path)


__all__ = ["BibtexSyncError", "SyncResult", "sync_bibtex"]
