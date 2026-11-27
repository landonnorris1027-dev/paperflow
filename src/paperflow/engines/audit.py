"""Deterministic final audit for one fenced slot and content version.

B4 runs this behind the MCP server after the server has bound a workspace and
slot.  It is deliberately independent of MCP transport so it can be tested and
reused by future CLI/UI entry points.
"""

from __future__ import annotations

import json
import sqlite3
from contextlib import closing
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from uuid import UUID, uuid4

from pydantic import ValidationError

from paperflow.core.db import (
    SCHEMA_VERSION,
    PaperFlowError,
    connect_database,
    database_path,
    resolve_workspace,
)
from paperflow.core.models import QuoteMatch, SynthesisTarget
from paperflow.engines.outline import (
    DEFAULT_OUTLINE_PATH,
    OutlineError,
    extract_citations,
    load_outline,
    read_slot_body,
    unauthorized_citation_keys,
)
from paperflow.engines.refs import sha256_file


class AuditReadError(PaperFlowError):
    def __init__(self, code: str, message: str, hint: str = "") -> None:
        super().__init__(message)
        self.code = code
        self.hint = hint


@dataclass(frozen=True)
class SlotAudits:
    slot_id: str
    current_content_hash: str | None
    body_error: str | None
    audits: list[dict[str, object]]


def read_slot_audits(
    workspace: str | Path | None,
    slot_id: str,
    content_hash: str | None = None,
    *,
    audit_id: str | None = None,
    include_cards: bool = True,
) -> SlotAudits:
    """Read stored rounds and optional cards without re-running verification."""
    root = resolve_workspace(workspace)
    try:
        outline = load_outline(root)
    except OutlineError as exc:
        code = "ERR_OUTLINE_INVALID" if (root / DEFAULT_OUTLINE_PATH).exists() else (
            "ERR_OUTLINE_MISSING"
        )
        raise AuditReadError(code, str(exc)) from exc
    if slot_id not in outline.slots:
        raise AuditReadError("ERR_SLOT_NOT_FOUND", f"Slot not found in outline: {slot_id}")

    current_hash = None
    body_error = None
    try:
        current_hash = read_slot_body(root, slot_id, outline=outline).content_hash
    except OutlineError as exc:
        body_error = str(exc)

    path = database_path(root)
    if not path.is_file():
        raise AuditReadError("ERR_WORKSPACE_NOT_INITIALIZED", "Run pf init in this workspace.")
    params = [slot_id]
    predicate = "a.slot_id = ?"
    if content_hash is not None:
        predicate += " AND a.content_hash = ?"
        params.append(content_hash)
    if audit_id is not None:
        predicate += " AND a.audit_id = ?"
        params.append(audit_id)

    try:
        uri = f"{path.as_uri()}?mode=ro"
        with closing(sqlite3.connect(uri, uri=True)) as connection, connection:
            connection.row_factory = sqlite3.Row
            connection.execute("BEGIN")
            rounds = [
                _decode_audit_row(row) for row in connection.execute(
                    f"SELECT a.* FROM slot_audits a WHERE {predicate} "
                    "ORDER BY a.created_at DESC, a.rowid DESC",
                    params,
                )
            ]
            if audit_id is not None and not rounds:
                raise AuditReadError(
                    "ERR_AUDIT_NOT_FOUND", "Audit round not found for this slot."
                )
            if include_cards:
                cards: dict[object, list[dict[str, object]]] = {}
                for row in connection.execute(
                    "SELECT c.* FROM evidence_cards c JOIN slot_audits a "
                    "ON c.audit_id = a.audit_id AND c.slot_id = a.slot_id "
                    f"AND c.content_hash = a.content_hash WHERE {predicate} "
                    "ORDER BY c.created_at, c.rowid",
                    params,
                ):
                    cards.setdefault(row["audit_id"], []).append(_decode_audit_row(row))
                for record in rounds:
                    record["cards"] = cards.get(record["audit_id"], [])
    except (sqlite3.Error, ValueError) as exc:
        raise AuditReadError(
            "ERR_AUDIT_READ", f"Could not read the audit history: {exc}", "Run pf doctor."
        ) from exc
    for record in rounds:
        record["stale"] = None if current_hash is None else record["content_hash"] != current_hash
    return SlotAudits(slot_id, current_hash, body_error, rounds)


def _decode_audit_row(row: sqlite3.Row) -> dict[str, object]:
    return {
        key.removesuffix("_json"): (
            json.loads(str(value)) if key.endswith("_json") and value is not None else value
        )
        for key, value in dict(row).items()
    }


@dataclass(frozen=True)
class FinalizeResult:
    ok: bool
    audit_id: UUID | None
    audit_status: str
    summary: dict[str, int]
    missing_citations: list[str]
    unauthorized_citations: list[str]
    failure_reasons: list[str]
    error_code: str | None = None
    message: str | None = None
    hint: str | None = None

    def to_dict(self) -> dict[str, object]:
        if self.ok:
            return {
                "ok": True,
                "audit_id": str(self.audit_id),
                "audit_status": self.audit_status,
                "summary": self.summary,
                "missing_citations": self.missing_citations,
                "unauthorized_citations": self.unauthorized_citations,
                "failure_reasons": self.failure_reasons,
            }
        result: dict[str, object] = {
            "ok": False,
            "error_code": self.error_code,
            "message": self.message,
            "hint": self.hint,
            "audit_id": str(self.audit_id) if self.audit_id is not None else None,
            "audit_status": self.audit_status,
            "summary": self.summary,
            "missing_citations": self.missing_citations,
            "unauthorized_citations": self.unauthorized_citations,
            "failure_reasons": self.failure_reasons,
        }
        return result


def finalize_slot_audit(
    workspace: str | Path | None,
    slot_id: str,
    content_hash: str,
) -> FinalizeResult:
    root = resolve_workspace(workspace)
    try:
        outline = load_outline(root)
        slot = outline.slots.get(slot_id)
        if slot is None:
            return _failure(
                "ERR_SLOT_CONTEXT",
                f"Slot not found in outline: {slot_id}",
                "Use a slot id declared in prewrite/outline.yaml.",
                audit_status="failed",
            )
        body = read_slot_body(root, slot_id, outline=outline)
    except OutlineError as exc:
        return _failure(
            "ERR_SLOT_CONTEXT",
            str(exc),
            "Fix prewrite/outline.yaml and the unique slot fences.",
            audit_status="failed",
        )

    if content_hash != body.content_hash:
        return _failure(
            "ERR_STALE_CONTENT",
            f"Requested content hash {content_hash!r} does not match the current slot body "
            f"hash {body.content_hash!r}.",
            "Re-read the current slot body, sign cards for the new hash, and finalize again.",
            audit_status="failed",
        )

    try:
        if not database_path(root).is_file():
            raise PaperFlowError("Workspace database is not initialized.")
        with closing(connect_database(database_path(root))) as connection, connection:
            connection.execute("BEGIN IMMEDIATE")
            schema = connection.execute(
                "SELECT value FROM system_meta WHERE key = 'schema_version'"
            ).fetchone()
            if schema is None or schema[0] != SCHEMA_VERSION:
                return _failure(
                    "ERR_SLOT_CONTEXT",
                    "Workspace schema is not initialized.",
                    "Run `pf init` in the bound workspace.",
                    audit_status="failed",
                )

            cards = connection.execute(
                "SELECT basis_type, status, error_category, quote_match_json, "
                "synthesis_target_json FROM evidence_cards "
                "WHERE slot_id = ? AND content_hash = ?",
                (slot_id, body.content_hash),
            ).fetchall()
            body_keys = set(extract_citations(
                body.body, latex=body.draft_file.suffix.lower() == ".tex"
            ))
            fingerprints = _current_fingerprints(
                connection, root, body_keys & set(slot.allowed_refs)
            )
            summary = {"green": 0, "yellow": 0, "red": 0, "orange": 0}
            card_keys: set[str] = set()
            covered_keys: set[str] = set()
            for card in cards:
                kind, status = card["basis_type"], card["status"]
                if kind == "synthesis" and status == "orange":
                    if card["error_category"] != "synthesis_risk":
                        continue
                    try:
                        target = SynthesisTarget.model_validate_json(card["synthesis_target_json"])
                        if len(target.reviewer_question.strip()) >= 15:
                            summary["orange"] += 1
                    except ValidationError:
                        continue
                elif kind == "literature":
                    raw_match = _json_object(card["quote_match_json"]) or {}
                    key = raw_match.get("cite_key")
                    if isinstance(key, str) and key:
                        card_keys.add(key)
                    if status not in {"green", "yellow", "red"}:
                        continue
                    summary[status] += 1
                    try:
                        match = QuoteMatch.model_validate(raw_match)
                    except ValidationError:
                        continue
                    if match.verified and fingerprints.get(match.cite_key) == match.pdf_sha256:
                        covered_keys.add(match.cite_key)
                elif status in {"green", "yellow", "red"}:
                    summary[status] += 1

            missing = sorted(body_keys - covered_keys)
            unauthorized = unauthorized_citation_keys(
                body_keys, card_keys, slot.allowed_refs
            )
            reasons: list[str] = []
            if summary["orange"] == 0:
                reasons.append(
                    "ERR_MISSING_ORANGE_CARD: at least one signed synthesis orange card "
                    "for this content version is required."
                )
            if missing:
                reasons.append(f"ERR_MISSING_CITATION: {', '.join(missing)}")
            if unauthorized:
                reasons.append(f"ERR_REF_NOT_WHITELISTED: {', '.join(unauthorized)}")

            latest = read_slot_body(root, slot_id)
            if latest.content_hash != body.content_hash or latest.allowed_refs != body.allowed_refs:
                return _failure(
                    "ERR_STALE_CONTENT",
                    "The slot body or its authorization changed during finalization.",
                    "Re-read the slot and retry.",
                    audit_status="failed",
                )
            passed = not reasons
            audit_id = _persist_audit(
                connection,
                slot_id=slot_id,
                content_hash=body.content_hash,
                passed=passed,
                summary=summary,
                missing=missing,
                unauthorized=unauthorized,
                reasons=reasons,
            )
            if passed:
                return FinalizeResult(
                    ok=True,
                    audit_id=audit_id,
                    audit_status="passed",
                    summary=summary,
                    missing_citations=[],
                    unauthorized_citations=[],
                    failure_reasons=[],
                )
            if unauthorized:
                code = "ERR_REF_NOT_WHITELISTED"
                message = f"Citations outside the slot whitelist: {', '.join(unauthorized)}"
                hint = "Remove unauthorized citations or restore the authorized reference."
            elif missing:
                code = "ERR_MISSING_CITATION"
                message = f"Missing literature-card coverage for: {', '.join(missing)}"
                hint = "Sign a literature card with a current PDF fingerprint for each citation."
            else:
                code = "ERR_MISSING_ORANGE_CARD"
                message = "The slot has no signed synthesis orange card."
                hint = "Emit a concrete orange card for this exact content hash."
            return FinalizeResult(
                ok=False,
                audit_id=audit_id,
                audit_status="failed",
                summary=summary,
                missing_citations=missing,
                unauthorized_citations=unauthorized,
                failure_reasons=reasons,
                error_code=code,
                message=message,
                hint=hint,
            )
    except (PaperFlowError, sqlite3.Error) as exc:
        return _failure(
            "ERR_DB",
            f"Could not finalize slot audit: {exc}",
            "Run `pf doctor` and retry.",
            audit_status="failed",
        )


def _persist_audit(
    connection: sqlite3.Connection,
    *,
    slot_id: str,
    content_hash: str,
    passed: bool,
    summary: dict[str, int],
    missing: list[str],
    unauthorized: list[str],
    reasons: list[str],
) -> UUID:
    row = connection.execute(
        "SELECT audit_id FROM slot_audits WHERE slot_id = ? AND content_hash = ?",
        (slot_id, content_hash),
    ).fetchone()
    if row is None:
        audit_id = uuid4()
        connection.execute(
            "INSERT INTO slot_audits(audit_id, slot_id, content_hash, status) "
            "VALUES (?, ?, ?, 'in_progress')",
            (str(audit_id), slot_id, content_hash),
        )
    else:
        audit_id = UUID(str(row[0]))
    total = sum(summary.values())
    connection.execute(
        "UPDATE slot_audits SET status = ?, total_cards = ?, green_count = ?, "
        "yellow_count = ?, red_count = ?, orange_count = ?, "
        "missing_citations_json = ?, unauthorized_citations_json = ?, "
        "failure_reasons_json = ?, finalized_at = ? WHERE audit_id = ?",
        (
            "passed" if passed else "failed",
            total,
            summary["green"],
            summary["yellow"],
            summary["red"],
            summary["orange"],
            json.dumps(missing, ensure_ascii=False),
            json.dumps(unauthorized, ensure_ascii=False),
            json.dumps(reasons, ensure_ascii=False),
            datetime.now(UTC).isoformat(timespec="seconds"),
            str(audit_id),
        ),
    )
    return audit_id


def _current_fingerprints(
    connection: sqlite3.Connection, root: Path, keys: set[str]
) -> dict[str, str]:
    if not keys:
        return {}
    fingerprints: dict[str, str] = {}
    rows = connection.execute("SELECT cite_key, pdf_sha256, pdf_path FROM references_meta")
    for key, expected, stored in rows:
        if key not in keys or not expected or not stored:
            continue
        path = root / Path(stored)
        try:
            if sha256_file(path) == expected:
                fingerprints[key] = expected
        except PaperFlowError:
            continue
    return fingerprints


def _json_object(value: object) -> dict[str, object] | None:
    if not value:
        return None
    try:
        parsed = json.loads(str(value))
    except (TypeError, ValueError):
        return None
    return parsed if isinstance(parsed, dict) else None


def _failure(
    code: str,
    message: str,
    hint: str,
    *,
    audit_status: str,
) -> FinalizeResult:
    return FinalizeResult(
        ok=False,
        audit_id=None,
        audit_status=audit_status,
        summary={"green": 0, "yellow": 0, "red": 0, "orange": 0},
        missing_citations=[],
        unauthorized_citations=[],
        failure_reasons=[f"{code}: {message}"],
        error_code=code,
        message=message,
        hint=hint,
    )


__all__ = [
    "AuditReadError", "FinalizeResult", "SlotAudits", "finalize_slot_audit", "read_slot_audits",
]
