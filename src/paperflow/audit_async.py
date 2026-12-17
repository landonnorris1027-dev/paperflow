"""Non-blocking asynchronous verification engine for PaperFlow v2.0 (Milestone 3).

Provides:
- Claim-bound, relation- and order-sensitive ``fact_fingerprint`` computation;
- Deterministic citation matching against imported PDF pages with 150 DPI
  pre-rendering and CropBox/rotation-aware normalized highlight boxes;
- Locked experimental asset metric checks and synthesis risk heuristics;
- Non-blocking debounced (2s) background verification with workspace version
  barrier synchronization and stale-result discard;
- Safe re-anchoring after non-factual punctuation/filler edits and automatic
  invalidation when evidence versions change.
"""

# ruff: noqa: RUF001

from __future__ import annotations

import hashlib
import json
import logging
import re
import sqlite3
import threading
import unicodedata
from collections.abc import Callable, Iterator, Mapping, Sequence
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing, contextmanager, suppress
from dataclasses import dataclass, replace
from datetime import UTC, datetime
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any, Literal
from urllib.parse import quote
from uuid import uuid4

import pymupdf
from rapidfuzz import fuzz

from paperflow.core.db import PaperFlowError, connect_database, database_path, resolve_workspace
from paperflow.core.db_migrate import database_maintenance_pending, ensure_v2_m3_schema
from paperflow.core.events import WorkspaceEventBus
from paperflow.core.models import (
    AgentRunnerKind,
    AgentSkill,
    AgentTask,
    AgentTaskScope,
    AgentTaskStatus,
    AuditAnnotation,
    AuditAnnotationKind,
    AuditAnnotationStatus,
    AuditCounts,
    AuditMetricCoverage,
    AuditSkippedMetricItem,
    DocumentSection,
    MetricsManifestV2,
    MetricVerificationDetail,
    PdfHighlightBox,
    ResultsManifest,
    SynthesisRiskDetail,
    SynthesisRiskType,
    TaskErrorDetail,
    WorktreeStatus,
)
from paperflow.drafting import (
    DocumentError,
    DocumentState,
    load_document,
    normalize_lf,
    workspace_publish_lock,
)
from paperflow.engines.assets import AssetError, load_locked_manifest
from paperflow.engines.refs import normalize_text, render_ref_page
from paperflow.engines.verifier import (
    _CLAIM_NUMBER_RE,
    _EN_NEGATION,
    _NUMBER_RE,
    _UNIT_RE,
    _ZH_NEGATION,
    ARTIFACT_RELATIVE_TOLERANCE,
    MIN_QUOTE_SCORE,
    _numbers_in_span,
    _numeric_tokens,
    normalize_with_offsets,
)
from paperflow.metrics import compute_table_readiness
from paperflow.worktree import WorktreeError, get_worktree_task, read_worktree_base_file

DEFAULT_AUDIT_DEBOUNCE_SECONDS = 2.0
_logger = logging.getLogger(__name__)
_CANDIDATE_PATH_PREFIX = ".paperflow/worktrees/"
_FACT_FINGERPRINT_VERSION = 2

_ANCHOR_LINE_RE = re.compile(r"^\s*<!--\s*pf:sec=([A-Za-z0-9_.:-]+)\s*-->\s*$")
_HEADING_RE = re.compile(r"^(#{1,6})\s+(.+?)\s*$")
_FENCE_RE = re.compile(r"^\s*(```|~~~)")
_CITE_GROUP_RE = re.compile(r"\[([^\[\]]*@[A-Za-z0-9_.:#$%&+?<>~/!{-]+[^\[\]]*)\]")
_CITE_KEY_RE = re.compile(
    r"(?<![A-Za-z0-9_\\])@(?:\{([^{}\s]+)\}|([A-Za-z0-9_](?:[A-Za-z0-9_.:#$%&+?<>~/!-]*[A-Za-z0-9_])?))"
)
_CITATION_SPAN_RE = re.compile(_CITE_GROUP_RE.pattern + "|" + _CITE_KEY_RE.pattern)
_PDF_SENTENCE_BOUNDARY = (
    r"(?<!\be\.g)(?<!\bi\.e)(?<!\bFig)(?<!\bTable)(?<!\bEq)(?<!\bDr)(?<!\bProf)"
    r"\.(?=\s|$)|[。!?！？]"
)
_PDF_SENTENCE_RE = re.compile(_PDF_SENTENCE_BOUNDARY)
_SENTENCE_SPLIT_RE = re.compile(
    _PDF_SENTENCE_BOUNDARY + r"|[；;]|(?:\s+\b(?:but|whereas|while)\b\s+)|(?:而|但是)"
)
_LEADIN_RE = re.compile(
    r"\b(?:we\s+(?:observe|show|demonstrate|find|note|report)\s+(?:that\s+)?|"
    r"our\s+results\s+(?:show|demonstrate)\s+(?:that\s+)?|"
    r"it\s+is\s+(?:shown|observed|noted)\s+(?:that\s+)?|"
    r"(?:this|these)\s+(?:results?|findings?)\s+(?:show|demonstrate)\s+(?:that\s+)?|"
    r"(?:demonstrates?|shows?)\s+that\b|"
    r"(?-i:the|The|an?|An))\b|"
    r"(?:结果表明|研究表明|实验表明|数据显示|表明|显示|观察到|可见|了|的)",
    re.IGNORECASE,
)
_CLAIM_LEADIN_PREFIX_RE = re.compile(
    r"^(?:(?:we|authors|prior\s+work)\s+(?:observe|show|demonstrate|find|note|report)\s+that|"
    r"(?:our|their|these)\s+(?:results|findings)\s+(?:show|demonstrate|indicate|suggest)\s+that|"
    r"it\s+(?:is|has\s+been)\s+(?:shown|observed|noted)\s+that)\s+",
    re.IGNORECASE,
)
_RELATION_MAP: dict[str, str] = {
    "outperform": "outperform",
    "outperforms": "outperform",
    "outperformed": "outperform",
    "exceed": "exceed",
    "exceeds": "exceed",
    "exceeded": "exceed",
    "beat": "beat",
    "beats": "beat",
    "surpass": "surpass",
    "surpasses": "surpass",
    "improve": "improve",
    "improves": "improve",
    "improved": "improve",
    "increase": "increase",
    "increases": "increase",
    "increased": "increase",
    "decrease": "decrease",
    "decreases": "decrease",
    "decreased": "decrease",
    "reduce": "reduce",
    "reduces": "reduce",
    "reduced": "reduce",
    "cause": "cause",
    "causes": "cause",
    "caused": "cause",
    "induce": "induce",
    "induces": "induce",
    "induced": "induce",
    "lead": "lead_to",
    "leads": "lead_to",
    "correlate": "correlate",
    "correlates": "correlate",
    "correlated": "correlate",
    "associate": "associate",
    "associated": "associate",
    "differ": "differ",
    "differs": "differ",
    "equal": "equal",
    "equals": "equal",
    "achieve": "achieve",
    "achieves": "achieve",
    "achieved": "achieve",
    "reach": "reach",
    "reaches": "reach",
    "reached": "reach",
    "优于": "outperform",
    "高于": "exceed",
    "低于": "below",
    "超过": "exceed",
    "提高": "improve",
    "提升": "improve",
    "降低": "reduce",
    "下降": "decrease",
    "增加": "increase",
    "减少": "reduce",
    "导致": "cause",
    "引起": "cause",
    "相关": "correlate",
    "等于": "equal",
    "达到": "achieve",
}
_QUALIFIERS = frozenset(
    {
        "may",
        "might",
        "could",
        "would",
        "can",
        "must",
        "should",
        "partially",
        "all",
        "every",
        "only",
        "some",
        "most",
        "many",
        "few",
        "significantly",
        "marginally",
        "slightly",
        "substantially",
        "if",
        "when",
        "unless",
        "although",
        "though",
        "可能",
        "也许",
        "或许",
        "必须",
        "应当",
        "部分",
        "全部",
        "所有",
        "仅",
        "只",
        "显著",
        "略微",
        "如果",
        "若",
        "当",
        "除非",
    }
)
_TOKEN_SCAN_RE = re.compile(
    r">=|<=|!=|≈|>|<|=|±|"
    + _NUMBER_RE.pattern +
    r"(?:\s*(?i:%|‰|‱|٪|°C|°F|ms|s|min|h|hr|kg|g|mg|ug|µg|mm|cm|km|m|"
    r"kpa|mpa|pa|ml|l|ppm|ppb)"
    r"(?![A-Za-z]))?|"
    r"[^\W\d_]\w*(?:-[^\W_]\w*)*|[^\w\s]"
)
_OVERCLAIM_RE = re.compile(
    r"\b(?:proves?|proving|always|never|universally|completely|guarantees?)\b|"
    r"(?:证明了|绝对|完全消除|必然导致|总是)",
    re.IGNORECASE,
)
_METRIC_NON_EQUALITY_RE = re.compile(
    r"[<>≤≥≠≈±~]|\b(?:at least|at most|approximately|roughly|more than|less than|"
    r"no more than|no less than|about|up to|or more|or less|between)\b|"
    r"(?:至少|至多|不低于|不高于|高于|低于|大约|约为|左右|介于)",
    re.IGNORECASE,
)
_METRIC_QUALIFIER_RE = re.compile(
    r"\b(?:" + "|".join(sorted(token for token in _QUALIFIERS if token.isascii()))
    + r"|possible|assumed|provided that|in case of|subject to|depends? on)\b|"
    + "|".join(sorted(token for token in _QUALIFIERS if not token.isascii())),
    re.IGNORECASE,
)


class AuditAsyncError(PaperFlowError):
    """Structured error for M3 async audit operations."""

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


@dataclass(frozen=True)
class _DocumentBlock:
    block_id: str
    section_id: str | None
    text: str


@dataclass(frozen=True)
class _ClaimUnit:
    block_id: str
    section_id: str | None
    claim_key: str
    target_text: str
    context_before: str
    context_after: str
    char_start: int
    char_end: int
    fact_fingerprint: str
    cite_keys: tuple[str, ...]


def _now_iso() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds").replace("+00:00", "Z")


@contextmanager
def annotation_bookkeeping() -> Iterator[None]:
    """Isolate annotation maintenance from already-published manuscript changes."""
    try:
        yield
    except Exception:
        _logger.exception("Could not update annotations after publishing a workspace change")


def _extract_cite_keys(text: str) -> tuple[str, ...]:
    keys: list[str] = []
    seen: set[str] = set()
    for match in _CITE_KEY_RE.finditer(text):
        key = match.group(1) or match.group(2)
        if key and key not in seen:
            seen.add(key)
            keys.append(key)
    return tuple(keys)


def _strip_citations(text: str) -> str:
    cleaned = _CITE_GROUP_RE.sub(" ", text)
    cleaned = _CITE_KEY_RE.sub(" ", cleaned)
    return re.sub(r"\s+", " ", cleaned).strip()


def _normalize_number_unit(token: str) -> str | None:
    normalized = token.replace("\u2212", "-").replace("\u2013", "-").replace("\uff05", "%")
    match = _NUMBER_RE.match(normalized)
    if not match:
        return None
    num = match[0].replace(",", "").lower()
    unit = normalized[match.end() :].strip()
    return f"{num}{unit}" if unit else num


def _claim_boundaries(text: str) -> list[re.Match[str]]:
    # Mask citation groups without changing offsets. Their semicolons separate
    # sources for the same claim, not clauses in the manuscript.
    prose = _CITE_GROUP_RE.sub(lambda match: " " * len(match[0]), text)
    return list(_SENTENCE_SPLIT_RE.finditer(prose))


def compute_fact_fingerprint(claim_text: str) -> str:
    """Compute a claim-bound, relation- and order-sensitive SHA-256 fingerprint.

    Pure punctuation and rhetorical lead-in polishing preserves the fingerprint;
    swapping entity/number bindings (``A 10%, B 20%`` vs ``B 10%, A 20%``),
    reversing direction (``A outperforms B`` vs ``B outperforms A``), changing
    relations (``causes`` vs ``correlates`` or ``>`` vs ``<``), adding hedges
    (``causes`` vs ``may cause``), or flipping polarity changes the fingerprint.
    """

    normalized = (
        unicodedata.normalize("NFC", normalize_lf(claim_text))
        .replace("\u2212", "-")
        .replace("\u2013", "-")
        .replace("\uff05", "%")
        .replace("≥", ">=")
        .replace("≤", "<=")
        .replace("≠", "!=")
    )
    boundaries = _claim_boundaries(normalized)
    starts = [0, *(match.end() for match in boundaries)]
    ends = [*(match.start() for match in boundaries), len(normalized)]
    clauses = [
        normalized[start:end].strip()
        for start, end in zip(starts, ends, strict=True)
        if normalized[start:end].strip()
    ]

    bound_claims: list[dict[str, Any]] = []
    for clause in clauses:
        cite_keys = list(_extract_cite_keys(clause))
        citations = list(_CITATION_SPAN_RE.finditer(clause))
        clause_no_cites = _CITATION_SPAN_RE.sub(lambda match: " " * len(match[0]), clause)
        stripped = _LEADIN_RE.sub(lambda match: " " * len(match[0]), clause_no_cites)
        polarity = (
            "neg"
            if (_EN_NEGATION.search(clause_no_cites) or _ZH_NEGATION.search(clause_no_cites))
            else "pos"
        )
        ordered_entities: list[str] = []
        relation_tokens: list[str] = []
        qualifiers: list[str] = []
        numbers_with_units: list[str] = []
        positioned_tokens = [
            (citation.start(), f"cite:{key}")
            for citation in citations for key in _extract_cite_keys(citation[0])
        ]
        for citation in citations:
            locator = _CITE_KEY_RE.sub(" ", citation[0])
            locator_tokens = re.findall(r"[\w-]+", locator.casefold())
            if locator_tokens:
                positioned_tokens.append(
                    (citation.start(), "cite-location:" + " ".join(locator_tokens))
                )

        for tok_match in _TOKEN_SCAN_RE.finditer(stripped):
            raw_tok = tok_match.group(0).strip()
            if not raw_tok:
                continue
            if (
                raw_tok in {">=", "<=", "!=", "-", "/", "^", "%", "‰", "‱", "٪", "٫", "٬"}
                or (len(raw_tok) == 1 and unicodedata.category(raw_tok).startswith("S"))
            ):
                relation_tokens.append(raw_tok)
                positioned_tokens.append((tok_match.start(), f"rel:{raw_tok}"))
                continue
            num_unit = _normalize_number_unit(raw_tok)
            if num_unit is not None and _NUMBER_RE.match(raw_tok):
                numbers_with_units.append(num_unit)
                positioned_tokens.append((tok_match.start(), f"num:{num_unit}"))
                continue
            if not raw_tok[0].isalnum():
                continue
            low = raw_tok.lower()
            if low in _QUALIFIERS:
                qualifiers.append(low)
                positioned_tokens.append((tok_match.start(), f"qual:{low}"))
                continue
            if low in _RELATION_MAP:
                rel = _RELATION_MAP[low]
                relation_tokens.append(rel)
                positioned_tokens.append((tok_match.start(), f"rel:{rel}"))
                continue
            entity = raw_tok if len(raw_tok) == 1 else low
            ordered_entities.append(entity)
            positioned_tokens.append((tok_match.start(), f"ent:{entity}"))
        positioned_tokens.sort(key=lambda token: token[0])

        bound_claims.append(
            {
                "ordered_entities": ordered_entities,
                "relation_tokens": relation_tokens,
                "qualifiers": qualifiers,
                "cite_keys": cite_keys,
                "numbers_with_units": numbers_with_units,
                "polarity": polarity,
                "positional_sequence": [token for _, token in positioned_tokens],
            }
        )

    payload = json.dumps(
        [_FACT_FINGERPRINT_VERSION, bound_claims], ensure_ascii=False, separators=(",", ":")
    )
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def _parse_blocks(
    file_path: str,
    content: str,
    sections: list[DocumentSection],
) -> list[_DocumentBlock]:
    lines = normalize_lf(content).split("\n")
    in_fence = False
    fence_marker = ""
    current_sec = next((sec.section_id for sec in sections if sec.file_path == file_path), None)
    blocks: list[_DocumentBlock] = []
    para_lines: list[str] = []
    sec_block_idx: dict[str, int] = {}

    def flush_para() -> None:
        if not para_lines:
            return
        text = "\n".join(para_lines).strip()
        para_lines.clear()
        if not text:
            return
        sec_key = current_sec or "root"
        idx = sec_block_idx.get(sec_key, 0)
        sec_block_idx[sec_key] = idx + 1
        blocks.append(
            _DocumentBlock(
                block_id=f"{file_path}:{sec_key}:b{idx}",
                section_id=current_sec,
                text=text,
            )
        )

    for line_no, raw_line in enumerate(lines, start=1):
        fence_match = _FENCE_RE.match(raw_line)
        if fence_match:
            marker = fence_match.group(1)
            if not in_fence:
                flush_para()
                in_fence = True
                fence_marker = marker
            elif marker == fence_marker:
                in_fence = False
                fence_marker = ""
            continue
        if in_fence:
            continue

        anchor = _ANCHOR_LINE_RE.match(raw_line)
        if anchor:
            flush_para()
            current_sec = anchor.group(1)
            continue

        heading = _HEADING_RE.match(raw_line)
        if heading:
            flush_para()
            for sec in sections:
                if sec.file_path == file_path and sec.start_line <= line_no <= sec.end_line:
                    current_sec = sec.section_id
                    break
            continue

        if not raw_line.strip():
            flush_para()
            continue

        para_lines.append(raw_line)

    flush_para()
    return blocks


def _split_claim_units(block: _DocumentBlock) -> list[_ClaimUnit]:
    text = block.text
    if not text:
        return []
    spans: list[tuple[int, int]] = []
    cursor = 0
    for match in _claim_boundaries(text):
        end = match.start()
        if match.group(0) in {".", "。", "；", ";"}:
            end = match.end()
        if end > cursor:
            spans.append((cursor, end))
        cursor = match.end()
    if cursor < len(text):
        spans.append((cursor, len(text)))

    units: list[_ClaimUnit] = []
    for idx, (raw_s, raw_e) in enumerate(spans):
        segment = text[raw_s:raw_e]
        stripped = segment.strip()
        if not stripped:
            continue
        lead_ws = len(segment) - len(segment.lstrip())
        trail_ws = len(segment) - len(segment.rstrip())
        s = raw_s + lead_ws
        e = raw_e - trail_ws
        target = text[s:e]
        ctx_before = text[max(0, s - 80) : s]
        ctx_after = text[e : min(len(text), e + 80)]
        units.append(
            _ClaimUnit(
                block_id=block.block_id,
                section_id=block.section_id,
                claim_key=f"sent_{idx}:claim_0",
                target_text=target,
                context_before=ctx_before,
                context_after=ctx_after,
                char_start=s,
                char_end=e,
                fact_fingerprint=compute_fact_fingerprint(target),
                cite_keys=_extract_cite_keys(target),
            )
        )
    return units


def compute_pdf_highlight_boxes(
    pdf_path: Path,
    page_num: int,
    excerpt: str,
) -> list[PdfHighlightBox]:
    """Locate ``excerpt`` on ``page_num`` and return normalized CropBox/rotation boxes.

    Coordinates from PyMuPDF unrotated space are multiplied by
    ``page.rotation_matrix``, intersected with rotated ``page.rect``, shifted by
    visible origin, and divided by visible width/height to ``[0.0, 1.0]``.
    """

    if not pdf_path.is_file() or not excerpt.strip() or page_num < 1:
        return []
    try:
        document = pymupdf.open(str(pdf_path))  # type: ignore[no-untyped-call]
    except Exception:
        return []
    try:
        page_index = page_num - 1
        if page_index < 0 or page_index >= document.page_count:
            return []
        page = document.load_page(page_index)  # type: ignore[no-untyped-call]
        visible = page.rect
        if visible.width <= 0 or visible.height <= 0:
            return []

        rot_mat = page.rotation_matrix
        raw_lines = [ln.strip() for ln in normalize_lf(excerpt).split("\n") if ln.strip()]
        if not raw_lines:
            raw_lines = [excerpt.strip()]

        rects: list[Any] = []
        for line in raw_lines:
            found = page.search_for(line)
            if len(found) != 1:
                # The stored excerpt has physical line breaks. With no unique
                # complete match for a line, display the excerpt without boxes.
                return []
            rects.append(found[0])

        boxes: list[PdfHighlightBox] = []
        seen: set[tuple[float, float, float, float]] = set()
        for rect in rects:
            transformed = (rect * rot_mat) & visible
            if transformed.is_empty or transformed.width <= 0 or transformed.height <= 0:
                continue
            x0 = max(0.0, min(1.0, (transformed.x0 - visible.x0) / visible.width))
            y0 = max(0.0, min(1.0, (transformed.y0 - visible.y0) / visible.height))
            x1 = max(0.0, min(1.0, (transformed.x1 - visible.x0) / visible.width))
            y1 = max(0.0, min(1.0, (transformed.y1 - visible.y0) / visible.height))
            if x1 <= x0 or y1 <= y0:
                continue
            key = (round(x0, 4), round(y0, 4), round(x1, 4), round(y1, 4))
            if key in seen:
                continue
            seen.add(key)
            boxes.append(
                PdfHighlightBox(
                    page=page_num,
                    x0=key[0],
                    y0=key[1],
                    x1=key[2],
                    y1=key[3],
                )
            )
        return boxes
    except Exception:
        return []
    finally:
        document.close()  # type: ignore[no-untyped-call]


def _resolve_stored_pdf(root: Path, stored: str) -> Path:
    path = Path(stored)
    return path if path.is_absolute() else root / path


@dataclass(frozen=True)
class _CitationSnapshot:
    ref_meta: dict[str, Any] | None
    pages: list[dict[str, Any]]


def _load_citation_snapshots(
    conn: sqlite3.Connection,
    cite_keys: set[str],
) -> dict[str, _CitationSnapshot]:
    snapshots: dict[str, _CitationSnapshot] = {}
    if not cite_keys:
        return snapshots
    placeholders = ",".join("?" for _ in cite_keys)
    ordered_keys = sorted(cite_keys)
    meta_rows = conn.execute(
        f"SELECT cite_key, title, pdf_path, pdf_sha256, page_count "
        f"FROM references_meta WHERE cite_key IN ({placeholders})",
        tuple(ordered_keys),
    ).fetchall()
    meta_by_key = {str(r["cite_key"]): dict(r) for r in meta_rows}
    page_rows = conn.execute(
        f"""
        SELECT p.cite_key, p.page_num, p.raw_text, p.normalized_text, p.image_cache_path,
               p.pdf_sha256, r.pdf_path, r.pdf_sha256 AS reference_sha
        FROM ref_pages AS p
        JOIN references_meta AS r ON r.cite_key = p.cite_key
        WHERE p.cite_key IN ({placeholders})
        ORDER BY p.cite_key, p.page_num
        """,
        tuple(ordered_keys),
    ).fetchall()
    pages_by_key: dict[str, list[dict[str, Any]]] = {}
    for row in page_rows:
        pages_by_key.setdefault(str(row["cite_key"]), []).append(dict(row))
    for key in ordered_keys:
        snapshots[key] = _CitationSnapshot(
            ref_meta=meta_by_key.get(key),
            pages=pages_by_key.get(key, []),
        )
    return snapshots


def _best_pdf_page_match(
    conn: sqlite3.Connection | None,
    cite_key: str,
    claim_text: str,
    *,
    page_rows: Sequence[Mapping[str, Any]] | None = None,
) -> tuple[Mapping[str, Any] | None, float, str | None, bool, bool, bool]:
    """Locate the source window and check values, polarity, and qualifier context."""

    if page_rows is not None:
        rows: Sequence[Mapping[str, Any]] = page_rows
    elif conn is not None:
        rows = conn.execute(
            """
            SELECT p.cite_key, p.page_num, p.raw_text, p.normalized_text, p.image_cache_path,
                   p.pdf_sha256, r.pdf_path, r.pdf_sha256 AS reference_sha
            FROM ref_pages AS p
            JOIN references_meta AS r ON r.cite_key = p.cite_key
            WHERE p.cite_key = ?
            ORDER BY p.page_num
            """,
            (cite_key,),
        ).fetchall()
    else:
        rows = ()
    if not rows:
        return None, 0.0, None, True, True, True

    query = normalize_text(_strip_citations(claim_text))
    if not query:
        return rows[0], 0.0, None, True, True, True
    stripped_query = _CLAIM_LEADIN_PREFIX_RE.sub("", query).strip()
    match_queries = [query]
    if stripped_query and stripped_query != query and len(stripped_query) >= 12:
        match_queries.append(stripped_query)
    claim_nums = _numeric_tokens(query)
    claim_neg = bool(_EN_NEGATION.search(query) or _ZH_NEGATION.search(query))
    claim_fingerprint = compute_fact_fingerprint(query)

    best_row: Mapping[str, Any] | None = None
    best_rank = -1.0
    best_score = 0.0
    best_excerpt: str | None = None
    best_num_ok = True
    best_pol_ok = True
    best_scope_ok = True

    for row in rows:
        norm_page, starts, ends = normalize_with_offsets(str(row["raw_text"]))
        if not norm_page:
            continue
        best_q: str | None = None
        alignment = None
        p_score = -1.0
        for candidate_q in match_queries:
            cand_align = fuzz.partial_ratio_alignment(candidate_q, norm_page)
            if cand_align is not None and float(cand_align.score) > p_score:
                p_score = float(cand_align.score)
                alignment = cand_align
                best_q = candidate_q
        if alignment is None or best_q is None:
            continue
        t_score = float(fuzz.token_set_ratio(best_q, norm_page))
        combined = 0.65 * p_score + 0.35 * t_score

        s = max(0, int(alignment.dest_start))
        e = min(len(norm_page), int(alignment.dest_end))
        excerpt: str | None = None
        if e > s and starts and ends and s < len(starts) and e - 1 < len(ends):
            raw_s = starts[s]
            raw_e = ends[e - 1]
            excerpt = str(row["raw_text"])[raw_s:raw_e].strip() or None

        window_text = norm_page[s:e]
        window_nums, cuts_number = _numbers_in_span(norm_page, s, e)
        num_ok = not cuts_number and claim_nums == window_nums
        region_start = 0
        region_end = len(norm_page)
        for boundary in _PDF_SENTENCE_RE.finditer(norm_page):
            if boundary.end() <= s:
                region_start = boundary.end()
            elif boundary.start() >= s:
                region_end = max(e, boundary.start())
                break
        claim_region = norm_page[region_start:region_end]
        region_neg = bool(_EN_NEGATION.search(claim_region) or _ZH_NEGATION.search(claim_region))
        pol_ok = claim_neg == region_neg
        scope_ok = (
            claim_fingerprint == compute_fact_fingerprint(claim_region)
            == compute_fact_fingerprint(window_text)
        )
        rank = combined + (10.0 if num_ok else -15.0)
        if rank > best_rank:
            best_rank = rank
            best_row = row
            best_score = round(p_score, 2)
            best_excerpt = excerpt
            best_num_ok = num_ok
            best_pol_ok = pol_ok
            best_scope_ok = scope_ok

    return best_row, best_score, best_excerpt, best_num_ok, best_pol_ok, best_scope_ok


def _verify_citation_unit(
    root: Path,
    conn: sqlite3.Connection | None,
    file_path: str,
    doc_sha256: str,
    unit: _ClaimUnit,
    cite_key: str,
    now: str,
    *,
    ref_snapshot: _CitationSnapshot | None = None,
) -> AuditAnnotation:
    if ref_snapshot is not None:
        ref_row: Mapping[str, Any] | None = ref_snapshot.ref_meta
        snapshot_pages: Sequence[Mapping[str, Any]] | None = ref_snapshot.pages
    elif conn is not None:
        ref_row = conn.execute(
            "SELECT cite_key, title, pdf_path, pdf_sha256, page_count "
            "FROM references_meta WHERE cite_key = ?",
            (cite_key,),
        ).fetchone()
        snapshot_pages = None
    else:
        ref_row = None
        snapshot_pages = ()

    if ref_row is None:
        return AuditAnnotation(
            annotation_id=uuid4().hex,
            file_path=file_path,
            section_id=unit.section_id,
            block_id=unit.block_id,
            doc_sha256=doc_sha256,
            evidence_version_key="missing_pdf",
            claim_key=unit.claim_key,
            target_text=unit.target_text,
            context_before=unit.context_before,
            context_after=unit.context_after,
            char_start=unit.char_start,
            char_end=unit.char_end,
            fact_fingerprint=unit.fact_fingerprint,
            recheck_recommended=False,
            kind=AuditAnnotationKind.CITATION,
            status=AuditAnnotationStatus.WARNING,
            summary=f"参考文献 @{cite_key} 尚未导入资料库，无法核验原文。",
            cite_key=cite_key,
            created_at=now,
            updated_at=now,
        )

    pdf_sha = str(ref_row["pdf_sha256"] or "")
    if not pdf_sha or re.fullmatch(r"[0-9a-f]{64}", pdf_sha) is None:
        return AuditAnnotation(
            annotation_id=uuid4().hex,
            file_path=file_path,
            section_id=unit.section_id,
            block_id=unit.block_id,
            doc_sha256=doc_sha256,
            evidence_version_key="missing_pdf",
            claim_key=unit.claim_key,
            target_text=unit.target_text,
            context_before=unit.context_before,
            context_after=unit.context_after,
            char_start=unit.char_start,
            char_end=unit.char_end,
            fact_fingerprint=unit.fact_fingerprint,
            recheck_recommended=False,
            kind=AuditAnnotationKind.CITATION,
            status=AuditAnnotationStatus.WARNING,
            summary=f"参考文献 @{cite_key} 仅有题录缺少 PDF 正文，暂无法逐页溯源。",
            cite_key=cite_key,
            created_at=now,
            updated_at=now,
        )

    best_row, score, matched_excerpt, num_ok, pol_ok, scope_ok = _best_pdf_page_match(
        conn, cite_key, unit.target_text, page_rows=snapshot_pages
    )
    if best_row is None:
        return AuditAnnotation(
            annotation_id=uuid4().hex,
            file_path=file_path,
            section_id=unit.section_id,
            block_id=unit.block_id,
            doc_sha256=doc_sha256,
            evidence_version_key=pdf_sha,
            claim_key=unit.claim_key,
            target_text=unit.target_text,
            context_before=unit.context_before,
            context_after=unit.context_after,
            char_start=unit.char_start,
            char_end=unit.char_end,
            fact_fingerprint=unit.fact_fingerprint,
            recheck_recommended=False,
            kind=AuditAnnotationKind.CITATION,
            status=AuditAnnotationStatus.WARNING,
            summary=f"@{cite_key} 已登记 PDF 但缺少已解析页文本，请重新导入文献。",
            cite_key=cite_key,
            pdf_sha256=pdf_sha,
            created_at=now,
            updated_at=now,
        )

    page_num = int(best_row["page_num"])
    pdf_path = _resolve_stored_pdf(root, str(best_row["pdf_path"] or ""))
    pdf_available = pdf_path.is_file()
    if not pdf_available:
        status = AuditAnnotationStatus.WARNING
        summary = f"@{cite_key} 的 PDF 已不可用，可查看先前索引的摘录。"
    elif not num_ok:
        status = AuditAnnotationStatus.MISMATCH
        summary = f"@{cite_key} 第 {page_num} 页命中片段中的数值与正文表述不一致，请核对。"
    elif not pol_ok:
        status = AuditAnnotationStatus.MISMATCH
        summary = f"@{cite_key} 第 {page_num} 页原文极性（肯定/否定）与正文论断冲突。"
    elif score >= MIN_QUOTE_SCORE and scope_ok and matched_excerpt:
        status = AuditAnnotationStatus.VERIFIED
        summary = f"@{cite_key} 第 {page_num} 页命中原文，论断表述一致。"
    elif score >= 60.0:
        status = AuditAnnotationStatus.WARNING
        summary = (
            f"@{cite_key} 第 {page_num} 页仅部分相似（匹配度 {score:.0f}%），"
            "请核对原文的关系与限定条件。"
        )
    else:
        status = AuditAnnotationStatus.MISMATCH
        summary = f"@{cite_key} 未能在第 {page_num} 页找到高置信度支撑片段（{score:.0f}%）。"

    image_cached = False
    if pdf_available:
        try:
            render_ref_page(root, cite_key, page_num)
            image_cached = True
        except (PaperFlowError, OSError):
            if status is AuditAnnotationStatus.VERIFIED:
                status = AuditAnnotationStatus.WARNING
                summary = f"@{cite_key} 第 {page_num} 页无法渲染，请核对原文摘录。"

    boxes = (
        compute_pdf_highlight_boxes(pdf_path, page_num, matched_excerpt or "")
        if matched_excerpt and pdf_available
        else []
    )

    return AuditAnnotation(
        annotation_id=uuid4().hex,
        file_path=file_path,
        section_id=unit.section_id,
        block_id=unit.block_id,
        doc_sha256=doc_sha256,
        evidence_version_key=pdf_sha if pdf_available else "missing_pdf",
        claim_key=unit.claim_key,
        target_text=unit.target_text,
        context_before=unit.context_before,
        context_after=unit.context_after,
        char_start=unit.char_start,
        char_end=unit.char_end,
        fact_fingerprint=unit.fact_fingerprint,
        recheck_recommended=False,
        kind=AuditAnnotationKind.CITATION,
        status=status,
        summary=summary,
        cite_key=cite_key,
        physical_page=page_num,
        pdf_sha256=pdf_sha,
        matched_pdf_excerpt=matched_excerpt,
        match_score=score,
        page_image_url=f"/api/refs/{quote(cite_key, safe='')}/pages/{page_num}/image",
        page_image_cached=image_cached,
        highlight_boxes=boxes,
        created_at=now,
        updated_at=now,
    )


def _metric_values_match(claimed: Decimal, expected: Decimal) -> bool:
    if expected == Decimal("0"):
        return claimed == Decimal("0")
    return abs(claimed - expected) <= abs(expected) * ARTIFACT_RELATIVE_TOLERANCE


def _load_v2_manifest_snapshot(
    root: Path,
    conn: sqlite3.Connection | None = None,
) -> tuple[str, MetricsManifestV2] | None:
    if conn is not None:
        has_tbl = conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'metrics_manifest_state'"
        ).fetchone()
        if has_tbl is None:
            return None
        row = conn.execute(
            "SELECT manifest_json, manifest_sha256 FROM metrics_manifest_state WHERE id = 1"
        ).fetchone()
        if row is None:
            return None
        return str(row["manifest_sha256"]), MetricsManifestV2.model_validate_json(
            str(row["manifest_json"])
        )
    db_file = database_path(root)
    if not db_file.is_file():
        return None
    with closing(connect_database(db_file, load_vector=False, must_exist=True)) as ro_conn:
        return _load_v2_manifest_snapshot(root, ro_conn)


@dataclass(frozen=True)
class _MetricSourceEntry:
    table_id: str
    row_id: str
    metric_key: str
    value: float
    unit: str
    stat_method: str
    is_v2: bool
    name_re: re.Pattern[str]
    stat_method_re: re.Pattern[str]
    table_name: str
    labels: tuple[str, ...]
    invalid_reason: str | None = None


def _compile_metric_entry(
    *,
    table_id: str,
    row_id: str,
    metric_key: str,
    value: float,
    unit: str,
    stat_method: str,
    is_v2: bool,
    table_name: str = "",
    labels: tuple[str, ...] = (),
    invalid_reason: str | None = None,
) -> _MetricSourceEntry:
    parts = [part for part in re.split(r"[_\s-]+", metric_key) if part]
    name_pat = (
        r"[_\s-]+".join(re.escape(part) for part in parts)
        if parts
        else re.escape(metric_key)
    )
    return _MetricSourceEntry(
        table_id=table_id,
        row_id=row_id,
        metric_key=metric_key,
        value=value,
        unit=unit,
        stat_method=stat_method,
        is_v2=is_v2,
        table_name=table_name,
        labels=labels,
        invalid_reason=invalid_reason,
        name_re=re.compile(rf"(?<![A-Za-z0-9_]){name_pat}(?![A-Za-z0-9_])", re.IGNORECASE),
        stat_method_re=re.compile(
            rf"(?<![A-Za-z0-9_]){re.escape(stat_method)}(?![A-Za-z0-9_])", re.IGNORECASE
        ),
    )


def _load_metric_manifest(
    root: Path,
    conn: sqlite3.Connection | None = None,
) -> tuple[str, MetricsManifestV2 | ResultsManifest] | None:
    v2_snapshot = _load_v2_manifest_snapshot(root, conn)
    if v2_snapshot is not None:
        return v2_snapshot
    try:
        locked = load_locked_manifest(root, connection=conn)
    except AssetError:
        return None
    return locked.manifest_sha256, locked.manifest


# Metadata columns can contain words from the assertion itself (e.g. Note=mean).
# Without an explicit identity field, require the actual row ID. Unknown layouts
# can still be reviewed without inferring an experiment from arbitrary text.
_OBJECT_COLUMN = re.compile(
    r"(?:model|method|experiment|approach|algorithm|variant|system|arm|group|treatment|"
    r"object|entity|sample|run|condition|configuration|config|name|模型|方法|实验|算法|"
    r"方案|对象|组别|样本|分组|实验组|实验对象)(?:[_ -]?(?:name|id|名称|名|编号))?",
    re.I,
)


def _metric_entries(
    snapshot: tuple[str, MetricsManifestV2 | ResultsManifest] | None,
) -> tuple[str, list[_MetricSourceEntry]] | None:
    if snapshot is None:
        return None
    manifest_sha, manifest = snapshot
    entries: list[_MetricSourceEntry] = []
    if isinstance(manifest, MetricsManifestV2):
        for table in manifest.tables:
            # A missing measurement still competes for the same experiment label.
            # Discarding it here could verify the claim against a different table.
            for row in table.rows:
                labels = tuple(
                    val.strip() for key, val in row.values.items()
                    if isinstance(val, str) and val.strip()
                    and _OBJECT_COLUMN.fullmatch(key.strip())
                )
                for col in table.columns:
                    if _OBJECT_COLUMN.fullmatch(col.key.strip()):
                        continue
                    raw = row.values.get(col.key)
                    numeric = isinstance(raw, (int, float)) and not isinstance(raw, bool)
                    reason = None
                    if not numeric:
                        reason = "invalid_value"
                    elif not col.unit.strip() or not col.stat_method.strip():
                        reason = "missing_metadata"
                    entries.append(
                        _compile_metric_entry(
                            table_id=table.table_id,
                            row_id=row.row_id,
                            metric_key=col.key,
                            value=float(raw) if isinstance(raw, (float, int)) else 0.0,
                            unit=col.unit.strip(),
                            stat_method=col.stat_method.strip(),
                            is_v2=True,
                            table_name=table.name,
                            labels=labels,
                            invalid_reason=reason,
                        )
                    )
        return manifest_sha, entries

    for asset in manifest.assets:
        for metric in asset.metrics:
            entries.append(
                _compile_metric_entry(
                    table_id=asset.asset_id,
                    row_id=asset.asset_id,
                    metric_key=metric.metric_key,
                    value=metric.value,
                    unit=metric.unit,
                    stat_method=metric.stat_method,
                    is_v2=False,
                )
            )
    return manifest_sha, entries


_UNSET_METRIC_SNAPSHOT: Any = object()


def _mentions(text: str, label: str) -> bool:
    # Include typographic hyphens (in particular Word's non-breaking hyphen),
    # while keeping ASCII alphanumeric edges so CJK-adjacent labels match cleanly.
    edge = r"[A-Za-z0-9_+/\u2010-\u2015\u2212-]"
    return bool(
        label
        and re.search(
            rf"(?<!{edge})(?<![A-Za-z0-9_]\.){re.escape(label)}(?!{edge}|\.[A-Za-z0-9_])",
            text,
            re.IGNORECASE,
        )
    )


_METRIC_METHOD = re.compile(r"\b(?:mean|median|std|average|min|max)\b|±", re.I)


def _bind_metric(
    phrase: str, group: list[_MetricSourceEntry],
) -> tuple[_MetricSourceEntry | None, str | None]:
    """Resolve a source independently of the reported number, unit or method."""
    if not group[0].is_v2:
        return (group[0], None) if len(group) == 1 else (None, None)
    if re.search(
        r"\b(?:vs|versus|compared|than|respectively|and|or)\b|&|相比|分别", phrase, re.I
    ):
        return None, None
    # A table prefix is independent evidence. Consume it before looking for
    # the experiment so "Alpha: Beta ..." cannot also identify row Alpha.
    prefix = re.match(r"^\s*([^:：]+)[:：]\s*", phrase)
    named = []
    if prefix:
        name = prefix[1].strip().casefold()
        named = [
            e for e in group if name in {e.table_id.casefold(), e.table_name.casefold()}
        ]
        if named:
            phrase = phrase[prefix.end():]
    if not named:
        # An unqualified token shared with a model, metric or statistic
        # cannot disambiguate two tables, even if the number happens to match.
        reserved = {
            token.casefold() for e in group
            for token in (*e.labels, e.row_id, e.metric_key, e.unit, e.stat_method)
        }
        named = [
            e for e in group if any(
                token.casefold() not in reserved and _mentions(phrase, token)
                for token in (e.table_id, e.table_name)
            )
        ]
    if len({e.table_id for e in named or group}) != 1:
        return None, None
    rows = named or group
    hits: list[tuple[_MetricSourceEntry, str]] = []
    for entry in rows:
        labels = [
            v for v in (*entry.labels, entry.row_id)
            if v.casefold() not in {
                entry.stat_method.casefold(), entry.metric_key.casefold(), entry.unit.casefold(),
            } and _mentions(phrase, v)
        ]
        if labels:
            hits.append((entry, labels[0]))
    if len(hits) == 1:
        return hits[0]
    return None, None


_DIMENSIONLESS_AUDIT_UNITS = frozenset({"dimensionless", "无量纲", "unitless"})
_DECIMAL_AUDIT_UNITS = frozenset({"decimal", "小数", "proportion", "0-1"})
_PERCENT_AUDIT_UNITS = frozenset({"%", "％", "percent", "百分比"})


def _metric_units_match(claimed_unit: str, table_unit: str) -> bool:
    t_unit = table_unit.strip()
    c_unit = claimed_unit.strip()
    t_lower = t_unit.lower()
    if t_lower in _DIMENSIONLESS_AUDIT_UNITS or t_lower in _DECIMAL_AUDIT_UNITS:
        return c_unit == ""
    if t_unit in _PERCENT_AUDIT_UNITS or t_lower in _PERCENT_AUDIT_UNITS:
        return c_unit in {"%", "％"}
    return c_unit == t_unit


def _display_table_unit(unit: str) -> str:
    lowered = unit.strip().lower()
    if lowered in _DIMENSIONLESS_AUDIT_UNITS:
        return "无量纲"
    if lowered in _DECIMAL_AUDIT_UNITS:
        return "小数(0-1)"
    return unit.strip()


@dataclass(frozen=True)
class _Measurement:
    start: int
    end: int
    right: int
    phrase: str
    number: re.Match[str]
    direct: bool
    group: list[_MetricSourceEntry]
    source: _MetricSourceEntry | None
    experiment: str | None


def _measurements(text: str, entries: list[_MetricSourceEntry]) -> Iterator[_Measurement]:
    claims_nums = list(_CLAIM_NUMBER_RE.finditer(text))
    if not claims_nums:
        return

    groups: dict[tuple[int, int], list[_MetricSourceEntry]] = {}
    for entry in entries:
        for match in entry.name_re.finditer(text):
            groups.setdefault(match.span(), []).append(entry)

    separators = [m.start() for m in re.finditer(r"(?<!\d),|,(?!\d)|，", text)]
    for (start, end), group in groups.items():
        # A comma delimits measurements, except inside a thousands group.
        left = max((i + 1 for i in separators if i < start), default=0)
        right = min((i for i in separators if i >= end), default=len(text))
        phrase = text[left:right]
        nums = [
            n
            for n in claims_nums
            if left <= n.start() < right and not (n.start() < end and n.end() > start)
        ]
        number = next((n for n in nums if n.start() >= end), None)
        connector = text[end : number.start()] if number is not None else ""
        if number is not None and any(
            e.stat_method and e.stat_method_re.search(connector) for e in group
        ):
            connector = re.sub(r"[\(（][^()（）]{1,24}[\)）]", " ", connector)
        direct_binding = number is not None and bool(
            re.fullmatch(
                r"\s*(?:(?:=|:|为|是|was|is|of|reached)\s*)?",
                connector,
                re.IGNORECASE,
            )
        )
        if number is None:
            if len(nums) != 1:
                continue
            number = nums[0]
        source, experiment = _bind_metric(phrase, group)
        if (
            source is None
            and left > 0
            and not re.search(
                r"\b(?:vs|versus|compared|than|respectively|and|or)\b|&|相比|分别",
                phrase,
                re.IGNORECASE,
            )
        ):
            prev_left = max((i + 1 for i in separators if i < left - 1), default=0)
            prev_phrase = text[prev_left : left - 1]
            if (
                prev_phrase.strip()
                and _CLAIM_NUMBER_RE.search(prev_phrase) is None
                and not any(e.name_re.search(prev_phrase) for e in entries)
                and not re.search(
                    r"\b(?:vs|versus|compared|than|respectively|and|or)\b|&|相比|分别",
                    prev_phrase,
                    re.IGNORECASE,
                )
            ):
                source, experiment = _bind_metric(f"{prev_phrase}, {phrase}", group)
        yield _Measurement(
            start, end, right, phrase, number, direct_binding and len(nums) == 1,
            group, source, experiment,
        )


def _verify_metric_unit(
    root: Path,
    file_path: str,
    doc_sha256: str,
    unit: _ClaimUnit,
    now: str,
    *,
    metric_snapshot: Any = _UNSET_METRIC_SNAPSHOT,
) -> list[AuditAnnotation]:
    snapshot = (
        _metric_entries(_load_metric_manifest(root))
        if metric_snapshot is _UNSET_METRIC_SNAPSHOT
        else metric_snapshot
    )
    if snapshot is None:
        return []
    manifest_sha, entries = snapshot
    if not entries:
        return []

    text = normalize_text(_strip_citations(unit.target_text))
    results: list[AuditAnnotation] = []
    for claim in _measurements(text, entries):
        start, end, right = claim.start, claim.end, claim.right
        phrase, number, direct_binding = claim.phrase, claim.number, claim.direct
        group, source, experiment = claim.group, claim.source, claim.experiment
        if source is not None and source.invalid_reason is not None:
            continue
        valid_group = [item for item in group if item.invalid_reason is None]
        if source is None and not valid_group:
            continue
        # Only the label is displayed for an unresolved measurement. Do not
        # attribute it to an arbitrary first row, even if the number matches.
        entry = source or valid_group[0]
        claimed_val = None
        with suppress(InvalidOperation):
            claimed_val = Decimal(number[0].replace(",", ""))
        if claimed_val is None:
            continue
        expected_val = Decimal(str(entry.value))
        suffix = text[number.end() : right].lstrip()
        unit_match = _UNIT_RE.match(suffix)
        claimed_unit = unit_match.group(0) if unit_match else ""
        if unit_match and entry.is_v2:
            denominator = re.match(r"\s*(?:/|per\b)\s*\w+", suffix[unit_match.end() :], re.I)
            if denominator:
                claimed_unit += denominator[0]
        # A table named "mean" is not a statement of statistical method.
        measurement = phrase
        if source and source.is_v2:
            prefix = re.match(r"^\s*([^:：]+)[:：]\s*", phrase)
            if prefix and prefix[1].strip().casefold() in {
                source.table_name.casefold(),
                source.table_id.casefold(),
            }:
                measurement = phrase[prefix.end() :]
        method_match = entry.stat_method_re.search(measurement)
        observed_method = method_match or _METRIC_METHOD.search(measurement)
        claimed_method = observed_method[0] if observed_method else ""
        exact_assertion = direct_binding and not (
            _EN_NEGATION.search(phrase)
            or _ZH_NEGATION.search(phrase)
            or _METRIC_NON_EQUALITY_RE.search(phrase)
            or _METRIC_QUALIFIER_RE.search(text)
        )
        unit_ok = _metric_units_match(claimed_unit, entry.unit)
        extra_method = bool(
            _METRIC_METHOD.search(entry.stat_method_re.sub("", measurement))
        )
        if source is None:
            status = AuditAnnotationStatus.WARNING
            summary = f"指标 {text[start:end]} 无法唯一定位实验表和对象，请复核。"
        elif not exact_assertion:
            status = AuditAnnotationStatus.WARNING
            summary = f"指标 {entry.metric_key} 请复核数值关系、单位和统计口径。"
        elif not _metric_values_match(claimed_val, expected_val):
            status = AuditAnnotationStatus.MISMATCH
            scale_hint = ""
            if claimed_val != Decimal("0") and expected_val != Decimal("0"):
                ratio = abs(claimed_val / expected_val)
                if ratio == Decimal("100") or ratio == Decimal("0.01"):
                    scale_hint = "（请勿在缺少换算依据时混用 0.92、92 与 92%）"
            summary = (
                f"指标 {entry.metric_key} 正文数值 {float(claimed_val):g}{claimed_unit} "
                f"与实验记录 {entry.value:g} {_display_table_unit(entry.unit)} 不一致{scale_hint}。"
            )
        elif not entry.is_v2 and (not unit_ok or method_match is None):
            status = AuditAnnotationStatus.WARNING
            summary = f"指标 {entry.metric_key} 数值一致，请核对正文的单位和统计口径。"
        elif not unit_ok or method_match is None or extra_method:
            status = AuditAnnotationStatus.WARNING
            reasons: list[str] = []
            if not unit_ok:
                exp_unit = _display_table_unit(entry.unit)
                reasons.append(
                    f"单位差异（正文「{claimed_unit or '无'}」 vs 实验表「{exp_unit}」）"
                )
            if method_match is None or extra_method:
                got_method = claimed_method or "未声明"
                reasons.append(
                    f"统计口径待核对（正文「{got_method}」 vs 实验表「{entry.stat_method}」）"
                )
            summary = f"指标 {entry.metric_key} 数值一致，但存在{'、'.join(reasons)}。"
        else:
            status = AuditAnnotationStatus.VERIFIED
            summary = (
                f"指标 {entry.metric_key}={float(claimed_val):g}{claimed_unit} "
                f"（{_display_table_unit(entry.unit)} / {entry.stat_method}）与已锁定实验记录一致。"
            )

        claim_key = f"{unit.claim_key}:metric:{start}:{text[start:end]}"
        results.append(
            AuditAnnotation(
                annotation_id=uuid4().hex,
                file_path=file_path,
                section_id=unit.section_id,
                block_id=unit.block_id,
                doc_sha256=doc_sha256,
                evidence_version_key=manifest_sha,
                claim_key=claim_key,
                target_text=unit.target_text,
                context_before=unit.context_before,
                context_after=unit.context_after,
                char_start=unit.char_start,
                char_end=unit.char_end,
                fact_fingerprint=unit.fact_fingerprint,
                recheck_recommended=False,
                kind=AuditAnnotationKind.METRIC,
                status=status,
                summary=summary,
                metric_ref=MetricVerificationDetail(
                    binding_status="bound" if source else "ambiguous",
                    experiment=experiment,
                    candidate_count=1 if source else len(group),
                    table_id=source.table_id if source else "?",
                    row_id=source.row_id if source else "?",
                    metric_key=source.metric_key if source else text[start:end],
                    claimed_value=float(claimed_val),
                    claimed_unit=claimed_unit,
                    claimed_stat_method=claimed_method if source else "",
                    table_value=source.value if source else None,
                    table_unit=source.unit if source else None,
                    table_stat_method=source.stat_method if source else None,
                ),
                created_at=now,
                updated_at=now,
            )
        )
    return results


def _detect_synthesis_risk(
    file_path: str,
    doc_sha256: str,
    unit: _ClaimUnit,
    now: str,
    *,
    aggressive: bool = False,
) -> AuditAnnotation | None:
    text = unit.target_text
    if _OVERCLAIM_RE.search(text):
        return AuditAnnotation(
            annotation_id=uuid4().hex,
            file_path=file_path,
            section_id=unit.section_id,
            block_id=unit.block_id,
            doc_sha256=doc_sha256,
            evidence_version_key="synthesis_v1",
            claim_key=f"{unit.claim_key}:risk",
            target_text=text,
            context_before=unit.context_before,
            context_after=unit.context_after,
            char_start=unit.char_start,
            char_end=unit.char_end,
            fact_fingerprint=unit.fact_fingerprint,
            recheck_recommended=False,
            kind=AuditAnnotationKind.SYNTHESIS_RISK,
            status=AuditAnnotationStatus.RISK,
            summary="论断措辞偏绝对，审稿人可能质疑适用边界与样本局限。",
            risk_detail=SynthesisRiskDetail(
                risk_type=SynthesisRiskType.OMITTED_LIMITATION,
                reviewer_question="该结论是否适用于不同数据分布或样本规模？请说明前提条件与局限性。",
                suggested_fix="将绝对化措辞改为有条件表述，并补充适用条件或消融限制说明。",
                one_click_prompt=f"审慎修饰下述论断边界并补充适用条件，避免过度绝对化：{text}",
            ),
            created_at=now,
            updated_at=now,
        )
    if aggressive and not unit.cite_keys and any(
        w in text.lower() for w in ("outperform", "cause", "superior", "优于", "导致")
    ):
        return AuditAnnotation(
            annotation_id=uuid4().hex,
            file_path=file_path,
            section_id=unit.section_id,
            block_id=unit.block_id,
            doc_sha256=doc_sha256,
            evidence_version_key="synthesis_v1",
            claim_key=f"{unit.claim_key}:risk",
            target_text=text,
            context_before=unit.context_before,
            context_after=unit.context_after,
            char_start=unit.char_start,
            char_end=unit.char_end,
            fact_fingerprint=unit.fact_fingerprint,
            recheck_recommended=False,
            kind=AuditAnnotationKind.SYNTHESIS_RISK,
            status=AuditAnnotationStatus.RISK,
            summary="因果或优势对比论断缺少直接文献引用或对照支撑。",
            risk_detail=SynthesisRiskDetail(
                risk_type=SynthesisRiskType.LOGICAL_LEAP,
                reviewer_question="请补充支持该因果/优势对比的实验证据或前人文献对照。",
                suggested_fix="补充量化对照结果或权威文献引用以弥合推理跨度。",
                one_click_prompt=f"补充支持下述对比/因果论断的证据与条件限定：{text}",
            ),
            created_at=now,
            updated_at=now,
        )
    return None


def _row_to_audit_annotation(row: sqlite3.Row) -> AuditAnnotation:
    boxes_raw = json.loads(str(row["highlight_boxes_json"] or "[]"))
    metric_raw = row["metric_ref_json"]
    risk_raw = row["risk_detail_json"]
    return AuditAnnotation(
        annotation_id=str(row["annotation_id"]),
        file_path=str(row["file_path"]),
        section_id=str(row["section_id"]) if row["section_id"] else None,
        block_id=str(row["block_id"]),
        doc_sha256=str(row["doc_sha256"]),
        evidence_version_key=str(row["evidence_version_key"]),
        claim_key=str(row["claim_key"]),
        target_text=str(row["target_text"]),
        context_before=str(row["context_before"] or ""),
        context_after=str(row["context_after"] or ""),
        char_start=int(row["char_start"]),
        char_end=int(row["char_end"]),
        fact_fingerprint=str(row["fact_fingerprint"]),
        recheck_recommended=bool(row["recheck_recommended"]),
        kind=AuditAnnotationKind(str(row["kind"])),
        status=AuditAnnotationStatus(str(row["status"])),
        summary=str(row["summary"]),
        cite_key=str(row["cite_key"]) if row["cite_key"] else None,
        physical_page=int(row["physical_page"]) if row["physical_page"] is not None else None,
        pdf_sha256=str(row["pdf_sha256"]) if row["pdf_sha256"] else None,
        matched_pdf_excerpt=str(row["matched_pdf_excerpt"]) if row["matched_pdf_excerpt"] else None,
        match_score=float(row["match_score"]) if row["match_score"] is not None else None,
        page_image_url=str(row["page_image_url"]) if row["page_image_url"] else None,
        page_image_cached=bool(row["page_image_cached"]),
        highlight_boxes=[PdfHighlightBox.model_validate(item) for item in boxes_raw],
        metric_ref=(
            MetricVerificationDetail.model_validate_json(str(metric_raw))
            if metric_raw
            else None
        ),
        risk_detail=(
            SynthesisRiskDetail.model_validate_json(str(risk_raw)) if risk_raw else None
        ),
        created_at=str(row["created_at"]),
        updated_at=str(row["updated_at"]),
    )


def _insert_audit_annotation(conn: sqlite3.Connection, item: AuditAnnotation) -> None:
    conn.execute(
        """
        INSERT INTO audit_annotations(
            annotation_id, file_path, section_id, block_id, doc_sha256,
            evidence_version_key, claim_key, target_text, context_before, context_after,
            char_start, char_end, fact_fingerprint, recheck_recommended, kind, status,
            summary, cite_key, physical_page, pdf_sha256, matched_pdf_excerpt,
            match_score, page_image_url, page_image_cached, highlight_boxes_json,
            metric_ref_json, risk_detail_json, created_at, updated_at
        ) VALUES (
            ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?
        )
        """,
        (
            item.annotation_id,
            item.file_path,
            item.section_id,
            item.block_id,
            item.doc_sha256,
            item.evidence_version_key,
            item.claim_key,
            item.target_text,
            item.context_before,
            item.context_after,
            item.char_start,
            item.char_end,
            item.fact_fingerprint,
            1 if item.recheck_recommended else 0,
            item.kind.value,
            item.status.value,
            item.summary,
            item.cite_key,
            item.physical_page,
            item.pdf_sha256,
            item.matched_pdf_excerpt,
            item.match_score,
            item.page_image_url,
            1 if item.page_image_cached else 0,
            json.dumps(
                [b.model_dump(mode="json") for b in item.highlight_boxes],
                ensure_ascii=False,
            ),
            item.metric_ref.model_dump_json() if item.metric_ref is not None else None,
            item.risk_detail.model_dump_json() if item.risk_detail is not None else None,
            item.created_at,
            item.updated_at,
        ),
    )


def compute_metric_coverage(
    workspace: str | Path | None,
    annotations: Sequence[AuditAnnotation],
    *,
    file_path: str | None = None,
    section_id: str | None = None,
) -> AuditMetricCoverage:
    """Summarize metric audit coverage vs pass rate and list skipped claims transparently."""

    root = resolve_workspace(workspace)
    try:
        doc_state = load_document(root)
    except DocumentError:
        doc_state = None

    db_file = database_path(root)
    manifest: tuple[str, MetricsManifestV2 | ResultsManifest] | None = None
    if db_file.is_file():
        with closing(connect_database(db_file, load_vector=False, must_exist=True)) as conn:
            manifest = _load_metric_manifest(root, conn)
    else:
        manifest = _load_metric_manifest(root, None)

    metric_items = [item for item in annotations if item.kind is AuditAnnotationKind.METRIC]
    verified_count = sum(
        1 for item in metric_items if item.status is AuditAnnotationStatus.VERIFIED
    )
    mismatch_count = sum(
        1 for item in metric_items if item.status is AuditAnnotationStatus.MISMATCH
    )
    warning_count = sum(
        1 for item in metric_items if item.status is AuditAnnotationStatus.WARNING
    )
    ambiguous_count = sum(
        1
        for item in metric_items
        if item.status is AuditAnnotationStatus.WARNING
        and item.metric_ref is not None
        and item.metric_ref.binding_status == "ambiguous"
    )
    compared_warning_count = max(0, warning_count - ambiguous_count)
    numerator_compared = verified_count + mismatch_count + compared_warning_count

    if manifest is None or (isinstance(manifest[1], MetricsManifestV2) and not manifest[1].tables):
        return AuditMetricCoverage(
            denominator_claims=len(metric_items),
            numerator_compared=numerator_compared,
            coverage_ratio=(
                round(numerator_compared / len(metric_items), 4) if metric_items else 0.0
            ),
            verified_count=verified_count,
            mismatch_count=mismatch_count,
            warning_count=warning_count,
            ambiguous_count=ambiguous_count,
            pass_rate=(
                round(verified_count / numerator_compared, 4)
                if numerator_compared > 0
                else None
            ),
            status=(
                "covered"
                if metric_items and numerator_compared == len(metric_items)
                else "no_tables"
            ),
            summary_message=(
                f"已比对 {numerator_compared} 处实验数值引用。"
                if metric_items
                else "尚未导入实验数据表，暂未进行实验数值自动核验。"
            ),
        )

    if isinstance(manifest[1], ResultsManifest):
        denom = len(metric_items)
        table_count = len(manifest[1].assets)
        if denom > 0 and numerator_compared == denom:
            cov_state: Literal["covered", "partial", "zero_coverage", "no_claims", "no_tables"] = (
                "covered"
            )
        elif numerator_compared > 0:
            cov_state = "partial"
        else:
            cov_state = "no_claims"
        return AuditMetricCoverage(
            denominator_claims=denom,
            numerator_compared=numerator_compared,
            coverage_ratio=round(numerator_compared / denom, 4) if denom else 0.0,
            verified_count=verified_count,
            mismatch_count=mismatch_count,
            warning_count=warning_count,
            ambiguous_count=ambiguous_count,
            pass_rate=(
                round(verified_count / numerator_compared, 4) if numerator_compared > 0 else None
            ),
            tables_total=table_count,
            tables_ready=table_count,
            status=cov_state,
            summary_message=(
                f"已核验 {numerator_compared}/{denom} 处实验声明。"
                if denom
                else "当前范围未检测到实验数值引用。"
            ),
        )

    v2_manifest = manifest[1]
    tables_total = len(v2_manifest.tables)
    tables_ready = 0
    total_metric_cells = 0
    verifiable_cells = 0
    for table in v2_manifest.tables:
        readiness = compute_table_readiness(table)
        if readiness.status == "ready":
            tables_ready += 1
        total_metric_cells += readiness.total_metric_cells
        verifiable_cells += readiness.verifiable_cells

    covered_spans: set[tuple[str, str, int, str]] = set()
    for item in metric_items:
        # claim_key format: "sent_<idx>:claim_<c>:metric:<start>:<matched_token>"
        parts = item.claim_key.split(":")
        if len(parts) >= 5 and parts[2] == "metric" and parts[3].isdigit():
            covered_spans.add(
                (item.block_id, ":".join(parts[:2]), int(parts[3]), parts[4].casefold())
            )

    skipped_items: list[AuditSkippedMetricItem] = []
    skipped_missing_meta = 0
    skipped_invalid = 0
    pending = 0
    snapshot = _metric_entries(manifest)
    entries = snapshot[1] if snapshot else []
    if doc_state is not None and not doc_state.read_only and entries:
        target_files = (
            [file_path]
            if file_path and file_path in doc_state.file_contents
            else list(doc_state.files)
        )
        seen_skip_spans: set[tuple[str, str, int, str]] = set()
        for rel in target_files:
            blocks = _parse_blocks(rel, doc_state.file_contents[rel], doc_state.sections)
            for block in blocks:
                if section_id is not None and block.section_id != section_id:
                    continue
                for unit in _split_claim_units(block):
                    text = normalize_text(_strip_citations(unit.target_text))
                    for claim in _measurements(text, entries):
                        span_id = (
                            unit.block_id, unit.claim_key, claim.start,
                            text[claim.start:claim.end].casefold(),
                        )
                        if span_id in covered_spans or span_id in seen_skip_spans:
                            continue
                        seen_skip_spans.add(span_id)
                        bound = claim.source
                        if bound is None or not bound.invalid_reason:
                            pending += 1
                            continue
                        tid, col_key = bound.table_id, bound.metric_key
                        unit_missing = not bound.unit
                        method_missing = not bound.stat_method
                        reason: Literal[
                            "missing_unit",
                            "missing_stat_method",
                            "missing_metadata",
                            "invalid_value",
                        ]
                        if bound.invalid_reason == "invalid_value":
                            reason = "invalid_value"
                            skipped_invalid += 1
                            detail = f"实验表 {tid} 行 {bound.row_id} 的 {col_key} 值无效。"
                        elif unit_missing and method_missing:
                            reason = "missing_metadata"
                            skipped_missing_meta += 1
                            detail = (
                                f"实验表 {tid} 列 {col_key} 缺少单位与统计口径"
                                "（不会自动按无量纲核验）。"
                            )
                        elif unit_missing:
                            reason = "missing_unit"
                            skipped_missing_meta += 1
                            detail = (
                                f"实验表 {tid} 列 {col_key} 缺少单位声明"
                                "（不会自动按无量纲核验）。"
                            )
                        else:
                            reason = "missing_stat_method"
                            skipped_missing_meta += 1
                            detail = (
                                f"实验表 {tid} 列 {col_key} 缺少统计口径"
                                "（如 mean/median）。"
                            )
                        if len(skipped_items) < 50:
                            skipped_items.append(
                                AuditSkippedMetricItem(
                                    table_id=tid,
                                    row_id=bound.row_id,
                                    metric_key=col_key,
                                    target_text=unit.target_text[:200],
                                    file_path=rel,
                                    section_id=unit.section_id,
                                    reason=reason,
                                    detail=detail,
                                )
                            )

    denominator_claims = len(metric_items) + skipped_missing_meta + skipped_invalid + pending
    coverage_ratio = (
        round(numerator_compared / denominator_claims, 4)
        if denominator_claims > 0
        else 0.0
    )
    pass_rate = (
        round(verified_count / numerator_compared, 4)
        if numerator_compared > 0
        else None
    )

    if denominator_claims == 0:
        cov_status: Literal[
            "covered", "partial", "zero_coverage", "no_claims", "no_tables"
        ] = "no_claims"
        if verifiable_cells == 0 and total_metric_cells > 0:
            summary_msg = (
                f"当前范围未检测到指标声明；实验表 0/{total_metric_cells} 格具备核验元数据"
                "（请先补全单位和统计口径）。"
            )
        else:
            summary_msg = (
                "当前范围未检测到正文实验数值引用"
                f"（实验表 {verifiable_cells}/{total_metric_cells} 格就绪）。"
            )
    elif numerator_compared == 0:
        cov_status = "zero_coverage"
        summary_msg = (
            f"检测到 {denominator_claims} 处实验数值引用，实际完成核验 0 处（覆盖率 0%）："
            f"其中 {skipped_missing_meta} 处缺少单位/统计口径，"
            f"{skipped_invalid} 处为无效值，{ambiguous_count} 处待绑定对象。"
        )
    elif numerator_compared < denominator_claims:
        cov_status = "partial"
        summary_msg = (
            f"实验数值覆盖 {numerator_compared}/{denominator_claims} 处（{coverage_ratio:.0%}）；"
            f"已核验通过 {verified_count} 处、不一致 {mismatch_count} 处、"
            f"跳过 {skipped_missing_meta + skipped_invalid} 处。"
        )
    else:
        cov_status = "covered"
        summary_msg = (
            f"实验数值覆盖 {numerator_compared}/{denominator_claims} 处（100%）；"
            f"一致 {verified_count} 处、不一致 {mismatch_count} 处、"
            f"待核对单位/口径 {compared_warning_count} 处。"
        )

    if pending:
        summary_msg += f" 另有 {pending} 处尚无核验结果。"
    return AuditMetricCoverage(
        denominator_claims=denominator_claims,
        numerator_compared=numerator_compared,
        coverage_ratio=coverage_ratio,
        verified_count=verified_count,
        mismatch_count=mismatch_count,
        warning_count=warning_count,
        ambiguous_count=ambiguous_count,
        skipped_missing_metadata_count=skipped_missing_meta,
        skipped_invalid_value_count=skipped_invalid,
        pass_rate=pass_rate,
        tables_total=tables_total,
        tables_ready=tables_ready,
        total_metric_cells=total_metric_cells,
        verifiable_cells=verifiable_cells,
        status=cov_status,
        summary_message=summary_msg,
        skipped_items=skipped_items,
    )


def compute_audit_counts(annotations: list[AuditAnnotation]) -> AuditCounts:
    counts = {"verified": 0, "warning": 0, "mismatch": 0, "risk": 0}
    for item in annotations:
        counts[item.status.value] = counts.get(item.status.value, 0) + 1
    return AuditCounts(**counts)


def _result_identity(item: AuditAnnotation) -> tuple[str, str, str, str | None, str | None]:
    return (
        item.block_id,
        item.claim_key,
        item.kind.value,
        item.cite_key,
        item.metric_ref.table_id if item.metric_ref is not None else None,
    )


def _current_ref_versions(
    root: Path,
    conn: sqlite3.Connection,
) -> dict[str, str]:
    refs: dict[str, str] = {}
    for row in conn.execute("SELECT cite_key, pdf_path, pdf_sha256 FROM references_meta"):
        sha = str(row["pdf_sha256"] or "")
        pdf_path = str(row["pdf_path"] or "")
        refs[str(row["cite_key"])] = (
            sha if pdf_path and re.fullmatch(r"[0-9a-f]{64}", sha)
            and _resolve_stored_pdf(root, pdf_path).is_file() else "missing_pdf"
        )
    return refs


def _current_evidence_versions(
    root: Path,
    conn: sqlite3.Connection,
) -> tuple[dict[str, str], str | None]:
    refs = _current_ref_versions(root, conn)
    if conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'metrics_manifest_state'"
    ).fetchone():
        state = conn.execute(
            "SELECT manifest_sha256 FROM metrics_manifest_state WHERE id = 1"
        ).fetchone()
        if state is not None:
            return refs, str(state["manifest_sha256"])
    try:
        return refs, load_locked_manifest(root, connection=conn).manifest_sha256
    except AssetError:
        return refs, None


def audit_evidence_versions(workspace: Path) -> tuple[dict[str, str], str | None]:
    db_file = database_path(workspace)
    if not db_file.is_file():
        return {}, None
    with closing(connect_database(db_file, load_vector=False, must_exist=True)) as conn:
        return _current_evidence_versions(workspace, conn)


def _annotation_evidence_is_current(
    item: AuditAnnotation,
    ref_versions: dict[str, str],
    manifest_sha: str | None,
) -> bool:
    if item.kind is AuditAnnotationKind.CITATION:
        expected = ref_versions.get(item.cite_key or "", "missing_pdf")
        return item.evidence_version_key == expected
    if item.kind is AuditAnnotationKind.METRIC:
        if (item.metric_ref and item.metric_ref.binding_status == "legacy"
                and ":metric:" in item.claim_key):
            return False
        return manifest_sha is not None and item.evidence_version_key == manifest_sha
    return True


def reanchor_audit_annotations(
    workspace: str | Path | None,
    file_path: str,
    new_content: str,
    new_doc_sha256: str,
    sections: list[DocumentSection],
) -> tuple[int, int]:
    """Re-anchor valid audit badges after a document update; drop invalidated ones.

    Returns ``(reanchored_count, invalidated_count)``.
    """

    root = resolve_workspace(workspace)
    db_file = database_path(root)
    if not db_file.is_file():
        return 0, 0
    blocks = _parse_blocks(file_path, new_content, sections)
    units_by_fp: dict[str, list[_ClaimUnit]] = {}
    for block in blocks:
        for unit in _split_claim_units(block):
            units_by_fp.setdefault(unit.fact_fingerprint, []).append(unit)

    now = _now_iso()
    reanchored = 0
    invalidated = 0
    with closing(connect_database(db_file, load_vector=False, must_exist=True)) as conn:
        if not conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='audit_annotations'"
        ).fetchone():
            return 0, 0
        ref_versions, manifest_sha = _current_evidence_versions(root, conn)
        rows = conn.execute(
            "SELECT * FROM audit_annotations WHERE file_path = ?",
            (file_path,),
        ).fetchall()
        if not rows:
            return 0, 0

        existing = [_row_to_audit_annotation(r) for r in rows]
        previous_claims: dict[str, set[tuple[str, str]]] = {}
        for item in existing:
            previous_claims.setdefault(item.fact_fingerprint, set()).add(
                (item.block_id, ":".join(item.claim_key.split(":", 2)[:2]))
            )
        kept: list[AuditAnnotation] = []
        anchors: dict[tuple[str, str], _ClaimUnit | None] = {}
        used_unit_keys: set[tuple[str, str]] = set()
        for item in existing:
            if not _annotation_evidence_is_current(item, ref_versions, manifest_sha):
                invalidated += 1
                continue
            claim_parts = item.claim_key.split(":", 2)
            old_key = (item.block_id, ":".join(claim_parts[:2]))
            if old_key not in anchors:
                candidates = [
                    u
                    for u in units_by_fp.get(item.fact_fingerprint, [])
                    if (u.block_id, u.claim_key) not in used_unit_keys
                ]
                matched = None
                if len(candidates) == 1 and len(previous_claims[item.fact_fingerprint]) == 1:
                    matched = candidates[0]
                else:
                    ctx_matches = [
                        u for u in candidates
                        if (item.context_before or item.context_after)
                        and (u.context_before, u.context_after)
                        == (item.context_before, item.context_after)
                    ]
                    if len(ctx_matches) == 1:
                        matched = ctx_matches[0]
                anchors[old_key] = matched
                if matched is not None:
                    used_unit_keys.add((matched.block_id, matched.claim_key))

            matched = anchors[old_key]
            if matched and item.kind is AuditAnnotationKind.METRIC and (
                matched.target_text != item.target_text
            ):
                # Generic fingerprints fold case and punctuation (e.g. MPa vs mPa).
                invalidated += 1
                continue
            if matched is None:
                invalidated += 1
                continue

            kept.append(
                item.model_copy(
                    update={
                        "section_id": matched.section_id,
                        "block_id": matched.block_id,
                        "doc_sha256": new_doc_sha256,
                        "claim_key": ":".join([matched.claim_key, *claim_parts[2:]]),
                        "target_text": matched.target_text,
                        "context_before": matched.context_before,
                        "context_after": matched.context_after,
                        "char_start": matched.char_start,
                        "char_end": matched.char_end,
                        "recheck_recommended": False,
                        "updated_at": now,
                    }
                )
            )
            reanchored += 1

        conn.execute("BEGIN IMMEDIATE")
        try:
            conn.execute("DELETE FROM audit_annotations WHERE file_path = ?", (file_path,))
            for item in kept:
                _insert_audit_annotation(conn, item)
            conn.execute("COMMIT")
        except BaseException:
            if conn.in_transaction:
                conn.execute("ROLLBACK")
            raise

    return reanchored, invalidated


def invalidate_audit_for_evidence(
    workspace: str | Path | None,
    *,
    cite_keys: list[str] | None = None,
    invalidate_metrics: bool = False,
) -> int:
    """Evict cached audit badges whose underlying PDF or metric manifest changed."""

    root = resolve_workspace(workspace)
    db_file = database_path(root)
    if not db_file.is_file():
        return 0
    with closing(connect_database(db_file, load_vector=False, must_exist=True)) as conn:
        has_tbl = conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='audit_annotations'"
        ).fetchone()
        if has_tbl is None:
            return 0
        ref_versions, manifest_sha = _current_evidence_versions(root, conn)
        rows = conn.execute("SELECT * FROM audit_annotations").fetchall()
        stale_ids: list[str] = []
        for row in rows:
            item = _row_to_audit_annotation(row)
            if (
                (cite_keys and item.cite_key in cite_keys)
                or (invalidate_metrics and item.kind is AuditAnnotationKind.METRIC)
                or not _annotation_evidence_is_current(item, ref_versions, manifest_sha)
            ):
                stale_ids.append(item.annotation_id)
        if not stale_ids:
            return 0
        conn.execute("BEGIN IMMEDIATE")
        try:
            placeholders = ",".join("?" for _ in stale_ids)
            conn.execute(
                f"DELETE FROM audit_annotations WHERE annotation_id IN ({placeholders})",
                tuple(stale_ids),
            )
            conn.execute("COMMIT")
        except BaseException:
            if conn.in_transaction:
                conn.execute("ROLLBACK")
            raise
        return len(stale_ids)


def _annotation_is_current(
    item: AuditAnnotation,
    document: DocumentState,
    evidence: tuple[dict[str, str], str | None],
) -> bool:
    return (
        not document.read_only
        and item.file_path in document.file_contents
        and item.doc_sha256 == document.doc_sha256
        and _annotation_evidence_is_current(item, *evidence)
        and item.fact_fingerprint == compute_fact_fingerprint(item.target_text)
    )


def list_audit_annotations(
    workspace: str | Path | None,
    *,
    file_path: str | None = None,
    section_id: str | None = None,
) -> tuple[list[AuditAnnotation], AuditCounts, bool]:
    """Return current non-stale audit annotations, counts, and whether recheck is needed."""

    root = resolve_workspace(workspace)
    db_file = database_path(root)
    if not db_file.is_file():
        return [], AuditCounts(), False

    try:
        doc_state = load_document(root)
    except DocumentError:
        return [], AuditCounts(), False

    if doc_state.read_only:
        return [], AuditCounts(), False

    with closing(connect_database(db_file, load_vector=False, must_exist=True)) as conn:
        has_tbl = conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='audit_annotations'"
        ).fetchone()
        if has_tbl is None:
            return [], AuditCounts(), False

        evidence = _current_evidence_versions(root, conn)
        clauses = ["file_path NOT GLOB ?"]
        params: list[object] = [_CANDIDATE_PATH_PREFIX + "*"]
        if file_path is not None:
            clauses.append("file_path = ?")
            params.append(file_path)
        if section_id is not None:
            clauses.append("section_id = ?")
            params.append(section_id)
        where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        rows = conn.execute(
            f"SELECT * FROM audit_annotations {where} ORDER BY file_path, block_id, char_start",
            tuple(params),
        ).fetchall()

        current_items: list[AuditAnnotation] = []
        stale_ids: list[str] = []
        for row in rows:
            item = _row_to_audit_annotation(row)
            if not _annotation_is_current(item, doc_state, evidence):
                stale_ids.append(item.annotation_id)
                continue
            current_items.append(item)

        if stale_ids:
            conn.execute("BEGIN IMMEDIATE")
            try:
                placeholders = ",".join("?" for _ in stale_ids)
                conn.execute(
                    f"DELETE FROM audit_annotations WHERE annotation_id IN ({placeholders})",
                    tuple(stale_ids),
                )
                conn.execute("COMMIT")
            except BaseException:
                if conn.in_transaction:
                    conn.execute("ROLLBACK")
                raise

        return current_items, compute_audit_counts(current_items), bool(stale_ids)


def get_audit_annotation(
    workspace: str | Path | None,
    annotation_id: str,
    *,
    on_stale: Callable[[], None] | None = None,
) -> AuditAnnotation:
    root = resolve_workspace(workspace)
    db_file = database_path(root)
    if not db_file.is_file():
        raise AuditAsyncError(
            "ERR_AUDIT_ANNOTATION_NOT_FOUND",
            f"未找到核验批注：{annotation_id}",
        )
    with closing(connect_database(db_file, load_vector=False, must_exist=True)) as conn:
        has_tbl = conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='audit_annotations'"
        ).fetchone()
        if has_tbl is None:
            raise AuditAsyncError(
                "ERR_AUDIT_ANNOTATION_NOT_FOUND",
                f"未找到核验批注：{annotation_id}",
            )
        row = conn.execute(
            "SELECT * FROM audit_annotations WHERE annotation_id = ?",
            (annotation_id,),
        ).fetchone()
        if row is not None:
            item = _row_to_audit_annotation(row)
            with suppress(DocumentError):
                if _annotation_is_current(
                    item, load_document(root), _current_evidence_versions(root, conn)
                ):
                    return item
            if on_stale is not None:
                on_stale()
    raise AuditAsyncError(
        "ERR_AUDIT_ANNOTATION_NOT_FOUND",
        f"未找到有效的核验批注：{annotation_id}",
    )


class AuditManager:
    """Coordinates debounced background verification and manual audit runs."""

    def __init__(
        self,
        workspace: Path,
        event_bus: WorkspaceEventBus,
        *,
        debounce_seconds: float = DEFAULT_AUDIT_DEBOUNCE_SECONDS,
    ) -> None:
        self.workspace = resolve_workspace(workspace)
        self.event_bus = event_bus
        self.debounce_seconds = max(0.01, debounce_seconds)
        self._lock = threading.RLock()
        self._timers: dict[str, threading.Timer] = {}
        self._executor = ThreadPoolExecutor(max_workers=2, thread_name_prefix="pf-v2-audit")
        self._shutdown = False

    def schedule_debounced(
        self,
        *,
        file_path: str | None = None,
        section_id: str | None = None,
        mode: str = "fact_check",
        delay_seconds: float | None = None,
        candidate_task_id: str | None = None,
    ) -> None:
        key = f"{candidate_task_id or '*'}:{file_path or '*'}:{section_id or '*'}:{mode}"

        def submit() -> None:
            with self._lock:
                if self._shutdown or self._timers.get(key) is not timer:
                    return
                del self._timers[key]
                self._executor.submit(
                    self._execute_audit, file_path=file_path, section_id=section_id, mode=mode,
                    candidate_task_id=candidate_task_id,
                )

        with self._lock:
            if self._shutdown:
                return
            old = self._timers.pop(key, None)
            if old is not None:
                old.cancel()
            delay = self.debounce_seconds if delay_seconds is None else delay_seconds
            timer = threading.Timer(delay, submit)
            timer.daemon = True
            self._timers[key] = timer
            timer.start()

    def schedule_candidate(self, task_id: str) -> None:
        self.schedule_debounced(candidate_task_id=task_id)

    def _load_audit_document(self, candidate_task_id: str | None) -> DocumentState | None:
        if candidate_task_id is None:
            return load_document(self.workspace)
        try:
            task = get_worktree_task(self.workspace, candidate_task_id)
            if task.status is not WorktreeStatus.DIFF_READY or task.head_commit is None:
                return None
            document = load_document(self.workspace / task.worktree_path)
        except (WorktreeError, DocumentError):
            return None
        if document.head_commit != task.head_commit:
            return None
        if any(
            document.file_contents.get(path)
            != read_worktree_base_file(self.workspace, task.head_commit, path)
            for path in task.target_files
        ):
            return None
        prefix = task.worktree_path + "/"
        return replace(
            document,
            files=[prefix + path for path in task.target_files if path in document.file_contents],
            file_contents={prefix + path: text for path, text in document.file_contents.items()},
            sections=[
                section.model_copy(update={"file_path": prefix + section.file_path})
                for section in document.sections
            ],
        )

    def start_manual_run(
        self,
        *,
        file_path: str | None = None,
        section_id: str | None = None,
        mode: str = "fact_check",
    ) -> AgentTask:
        """Persist an ``AgentTask`` for ``POST /api/audit/run`` and execute asynchronously."""

        doc_state = load_document(self.workspace)
        if doc_state.read_only:
            raise DocumentError(
                "ERR_DOC_READONLY_COMPAT",
                "当前工作区处于旧稿只读兼容模式，无法发起异步核验任务。",
                "请先确认迁徙至 manuscript/ 后重试。",
            )
        if file_path is not None and file_path not in doc_state.file_contents:
            raise DocumentError("ERR_DOC_NOT_FOUND", f"未找到核验目标文稿：{file_path}")
        if section_id is not None and not any(
            section.section_id == section_id
            and (file_path is None or section.file_path == file_path)
            for section in doc_state.sections
        ):
            raise DocumentError("ERR_DOC_SECTION_NOT_FOUND", f"未找到核验目标章节：{section_id}")
        ensure_v2_m3_schema(self.workspace)
        skill = (
            AgentSkill.REVIEWER_ATTACK
            if mode == "reviewer_attack"
            else AgentSkill.FACT_CHECK
        )
        task_id = uuid4().hex
        now = _now_iso()
        scope = AgentTaskScope(file_path=file_path, section_id=section_id)
        task = AgentTask(
            task_id=task_id,
            skill=skill,
            instruction=f"Run async {mode} verification",
            runner=AgentRunnerKind.CODEX,
            model=None,
            status=AgentTaskStatus.QUEUED,
            permission_prompt=None,
            scope=scope,
            ref_keys=[],
            metric_table_ids=[],
            worktree_task_id=None,
            parent_task_id=None,
            error=None,
            created_at=now,
            finished_at=None,
        )
        db_file = database_path(self.workspace)
        with closing(connect_database(db_file, load_vector=False, must_exist=True)) as conn:
            conn.execute("BEGIN IMMEDIATE")
            try:
                conn.execute(
                    """
                    INSERT INTO agent_tasks(
                        task_id, skill, instruction, runner, model, status,
                        permission_prompt_json, scope_json, ref_keys_json,
                        metric_table_ids_json, worktree_task_id, parent_task_id,
                        error_json, logs_json, summary, created_at, finished_at
                    ) VALUES (
                        ?, ?, ?, ?, ?, ?, NULL, ?, '[]', '[]',
                        NULL, NULL, NULL, '[]', '', ?, NULL
                    )
                    """,
                    (
                        task.task_id,
                        task.skill.value,
                        task.instruction,
                        task.runner.value,
                        task.model,
                        task.status.value,
                        task.scope.model_dump_json(),
                        task.created_at,
                    ),
                )
                conn.execute("COMMIT")
            except BaseException:
                if conn.in_transaction:
                    conn.execute("ROLLBACK")
                raise

        with self.event_bus.barrier():
            self.event_bus.publish(
                "task.queued",
                {"task_id": task.task_id, "skill": task.skill.value, "runner": task.runner.value},
                task_id=task.task_id,
            )
            self.event_bus.publish_invalidated(["/api/tasks"])

        with self._lock:
            if not self._shutdown:
                self._executor.submit(
                    self._execute_audit,
                    file_path=file_path,
                    section_id=section_id,
                    mode=mode,
                    task_id=task_id,
                )
        return task

    def _update_task_status(
        self,
        task_id: str,
        status: AgentTaskStatus,
        *,
        summary: str = "",
        finished_at: str | None = None,
        error: TaskErrorDetail | None = None,
    ) -> bool:
        db_file = database_path(self.workspace)
        if not db_file.is_file():
            return False
        previous = (
            AgentTaskStatus.QUEUED if status is AgentTaskStatus.RUNNING else AgentTaskStatus.RUNNING
        )
        with closing(connect_database(db_file, load_vector=False, must_exist=True)) as conn:
            conn.execute("BEGIN IMMEDIATE")
            try:
                updated = conn.execute(
                    "UPDATE agent_tasks SET status = ?, summary = ?, finished_at = ?, "
                    "error_json = ? WHERE task_id = ? AND status = ?",
                    (
                        status.value, summary, finished_at,
                        error.model_dump_json() if error is not None else None,
                        task_id, previous.value,
                    ),
                )
                conn.execute("COMMIT")
                return updated.rowcount == 1
            except BaseException:
                if conn.in_transaction:
                    conn.execute("ROLLBACK")
                raise

    def _complete_task(self, task_id: str, summary: str) -> None:
        if self._update_task_status(
            task_id, AgentTaskStatus.SUCCEEDED, summary=summary, finished_at=_now_iso()
        ):
            self.event_bus.publish(
                "task.completed",
                {
                    "task_id": task_id, "status": "succeeded",
                    "worktree_task_id": None, "summary": summary,
                },
                task_id=task_id,
            )
            self.event_bus.publish_invalidated(["/api/tasks"])

    def _execute_audit(
        self,
        *,
        file_path: str | None,
        section_id: str | None,
        mode: str,
        task_id: str | None = None,
        candidate_task_id: str | None = None,
    ) -> None:
        if task_id is not None:
            with self.event_bus.barrier():
                if not self._update_task_status(task_id, AgentTaskStatus.RUNNING):
                    return
                self.event_bus.publish(
                    "task.started",
                    {"task_id": task_id, "worktree_path": None, "base_commit": None},
                    task_id=task_id,
                )
                self.event_bus.publish_invalidated(["/api/tasks"])

        try:
            self._audit_current_document(
                file_path=file_path, section_id=section_id, mode=mode, task_id=task_id,
                candidate_task_id=candidate_task_id,
            )
        except Exception:
            _logger.exception("Background verification failed")
            if task_id is not None:
                error = TaskErrorDetail(error_code="ERR_INTERNAL", message="后台核验失败，请重试。")
                with self.event_bus.barrier():
                    if self._update_task_status(
                        task_id, AgentTaskStatus.FAILED, error=error, finished_at=_now_iso()
                    ):
                        self.event_bus.publish(
                            "task.failed",
                            {
                                "task_id": task_id, "error": error.model_dump(mode="json"),
                                "cleaned_worktree": True,
                            },
                            task_id=task_id,
                        )
                        self.event_bus.publish_invalidated(["/api/tasks"])

    def _audit_current_document(
        self,
        *,
        file_path: str | None,
        section_id: str | None,
        mode: str,
        task_id: str | None,
        candidate_task_id: str | None,
    ) -> None:
        if database_maintenance_pending(self.workspace):
            return
        doc_state = self._load_audit_document(candidate_task_id)
        if doc_state is None:
            return
        if doc_state.read_only:
            if task_id is not None:
                with self.event_bus.barrier():
                    self._complete_task(task_id, "当前文稿为只读，未执行核验。")
            return

        ensure_v2_m3_schema(self.workspace)
        snapshot_doc_sha = doc_state.doc_sha256
        target_files = (
            [file_path]
            if file_path and file_path in doc_state.file_contents
            else list(doc_state.files)
        )

        units_by_file: dict[str, list[_ClaimUnit]] = {}
        cited_keys: set[str] = set()
        for rel in target_files:
            content = doc_state.file_contents[rel]
            blocks = _parse_blocks(rel, content, doc_state.sections)
            file_units: list[_ClaimUnit] = []
            for block in blocks:
                if section_id is not None and block.section_id != section_id:
                    continue
                for unit in _split_claim_units(block):
                    file_units.append(unit)
                    cited_keys.update(unit.cite_keys)
            units_by_file[rel] = file_units

        db_file = database_path(self.workspace)
        with closing(connect_database(db_file, load_vector=False, must_exist=True)) as conn:
            conn.execute("BEGIN")
            try:
                snapshot_refs = _current_ref_versions(self.workspace, conn)
                citation_snapshots = _load_citation_snapshots(conn, cited_keys)
                manifest = _load_metric_manifest(self.workspace, conn)
            finally:
                if conn.in_transaction:
                    conn.execute("COMMIT")

        snapshot_manifest_sha = manifest[0] if manifest is not None else None
        metric_snapshot = _metric_entries(manifest)
        now = _now_iso()
        computed_by_file: dict[str, list[AuditAnnotation]] = {}
        for rel in target_files:
            file_doc_sha = snapshot_doc_sha
            items: list[AuditAnnotation] = []
            for unit in units_by_file[rel]:
                for cite_key in unit.cite_keys:
                    items.append(
                        _verify_citation_unit(
                            self.workspace,
                            None,
                            rel,
                            file_doc_sha,
                            unit,
                            cite_key,
                            now,
                            ref_snapshot=citation_snapshots.get(cite_key),
                        )
                    )
                items.extend(
                    _verify_metric_unit(
                        self.workspace,
                        rel,
                        file_doc_sha,
                        unit,
                        now,
                        metric_snapshot=metric_snapshot,
                    )
                )
                risk = _detect_synthesis_risk(
                    rel,
                    file_doc_sha,
                    unit,
                    now,
                    aggressive=(mode == "reviewer_attack"),
                )
                if risk is not None:
                    items.append(risk)
            computed_by_file[rel] = items

        # Enter workspace version barrier; discard if document or evidence changed mid-flight
        with self.event_bus.barrier(), workspace_publish_lock(self.workspace):
            latest_doc = self._load_audit_document(candidate_task_id)
            if latest_doc is None or latest_doc.doc_sha256 != snapshot_doc_sha:
                if task_id is not None:
                    self._complete_task(task_id, "文稿已更新，本轮结果已作废。")
                return

            with closing(
                connect_database(database_path(self.workspace), load_vector=False, must_exist=True)
            ) as conn:
                conn.execute("BEGIN IMMEDIATE")
                try:
                    if candidate_task_id is not None:
                        candidate = conn.execute(
                            "SELECT status, head_commit FROM worktree_tasks WHERE task_id = ?",
                            (candidate_task_id,),
                        ).fetchone()
                        if (
                            candidate is None
                            or candidate["status"] != WorktreeStatus.DIFF_READY.value
                            or candidate["head_commit"] != latest_doc.head_commit
                        ):
                            conn.execute("ROLLBACK")
                            return
                    if task_id is not None:
                        row = conn.execute(
                            "SELECT status FROM agent_tasks WHERE task_id = ?", (task_id,)
                        ).fetchone()
                        if row is None or row["status"] != AgentTaskStatus.RUNNING.value:
                            conn.execute("ROLLBACK")
                            return
                    evidence = _current_evidence_versions(self.workspace, conn)
                    if evidence != (snapshot_refs, snapshot_manifest_sha):
                        conn.execute("ROLLBACK")
                        if task_id is not None:
                            self._complete_task(task_id, "证据已更新，本轮结果已作废。")
                        self.schedule_debounced(
                            file_path=file_path, candidate_task_id=candidate_task_id
                        )
                        return
                    for rel, items in computed_by_file.items():
                        previous = {}
                        for row in conn.execute(
                            "SELECT * FROM audit_annotations WHERE file_path = ?", (rel,)
                        ):
                            existing = _row_to_audit_annotation(row)
                            previous[_result_identity(existing)] = existing
                        if section_id is None:
                            conn.execute(
                                "DELETE FROM audit_annotations WHERE file_path = ?",
                                (rel,),
                            )
                        else:
                            conn.execute(
                                "DELETE FROM audit_annotations "
                                "WHERE file_path = ? AND section_id = ?",
                                (rel, section_id),
                            )
                        for item in items:
                            old = previous.pop(_result_identity(item), None)
                            if old is not None and (
                                old.fact_fingerprint == item.fact_fingerprint
                                and old.evidence_version_key == item.evidence_version_key
                                and old.doc_sha256 == item.doc_sha256
                            ):
                                if (
                                    task_id is None and not old.recheck_recommended
                                    and (item.metric_ref is None or (
                                        old.metric_ref == item.metric_ref
                                        and old.status == item.status
                                    ))
                                ):
                                    item = old
                                else:
                                    item = item.model_copy(update={
                                        "annotation_id": old.annotation_id,
                                        "created_at": old.created_at,
                                        "recheck_recommended": old.recheck_recommended,
                                    })
                            else:
                                item = item.model_copy(update={"recheck_recommended": True})
                            _insert_audit_annotation(conn, item)
                        if mode == "fact_check":
                            for old in previous.values():
                                if (
                                    old.kind is AuditAnnotationKind.SYNTHESIS_RISK
                                    and (section_id is None or old.section_id == section_id)
                                    and _annotation_is_current(old, latest_doc, evidence)
                                ):
                                    _insert_audit_annotation(conn, old)
                    conn.execute("COMMIT")
                except BaseException:
                    if conn.in_transaction:
                        conn.execute("ROLLBACK")
                    raise

                all_rows = conn.execute("SELECT * FROM audit_annotations").fetchall()
                all_items = [
                    item for row in all_rows
                    if _annotation_is_current(item := _row_to_audit_annotation(row),
                                              latest_doc, evidence)
                ]

            counts = compute_audit_counts(all_items)
            for rel in computed_by_file:
                self.event_bus.publish(
                    "audit.updated",
                    {
                        "file_path": rel,
                        "doc_sha256": snapshot_doc_sha,
                        "annotations_count": sum(item.file_path == rel for item in all_items),
                        "counts": counts.model_dump(mode="json"),
                    },
                    task_id=candidate_task_id,
                )
            if candidate_task_id is not None:
                line = (
                    f"候选修改核验完成：{counts.verified} 条通过，{counts.warning} 条待复核，"
                    f"{counts.mismatch} 条冲突，{counts.risk} 条审稿风险。"
                )
                self.event_bus.publish(
                    "task.log",
                    {
                        "task_id": candidate_task_id, "stream": "system",
                        "line": line, "truncated": False,
                    },
                    task_id=candidate_task_id,
                )
                return
            if task_id is not None:
                self._complete_task(task_id, f"已完成 {len(all_items)} 条非阻塞核验")
            self.event_bus.publish_invalidated(["/api/audit/annotations"])

    def shutdown(self) -> None:
        with self._lock:
            self._shutdown = True
            for timer in self._timers.values():
                timer.cancel()
            self._timers.clear()
        self._executor.shutdown(wait=True, cancel_futures=True)


def generate_current_audit_annotations(
    workspace: str | Path | None,
    *,
    mode: str = "fact_check",
) -> list[AuditAnnotation]:
    """Deterministically (re)compute non-blocking annotations from current evidence.

    Uses the same citation, metric and synthesis checks as the background audit
    so Demo bootstrap never hand-writes verified excerpts, scores or row ids.
    """

    root = resolve_workspace(workspace)
    doc_state = load_document(root)
    if doc_state.read_only:
        return []
    ensure_v2_m3_schema(root)
    units_by_file: dict[str, list[_ClaimUnit]] = {}
    cited_keys: set[str] = set()
    for rel in doc_state.files:
        units = [
            unit
            for block in _parse_blocks(rel, doc_state.file_contents[rel], doc_state.sections)
            for unit in _split_claim_units(block)
        ]
        units_by_file[rel] = units
        for unit in units:
            cited_keys.update(unit.cite_keys)

    db_file = database_path(root)
    with closing(connect_database(db_file, load_vector=False, must_exist=True)) as conn:
        citation_snapshots = _load_citation_snapshots(conn, cited_keys)
        metric_snapshot = _metric_entries(_load_metric_manifest(root, conn))
        now = _now_iso()
        computed_by_file: dict[str, list[AuditAnnotation]] = {}
        for rel, units in units_by_file.items():
            items: list[AuditAnnotation] = []
            for unit in units:
                for cite_key in unit.cite_keys:
                    items.append(
                        _verify_citation_unit(
                            root,
                            None,
                            rel,
                            doc_state.doc_sha256,
                            unit,
                            cite_key,
                            now,
                            ref_snapshot=citation_snapshots.get(cite_key),
                        )
                    )
                items.extend(
                    _verify_metric_unit(
                        root,
                        rel,
                        doc_state.doc_sha256,
                        unit,
                        now,
                        metric_snapshot=metric_snapshot,
                    )
                )
                risk = _detect_synthesis_risk(
                    rel,
                    doc_state.doc_sha256,
                    unit,
                    now,
                    aggressive=(mode == "reviewer_attack"),
                )
                if risk is not None:
                    items.append(risk)
            computed_by_file[rel] = items

        conn.execute("BEGIN IMMEDIATE")
        try:
            for rel, items in computed_by_file.items():
                conn.execute("DELETE FROM audit_annotations WHERE file_path = ?", (rel,))
                for item in items:
                    _insert_audit_annotation(conn, item)
            conn.execute("COMMIT")
        except BaseException:
            if conn.in_transaction:
                conn.execute("ROLLBACK")
            raise
        rows = conn.execute(
            "SELECT * FROM audit_annotations ORDER BY file_path, char_start, kind"
        ).fetchall()
        return [_row_to_audit_annotation(row) for row in rows]


__all__ = [
    "DEFAULT_AUDIT_DEBOUNCE_SECONDS",
    "AuditAsyncError",
    "AuditManager",
    "compute_audit_counts",
    "compute_fact_fingerprint",
    "compute_pdf_highlight_boxes",
    "generate_current_audit_annotations",
    "get_audit_annotation",
    "invalidate_audit_for_evidence",
    "list_audit_annotations",
    "reanchor_audit_annotations",
]
