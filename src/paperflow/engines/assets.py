"""Locked local experiment facts and manifest queries.

C1 registers ``artifacts/results_manifest.json`` once, stores its digest in
``system_meta`` and refuses to read or compare against any later edit unless the
human explicitly re-registers it.  Artifact cards use the same locked snapshot,
so the manifest cannot drift between ``get_asset_fact`` and card issuance.
"""

from __future__ import annotations

import hashlib
import json
import re
import sqlite3
from collections.abc import Iterator
from contextlib import closing, contextmanager
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from pydantic import ValidationError

from paperflow.core.db import (
    SCHEMA_VERSION,
    PaperFlowError,
    connect_database,
    database_path,
    resolve_workspace,
)
from paperflow.core.models import ManifestAsset, ManifestMetric, ResultsManifest

DEFAULT_MANIFEST_PATH = Path("artifacts") / "results_manifest.json"

META_PATH = "results_manifest_path"
META_SHA256 = "results_manifest_sha256"
META_REGISTERED_AT = "results_manifest_registered_at"
META_ASSET_COUNT = "results_manifest_asset_count"
META_METRIC_COUNT = "results_manifest_metric_count"

_LOCK_KEYS = (
    META_PATH,
    META_SHA256,
    META_REGISTERED_AT,
    META_ASSET_COUNT,
    META_METRIC_COUNT,
)


class AssetError(PaperFlowError):
    """A manifest lock, query or artifact comparison failed."""

    def __init__(
        self, code: str, message: str, hint: str = "", *, details: dict[str, str] | None = None
    ) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.hint = hint
        self.details = details


@dataclass(frozen=True)
class ManifestRegistration:
    manifest_path: str
    manifest_sha256: str
    asset_count: int
    metric_count: int
    already_locked: bool = False
    relocked: bool = False


@dataclass(frozen=True)
class LockedManifest:
    manifest: ResultsManifest
    manifest_path: Path
    relative_path: str
    manifest_sha256: str
    registered_at: str | None


@dataclass(frozen=True)
class AssetFacts:
    manifest_locked: bool
    assets: list[dict[str, Any]]
    manifest_sha256: str
    manifest_path: str
    registered_at: str | None
    manifest_version: int

    def to_dict(self) -> dict[str, Any]:
        return {
            "ok": True,
            "manifest_locked": self.manifest_locked,
            "assets": self.assets,
        }


def register_results_manifest(
    workspace: str | Path | None,
    manifest_path: str | Path | None = None,
    *,
    force: bool = False,
    use_locked_path: bool = False,
    expected_manifest_sha256: str | None = None,
) -> ManifestRegistration:
    """Validate, snapshot and lock a results manifest.

    The first registration wins.  A byte-identical re-registration is
    idempotent; a changed manifest is refused unless ``force`` is explicitly
    supplied by the human.  The digest is calculated over UTF-8 text with CRLF
    and CR normalised to LF, so a Git line-ending checkout does not invalidate
    the lock.
    """

    root = resolve_workspace(workspace)
    with _open_workspace_db(root) as connection:
        connection.execute("BEGIN IMMEDIATE")
        relocked = False
        try:
            try:
                current = _read_lock_meta(connection)
            except AssetError as exc:
                if exc.code != "ERR_MANIFEST_LOCK_CORRUPT" or not force:
                    raise
                current = None
                relocked = True
            if use_locked_path and current is not None and manifest_path is None:
                manifest_path = current["relative_path"]
            path = _resolve_manifest_path(root, manifest_path)
            text = _read_manifest_text(path)
            digest = manifest_digest(text)
            relative = _relative_manifest_path(root, path)
            if expected_manifest_sha256 is not None and digest != expected_manifest_sha256:
                raise _manifest_changed(
                    relative, current["sha256"] if current else "", digest
                )
            if (
                use_locked_path and current is not None and not force
                and current["sha256"] != digest and current["relative_path"] == relative
            ):
                raise _manifest_changed(relative, current["sha256"], digest)
            manifest = _parse_manifest(text, path)
            counts = _manifest_counts(manifest)
            if current is not None:
                if current["sha256"] == digest and current["relative_path"] == relative:
                    connection.execute("COMMIT")
                    return ManifestRegistration(
                        manifest_path=relative,
                        manifest_sha256=digest,
                        asset_count=counts[0],
                        metric_count=counts[1],
                        already_locked=True,
                    )
                if not force:
                    raise AssetError(
                        "ERR_MANIFEST_ALREADY_LOCKED",
                        "The results manifest is already locked to a different "
                        f"version or path ({current['relative_path']}, "
                        f"sha256={current['sha256'][:12]}).",
                        "Restore the registered manifest or re-run with --force after "
                        "reviewing the changed experiment facts.",
                    )
                relocked = True
            _write_lock_meta(
                connection,
                relative_path=relative,
                digest=digest,
                registered_at=datetime.now(UTC).isoformat(timespec="seconds"),
                asset_count=counts[0],
                metric_count=counts[1],
            )
            if expected_manifest_sha256 is not None:
                latest_digest = manifest_digest(_read_manifest_text(path))
                if latest_digest != expected_manifest_sha256:
                    raise _manifest_changed(
                        relative, current["sha256"] if current else "", latest_digest
                    )
            connection.execute("COMMIT")
        except BaseException:
            if connection.in_transaction:
                connection.execute("ROLLBACK")
            raise

    return ManifestRegistration(
        manifest_path=relative,
        manifest_sha256=digest,
        asset_count=counts[0],
        metric_count=counts[1],
        relocked=relocked,
    )


def load_locked_manifest(
    workspace: str | Path | None,
    *,
    connection: sqlite3.Connection | None = None,
) -> LockedManifest:
    """Return the registered manifest only if its digest still matches."""

    root = resolve_workspace(workspace)
    if connection is None:
        with _open_workspace_db(root, read_only=True) as opened:
            return _load_locked_manifest(opened, root)
    return _load_locked_manifest(connection, root)


def get_asset_facts(
    workspace: str | Path | None,
    *,
    asset_id: str | None = None,
    query: str | None = None,
) -> AssetFacts:
    """Read the locked manifest by exact asset id or keyword query."""

    root = resolve_workspace(workspace)
    locked = load_locked_manifest(root)
    assets = list(locked.manifest.assets)

    normalized_id = asset_id.strip() if isinstance(asset_id, str) else None
    if normalized_id:
        assets = [asset for asset in assets if asset.asset_id == normalized_id]
        if not assets:
            raise AssetError(
                "ERR_ASSET_NOT_FOUND",
                f"Asset {normalized_id!r} is not present in the locked results manifest.",
                "Call get_asset_fact with a query to list available assets.",
            )

    terms = _query_terms(query)
    if terms:
        assets = [asset for asset in assets if _asset_matches(asset, terms)]

    return AssetFacts(
        manifest_locked=True,
        assets=[asset.model_dump(mode="json") for asset in assets],
        manifest_sha256=locked.manifest_sha256,
        manifest_path=locked.relative_path,
        registered_at=locked.registered_at,
        manifest_version=locked.manifest.version,
    )


def find_asset(manifest: ResultsManifest, asset_id: str) -> ManifestAsset | None:
    for asset in manifest.assets:
        if asset.asset_id == asset_id:
            return asset
    return None


def find_metric(asset: ManifestAsset, metric_key: str) -> ManifestMetric | None:
    for metric in asset.metrics:
        if metric.metric_key == metric_key:
            return metric
    return None


def manifest_digest(text: str) -> str:
    normalized = text.replace("\r\n", "\n").replace("\r", "\n")
    return hashlib.sha256(normalized.encode("utf-8")).hexdigest()


def _resolve_manifest_path(root: Path, manifest_path: str | Path | None) -> Path:
    if manifest_path is None:
        path = root / DEFAULT_MANIFEST_PATH
    else:
        candidate = Path(manifest_path).expanduser()
        path = candidate if candidate.is_absolute() else root / candidate
    path = path.resolve()
    try:
        path.relative_to(root.resolve())
    except ValueError as exc:
        raise AssetError(
            "ERR_MANIFEST_OUTSIDE",
            f"The results manifest must be inside the workspace: {path}",
            "Place it at artifacts/results_manifest.json or pass an in-workspace path.",
        ) from exc
    if not path.is_file():
        raise AssetError(
            "ERR_MANIFEST_NOT_FOUND",
            f"Results manifest not found: {path}",
            "Create artifacts/results_manifest.json and register it.",
        )
    return path


def _relative_manifest_path(root: Path, path: Path) -> str:
    return path.relative_to(root.resolve()).as_posix()


def _read_manifest_text(path: Path) -> str:
    try:
        text = path.read_text(encoding="utf-8-sig")
    except (OSError, UnicodeDecodeError) as exc:
        raise AssetError(
            "ERR_MANIFEST_INVALID",
            f"Could not read the results manifest {path}: {exc}",
            "Save it as UTF-8 JSON and retry.",
        ) from exc
    return text.replace("\r\n", "\n").replace("\r", "\n")


def _parse_manifest(text: str, path: Path) -> ResultsManifest:
    try:
        raw = json.loads(text)
    except json.JSONDecodeError as exc:
        raise AssetError(
            "ERR_MANIFEST_INVALID",
            f"Results manifest is not valid JSON ({path}): line {exc.lineno}, "
            f"column {exc.colno}: {exc.msg}",
            "Fix the JSON syntax and register the manifest again.",
        ) from exc
    try:
        return ResultsManifest.model_validate(raw)
    except ValidationError as exc:
        first = exc.errors()[0]
        location = ".".join(str(part) for part in first.get("loc", ())) or "<root>"
        raise AssetError(
            "ERR_MANIFEST_INVALID",
            f"Results manifest validation failed at {location}: "
            f"{first.get('msg', 'invalid value')}",
            "Check schemas/results_manifest.schema.json and register it again.",
        ) from exc


def _manifest_counts(manifest: ResultsManifest) -> tuple[int, int]:
    return len(manifest.assets), sum(len(asset.metrics) for asset in manifest.assets)


def _load_locked_manifest(connection: sqlite3.Connection, root: Path) -> LockedManifest:
    meta = _read_lock_meta(connection)
    if meta is None:
        raise AssetError(
            "ERR_MANIFEST_NOT_LOCKED",
            "No results manifest has been registered in this workspace.",
            "Run `pf assets register --workspace <workspace>` first.",
        )

    path = (root / Path(meta["relative_path"])).resolve()
    try:
        path.relative_to(root.resolve())
    except ValueError as exc:
        raise AssetError(
            "ERR_MANIFEST_OUTSIDE",
            f"The locked results manifest path is outside the workspace: {path}",
            "Register the manifest again from inside the workspace.",
        ) from exc
    if not path.is_file():
        raise AssetError(
            "ERR_MANIFEST_NOT_FOUND",
            f"The locked results manifest is missing: {path}",
            "Restore it or register the current manifest again.",
        )

    text = _read_manifest_text(path)
    digest = manifest_digest(text)
    if digest != meta["sha256"]:
        raise _manifest_changed(meta["relative_path"], meta["sha256"], digest)

    manifest = _parse_manifest(text, path)
    return LockedManifest(
        manifest=manifest,
        manifest_path=path,
        relative_path=meta["relative_path"],
        manifest_sha256=digest,
        registered_at=meta.get("registered_at") or None,
    )


def _manifest_changed(path: str, locked_sha256: str, current_sha256: str) -> AssetError:
    return AssetError(
        "ERR_MANIFEST_CHANGED",
        "The results manifest changed after it was locked or reviewed "
        f"(locked sha256={locked_sha256[:12]}, current sha256={current_sha256[:12]}).",
        "Restore the registered manifest, or re-register with --force after "
        "reviewing the changed experiment facts.",
        details={
            "manifest_path": path,
            "locked_sha256": locked_sha256,
            "current_sha256": current_sha256,
        },
    )


def _read_lock_meta(connection: sqlite3.Connection) -> dict[str, str] | None:
    placeholders = ",".join("?" for _ in _LOCK_KEYS)
    rows = connection.execute(
        f"SELECT key, value FROM system_meta WHERE key IN ({placeholders})",
        _LOCK_KEYS,
    ).fetchall()
    values = {str(row["key"]): str(row["value"]) for row in rows}
    if not values:
        return None
    if META_PATH not in values or META_SHA256 not in values:
        raise AssetError(
            "ERR_MANIFEST_LOCK_CORRUPT",
            "The results manifest lock metadata is incomplete.",
            "Re-run `pf assets register --force` to repair the lock.",
        )
    return {
        "relative_path": values[META_PATH],
        "sha256": values[META_SHA256],
        "registered_at": values.get(META_REGISTERED_AT, ""),
        "asset_count": values.get(META_ASSET_COUNT, ""),
        "metric_count": values.get(META_METRIC_COUNT, ""),
    }


def _write_lock_meta(
    connection: sqlite3.Connection,
    *,
    relative_path: str,
    digest: str,
    registered_at: str,
    asset_count: int,
    metric_count: int,
) -> None:
    values = {
        META_PATH: relative_path,
        META_SHA256: digest,
        META_REGISTERED_AT: registered_at,
        META_ASSET_COUNT: str(asset_count),
        META_METRIC_COUNT: str(metric_count),
    }
    for key, value in values.items():
        connection.execute(
            "INSERT INTO system_meta(key, value, updated_at) "
            "VALUES (?, ?, datetime('now')) "
            "ON CONFLICT(key) DO UPDATE SET value = excluded.value, "
            "updated_at = datetime('now')",
            (key, value),
        )


def _query_terms(query: str | None) -> list[str]:
    if not isinstance(query, str):
        return []
    return [
        term
        for term in re.split(r"[\s,;\uff0c\uff1b\u3001]+", query.casefold())
        if term
    ]


def _asset_matches(asset: ManifestAsset, terms: list[str]) -> bool:
    parts = [asset.asset_id, asset.description, asset.source_file]
    for metric in asset.metrics:
        parts.extend(
            (
                metric.metric_key,
                metric.unit,
                metric.stat_method,
                str(metric.value),
            )
        )
    haystack = " ".join(parts).casefold()
    return all(term in haystack for term in terms)


@contextmanager
def _open_workspace_db(root: Path, *, read_only: bool = False) -> Iterator[sqlite3.Connection]:
    path = database_path(root)
    if not path.is_file():
        raise AssetError(
            "ERR_WORKSPACE_NOT_INITIALIZED",
            f"Workspace is not initialized: {root}",
            "Run `pf init --workspace <workspace>` first.",
        )
    connection = (
        sqlite3.connect(f"{path.as_uri()}?mode=ro", uri=True)
        if read_only
        else connect_database(path)
    )
    with closing(connection):
        connection.row_factory = sqlite3.Row
        row = connection.execute(
            "SELECT value FROM system_meta WHERE key = 'schema_version'"
        ).fetchone()
        if row is None or str(row[0]) != SCHEMA_VERSION:
            found = str(row[0]) if row is not None else None
            raise AssetError(
                "ERR_WORKSPACE_NOT_INITIALIZED",
                f"Workspace schema version is {found!r}; expected {SCHEMA_VERSION!r}.",
                "Run `pf init` with a matching PaperFlow build.",
            )
        yield connection


__all__ = [
    "DEFAULT_MANIFEST_PATH",
    "META_ASSET_COUNT",
    "META_METRIC_COUNT",
    "META_PATH",
    "META_REGISTERED_AT",
    "META_SHA256",
    "AssetError",
    "AssetFacts",
    "LockedManifest",
    "ManifestRegistration",
    "find_asset",
    "find_metric",
    "get_asset_facts",
    "load_locked_manifest",
    "manifest_digest",
    "register_results_manifest",
]
