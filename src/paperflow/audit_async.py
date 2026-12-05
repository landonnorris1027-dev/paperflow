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
import re
import sqlite3
import threading
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing, suppress
from dataclasses import dataclass
from datetime import UTC, datetime
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any
from uuid import uuid4

import pymupdf
from rapidfuzz import fuzz

from paperflow.core.db import PaperFlowError, connect_database, database_path, resolve_workspace
from paperflow.core.db_migrate import ensure_v2_m3_schema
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
    DocumentSection,
    MetricVerificationDetail,
    PdfHighlightBox,
    SynthesisRiskDetail,
    SynthesisRiskType,
)
from paperflow.drafting import DocumentError, load_document, normalize_lf, sha256_lf
from paperflow.engines.assets import AssetError, load_locked_manifest
from paperflow.engines.refs import normalize_text, render_ref_page
from paperflow.engines.verifier import (
    _EN_NEGATION,
    _NUMBER_RE,
    _UNIT_RE,
    _ZH_NEGATION,
    ARTIFACT_RELATIVE_TOLERANCE,
    MIN_QUOTE_SCORE,
    _numeric_tokens,
    normalize_with_offsets,
)

DEFAULT_AUDIT_DEBOUNCE_SECONDS = 2.0

_ANCHOR_LINE_RE = re.compile(r"^\s*<!--\s*pf:sec=([A-Za-z0-9_.:-]+)\s*-->\s*$")
_HEADING_RE = re.compile(r"^(#{1,6})\s+(.+?)\s*$")
_FENCE_RE = re.compile(r"^\s*(```|~~~)")
_CITE_GROUP_RE = re.compile(r"\[([^\[\]]*@[A-Za-z0-9_.:#$%&+?<>~/!-]+[^\[\]]*)\]")
_CITE_KEY_RE = re.compile(
    r"(?<![A-Za-z0-9_\\])@(?:\{([^{}\s]+)\}|([A-Za-z0-9_](?:[A-Za-z0-9_.:#$%&+?<>~/!-]*[A-Za-z0-9_])?))"
)
_SENTENCE_SPLIT_RE = re.compile(
    r"(?<!\be\.g)(?<!\bi\.e)(?<!\bFig)(?<!\bTable)(?<!\bEq)(?<!\bDr)(?<!\bProf)"
    r"(?<!\d)\.(?=\s|$)|[。；;]|(?:\s+\b(?:but|whereas|while)\b\s+)|(?:而|但是)"
)
_LEADIN_RE = re.compile(
    r"\b(?:we\s+(?:observe|show|demonstrate|find|note|report)\s+(?:that\s+)?|"
    r"our\s+results\s+(?:show|demonstrate|indicate|suggest)\s+(?:that\s+)?|"
    r"it\s+is\s+(?:shown|observed|noted)\s+(?:that\s+)?|"
    r"(?:this|these)\s+(?:results?|findings?)\s+(?:show|demonstrate|indicate|suggest)\s+(?:that\s+)?|"
    r"(?:demonstrates?|shows?|indicates?|suggests?)\s+that\b|"
    r"the|an?)\b|"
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
_STOP_CONNECTORS = frozenset(
    {
        "is",
        "are",
        "was",
        "were",
        "be",
        "been",
        "being",
        "to",
        "with",
        "of",
        "in",
        "on",
        "at",
        "by",
        "for",
        "from",
        "as",
        "and",
        "or",
        "than",
    }
)
_TOKEN_SCAN_RE = re.compile(
    r">=|<=|!=|≈|>|<|=|"
    r"[+-]?(?:\d{1,3}(?:,\d{3})+|\d+)(?:\.\d+)?(?:\s*(?:%|°C|°F|ms|s|min|h|hr|kg|g|mg|ug|µg|mm|cm|km|m|kpa|mpa|pa|ml|l|ppm|ppb))?|"
    r"[A-Za-z][A-Za-z0-9_-]*|[\u4e00-\u9fff]+"
)
_NUMERIC_UNIT_SPLIT_RE = re.compile(
    r"^([+-]?(?:\d{1,3}(?:,\d{3})+|\d+)(?:\.\d+)?)\s*(.*)$"
)
_OVERCLAIM_RE = re.compile(
    r"\b(?:proves?|proving|always|never|universally|completely|guarantees?)\b|"
    r"(?:证明了|绝对|完全消除|必然导致|总是)",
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
    match = _NUMERIC_UNIT_SPLIT_RE.match(normalized.strip())
    if not match:
        return None
    num = match.group(1).replace(",", "")
    unit = match.group(2).strip().lower()
    return f"{num}{unit}" if unit else num


def compute_fact_fingerprint(claim_text: str) -> str:
    """Compute a claim-bound, relation- and order-sensitive SHA-256 fingerprint.

    Pure punctuation and rhetorical lead-in polishing preserves the fingerprint;
    swapping entity/number bindings (``A 10%, B 20%`` vs ``B 10%, A 20%``),
    reversing direction (``A outperforms B`` vs ``B outperforms A``), changing
    relations (``causes`` vs ``correlates`` or ``>`` vs ``<``), adding hedges
    (``causes`` vs ``may cause``), or flipping polarity changes the fingerprint.
    """

    normalized = (
        normalize_lf(claim_text)
        .replace("\u2212", "-")
        .replace("\u2013", "-")
        .replace("\uff05", "%")
    )
    clauses = [part.strip() for part in _SENTENCE_SPLIT_RE.split(normalized) if part.strip()]
    if not clauses:
        clauses = [normalized.strip()]

    bound_claims: list[dict[str, Any]] = []
    for clause in clauses:
        cite_keys = list(_extract_cite_keys(clause))
        clause_no_cites = _strip_citations(clause)
        stripped = _LEADIN_RE.sub(" ", clause_no_cites)
        polarity = (
            "neg"
            if (_EN_NEGATION.search(clause_no_cites) or _ZH_NEGATION.search(clause_no_cites))
            else "pos"
        )
        ordered_entities: list[str] = []
        relation_tokens: list[str] = []
        qualifiers: list[str] = []
        numbers_with_units: list[str] = []
        positional_sequence: list[str] = []

        for tok_match in _TOKEN_SCAN_RE.finditer(stripped):
            raw_tok = tok_match.group(0).strip()
            if not raw_tok:
                continue
            if raw_tok in {">=", "<=", "!=", "≈", ">", "<", "="}:
                relation_tokens.append(raw_tok)
                positional_sequence.append(f"rel:{raw_tok}")
                continue
            num_unit = _normalize_number_unit(raw_tok)
            if num_unit is not None and _NUMBER_RE.match(raw_tok):
                numbers_with_units.append(num_unit)
                positional_sequence.append(f"num:{num_unit}")
                continue
            low = raw_tok.lower()
            if low in _QUALIFIERS:
                qualifiers.append(low)
                positional_sequence.append(f"qual:{low}")
                continue
            if low in _RELATION_MAP:
                rel = _RELATION_MAP[low]
                relation_tokens.append(rel)
                positional_sequence.append(f"rel:{rel}")
                continue
            if low in _STOP_CONNECTORS:
                continue
            ordered_entities.append(low)
            positional_sequence.append(f"ent:{low}")

        bound_claims.append(
            {
                "ordered_entities": ordered_entities,
                "relation_tokens": relation_tokens,
                "qualifiers": qualifiers,
                "cite_keys": cite_keys,
                "numbers_with_units": numbers_with_units,
                "polarity": polarity,
                "positional_sequence": positional_sequence,
            }
        )

    payload = json.dumps(bound_claims, ensure_ascii=False, separators=(",", ":"))
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def _parse_blocks(
    file_path: str,
    content: str,
    sections: list[DocumentSection],
) -> list[_DocumentBlock]:
    lines = normalize_lf(content).split("\n")
    in_fence = False
    fence_marker = ""
    current_sec: str | None = sections[0].section_id if sections else None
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
    for match in _SENTENCE_SPLIT_RE.finditer(text):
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
            if not found and len(line) > 32:
                # Try shorter sliding phrases if wrapped across columns
                words = line.split()
                if len(words) >= 4:
                    found = page.search_for(" ".join(words[:5]))
            rects.extend(found)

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


def _best_pdf_page_match(
    conn: sqlite3.Connection,
    cite_key: str,
    claim_text: str,
) -> tuple[sqlite3.Row | None, float, str | None, bool, bool]:
    """Return ``(best_row, score, matched_excerpt, numeric_ok, polarity_ok)``."""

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
    if not rows:
        return None, 0.0, None, True, True

    query = normalize_text(_strip_citations(claim_text))
    if not query:
        return rows[0], 0.0, None, True, True
    stripped_query = _CLAIM_LEADIN_PREFIX_RE.sub("", query).strip()
    match_queries = [query]
    if stripped_query and stripped_query != query and len(stripped_query) >= 12:
        match_queries.append(stripped_query)
    claim_nums = _numeric_tokens(query)
    claim_neg = bool(_EN_NEGATION.search(query) or _ZH_NEGATION.search(query))

    best_row: sqlite3.Row | None = None
    best_rank = -1.0
    best_score = 0.0
    best_excerpt: str | None = None
    best_num_ok = True
    best_pol_ok = True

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

        window_text = norm_page[s:e] if e > s else norm_page
        window_nums = _numeric_tokens(window_text)
        num_ok = True
        if claim_nums:
            num_ok = all(tok in window_nums for tok in claim_nums)
            if not num_ok:
                # Check if the number appears in surrounding sentence window on same page
                wide_nums = _numeric_tokens(norm_page[max(0, s - 40) : min(len(norm_page), e + 40)])
                if not all(tok in wide_nums for tok in claim_nums):
                    num_ok = False
        window_neg = bool(_EN_NEGATION.search(window_text) or _ZH_NEGATION.search(window_text))
        pol_ok = claim_neg == window_neg
        rank = combined + (10.0 if num_ok else -15.0)
        if rank > best_rank:
            best_rank = rank
            best_row = row
            best_score = round(p_score, 2)
            best_excerpt = excerpt
            best_num_ok = num_ok
            best_pol_ok = pol_ok

    return best_row, best_score, best_excerpt, best_num_ok, best_pol_ok


def _verify_citation_unit(
    root: Path,
    conn: sqlite3.Connection,
    file_path: str,
    doc_sha256: str,
    unit: _ClaimUnit,
    cite_key: str,
    now: str,
) -> AuditAnnotation:
    ref_row = conn.execute(
        "SELECT cite_key, title, pdf_path, pdf_sha256, page_count "
        "FROM references_meta WHERE cite_key = ?",
        (cite_key,),
    ).fetchone()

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

    best_row, score, matched_excerpt, num_ok, pol_ok = _best_pdf_page_match(
        conn, cite_key, unit.target_text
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
    page_sha = str(best_row["pdf_sha256"])
    pdf_path = _resolve_stored_pdf(root, str(best_row["pdf_path"] or ""))

    if not num_ok:
        status = AuditAnnotationStatus.MISMATCH
        summary = f"@{cite_key} 第 {page_num} 页命中片段中的数值与正文表述不一致，请核对。"
    elif not pol_ok:
        status = AuditAnnotationStatus.MISMATCH
        summary = f"@{cite_key} 第 {page_num} 页原文极性（肯定/否定）与正文论断冲突。"
    elif score >= MIN_QUOTE_SCORE:
        status = AuditAnnotationStatus.VERIFIED
        summary = f"@{cite_key} 第 {page_num} 页命中原文支持（匹配度 {score:.0f}%）。"
    elif score >= 60.0:
        status = AuditAnnotationStatus.WARNING
        summary = f"@{cite_key} 第 {page_num} 页仅部分相似（匹配度 {score:.0f}%），建议复核原文。"
    else:
        status = AuditAnnotationStatus.MISMATCH
        summary = f"@{cite_key} 未能在第 {page_num} 页找到高置信度支撑片段（{score:.0f}%）。"

    image_cached = False
    if pdf_path.is_file():
        with suppress(PaperFlowError, OSError):
            render_ref_page(root, cite_key, page_num)
            image_cached = True

    boxes = (
        compute_pdf_highlight_boxes(pdf_path, page_num, matched_excerpt or "")
        if matched_excerpt and pdf_path.is_file()
        else []
    )

    return AuditAnnotation(
        annotation_id=uuid4().hex,
        file_path=file_path,
        section_id=unit.section_id,
        block_id=unit.block_id,
        doc_sha256=doc_sha256,
        evidence_version_key=page_sha,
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
        pdf_sha256=page_sha,
        matched_pdf_excerpt=matched_excerpt,
        match_score=score,
        page_image_url=f"/api/refs/{cite_key}/pages/{page_num}/image",
        page_image_cached=image_cached,
        highlight_boxes=boxes,
        created_at=now,
        updated_at=now,
    )


def _metric_values_match(claimed: Decimal, expected: Decimal) -> bool:
    if expected == Decimal("0"):
        return claimed == Decimal("0")
    return abs(claimed - expected) <= abs(expected) * ARTIFACT_RELATIVE_TOLERANCE


def _verify_metric_unit(
    root: Path,
    file_path: str,
    doc_sha256: str,
    unit: _ClaimUnit,
    now: str,
) -> list[AuditAnnotation]:
    try:
        locked = load_locked_manifest(root)
    except AssetError:
        return []

    manifest_sha = locked.manifest_sha256
    text_lower = unit.target_text.lower()
    claims_nums = _numeric_tokens(unit.target_text)
    if not claims_nums:
        return []

    results: list[AuditAnnotation] = []
    for asset in locked.manifest.assets:
        for metric in asset.metrics:
            key_tokens = [
                tok for tok in re.split(r"[_\-\s]+", metric.metric_key.lower()) if len(tok) >= 2
            ]
            if metric.metric_key.lower() not in text_lower and not (
                len(key_tokens) >= 2 and all(tok in text_lower for tok in key_tokens)
            ):
                continue
            claimed_val = None
            for tok in claims_nums:
                with suppress(InvalidOperation):
                    claimed_val = Decimal(tok)
                    break
            if claimed_val is None:
                continue
            expected_val = Decimal(str(metric.value))
            unit_match = _UNIT_RE.search(unit.target_text)
            claimed_unit = unit_match.group(0) if unit_match else ""
            if _metric_values_match(claimed_val, expected_val):
                unit_ok = (
                    not metric.unit
                    or not claimed_unit
                    or claimed_unit.lower() == metric.unit.lower()
                )
                status = (
                    AuditAnnotationStatus.VERIFIED
                    if unit_ok
                    else AuditAnnotationStatus.WARNING
                )
                summary = (
                    f"指标 {metric.metric_key}={float(claimed_val):g} 与已锁定实验记录一致。"
                    if status is AuditAnnotationStatus.VERIFIED
                    else (
                        f"指标 {metric.metric_key} 数值一致，"
                        f"但单位与实验记录（{metric.unit}）存在差异。"
                    )
                )
            else:
                status = AuditAnnotationStatus.MISMATCH
                summary = (
                    f"指标 {metric.metric_key} 正文数值 {float(claimed_val):g} "
                    f"与实验记录 {metric.value:g} {metric.unit} 不一致。"
                )

            results.append(
                AuditAnnotation(
                    annotation_id=uuid4().hex,
                    file_path=file_path,
                    section_id=unit.section_id,
                    block_id=unit.block_id,
                    doc_sha256=doc_sha256,
                    evidence_version_key=manifest_sha,
                    claim_key=f"{unit.claim_key}:metric:{metric.metric_key}",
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
                        table_id=asset.asset_id,
                        row_id=asset.asset_id,
                        metric_key=metric.metric_key,
                        claimed_value=float(claimed_val),
                        claimed_unit=claimed_unit,
                        claimed_stat_method="",
                        table_value=metric.value,
                        table_unit=metric.unit,
                        table_stat_method=metric.stat_method,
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


def compute_audit_counts(annotations: list[AuditAnnotation]) -> AuditCounts:
    counts = {"verified": 0, "warning": 0, "mismatch": 0, "risk": 0}
    for item in annotations:
        counts[item.status.value] = counts.get(item.status.value, 0) + 1
    return AuditCounts(**counts)


def _current_evidence_versions(
    root: Path,
    conn: sqlite3.Connection,
) -> tuple[dict[str, str], str | None]:
    refs: dict[str, str] = {}
    for row in conn.execute("SELECT cite_key, pdf_sha256 FROM references_meta").fetchall():
        sha = str(row["pdf_sha256"] or "")
        refs[str(row["cite_key"])] = sha if re.fullmatch(r"[0-9a-f]{64}", sha) else "missing_pdf"
    manifest_sha: str | None = None
    try:
        manifest_sha = load_locked_manifest(root, connection=conn).manifest_sha256
    except AssetError:
        manifest_sha = None
    return refs, manifest_sha


def _annotation_evidence_is_current(
    item: AuditAnnotation,
    ref_versions: dict[str, str],
    manifest_sha: str | None,
) -> bool:
    if item.kind is AuditAnnotationKind.CITATION:
        expected = ref_versions.get(item.cite_key or "", "missing_pdf")
        return item.evidence_version_key == expected
    if item.kind is AuditAnnotationKind.METRIC:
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
    ensure_v2_m3_schema(root)

    blocks = _parse_blocks(file_path, new_content, sections)
    units_by_fp: dict[str, list[_ClaimUnit]] = {}
    for block in blocks:
        for unit in _split_claim_units(block):
            units_by_fp.setdefault(unit.fact_fingerprint, []).append(unit)

    now = _now_iso()
    reanchored = 0
    invalidated = 0
    with closing(connect_database(db_file, load_vector=False, must_exist=True)) as conn:
        ref_versions, manifest_sha = _current_evidence_versions(root, conn)
        rows = conn.execute(
            "SELECT * FROM audit_annotations WHERE file_path = ?",
            (file_path,),
        ).fetchall()
        if not rows:
            return 0, 0

        existing = [_row_to_audit_annotation(r) for r in rows]
        kept: list[AuditAnnotation] = []
        used_unit_keys: set[tuple[str, str]] = set()
        for item in existing:
            if not _annotation_evidence_is_current(item, ref_versions, manifest_sha):
                invalidated += 1
                continue
            candidates = [
                u
                for u in units_by_fp.get(item.fact_fingerprint, [])
                if (u.block_id, u.claim_key) not in used_unit_keys
            ]
            if not candidates:
                invalidated += 1
                continue
            # Prefer exact block_id match or unique context match; never inherit if ambiguous
            matched: _ClaimUnit | None = None
            same_block = [u for u in candidates if u.block_id == item.block_id]
            if len(same_block) == 1:
                matched = same_block[0]
            elif len(candidates) == 1:
                matched = candidates[0]
            else:
                ctx_matches = [
                    u
                    for u in candidates
                    if fuzz.ratio(
                        item.context_before[-24:] + item.target_text + item.context_after[:24],
                        u.context_before[-24:] + u.target_text + u.context_after[:24],
                    )
                    >= 70.0
                ]
                if len(ctx_matches) == 1:
                    matched = ctx_matches[0]
            if matched is None:
                invalidated += 1
                continue

            used_unit_keys.add((matched.block_id, matched.claim_key))
            kept.append(
                item.model_copy(
                    update={
                        "section_id": matched.section_id,
                        "block_id": matched.block_id,
                        "doc_sha256": new_doc_sha256,
                        "claim_key": matched.claim_key,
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

        ref_versions, manifest_sha = _current_evidence_versions(root, conn)
        clauses: list[str] = []
        params: list[object] = []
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
            file_text = doc_state.file_contents.get(item.file_path)
            if file_text is None:
                stale_ids.append(item.annotation_id)
                continue
            expected_sha = (
                doc_state.doc_sha256 if len(doc_state.files) > 1 else sha256_lf(file_text)
            )
            if item.doc_sha256 != expected_sha or not _annotation_evidence_is_current(
                item, ref_versions, manifest_sha
            ):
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


def get_audit_annotation(workspace: str | Path | None, annotation_id: str) -> AuditAnnotation:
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
    if row is None:
        raise AuditAsyncError(
            "ERR_AUDIT_ANNOTATION_NOT_FOUND",
            f"未找到核验批注：{annotation_id}",
        )
    return _row_to_audit_annotation(row)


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
    ) -> None:
        key = f"{file_path or '*'}:{mode}"
        with self._lock:
            if self._shutdown:
                return
            old = self._timers.pop(key, None)
            if old is not None:
                old.cancel()
            timer = threading.Timer(
                self.debounce_seconds,
                self._submit_run,
                kwargs={"file_path": file_path, "section_id": section_id, "mode": mode},
            )
            timer.daemon = True
            self._timers[key] = timer
            timer.start()

    def _submit_run(
        self,
        *,
        file_path: str | None,
        section_id: str | None,
        mode: str,
        task_id: str | None = None,
    ) -> None:
        with self._lock:
            if self._shutdown:
                return
            self._timers.pop(f"{file_path or '*'}:{mode}", None)
            self._executor.submit(
                self._execute_audit,
                file_path=file_path,
                section_id=section_id,
                mode=mode,
                task_id=task_id,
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
    ) -> None:
        db_file = database_path(self.workspace)
        if not db_file.is_file():
            return
        with closing(connect_database(db_file, load_vector=False, must_exist=True)) as conn:
            conn.execute("BEGIN IMMEDIATE")
            try:
                conn.execute(
                    "UPDATE agent_tasks SET status = ?, summary = ?, finished_at = ? "
                    "WHERE task_id = ?",
                    (status.value, summary, finished_at, task_id),
                )
                conn.execute("COMMIT")
            except BaseException:
                if conn.in_transaction:
                    conn.execute("ROLLBACK")
                raise

    def _execute_audit(
        self,
        *,
        file_path: str | None,
        section_id: str | None,
        mode: str,
        task_id: str | None = None,
    ) -> None:
        if task_id is not None:
            self._update_task_status(task_id, AgentTaskStatus.RUNNING)
            with self.event_bus.barrier():
                self.event_bus.publish(
                    "task.started",
                    {"task_id": task_id, "worktree_path": None, "base_commit": None},
                    task_id=task_id,
                )
                self.event_bus.publish_invalidated(["/api/tasks"])

        try:
            doc_state = load_document(self.workspace)
        except DocumentError:
            if task_id is not None:
                self._update_task_status(
                    task_id,
                    AgentTaskStatus.SUCCEEDED,
                    summary="No manuscript found",
                    finished_at=_now_iso(),
                )
            return

        if doc_state.read_only:
            if task_id is not None:
                self._update_task_status(
                    task_id,
                    AgentTaskStatus.SUCCEEDED,
                    summary="Read-only compat",
                    finished_at=_now_iso(),
                )
            return

        ensure_v2_m3_schema(self.workspace)
        snapshot_doc_sha = doc_state.doc_sha256
        target_files = (
            [file_path]
            if file_path and file_path in doc_state.file_contents
            else list(doc_state.files)
        )

        db_file = database_path(self.workspace)
        with closing(connect_database(db_file, load_vector=False, must_exist=True)) as conn:
            snapshot_refs, snapshot_manifest_sha = _current_evidence_versions(self.workspace, conn)
            now = _now_iso()
            computed_by_file: dict[str, list[AuditAnnotation]] = {}
            for rel in target_files:
                content = doc_state.file_contents[rel]
                file_doc_sha = snapshot_doc_sha if len(doc_state.files) > 1 else sha256_lf(content)
                blocks = _parse_blocks(rel, content, doc_state.sections)
                items: list[AuditAnnotation] = []
                for block in blocks:
                    if section_id is not None and block.section_id != section_id:
                        continue
                    for unit in _split_claim_units(block):
                        for cite_key in unit.cite_keys:
                            items.append(
                                _verify_citation_unit(
                                    self.workspace,
                                    conn,
                                    rel,
                                    file_doc_sha,
                                    unit,
                                    cite_key,
                                    now,
                                )
                            )
                        items.extend(
                            _verify_metric_unit(self.workspace, rel, file_doc_sha, unit, now)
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
        with self.event_bus.barrier():
            try:
                latest_doc = load_document(self.workspace)
            except DocumentError:
                return
            if latest_doc.doc_sha256 != snapshot_doc_sha:
                # Stale audit result discarded silently per v2_api_contract.md §7.3
                if task_id is not None:
                    finished = _now_iso()
                    self._update_task_status(
                        task_id,
                        AgentTaskStatus.SUCCEEDED,
                        summary="Discarded stale audit after concurrent edit",
                        finished_at=finished,
                    )
                    self.event_bus.publish(
                        "task.completed",
                        {
                            "task_id": task_id,
                            "status": "succeeded",
                            "worktree_task_id": None,
                            "summary": "Discarded stale audit",
                        },
                        task_id=task_id,
                    )
                    self.event_bus.publish_invalidated(["/api/tasks"])
                return

            with closing(
                connect_database(database_path(self.workspace), load_vector=False, must_exist=True)
            ) as conn:
                latest_refs, latest_manifest_sha = _current_evidence_versions(self.workspace, conn)
                if latest_refs != snapshot_refs or latest_manifest_sha != snapshot_manifest_sha:
                    # Evidence updated mid-flight: discard stale result
                    return

                conn.execute("BEGIN IMMEDIATE")
                try:
                    for rel, items in computed_by_file.items():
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
                            _insert_audit_annotation(conn, item)
                    conn.execute("COMMIT")
                except BaseException:
                    if conn.in_transaction:
                        conn.execute("ROLLBACK")
                    raise

                all_rows = conn.execute("SELECT * FROM audit_annotations").fetchall()
                all_items = [_row_to_audit_annotation(r) for r in all_rows]

            counts = compute_audit_counts(all_items)
            for rel, items in computed_by_file.items():
                rel_sha = (
                    latest_doc.doc_sha256
                    if len(latest_doc.files) > 1
                    else sha256_lf(latest_doc.file_contents[rel])
                )
                self.event_bus.publish(
                    "audit.updated",
                    {
                        "file_path": rel,
                        "doc_sha256": rel_sha,
                        "annotations_count": len(items),
                        "counts": counts.model_dump(mode="json"),
                    },
                )
            invalidated_paths = ["/api/audit/annotations"]
            if task_id is not None:
                finished = _now_iso()
                summary = f"已完成 {len(all_items)} 条非阻塞核验"
                self._update_task_status(
                    task_id,
                    AgentTaskStatus.SUCCEEDED,
                    summary=summary,
                    finished_at=finished,
                )
                self.event_bus.publish(
                    "task.completed",
                    {
                        "task_id": task_id,
                        "status": "succeeded",
                        "worktree_task_id": None,
                        "summary": summary,
                    },
                    task_id=task_id,
                )
                invalidated_paths.append("/api/tasks")
            self.event_bus.publish_invalidated(invalidated_paths)

    def shutdown(self) -> None:
        with self._lock:
            self._shutdown = True
            for timer in self._timers.values():
                timer.cancel()
            self._timers.clear()
        self._executor.shutdown(wait=True, cancel_futures=True)


__all__ = [
    "DEFAULT_AUDIT_DEBOUNCE_SECONDS",
    "AuditAsyncError",
    "AuditManager",
    "compute_audit_counts",
    "compute_fact_fingerprint",
    "compute_pdf_highlight_boxes",
    "get_audit_annotation",
    "invalidate_audit_for_evidence",
    "list_audit_annotations",
    "reanchor_audit_annotations",
]
