"""Outline and fenced-slot helpers shared by MCP and final audit.

The outline format intentionally stays small and explicit:

```yaml
version: 1
draft_file: draft_md/draft.md
slots:
  discussion_1:
    allowed_refs:
      - chen2022_scale
    topic_sentence: "..."
    closing_bridge: "..."
```

Slots may also be a list with an explicit ``id``.  A slot's body is the text
between exactly one matching HTML or LaTeX fence pair:

```text
<!-- SLOT_START: discussion_1 --> ... <!-- SLOT_END: discussion_1 -->
% SLOT_START: discussion_1 ... % SLOT_END: discussion_1
```
"""

from __future__ import annotations

import hashlib
import itertools
import json
import os
import re
import sqlite3
import tempfile
from collections.abc import Callable, Iterable
from contextlib import closing
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from uuid import uuid4

import yaml  # type: ignore[import-untyped]
from pydantic import ValidationError

from paperflow.core.db import (
    PaperFlowError,
    database_path,
    resolve_workspace,
)
from paperflow.core.models import OutlineBaseline, OutlineInput, SlotLanguage, WordExportBaseline

DEFAULT_OUTLINE_PATH = Path("prewrite") / "outline.yaml"
DEFAULT_DRAFT_PATH = Path("draft_md") / "draft.md"
DEFAULT_OUTLINE_BASELINE_PATH = Path(".paperflow") / "outline_baseline.json"
ENGLISH_WORD_LIMIT = 280
CHINESE_CHARACTER_LIMIT = 450


class OutlineError(PaperFlowError):
    """The outline or draft cannot provide a valid slot body."""


class OutlineCompileError(OutlineError):
    """A deterministic E1 compile check failed with a stable error code."""

    def __init__(
        self,
        code: str,
        message: str,
        hint: str = "",
        *,
        details: dict[str, object] | None = None,
    ) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.hint = hint
        self.details = details or {}

    def to_dict(self) -> dict[str, object]:
        payload: dict[str, object] = {
            "ok": False,
            "error_code": self.code,
            "message": self.message,
            "hint": self.hint,
        }
        if self.details:
            payload["details"] = self.details
        return payload


@dataclass(frozen=True)
class OutlineSlot:
    slot_id: str
    allowed_refs: tuple[str, ...]
    draft_file: Path
    topic_sentence: str = ""
    closing_bridge: str = ""
    language: SlotLanguage = SlotLanguage.ENGLISH
    word_budget: int | None = None


@dataclass(frozen=True)
class Outline:
    path: Path
    draft_file: Path
    slots: dict[str, OutlineSlot]


@dataclass(frozen=True)
class SlotBody:
    slot_id: str
    draft_file: Path
    body: str
    content_hash: str
    allowed_refs: tuple[str, ...]


@dataclass(frozen=True)
class SlotSpan:
    """Character offsets for one fenced slot in a normalized draft."""

    slot_id: str
    start_marker_start: int
    start_marker_end: int
    body_start: int
    body_end: int
    end_marker_start: int
    end_marker_end: int


@dataclass(frozen=True)
class CompiledSlot:
    """One validated slot produced by :func:`compile_outline`."""

    slot_id: str
    language: SlotLanguage
    unit: str
    count: int
    budget: int
    limit: int
    body: str
    content_hash: str
    allowed_refs: tuple[str, ...]
    citations: tuple[str, ...]
    signed_card_citations: tuple[str, ...]
    unauthorized_citations: tuple[str, ...]
    topic_sentence: str = ""
    closing_bridge: str = ""

    def to_dict(self) -> dict[str, object]:
        return {
            "slot_id": self.slot_id,
            "language": self.language.value,
            "unit": self.unit,
            "count": self.count,
            "budget": self.budget,
            "limit": self.limit,
            "content_hash": self.content_hash,
            "allowed_refs": list(self.allowed_refs),
            "citations": list(self.citations),
            "signed_card_citations": list(self.signed_card_citations),
            "unauthorized_citations": list(self.unauthorized_citations),
        }


@dataclass(frozen=True)
class CompiledOutline:
    """A successful E1 compilation of the whole outline and draft."""

    outline_path: Path
    draft_file: Path
    baseline_path: Path
    source_sha256: str
    protected_text_sha256: str
    slots: tuple[CompiledSlot, ...]

    @property
    def citation_keys(self) -> tuple[str, ...]:
        keys: set[str] = set()
        for slot in self.slots:
            keys.update(slot.citations)
        return tuple(sorted(keys))

    def to_dict(self) -> dict[str, object]:
        return {
            "ok": True,
            "outline_path": str(self.outline_path),
            "draft_file": str(self.draft_file),
            "baseline_path": str(self.baseline_path),
            "source_sha256": self.source_sha256,
            "protected_text_sha256": self.protected_text_sha256,
            "slot_count": len(self.slots),
            "citation_keys": list(self.citation_keys),
            "slots": [slot.to_dict() for slot in self.slots],
        }


@dataclass(frozen=True)
class _FenceMarker:
    style: str
    kind: str
    slot_id: str | None
    match: re.Match[str]


_FENCE = re.compile(
    r"(?m)^[ \t]*(?:<!--[ \t]*SLOT_(START|END)(?:[ \t]*:[ \t]*([^\n]+?))?[ \t]*-->"
    r"|%[ \t]*SLOT_(START|END)(?:[ \t]*:[ \t]*([^\n]+?))?)[ \t]*$"
)


def load_outline(
    workspace: str | Path | None = None,
    *,
    outline_path: str | Path | None = None,
) -> Outline:
    root = resolve_workspace(workspace)
    path = _workspace_path(root, outline_path or DEFAULT_OUTLINE_PATH)
    if not path.is_file():
        raise OutlineError(f"Outline not found: {path}")
    try:
        document = OutlineInput.model_validate(yaml.safe_load(path.read_text(encoding="utf-8")))
    except (OSError, UnicodeDecodeError, yaml.YAMLError, ValidationError) as exc:
        raise OutlineError(f"Could not read outline {path}: {exc}") from exc

    draft_file = _workspace_path(root, document.draft_file)
    entries = (
        document.slots.items()
        if isinstance(document.slots, dict)
        else ((None, value) for value in document.slots)
    )
    slots: dict[str, OutlineSlot] = {}
    for mapping_key, value in entries:
        slot_id = (value.id or value.slot_id or mapping_key or "").strip()
        if not slot_id:
            raise OutlineError("Each outline slot needs a non-empty id.")
        if slot_id in slots:
            raise OutlineError(f"Duplicate outline slot id: {slot_id}")
        slots[slot_id] = OutlineSlot(
            slot_id=slot_id,
            allowed_refs=tuple(ref.strip() for ref in value.allowed_refs if ref.strip()),
            draft_file=_workspace_path(root, value.draft_file or draft_file),
            topic_sentence=value.topic_sentence,
            closing_bridge=value.closing_bridge,
            language=value.language,
            word_budget=value.word_budget,
        )
    return Outline(path=path, draft_file=draft_file, slots=slots)


def read_slot_spans(text: str, outline: Outline) -> dict[str, SlotSpan]:
    """Return normalized character spans for every outline slot.

    The body offsets match :func:`read_slot_body`: the newline immediately after
    the start marker is excluded and the newline before the end marker is
    included.  Unknown explicit slot markers are rejected so Word export cannot
    silently hide orphan content.
    """

    normalized = text.replace("\r\n", "\n").replace("\r", "\n")
    scan_text = _mask_examples(normalized, keep_slot_fences=True)
    markers: list[_FenceMarker] = []
    for match in _FENCE.finditer(scan_text):
        html_kind, html_slot, tex_kind, tex_slot = match.groups()
        marker_slot = (html_slot or tex_slot or "").strip() or None
        markers.append(
            _FenceMarker(
                style="html" if html_kind else "latex",
                kind=html_kind or tex_kind,
                slot_id=marker_slot,
                match=match,
            )
        )

    unknown: set[str] = {
        marker.slot_id
        for marker in markers
        if marker.slot_id is not None and marker.slot_id not in outline.slots
    }
    if unknown:
        raise OutlineError(f"Unknown slot fence id(s): {', '.join(sorted(unknown))}")

    unnamed = [marker for marker in markers if marker.slot_id is None]
    if unnamed and (
        len(outline.slots) != 1 or len(unnamed) != len(markers)
    ):
        raise OutlineError("Unnamed slot fences require one slot and no named fences.")

    slots: dict[str, SlotSpan] = {}
    for slot_id in outline.slots:
        candidates = [marker for marker in markers if marker.slot_id == slot_id]
        if not candidates and len(outline.slots) == 1:
            candidates = [marker for marker in markers if marker.slot_id is None]
        starts = [marker for marker in candidates if marker.kind == "START"]
        ends = [marker for marker in candidates if marker.kind == "END"]
        if len(starts) != 1 or len(ends) != 1:
            raise OutlineError(
                f"Slot {slot_id} must have exactly one matching start/end fence pair "
                f"(found {len(starts)} start, {len(ends)} end)."
            )
        start = starts[0]
        end = ends[0]
        if start.style != end.style:
            raise OutlineError(f"Slot {slot_id} must use matching start/end fence styles.")
        body_start = start.match.end() + 1
        body_end = end.match.start()
        if body_start > body_end:
            raise OutlineError(f"Slot {slot_id} start fence must precede its end fence.")
        slots[slot_id] = SlotSpan(
            slot_id=slot_id,
            start_marker_start=start.match.start(),
            start_marker_end=start.match.end(),
            body_start=body_start,
            body_end=body_end,
            end_marker_start=end.match.start(),
            end_marker_end=end.match.end(),
        )

    ordered = sorted(slots.values(), key=lambda span: span.start_marker_start)
    for previous, current in itertools.pairwise(ordered):
        if current.start_marker_start < previous.end_marker_end:
            raise OutlineError(
                f"Slot fences overlap: {previous.slot_id!r} and {current.slot_id!r}."
            )
    return slots


def extract_protected_text(text: str, spans: Iterable[SlotSpan]) -> str:
    """Remove slot bodies while retaining fence lines and all surrounding text."""

    normalized = text.replace("\r\n", "\n").replace("\r", "\n")
    pieces: list[str] = []
    cursor = 0
    for span in sorted(spans, key=lambda item: item.body_start):
        if span.body_start < cursor:
            raise OutlineError(f"Slot spans overlap near {span.slot_id!r}.")
        pieces.append(normalized[cursor : span.body_start])
        cursor = span.body_end
    pieces.append(normalized[cursor:])
    return "".join(pieces)


def normalize_newlines(text: str) -> str:
    """Apply the shared CRLF/CR-to-LF rule without changing any other character."""

    return text.replace("\r\n", "\n").replace("\r", "\n")


def sha256_text(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def protected_text_sha256(text: str, spans: Iterable[SlotSpan]) -> str:
    """Hash protected text with the same rule used by the D1/D2 Word baseline."""

    return sha256_text(extract_protected_text(normalize_newlines(text), spans))


def slot_budget_limit(language: SlotLanguage) -> tuple[int, str]:
    """Return the hard ceiling and counting unit for a declared primary language."""

    if language is SlotLanguage.CHINESE:
        return CHINESE_CHARACTER_LIMIT, "characters"
    return ENGLISH_WORD_LIMIT, "words"


def count_slot_units(body: str, language: SlotLanguage) -> int:
    """Count only fenced body text using the slot's declared primary language.

    English uses whitespace-delimited words.  Chinese removes all whitespace and
    counts the remaining characters.  Mixed Chinese/English prose is deliberately
    counted with the declared primary language, not by detecting script per word.
    Locked topic/closing sentences live outside the fences and therefore never
    contribute to this number.
    """

    if language is SlotLanguage.CHINESE:
        return len("".join(body.split()))
    return len(body.split())


def read_slot_body(
    workspace: str | Path | None,
    slot_id: str,
    *,
    outline: Outline | None = None,
) -> SlotBody:
    root = resolve_workspace(workspace)
    current = outline or load_outline(root)
    slot = current.slots.get(slot_id)
    if slot is None:
        raise OutlineError(f"Slot not found in outline: {slot_id}")
    if not slot.draft_file.is_file():
        raise OutlineError(f"Draft file not found for {slot_id}: {slot.draft_file}")
    try:
        text = slot.draft_file.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as exc:
        raise OutlineError(f"Could not read draft {slot.draft_file}: {exc}") from exc
    text = text.replace("\r\n", "\n").replace("\r", "\n")

    markers: list[tuple[str, str, re.Match[str]]] = []
    scan_text = _mask_examples(text, keep_slot_fences=True)
    for match in _FENCE.finditer(scan_text):
        html_kind, html_slot, tex_kind, tex_slot = match.groups()
        marker_slot = html_slot or tex_slot
        if marker_slot is not None and marker_slot.strip() != slot_id:
            continue
        if marker_slot is None and len(current.slots) != 1:
            continue
        markers.append(("html" if html_kind else "latex", html_kind or tex_kind, match))
    if len(markers) != 2 or [kind for _, kind, _ in markers] != ["START", "END"]:
        raise OutlineError(f"Slot {slot_id} must have exactly one ordered start/end fence pair.")
    (start_style, _, start), (end_style, _, end) = markers
    if start_style != end_style:
        raise OutlineError(f"Slot {slot_id} must use matching start/end fence styles.")
    body = text[start.end() + 1 : end.start()]
    digest = hashlib.sha256(body.encode("utf-8")).hexdigest()
    return SlotBody(
        slot_id=slot_id,
        draft_file=slot.draft_file,
        body=body,
        content_hash=digest,
        allowed_refs=slot.allowed_refs,
    )


_CITATION = re.compile(r"(?<![\w\\])@(?:\{([^{}\s]+)\}|(\w(?:[\w:.#$%&+?<>~/!-]*\w)?))")
_LATEX_CITATION = re.compile(
    r"(?<!\\)\\(?:cite|citep|citet|citealp|citealt)\*?\s*(?:\[[^\]]*\]\s*)*\{([^}]+)\}"
)
_CODE_OR_COMMENT = re.compile(
    r"(?ms)^[ \t]*(?P<marker>`{3,}|~{3,})[^\n]*\n.*?"
    r"(?:^[ \t]*(?P=marker)[`~]*[ \t]*(?=\n|$)|\Z)"
    r"|(?<!`)(?P<ticks>`+)(?!`).*?(?<!`)(?P=ticks)(?!`)"
    r"|<!--.*?(?:-->|\Z)"
)


def visible_slot_text(body: SlotBody) -> str:
    """Mask draft examples and comments before grounding an evidence excerpt."""
    text = _mask_examples(body.body)
    latex = body.draft_file.suffix.lower() == ".tex"
    comment_pattern = r"(?m)(?<!\\)%[^\n]*" if latex else r"(?m)^[ \t]*%[^\n]*"
    return re.sub(comment_pattern, "", text)


def extract_citations(text: str, *, latex: bool = False) -> list[str]:
    """Extract Pandoc and LaTeX citation keys outside examples and comments."""
    return sorted({key for key, _ in citation_occurrences(text, latex=latex)})


def citation_occurrences(text: str, *, latex: bool = False) -> list[tuple[str, int]]:
    """Return each citation key with its one-based source line."""
    cleaned = _mask_examples(text)
    comment_pattern = r"(?m)(?<!\\)%[^\n]*" if latex else r"(?m)^[ \t]*%[^\n]*"
    cleaned = re.sub(comment_pattern, "", cleaned)
    matches = [
        (match[1] or match[2], cleaned.count("\n", 0, match.start()) + 1)
        for match in _CITATION.finditer(cleaned)
    ]
    for match in _LATEX_CITATION.finditer(cleaned):
        line = cleaned.count("\n", 0, match.start()) + 1
        matches.extend((key.strip(), line) for key in match[1].split(",") if key.strip())
    return matches


def unauthorized_citation_keys(
    body_keys: Iterable[str],
    card_keys: Iterable[str],
    allowed_refs: Iterable[str],
) -> list[str]:
    """Apply the B4/E1 exit rule: body keys plus signed-card keys minus whitelist."""

    return sorted((set(body_keys) | set(card_keys)) - set(allowed_refs))


def compile_outline(
    workspace: str | Path | None,
    *,
    outline_path: str | Path | None = None,
    baseline_path: str | Path | None = None,
    draft_text: str | None = None,
) -> CompiledOutline:
    """Compile and validate every fenced slot without modifying any file.

    When ``draft_text`` is supplied, it is treated as a candidate revision of
    ``outline.draft_file`` and validated against the same approved baseline.  The
    baseline remains bound to the on-disk draft path; nothing is written.

    Checks, in order: outline/fence structure, the human-approved protected-text
    baseline, configured budget ceilings, actual body budgets, and the B4 citation
    exit rule.  A baseline mismatch is always rejected; compile never refreshes it.
    """

    root = resolve_workspace(workspace)
    outline, draft_file, text, spans = _prepare_outline(
        root,
        outline_path,
        text_override=draft_text,
    )
    baseline_file, baseline = read_outline_baseline(root, baseline_path=baseline_path)
    relative_draft = _relative_path(root, draft_file)
    relative_outline = _relative_path(root, outline.path)
    approved_draft = (
        baseline.source_draft if isinstance(baseline, WordExportBaseline) else baseline.draft_file
    )
    if approved_draft != relative_draft or baseline.outline_path != relative_outline:
        raise OutlineCompileError(
            "ERR_OUTLINE_BASELINE_MISMATCH",
            f"Protected baseline belongs to {approved_draft!r} with {baseline.outline_path!r}, "
            f"not the current draft/outline pair.",
            "Approve a new protected baseline for the current outline draft.",
            details={
                "baseline_draft_file": approved_draft,
                "baseline_outline_path": baseline.outline_path,
                "current_outline_path": relative_outline,
                "current_draft_file": relative_draft,
            },
        )

    protected = extract_protected_text(text, spans.values())
    protected_hash = sha256_text(protected)
    if protected_hash != baseline.protected_text_sha256:
        raise OutlineCompileError(
            "ERR_PROTECTED_BASELINE_MISMATCH",
            "Text outside the slot fences no longer matches the approved protected baseline.",
            "Restore the protected text, or have a human explicitly refresh "
            "`pf outline baseline --force` after reviewing the change.",
            details={
                "baseline_path": str(baseline_file),
                "expected_protected_text_sha256": baseline.protected_text_sha256,
                "actual_protected_text_sha256": protected_hash,
            },
        )

    _check_locked_sentences(outline, text, spans)

    bodies = {
        span.slot_id: text[span.body_start : span.body_end]
        for span in spans.values()
    }
    pairs = {
        (slot_id, sha256_text(body))
        for slot_id, body in bodies.items()
    }
    card_keys = _signed_card_keys(root, pairs)
    latex = draft_file.suffix.lower() == ".tex"

    compiled: list[CompiledSlot] = []
    budget_config_errors: list[dict[str, object]] = []
    budget_exceeded_errors: list[dict[str, object]] = []
    unauthorized_by_slot: dict[str, list[str]] = {}
    for span in sorted(spans.values(), key=lambda item: item.body_start):
        slot = outline.slots[span.slot_id]
        body = bodies[span.slot_id]
        if not body.strip():
            raise OutlineCompileError(
                "ERR_SLOT_EMPTY",
                f"Slot {slot.slot_id!r} has an empty fenced body.",
                "Put at least one paragraph between the slot fences.",
                details={"slot_id": slot.slot_id},
            )

        limit, unit = slot_budget_limit(slot.language)
        budget = slot.word_budget if slot.word_budget is not None else limit
        count = count_slot_units(body, slot.language)
        if budget > limit:
            budget_config_errors.append(
                {
                    "slot_id": slot.slot_id,
                    "language": slot.language.value,
                    "configured_budget": budget,
                    "limit": limit,
                    "unit": unit,
                }
            )
        elif count > budget:
            budget_exceeded_errors.append(
                {
                    "slot_id": slot.slot_id,
                    "language": slot.language.value,
                    "count": count,
                    "budget": budget,
                    "limit": limit,
                    "unit": unit,
                }
            )

        citations = tuple(extract_citations(body, latex=latex))
        signed = tuple(sorted(card_keys.get((slot.slot_id, sha256_text(body)), set())))
        unauthorized = tuple(
            unauthorized_citation_keys(citations, signed, slot.allowed_refs)
        )
        if unauthorized:
            unauthorized_by_slot[slot.slot_id] = list(unauthorized)
        compiled.append(
            CompiledSlot(
                slot_id=slot.slot_id,
                language=slot.language,
                unit=unit,
                count=count,
                budget=budget,
                limit=limit,
                body=body,
                content_hash=sha256_text(body),
                allowed_refs=slot.allowed_refs,
                citations=citations,
                signed_card_citations=signed,
                unauthorized_citations=unauthorized,
                topic_sentence=slot.topic_sentence,
                closing_bridge=slot.closing_bridge,
            )
        )

    if budget_config_errors:
        first = budget_config_errors[0]
        raise OutlineCompileError(
            "ERR_SLOT_BUDGET_CONFIG",
            f"Slot {first['slot_id']!r} configures word_budget={first['configured_budget']} "
            f"above the {first['language']} limit of {first['limit']} {first['unit']}.",
            "Lower word_budget or omit it to use the language hard limit.",
            details={"slots": budget_config_errors},
        )
    if budget_exceeded_errors:
        first = budget_exceeded_errors[0]
        raise OutlineCompileError(
            "ERR_SLOT_BUDGET_EXCEEDED",
            f"Slot {first['slot_id']!r} has {first['count']} {first['unit']}; "
            f"budget is {first['budget']}.",
            "Shorten the fenced body. Locked topic/closing sentences are not counted.",
            details={"slots": budget_exceeded_errors},
        )
    if unauthorized_by_slot:
        all_unauthorized = sorted(
            {key for keys in unauthorized_by_slot.values() for key in keys}
        )
        detail = "; ".join(
            f"{slot_id}: {', '.join(keys)}"
            for slot_id, keys in sorted(unauthorized_by_slot.items())
        )
        raise OutlineCompileError(
            "ERR_REF_NOT_WHITELISTED",
            f"Citations outside the slot whitelist: {detail}.",
            "Remove the unauthorized keys or add them to allowed_refs after human approval.",
            details={
                "unauthorized_citations": all_unauthorized,
                "slots": unauthorized_by_slot,
            },
        )

    return CompiledOutline(
        outline_path=outline.path,
        draft_file=draft_file,
        baseline_path=baseline_file,
        source_sha256=sha256_text(text),
        protected_text_sha256=protected_hash,
        slots=tuple(compiled),
    )


def read_outline_baseline(
    workspace: str | Path | None,
    *,
    baseline_path: str | Path | None = None,
) -> tuple[Path, OutlineBaseline | WordExportBaseline]:
    """Load the approved protected baseline; never create or refresh it."""

    root = resolve_workspace(workspace)
    try:
        path = _workspace_path(root, baseline_path or DEFAULT_OUTLINE_BASELINE_PATH)
    except OutlineError as exc:
        raise OutlineCompileError(
            "ERR_OUTLINE_BASELINE_PATH",
            str(exc),
            "Use a baseline JSON path inside the workspace.",
        ) from exc
    if not path.is_file():
        raise OutlineCompileError(
            "ERR_OUTLINE_BASELINE_MISSING",
            f"Protected baseline not found: {path}",
            "Run `pf outline baseline --workspace <path>` once a human has "
            "approved the text outside the slot fences.",
            details={"baseline_path": str(path)},
        )
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
        if isinstance(payload, dict) and "source_draft" in payload:
            return path, WordExportBaseline.model_validate(payload)
        return path, OutlineBaseline.model_validate(payload)
    except (OSError, UnicodeDecodeError, ValueError) as exc:
        raise OutlineCompileError(
            "ERR_OUTLINE_BASELINE_INVALID",
            f"Could not read protected baseline {path}: {exc}",
            "Restore the baseline or approve a fresh one explicitly.",
            details={"baseline_path": str(path)},
        ) from exc


def preview_outline_protection(workspace: Path) -> tuple[Path, str, str]:
    """Return the E1 draft path, normalized protected text and its hash."""
    _, draft_file, text, spans = _prepare_outline(workspace, None)
    protected = extract_protected_text(text, spans.values())
    return draft_file, protected, sha256_text(protected)


def write_outline_baseline(
    workspace: str | Path | None,
    *,
    outline_path: str | Path | None = None,
    baseline_path: str | Path | None = None,
    force: bool = False,
    expected_protected_text_sha256: str | None = None,
    expected_draft_file: str | None = None,
) -> tuple[Path, OutlineBaseline]:
    """Explicitly approve the current protected text and write its baseline.

    Web approvals supply the hash presented to the user. Validation uses the
    same snapshot that supplies the stored hash, and rechecks before replacement.
    """

    root = resolve_workspace(workspace)
    def checked_snapshot() -> tuple[Outline, Path, str, dict[str, SlotSpan], str]:
        try:
            outline, draft_file, text, spans = _prepare_outline(root, outline_path)
        except OutlineCompileError as exc:
            if expected_protected_text_sha256 is None:
                raise
            raise OutlineCompileError(
                "ERR_BASELINE_PREVIEW_STALE",
                "The protected text can no longer be verified.",
                "修复当前草稿或 outline 后重新预览保护区。",
                details=exc.to_dict(),
            ) from exc
        if expected_draft_file is not None and str(draft_file) != expected_draft_file:
            raise OutlineCompileError(
                "ERR_BASELINE_PREVIEW_STALE",
                "The outline now selects a different draft than the one previewed.",
                "请重新预览当前草稿的保护区。",
            )
        actual_hash = protected_text_sha256(text, spans.values())
        if (
            expected_protected_text_sha256 is not None
            and actual_hash != expected_protected_text_sha256
        ):
            raise OutlineCompileError(
                "ERR_BASELINE_PREVIEW_STALE",
                "The protected text has changed since the preview.",
                "请重新预览保护区并输入确认词。",
                details={
                    "expected_protected_text_sha256": expected_protected_text_sha256,
                    "actual_protected_text_sha256": actual_hash,
                },
            )
        return outline, draft_file, text, spans, actual_hash

    outline, draft_file, text, spans, protected_hash = checked_snapshot()
    _check_locked_sentences(outline, text, spans)
    try:
        target = _workspace_path(root, baseline_path or DEFAULT_OUTLINE_BASELINE_PATH)
    except OutlineError as exc:
        raise OutlineCompileError(
            "ERR_OUTLINE_BASELINE_PATH",
            str(exc),
            "Use a baseline JSON path inside the workspace.",
        ) from exc
    if target.suffix.lower() != ".json":
        raise OutlineCompileError(
            "ERR_OUTLINE_BASELINE_PATH",
            f"Baseline must be a .json file: {target}",
            "Use .paperflow/outline_baseline.json or another .json path.",
        )
    if target in {outline.path, draft_file}:
        raise OutlineCompileError(
            "ERR_OUTLINE_BASELINE_PATH",
            "The baseline must not overwrite the outline or draft.",
            "Choose a separate path under .paperflow/.",
        )
    if (
        expected_protected_text_sha256 is not None
        and target != root / DEFAULT_OUTLINE_BASELINE_PATH
    ):
        raise OutlineCompileError(
            "ERR_OUTLINE_BASELINE_PATH",
            "Web approval requires the standard baseline path without redirects.",
            "Restore .paperflow/outline_baseline.json to its standard path.",
        )
    if target.exists() and not force:
        raise OutlineCompileError(
            "ERR_OUTLINE_BASELINE_EXISTS",
            f"Protected baseline already exists: {target}",
            "Review the protected change, then pass --force to refresh it explicitly.",
            details={"baseline_path": str(target)},
        )

    model = OutlineBaseline(
        baseline_id=uuid4(),
        draft_file=_relative_path(root, draft_file),
        source_sha256=sha256_text(text),
        outline_path=_relative_path(root, outline.path),
        protected_text_sha256=protected_hash,
        approved_at=datetime.now(UTC),
    )
    payload = json.dumps(
        model.model_dump(mode="json"),
        ensure_ascii=False,
        indent=2,
    ) + "\n"
    def recheck_before_replace() -> None:
        current_outline, current_draft, current_text, current_spans, _ = checked_snapshot()
        if current_outline.path != outline.path or current_draft != draft_file:
            raise OutlineCompileError(
                "ERR_BASELINE_PREVIEW_STALE",
                "The outline or draft path changed during approval.",
                "请重新预览保护区并输入确认词。",
            )
        _check_locked_sentences(current_outline, current_text, current_spans)

    _atomic_write_text(
        target,
        payload,
        force=force,
        before_replace=recheck_before_replace if expected_protected_text_sha256 else None,
    )
    return target, model


def _prepare_outline(
    root: Path,
    outline_path: str | Path | None,
    *,
    text_override: str | None = None,
) -> tuple[Outline, Path, str, dict[str, SlotSpan]]:
    try:
        outline = load_outline(root, outline_path=outline_path)
    except OutlineError as exc:
        raise OutlineCompileError(
            "ERR_OUTLINE_INVALID",
            str(exc),
            "Fix prewrite/outline.yaml and retry.",
        ) from exc

    draft_file = outline.draft_file
    if not draft_file.is_file():
        raise OutlineCompileError(
            "ERR_OUTLINE_DRAFT_NOT_FOUND",
            f"Draft file not found: {draft_file}",
            "Restore the outline draft_file or create the Markdown draft.",
            details={"draft_file": str(draft_file)},
        )
    multiple = sorted(
        {
            str(slot.draft_file)
            for slot in outline.slots.values()
            if slot.draft_file != draft_file
        }
    )
    if multiple:
        raise OutlineCompileError(
            "ERR_OUTLINE_MULTIPLE_DRAFTS",
            "E1 compiles one outline draft at a time; slot draft_file overrides differ: "
            + ", ".join(multiple),
            "Use the top-level draft_file for every slot in this outline.",
            details={"draft_file": str(draft_file), "other_drafts": multiple},
        )
    try:
        text = (
            draft_file.read_text(encoding="utf-8")
            if text_override is None
            else text_override
        )
    except (OSError, UnicodeDecodeError) as exc:
        raise OutlineCompileError(
            "ERR_OUTLINE_DRAFT_NOT_FOUND",
            f"Could not read draft {draft_file}: {exc}",
            "Save the draft as UTF-8 and retry.",
            details={"draft_file": str(draft_file)},
        ) from exc
    text = normalize_newlines(text)
    try:
        spans = read_slot_spans(text, outline)
    except OutlineError as exc:
        raise OutlineCompileError(
            "ERR_SLOT_FENCE",
            str(exc),
            "Use exactly one ordered HTML or LaTeX fence pair for every outline slot.",
        ) from exc
    missing = sorted(set(outline.slots) - set(spans))
    if missing:
        raise OutlineCompileError(
            "ERR_SLOT_FENCE",
            "Draft is missing slot fences for: " + ", ".join(missing),
            "Add exactly one matching fence pair for every outline slot.",
            details={"missing_slots": missing},
        )
    return outline, draft_file, text, spans


def _check_locked_sentences(outline: Outline, text: str, spans: dict[str, SlotSpan]) -> None:
    ordered = sorted(spans.values(), key=lambda span: span.body_start)
    for index, span in enumerate(ordered):
        slot = outline.slots[span.slot_id]
        previous_end = ordered[index - 1].end_marker_end if index else 0
        next_start = (
            ordered[index + 1].start_marker_start if index + 1 < len(ordered) else len(text)
        )
        for field, sentence, region in (
            ("topic_sentence", slot.topic_sentence, text[previous_end:span.start_marker_start]),
            ("closing_bridge", slot.closing_bridge, text[span.end_marker_end:next_start]),
        ):
            if sentence and normalize_newlines(sentence) not in region:
                raise OutlineCompileError(
                    "ERR_SLOT_LOCKED_SENTENCE",
                    f"Slot {slot.slot_id!r} is missing its locked {field} outside the fence.",
                    "Restore the outline sentence on the corresponding side of the slot fence.",
                    details={"slot_id": slot.slot_id, "field": field},
                )


def _signed_card_keys(
    root: Path,
    pairs: set[tuple[str, str]],
) -> dict[tuple[str, str], set[str]]:
    path = database_path(root)
    if not path.is_file() or not pairs:
        return {}
    keys: dict[tuple[str, str], set[str]] = {}
    try:
        with closing(sqlite3.connect(f"{path.as_uri()}?mode=ro", uri=True)) as connection:
            connection.execute("BEGIN")
            for pair in pairs:
                rows = connection.execute(
                    "SELECT quote_match_json FROM evidence_cards "
                    "WHERE basis_type = 'literature' AND slot_id = ? AND content_hash = ?",
                    pair,
                )
                for (raw,) in rows:
                    try:
                        payload = json.loads(raw or "{}")
                    except (TypeError, ValueError):
                        continue
                    cite_key = payload.get("cite_key") if isinstance(payload, dict) else None
                    if isinstance(cite_key, str) and cite_key.strip():
                        keys.setdefault(pair, set()).add(cite_key.strip())
    except sqlite3.Error as exc:
        raise OutlineCompileError(
            "ERR_OUTLINE_DB",
            f"Could not read signed evidence cards: {exc}",
            "Run `pf init` and `pf doctor`, then retry.",
        ) from exc
    return keys


def _relative_path(root: Path, path: Path) -> str:
    return path.relative_to(root).as_posix()


def _atomic_write_text(
    path: Path,
    content: str,
    *,
    force: bool,
    before_replace: Callable[[], None] | None = None,
) -> None:
    descriptor: int | None = None
    temporary: Path | None = None
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        descriptor, name = tempfile.mkstemp(
            prefix=".pf-outline-",
            suffix=".tmp",
            dir=path.parent,
        )
        temporary = Path(name)
        with os.fdopen(descriptor, "w", encoding="utf-8", newline="\n") as handle:
            descriptor = None
            handle.write(content)
            handle.flush()
            os.fsync(handle.fileno())
        try:
            if before_replace is not None:
                before_replace()
            if force:
                temporary.replace(path)
            elif os.name == "nt":
                temporary.rename(path)
            else:
                os.link(temporary, path)
        except FileExistsError as exc:
            raise OutlineCompileError(
                "ERR_OUTLINE_BASELINE_EXISTS",
                f"Protected baseline already exists: {path}",
                "Review the protected change, then pass --force to refresh it explicitly.",
                details={"baseline_path": str(path)},
            ) from exc
    except OSError as exc:
        raise OutlineCompileError(
            "ERR_OUTLINE_BASELINE_WRITE",
            f"Could not write protected baseline {path}: {exc}",
            "Check folder permissions and retry.",
            details={"baseline_path": str(path)},
        ) from exc
    finally:
        if descriptor is not None:
            os.close(descriptor)
        if temporary is not None:
            temporary.unlink(missing_ok=True)


def _mask_examples(text: str, *, keep_slot_fences: bool = False) -> str:
    def mask(match: re.Match[str]) -> str:
        value = match[0]
        if keep_slot_fences and re.fullmatch(
            r"<!--[ \t]*SLOT_(?:START|END)(?:[ \t]*:[^\n]+)?[ \t]*-->", value
        ):
            return value
        return "".join("\n" if char == "\n" else " " for char in value)

    return _CODE_OR_COMMENT.sub(mask, text)


def _workspace_path(root: Path, value: str | Path) -> Path:
    try:
        target = (root / Path(value).expanduser()).resolve()
        target.relative_to(root)
    except (OSError, ValueError, RuntimeError) as exc:
        raise OutlineError(f"Invalid path within the workspace: {value}") from exc
    return target


__all__ = [
    "CHINESE_CHARACTER_LIMIT",
    "DEFAULT_DRAFT_PATH",
    "DEFAULT_OUTLINE_BASELINE_PATH",
    "DEFAULT_OUTLINE_PATH",
    "ENGLISH_WORD_LIMIT",
    "CompiledOutline",
    "CompiledSlot",
    "Outline",
    "OutlineCompileError",
    "OutlineError",
    "OutlineSlot",
    "SlotBody",
    "SlotSpan",
    "compile_outline",
    "count_slot_units",
    "extract_citations",
    "extract_protected_text",
    "load_outline",
    "normalize_newlines",
    "protected_text_sha256",
    "read_outline_baseline",
    "read_slot_body",
    "read_slot_spans",
    "sha256_text",
    "slot_budget_limit",
    "unauthorized_citation_keys",
    "visible_slot_text",
    "write_outline_baseline",
]
