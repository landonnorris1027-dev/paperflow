"""Deterministic evidence-card verification and persistence.

B3 issues literature cards and adversarial orange cards; C1 adds locked
experiment-manifest cards.  MCP slot binding and finalize_slot_audit remain B4.

The two decisions are deliberately separate:

* ``quote_match_json`` contains only backend-computed evidence: score, page,
  PDF fingerprint, numeric checks, soft warnings and the actual raw excerpt.
* ``claim_judgment_json`` contains the Agent's semantic judgement and is stored
  verbatim as a separate field.
"""

from __future__ import annotations

import json
import re
import sqlite3
from collections.abc import Iterator, Sequence
from contextlib import closing, contextmanager
from dataclasses import dataclass
from datetime import UTC, datetime
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any
from uuid import UUID, uuid4

from pydantic import TypeAdapter, ValidationError
from rapidfuzz import fuzz

from paperflow.core.db import (
    SCHEMA_VERSION,
    PaperFlowError,
    connect_database,
    database_path,
    resolve_workspace,
)
from paperflow.core.models import (
    ArtifactEvidenceCardInput,
    ArtifactRef,
    EvidenceCardInput,
    EvidenceStatus,
    LiteratureEvidenceCardInput,
    QuoteMatch,
    SynthesisEvidenceCardInput,
    SynthesisTarget,
)
from paperflow.engines.assets import (
    AssetError,
    find_asset,
    find_metric,
    load_locked_manifest,
)
from paperflow.engines.outline import OutlineError, read_slot_body, visible_slot_text
from paperflow.engines.refs import normalize_text, sha256_file

MIN_QUOTE_SCORE = 85.0
SHALLOW_QUESTION_MIN_CHARS = 15
ARTIFACT_RELATIVE_TOLERANCE = Decimal("1e-4")
_DECIMAL_ZERO = Decimal("0")

_NUMBER_RE = re.compile(
    r"[+-]?(?:(?:\d{1,3}(?:,\d{3})+(?!\d)|\d+)(?:\.\d+)?|\.\d+)"
    r"(?:[eE][+-]?\d+)?"
)
_CLAIM_NUMBER_RE = re.compile(
    r"(?<![A-Za-z0-9_])"
    r"[+-]?(?:(?:\d{1,3}(?:,\d{3})+(?!\d)|\d+)(?:\.\d+)?|\.\d+)"
    r"(?:[eE][+-]?\d+)?"
)
_EN_NEGATION = re.compile(
    r"\b(?:not|no|never|without|neither)\b|\bnon-|insignificant", re.IGNORECASE
)
_ZH_NEGATION = re.compile(r"未|无|不|非|并非|缺乏")
_UNIT_RE = re.compile(
    r"%|°C|°F|(?<![A-Za-z])(?:mg|µg|ug|ng|g|kg|cm|mm|km|m|ms|s|min|h|hr|day|week|month|year|"
    r"pa|kpa|mpa|ml|l|ppm|ppb|k)(?![A-Za-z])|(?:毫克|微克|纳克|克|千克|厘米|毫米|千米|米|"
    r"毫秒|秒|分钟|小时|天|周|月|年|摄氏度)",
    re.IGNORECASE,
)

_CARD_ADAPTER: TypeAdapter[Any] = TypeAdapter(EvidenceCardInput)


@dataclass(frozen=True)
class CardIssuance:
    ok: bool
    card_id: UUID | None = None
    audit_id: UUID | None = None
    basis_type: str | None = None
    status: str | None = None
    quote_match: QuoteMatch | None = None
    artifact_ref: ArtifactRef | None = None
    synthesis_target: SynthesisTarget | None = None
    error_code: str | None = None
    message: str | None = None
    hint: str | None = None
    conflict_fields: tuple[str, ...] = ()

    def to_dict(self) -> dict[str, Any]:
        if not self.ok:
            result: dict[str, Any] = {
                "ok": False,
                "error_code": self.error_code,
                "message": self.message,
                "hint": self.hint,
            }
            if self.conflict_fields:
                result["conflict_fields"] = list(self.conflict_fields)
            return result
        result = {
            "ok": True,
            "card_id": str(self.card_id),
            "audit_id": str(self.audit_id),
            "basis_type": self.basis_type,
            "status": self.status,
        }
        if self.quote_match is not None:
            result["quote_match"] = self.quote_match.model_dump(mode="json")
        if self.artifact_ref is not None:
            result["artifact_ref"] = self.artifact_ref.model_dump(mode="json")
        if self.synthesis_target is not None:
            result["synthesis_target"] = self.synthesis_target.model_dump(mode="json")
        return result


class VerifierError(PaperFlowError):
    """Unexpected verifier infrastructure failure."""


def emit_evidence_card(
    workspace: str | Path | None,
    card: EvidenceCardInput | dict[str, Any],
    *,
    allowed_refs: Sequence[str] | None = None,
) -> CardIssuance:
    """Validate and persist one literature, artifact or synthesis evidence card.

    A rejected card is returned as ``ok=False`` and is never persisted.  Artifact
    cards compare their declared value, unit and statistical method against the
    locked ``artifacts/results_manifest.json``.
    """

    parsed, failure = _parse_card(card)
    if failure is not None:
        return failure

    root = resolve_workspace(workspace)
    try:
        if isinstance(parsed, LiteratureEvidenceCardInput):
            if allowed_refs is not None and parsed.literature_input.cite_key not in set(
                allowed_refs
            ):
                return _fail(
                    "ERR_REF_NOT_WHITELISTED",
                    f"Reference {parsed.literature_input.cite_key!r} is outside the "
                    "authorized whitelist.",
                    "Ask the server for an authorized reference or use an allowed cite_key.",
                )
            with _open_workspace_db(root) as read_conn:
                quote_match, failure = _verify_literature(read_conn, root, parsed)
            if failure is not None:
                return failure
            assert quote_match is not None
            with _open_workspace_db(root) as write_conn, write_conn:
                write_conn.execute("BEGIN IMMEDIATE")
                check_row = write_conn.execute(
                    """
                    SELECT p.pdf_sha256 AS page_sha, r.pdf_sha256 AS ref_sha
                    FROM ref_pages AS p
                    JOIN references_meta AS r ON r.cite_key = p.cite_key
                    WHERE p.cite_key = ? AND p.page_num = ?
                    """,
                    (parsed.literature_input.cite_key, parsed.literature_input.page_num),
                ).fetchone()
                if (
                    check_row is None
                    or str(check_row["page_sha"]) != quote_match.pdf_sha256
                    or str(check_row["ref_sha"]) != quote_match.pdf_sha256
                ):
                    write_conn.rollback()
                    return _fail(
                        "ERR_PDF_CHANGED",
                        f"Source PDF changed during verification for "
                        f"{parsed.literature_input.cite_key}; re-import and retry.",
                        "Run `pf refs import` and retry the card.",
                    )
                card_id, audit_id = _persist_card(
                    write_conn,
                    parsed,
                    quote_match=quote_match,
                    artifact_ref=None,
                    synthesis_target=None,
                )
            return CardIssuance(
                ok=True,
                card_id=card_id,
                audit_id=audit_id,
                basis_type=parsed.basis_type.value,
                status=parsed.status.value,
                quote_match=quote_match,
            )

        if isinstance(parsed, ArtifactEvidenceCardInput):
            with _open_workspace_db(root) as read_conn:
                artifact_ref, verified_manifest_sha, failure = _verify_artifact_with_sha(
                    read_conn, root, parsed
                )
            if failure is not None:
                return failure
            assert artifact_ref is not None
            with _open_workspace_db(root) as write_conn, write_conn:
                write_conn.execute("BEGIN IMMEDIATE")
                current_locked = load_locked_manifest(root, connection=write_conn)
                if (
                    verified_manifest_sha is not None
                    and current_locked.manifest_sha256 != verified_manifest_sha
                ):
                    write_conn.rollback()
                    return _fail(
                        "ERR_MANIFEST_CHANGED",
                        "Locked results manifest changed during card verification.",
                        "Call get_asset_fact again and re-emit the evidence card.",
                    )
                card_id, audit_id = _persist_card(
                    write_conn,
                    parsed,
                    quote_match=None,
                    artifact_ref=artifact_ref,
                    synthesis_target=None,
                )
            return CardIssuance(
                ok=True,
                card_id=card_id,
                audit_id=audit_id,
                basis_type=parsed.basis_type.value,
                status=parsed.status.value,
                artifact_ref=artifact_ref,
            )

        if isinstance(parsed, SynthesisEvidenceCardInput):
            synthesis_target = SynthesisTarget(
                risk_type=parsed.synthesis_input.risk_type,
                target_reasoning_step=parsed.synthesis_input.target_reasoning_step,
                reviewer_question=parsed.synthesis_input.reviewer_question,
                suggested_fix=parsed.synthesis_input.suggested_fix,
            )
            with _open_workspace_db(root) as write_conn, write_conn:
                write_conn.execute("BEGIN IMMEDIATE")
                card_id, audit_id = _persist_card(
                    write_conn,
                    parsed,
                    quote_match=None,
                    artifact_ref=None,
                    synthesis_target=synthesis_target,
                )
            return CardIssuance(
                ok=True,
                card_id=card_id,
                audit_id=audit_id,
                basis_type=parsed.basis_type.value,
                status=parsed.status.value,
                synthesis_target=synthesis_target,
            )
    except AssetError as exc:
        return _fail(exc.code, exc.message, exc.hint)
    except (PaperFlowError, sqlite3.Error) as exc:
        return _fail(
            "ERR_DB",
            f"Could not issue evidence card: {exc}",
            "Verify the workspace with `pf doctor` and retry.",
        )

    return _fail(
        "ERR_INVALID_CARD",
        "Unsupported evidence card type.",
        "Use literature, artifact or synthesis.",
    )


def _parse_card(
    card: EvidenceCardInput | dict[str, Any],
) -> tuple[Any | None, CardIssuance | None]:
    if isinstance(card, (
        LiteratureEvidenceCardInput, SynthesisEvidenceCardInput, ArtifactEvidenceCardInput
    )):
        card = card.model_dump(mode="python", warnings=False)
    if not isinstance(card, dict):
        return None, _fail(
            "ERR_INVALID_CARD",
            "Evidence card must be a Pydantic card object or a JSON object.",
            "Submit a discriminated card with basis_type literature, artifact or synthesis.",
        )

    basis = card.get("basis_type")
    if basis == "synthesis":
        synthesis_input = card.get("synthesis_input")
        question = (
            synthesis_input.get("reviewer_question")
            if isinstance(synthesis_input, dict)
            else None
        )
        if isinstance(question, str) and len(question.strip()) < SHALLOW_QUESTION_MIN_CHARS:
            return None, _fail(
                "ERR_SHALLOW_ORANGE_CARD",
                "Orange card reviewer_question is too short or too generic.",
                "Ask a concrete reviewer question of at least 15 meaningful characters.",
            )
        step = (
            synthesis_input.get("target_reasoning_step")
            if isinstance(synthesis_input, dict)
            else None
        )
        if isinstance(step, str) and not step.strip():
            return None, _fail(
                "ERR_INVALID_CARD",
                "Orange card target_reasoning_step cannot be blank.",
                "Name the specific step of reasoning that is being challenged.",
            )
        if card.get("status") != EvidenceStatus.ORANGE.value:
            return None, _fail(
                "ERR_INVALID_CARD",
                "Synthesis cards must use status 'orange'.",
                "Use status='orange' and error_category='synthesis_risk'.",
            )
        if card.get("error_category") != "synthesis_risk":
            return None, _fail(
                "ERR_INVALID_CARD",
                "Synthesis cards must use error_category 'synthesis_risk'.",
                "Use error_category='synthesis_risk' for an orange card.",
            )

    try:
        parsed = _CARD_ADAPTER.validate_python(card)
    except ValidationError as exc:
        locations = {str(item) for error in exc.errors() for item in error.get("loc", ())}
        if basis == "synthesis" and "reviewer_question" in locations:
            return None, _fail(
                "ERR_SHALLOW_ORANGE_CARD",
                "Orange card reviewer_question is too short or too generic.",
                "Ask a concrete reviewer question of at least 15 meaningful characters.",
            )
        if basis == "artifact":
            fields = ("claimed_value", "claimed_unit", "claimed_stat_method")
            conflicts = [(field, "missing or invalid") for field in fields if field in locations]
            if "artifact_input" in locations and not isinstance(card.get("artifact_input"), dict):
                conflicts = [(field, "missing or invalid") for field in fields]
            if conflicts:
                return None, _artifact_conflict(
                    "", "", conflicts, hint="Declare the actual value, unit and method."
                )
        return None, _fail(
            "ERR_INVALID_CARD",
            f"Evidence card validation failed: {exc.errors()[0].get('msg', str(exc))}",
            "Check the card against schemas/evidence_card_input.schema.json.",
        )
    return parsed, None


def _verify_literature(
    connection: sqlite3.Connection,
    root: Path,
    card: LiteratureEvidenceCardInput,
) -> tuple[QuoteMatch | None, CardIssuance | None]:
    literature = card.literature_input
    row = connection.execute(
        """
        SELECT p.raw_text, p.normalized_text, p.pdf_sha256, p.page_num,
               r.pdf_sha256 AS reference_sha, r.pdf_path, r.page_count
        FROM ref_pages AS p
        JOIN references_meta AS r ON r.cite_key = p.cite_key
        WHERE p.cite_key = ? AND p.page_num = ?
        """,
        (literature.cite_key, literature.page_num),
    ).fetchone()
    if row is None:
        reference = connection.execute(
            "SELECT page_count FROM references_meta WHERE cite_key = ?",
            (literature.cite_key,),
        ).fetchone()
        if reference is None:
            return None, _fail(
                "ERR_REF_NOT_FOUND",
                f"Reference not found in the workspace: {literature.cite_key}",
                "Run `pf refs import` or choose a citation key from `pf refs list`.",
            )
        total = int(reference["page_count"] or 0)
        return None, _fail(
            "ERR_PAGE_NOT_FOUND",
            f"Page {literature.page_num} not found for {literature.cite_key}; "
            f"the imported PDF has {total} page(s).",
            "Call `pf refs page` and verify the 1-based physical page.",
        )

    page_sha = str(row["pdf_sha256"])
    reference_sha = str(row["reference_sha"])
    if page_sha != reference_sha:
        return None, _fail(
            "ERR_PDF_CHANGED",
            f"PDF fingerprint disagreement for {literature.cite_key}; re-import the library.",
            "Run `pf refs import` and try the card again.",
        )

    stored_pdf = _resolve_pdf_path(root, str(row["pdf_path"] or ""))
    if not stored_pdf.is_file():
        return None, _fail(
            "ERR_PDF_CHANGED",
            f"Source PDF is missing for {literature.cite_key}; its fingerprint cannot be verified.",
            "Restore the PDF at its source path or re-import the reference.",
        )
    try:
        actual_sha = sha256_file(stored_pdf)
    except PaperFlowError as exc:
        return None, _fail(
            "ERR_PDF_CHANGED",
            f"Could not verify the source PDF: {exc}",
            "Re-import the reference and try again.",
        )
    if actual_sha != page_sha:
        return None, _fail(
            "ERR_PDF_CHANGED",
            f"Source PDF changed after import for {literature.cite_key}; re-import the library.",
            "Run `pf refs import` before emitting evidence.",
        )

    normalized_page, starts, ends = normalize_with_offsets(str(row["raw_text"]))
    if normalized_page != str(row["normalized_text"]):
        return None, _fail(
            "ERR_PDF_CHANGED",
            f"Stored page text for {literature.cite_key} p.{literature.page_num} "
            "does not match the raw PDF text; re-import the library.",
            "Run `pf refs import` and retry the card.",
        )

    quote = normalize_text(literature.verbatim_quote)
    if not quote:
        return None, _fail(
            "ERR_QUOTE_NOT_FOUND",
            "The verbatim quote is empty after normalisation.",
            "Call `pf refs page` and submit a non-empty verbatim excerpt.",
        )

    alignment = fuzz.partial_ratio_alignment(quote, normalized_page)
    if alignment is None or alignment.score < MIN_QUOTE_SCORE:
        score = 0.0 if alignment is None else float(alignment.score)
        return None, _fail(
            "ERR_QUOTE_NOT_FOUND",
            f"Quote match score {score:.2f} is below the required {MIN_QUOTE_SCORE:.0f}.",
            "Call `pf refs page` and verify the exact page and wording before re-emitting.",
        )

    start = int(alignment.dest_start)
    end = int(alignment.dest_end)
    if end <= start or start < 0 or end > len(normalized_page):
        return None, _fail(
            "ERR_QUOTE_NOT_FOUND",
            "The backend could not determine a valid quote match window.",
            "Call `pf refs page` and submit the exact excerpt.",
        )

    numeric_tokens, boundary_cut = _numbers_in_span(normalized_page, start, end)
    quote_tokens = _numeric_tokens(quote)
    if boundary_cut:
        return None, _fail(
            "ERR_NUMERIC_MISMATCH",
            "The matched window cuts through a numeric token; the card is unsafe.",
            "Submit a complete excerpt that does not cut off a number.",
        )
    if quote_tokens != numeric_tokens:
        return None, _fail(
            "ERR_NUMERIC_MISMATCH",
            f"Quote numeric tokens {quote_tokens!r} do not match the matched page window "
            f"{numeric_tokens!r}.",
            "Call `pf refs page` and verify every decimal, sign and occurrence in the same window.",
        )

    raw_start = starts[start]
    raw_end = ends[end - 1]
    raw_text = str(row["raw_text"])
    matched_excerpt = raw_text[raw_start:raw_end]
    if not matched_excerpt:
        return None, _fail(
            "ERR_QUOTE_NOT_FOUND",
            "The match could not be mapped back to the source PDF text.",
            "Call `pf refs page` and retry.",
        )

    soft_warnings = _soft_warnings(quote, normalized_page[start:end])
    try:
        quote_match = QuoteMatch(
            verified=True,
            match_score=float(alignment.score),
            cite_key=literature.cite_key,
            numeric_tokens_verified=numeric_tokens,
            physical_page=literature.page_num,
            pdf_sha256=page_sha,
            matched_pdf_excerpt=matched_excerpt,
            soft_warnings=soft_warnings,
            raw_start=raw_start,
            raw_end=raw_end,
        )
    except ValidationError as exc:
        return None, _fail(
            "ERR_INVALID_CARD",
            f"Backend quote match could not be recorded: {exc}",
            "Re-import the PDF and retry.",
        )
    return quote_match, None


def _verify_artifact(
    connection: sqlite3.Connection,
    root: Path,
    card: ArtifactEvidenceCardInput,
) -> tuple[ArtifactRef | None, CardIssuance | None]:
    ref, _manifest_sha, failure = _verify_artifact_with_sha(connection, root, card)
    return ref, failure


def _verify_artifact_with_sha(
    connection: sqlite3.Connection,
    root: Path,
    card: ArtifactEvidenceCardInput,
) -> tuple[ArtifactRef | None, str | None, CardIssuance | None]:
    artifact = card.artifact_input
    asset_id = artifact.asset_id.strip()
    metric_key = artifact.metric_key.strip()
    claimed_unit = artifact.claimed_unit.strip()
    claimed_stat_method = artifact.claimed_stat_method.strip()

    initial_conflicts: list[tuple[str, str]] = []
    if not asset_id:
        initial_conflicts.append(("artifact_input.asset_id", "asset_id is blank"))
    if not metric_key:
        initial_conflicts.append(("artifact_input.metric_key", "metric_key is blank"))
    if not claimed_unit:
        initial_conflicts.append(("claimed_unit", "claimed_unit is blank"))
    if not claimed_stat_method:
        initial_conflicts.append(
            ("claimed_stat_method", "claimed_stat_method is blank")
        )
    if initial_conflicts:
        return (
            None,
            None,
            _artifact_conflict(
                asset_id,
                metric_key,
                initial_conflicts,
                hint="Fill every artifact_input field with the draft's declared values.",
            ),
        )

    try:
        locked = load_locked_manifest(root, connection=connection)
    except AssetError as exc:
        return None, None, _fail(exc.code, exc.message, exc.hint)

    if not _claim_declares_value(card.claim_text, artifact.claimed_value):
        return (
            None,
            None,
            _artifact_conflict(
                asset_id,
                metric_key,
                [
                    (
                        "claim_text.claimed_value",
                        f"claim_text does not declare {artifact.claimed_value:g}",
                    )
                ],
                hint=(
                    "Put the value actually written in the draft into claim_text, or correct "
                    "artifact_input.claimed_value."
                ),
            ),
        )

    asset = find_asset(locked.manifest, asset_id)
    if asset is None:
        return (
            None,
            None,
            _fail(
                "ERR_ASSET_NOT_FOUND",
                f"Asset {asset_id!r} is not present in the locked results manifest.",
                "Call get_asset_fact to list the locked assets before submitting a card.",
            ),
        )
    metric = find_metric(asset, metric_key)
    if metric is None:
        return (
            None,
            None,
            _fail(
                "ERR_METRIC_NOT_FOUND",
                f"Metric {metric_key!r} is not present under asset {asset_id!r}.",
                "Call get_asset_fact with the asset id to list its metric keys.",
            ),
        )

    claimed_value = Decimal(str(artifact.claimed_value))
    manifest_value = Decimal(str(metric.value))
    conflicts: list[tuple[str, str]] = []
    if not _artifact_values_match(claimed_value, manifest_value):
        conflicts.append(
            (
                "claimed_value",
                f"manifest {metric.value:g}, claimed {artifact.claimed_value:g}",
            )
        )
    if claimed_unit != metric.unit:
        conflicts.append(
            ("claimed_unit", f"manifest {metric.unit!r}, claimed {claimed_unit!r}")
        )
    if claimed_stat_method != metric.stat_method:
        conflicts.append(
            (
                "claimed_stat_method",
                f"manifest {metric.stat_method!r}, claimed {claimed_stat_method!r}",
            )
        )
    if conflicts:
        return (
            None,
            None,
            _artifact_conflict(
                asset.asset_id,
                metric.metric_key,
                conflicts,
                hint=(
                    "Call get_asset_fact for this asset and submit the draft's actual value, "
                    "unit and stat_method; do not overwrite a different unit or aggregation."
                ),
            ),
        )

    try:
        body = read_slot_body(root, card.slot_id)
    except OutlineError as exc:
        return (
            None,
            None,
            _fail("ERR_OUTLINE_INVALID", str(exc), "Check the outline and draft fences."),
        )
    if body.content_hash != card.content_hash:
        return (
            None,
            None,
            _fail(
                "ERR_STALE_CONTENT",
                "Card content_hash does not match the current fenced slot body.",
                "Read the current draft before submitting the card.",
            ),
        )

    excerpt = card.claim_text.replace("\r\n", "\n").replace("\r", "\n").strip()
    if excerpt not in visible_slot_text(body):
        conflicts.append(("claim_text", "the excerpt does not occur in the current visible slot"))
    else:
        for field, declared in (
            ("claimed_unit", claimed_unit),
            ("claimed_stat_method", claimed_stat_method),
        ):
            if not re.search(r"(?<![^\W\d])" + re.escape(declared) + r"(?!\w)", excerpt):
                conflicts.append((field, "the full field does not occur in the draft excerpt"))
    if conflicts:
        return (
            None,
            None,
            _artifact_conflict(
                asset_id,
                metric_key,
                conflicts,
                hint="Quote the claim and its unit and method from the text, table or caption.",
            ),
        )

    try:
        artifact_ref = ArtifactRef(
            asset_id=asset.asset_id,
            metric_key=metric.metric_key,
            manifest_value=metric.value,
            manifest_unit=metric.unit,
            manifest_stat_method=metric.stat_method,
            claimed_value=artifact.claimed_value,
            claimed_unit=claimed_unit,
            claimed_stat_method=claimed_stat_method,
            source_file=asset.source_file,
            verified=True,
        )
    except ValidationError as exc:
        return (
            None,
            None,
            _fail(
                "ERR_INVALID_CARD",
                f"Backend artifact comparison could not be recorded: {exc}",
                "Fix the manifest and card fields, then retry.",
            ),
        )
    return artifact_ref, locked.manifest_sha256, None


def _artifact_conflict(
    asset_id: str,
    metric_key: str,
    conflicts: list[tuple[str, str]],
    *,
    hint: str,
) -> CardIssuance:
    fields = tuple(field for field, _ in conflicts)
    details = "; ".join(f"{field}: {detail}" for field, detail in conflicts)
    return _fail(
        "ERR_ARTIFACT_VALUE_CONFLICT",
        f"Artifact claim for {asset_id!r}/{metric_key!r} conflicts on "
        f"{', '.join(fields)} ({details}).",
        hint,
        conflict_fields=fields,
    )


def _claim_declares_value(text: str, value: float) -> bool:
    target = Decimal(str(value))
    normalized = text.replace("\u2212", "-").replace("\u2013", "-")
    for match in _CLAIM_NUMBER_RE.finditer(normalized):
        token = match.group(0).replace(",", "")
        try:
            if Decimal(token) == target:
                return True
        except InvalidOperation:
            continue
    return False


def _artifact_values_match(claimed: Decimal, manifest: Decimal) -> bool:
    if manifest == _DECIMAL_ZERO:
        return claimed == _DECIMAL_ZERO
    return abs(claimed - manifest) <= abs(manifest) * ARTIFACT_RELATIVE_TOLERANCE


def _persist_card(
    connection: sqlite3.Connection,
    card: LiteratureEvidenceCardInput | ArtifactEvidenceCardInput | SynthesisEvidenceCardInput,
    *,
    quote_match: QuoteMatch | None,
    artifact_ref: ArtifactRef | None,
    synthesis_target: SynthesisTarget | None,
) -> tuple[UUID, UUID]:
    card_id = uuid4()
    created_at = datetime.now(UTC).isoformat(timespec="seconds")

    audit = connection.execute(
        "SELECT audit_id FROM slot_audits WHERE slot_id = ? AND content_hash = ?",
        (card.slot_id, card.content_hash),
    ).fetchone()
    if audit is None:
        audit_id = uuid4()
        connection.execute(
            "INSERT INTO slot_audits"
            "(audit_id, slot_id, content_hash, status, total_cards, green_count, "
            "yellow_count, red_count, orange_count, missing_citations_json, "
            "unauthorized_citations_json, failure_reasons_json) "
            "VALUES (?, ?, ?, 'in_progress', 0, 0, 0, 0, 0, '[]', '[]', '[]')",
            (str(audit_id), card.slot_id, card.content_hash),
        )
    else:
        audit_id = UUID(str(audit[0]))

    connection.execute(
        "INSERT INTO evidence_cards"
        "(card_id, audit_id, slot_id, content_hash, basis_type, status, "
        "error_category, claim_text, claim_judgment_json, quote_match_json, "
        "artifact_ref_json, synthesis_target_json, created_at) "
        "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        (
            str(card_id),
            str(audit_id),
            card.slot_id,
            card.content_hash,
            card.basis_type.value,
            card.status.value,
            card.error_category.value,
            card.claim_text,
            json.dumps(
                card.claim_judgment.model_dump(mode="json"),
                ensure_ascii=False,
            ),
            (
                json.dumps(quote_match.model_dump(mode="json"), ensure_ascii=False)
                if quote_match is not None
                else None
            ),
            (
                json.dumps(artifact_ref.model_dump(mode="json"), ensure_ascii=False)
                if artifact_ref is not None
                else None
            ),
            (
                json.dumps(synthesis_target.model_dump(mode="json"), ensure_ascii=False)
                if synthesis_target is not None
                else None
            ),
            created_at,
        ),
    )

    counts = {
        str(row[0]): int(row[1])
        for row in connection.execute(
            "SELECT status, count(*) FROM evidence_cards WHERE audit_id = ? "
            "GROUP BY status",
            (str(audit_id),),
        ).fetchall()
    }
    total = sum(counts.values())
    connection.execute(
        "UPDATE slot_audits SET status = 'in_progress', total_cards = ?, "
        "green_count = ?, yellow_count = ?, red_count = ?, orange_count = ?, "
        "finalized_at = NULL WHERE audit_id = ?",
        (
            total,
            counts.get("green", 0),
            counts.get("yellow", 0),
            counts.get("red", 0),
            counts.get("orange", 0),
            str(audit_id),
        ),
    )
    return card_id, audit_id


def normalize_with_offsets(raw: str) -> tuple[str, list[int], list[int]]:
    """Apply B1 normalisation while retaining a raw-text span for each character.

    ``starts[i]`` and ``ends[i]`` are the raw half-open span represented by
    normalized character ``i``.  The returned normalized text is byte-for-byte
    the same string as ``paperflow.engines.refs.normalize_text``.
    """

    chars: list[str] = []
    starts: list[int] = []
    ends: list[int] = []
    index = 0
    while index < len(raw):
        if raw[index] == "\r":
            next_index = index + 1
            if next_index < len(raw) and raw[next_index] == "\n":
                next_index += 1
            chars.append("\n")
            starts.append(index)
            ends.append(next_index)
            index = next_index
        else:
            chars.append(raw[index])
            starts.append(index)
            ends.append(index + 1)
            index += 1

    hyphenated_chars: list[str] = []
    hyphenated_starts: list[int] = []
    hyphenated_ends: list[int] = []
    index = 0
    while index < len(chars):
        if (
            index + 3 < len(chars)
            and _ascii_letter(chars[index])
            and chars[index + 1] == "-"
            and chars[index + 2] == "\n"
            and _ascii_letter(chars[index + 3])
        ):
            hyphenated_chars.extend((chars[index], chars[index + 3]))
            hyphenated_starts.extend((starts[index], starts[index + 3]))
            hyphenated_ends.extend((ends[index], ends[index + 3]))
            index += 4
        else:
            hyphenated_chars.append(chars[index])
            hyphenated_starts.append(starts[index])
            hyphenated_ends.append(ends[index])
            index += 1

    translation: dict[str, str] = {
        "\u3000": " ",
        "\u00a0": " ",
        "\u2212": "-",
        "\u2013": "-",
        "\u2018": "'",
        "\u2019": "'",
        "\u201c": '"',
        "\u201d": '"',
        "\uff05": "%",
    }
    translated = [translation.get(char, char) for char in hyphenated_chars]

    collapsed: list[str] = []
    collapsed_starts: list[int] = []
    collapsed_ends: list[int] = []
    index = 0
    while index < len(translated):
        if translated[index].isspace():
            run_start = index
            while index < len(translated) and translated[index].isspace():
                index += 1
            collapsed.append(" ")
            collapsed_starts.append(hyphenated_starts[run_start])
            collapsed_ends.append(hyphenated_ends[index - 1])
        else:
            collapsed.append(translated[index])
            collapsed_starts.append(hyphenated_starts[index])
            collapsed_ends.append(hyphenated_ends[index])
            index += 1

    percent_chars: list[str] = []
    percent_starts: list[int] = []
    percent_ends: list[int] = []
    index = 0
    while index < len(collapsed):
        if collapsed[index] == " " and index + 1 < len(collapsed) and collapsed[index + 1] == "%":
            index += 1
            continue
        percent_chars.append(collapsed[index])
        percent_starts.append(collapsed_starts[index])
        percent_ends.append(collapsed_ends[index])
        index += 1

    left = 0
    while left < len(percent_chars) and percent_chars[left].isspace():
        left += 1
    right = len(percent_chars)
    while right > left and percent_chars[right - 1].isspace():
        right -= 1
    return (
        "".join(percent_chars[left:right]),
        percent_starts[left:right],
        percent_ends[left:right],
    )


def _ascii_letter(char: str) -> bool:
    return ("A" <= char <= "Z") or ("a" <= char <= "z")


def _numeric_tokens(text: str) -> list[str]:
    return [_canonical_number(match.group(0)) for match in _NUMBER_RE.finditer(text)]


def _numbers_in_span(text: str, start: int, end: int) -> tuple[list[str], bool]:
    numbers: list[str] = []
    for match in _NUMBER_RE.finditer(text):
        if match.end() <= start or match.start() >= end:
            continue
        if match.start() < start or match.end() > end:
            return [], True
        numbers.append(_canonical_number(match.group(0)))
    return numbers, False


def _canonical_number(token: str) -> str:
    return token.replace(",", "")


def _soft_warnings(quote: str, matched: str) -> list[str]:
    warnings: list[str] = []
    quote_negation = len(_EN_NEGATION.findall(quote)) + len(_ZH_NEGATION.findall(quote))
    page_negation = len(_EN_NEGATION.findall(matched)) + len(_ZH_NEGATION.findall(matched))
    if quote_negation != page_negation:
        warnings.append("negation mismatch: quote and PDF window differ in polarity")

    quote_units = [match.group(0).lower() for match in _UNIT_RE.finditer(quote)]
    page_units = [match.group(0).lower() for match in _UNIT_RE.finditer(matched)]
    if quote_units != page_units:
        warnings.append(
            f"unit drift: quote={quote_units!r}, PDF window={page_units!r}"
        )
    return warnings


def _resolve_pdf_path(root: Path, stored: str) -> Path:
    if not stored:
        return root
    path = Path(stored)
    return path if path.is_absolute() else root / path


@contextmanager
def _open_workspace_db(root: Path) -> Iterator[sqlite3.Connection]:
    path = database_path(root)
    if not path.is_file():
        raise VerifierError(f"Workspace is not initialized: {root}. Run `pf init` first.")
    with closing(connect_database(path)) as connection:
        version = connection.execute(
            "SELECT value FROM system_meta WHERE key = 'schema_version'"
        ).fetchone()
        if version is None or version[0] != SCHEMA_VERSION:
            found = version[0] if version is not None else None
            raise VerifierError(
                f"Workspace schema version is {found!r}; expected {SCHEMA_VERSION!r}."
            )
        yield connection


def _fail(
    code: str,
    message: str,
    hint: str,
    *,
    conflict_fields: tuple[str, ...] = (),
) -> CardIssuance:
    return CardIssuance(
        ok=False,
        error_code=code,
        message=message,
        hint=hint,
        conflict_fields=conflict_fields,
    )


__all__ = [
    "MIN_QUOTE_SCORE",
    "CardIssuance",
    "VerifierError",
    "emit_evidence_card",
    "normalize_with_offsets",
]
