"""R3 anchor location refresh, human verification, and rebuttal letter export."""

from __future__ import annotations

import hashlib
import json
import re
import shutil
import sqlite3
import subprocess
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path, PurePosixPath
from typing import Any
from uuid import UUID, uuid4

import pymupdf

from paperflow.core.db import ensure_rebuttal_r3_schema, resolve_workspace
from paperflow.core.models import (
    RebuttalAnchorRecord,
    RebuttalConcurrentConflict,
    RebuttalDiffReport,
    RebuttalExportBlocker,
    RebuttalItemRecord,
    RebuttalLetterExportAnchor,
    RebuttalLetterExportItem,
    RebuttalLetterExportRecord,
    RebuttalLetterMode,
    RebuttalLocationCandidate,
    RebuttalLocationConfirmInput,
    RebuttalLocationRecord,
    RebuttalLocationRefreshResult,
    RebuttalLocationSource,
    RebuttalLocationStatus,
    RebuttalLocationView,
    RebuttalPdfSpan,
    RebuttalRoundRecord,
    RebuttalStatus,
    RebuttalTreatment,
)
from paperflow.engines import rebuttal, rebuttal_diff

_SYNCTEX_TIMEOUT = 30
_MAX_SYNCTEX_LINE_SPAN = 30
_CJK_RE = re.compile(r"[\u4e00-\u9fff\u3400-\u4dbf\uf900-\ufaff]")
_TEX_WRAPPER_RE = re.compile(
    r"\\(?:textbf|textit|emph|underline|textrm|textsf|texttt|text|section|subsection|subsubsection|"
    r"paragraph|caption)\{([^{}]*)\}"
)


def _error(
    code: str,
    message: str,
    *,
    details: dict[str, Any] | None = None,
) -> rebuttal.RebuttalError:
    return rebuttal.RebuttalError(f"ERR_REBUTTAL_{code}", message, details=details)


def anchor_fingerprint(anchor: RebuttalAnchorRecord) -> str:
    """Return a deterministic SHA-256 fingerprint for an anchor's locating fields."""

    payload = {
        "tex_path": anchor.tex_path,
        "source_quote": anchor.source_quote,
        "context_before": anchor.context_before,
        "context_after": anchor.context_after,
        "visible_quote": anchor.visible_quote,
        "source_line_hint": anchor.source_line_hint,
    }
    encoded = json.dumps(
        payload, ensure_ascii=False, sort_keys=True, separators=(",", ":")
    ).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


@dataclass(frozen=True)
class _SourceMatch:
    tex_line_start: int
    tex_line_end: int
    start_offset: int
    end_offset: int


@dataclass(frozen=True)
class _PdfBodyLine:
    page: int
    line_index: int
    x0: float
    y0: float
    x1: float
    y1: float
    raw_text: str
    printed_line: int | None


@dataclass(frozen=True)
class _PdfPageInfo:
    page: int
    width: float
    height: float
    body_lines: tuple[_PdfBodyLine, ...]
    is_two_column: bool
    line_sequence_invalid: bool


@dataclass(frozen=True)
class _CharLineRef:
    page: int
    line_index: int


class _PdfDocumentIndex:
    """Extracted PyMuPDF body lines, margin line numbers, and searchable text."""

    def __init__(self, pdf_path: Path) -> None:
        self.pages: dict[int, _PdfPageInfo] = {}
        self.page_count: int = 0
        self._joined_text: str = ""
        self._char_refs: list[_CharLineRef | None] = []
        self._line_lookup: dict[tuple[int, int], _PdfBodyLine] = {}
        self._load(pdf_path)

    def _load(self, pdf_path: Path) -> None:
        page_items_type = list[tuple[float, float, float, float, str, float]]
        raw_pages: list[tuple[int, float, float, page_items_type]] = []
        try:
            with pymupdf.open(pdf_path) as doc:  # type: ignore[no-untyped-call]
                if not doc.is_pdf or doc.page_count < 1 or doc.is_encrypted or doc.is_repaired:
                    raise _error(
                        "LOC_FINGERPRINT",
                        f"Revised PDF is invalid or unreadable: {pdf_path.name}",
                    )
                self.page_count = doc.page_count
                for index in range(doc.page_count):
                    page = doc.load_page(index)
                    page_num = index + 1
                    rect = page.rect
                    extracted: list[tuple[float, float, float, float, str, float]] = []
                    data = page.get_text("dict")
                    for block in data.get("blocks", []):
                        if block.get("type", 0) != 0:
                            continue
                        for line in block.get("lines", []):
                            spans = line.get("spans", [])
                            text = "".join(str(span.get("text", "")) for span in spans)
                            if not text.strip():
                                continue
                            bbox = line.get("bbox", (0.0, 0.0, 0.0, 0.0))
                            sizes = [
                                float(span["size"])
                                for span in spans
                                if str(span.get("text", "")).strip() and "size" in span
                            ]
                            avg_size = sum(sizes) / len(sizes) if sizes else 10.0
                            extracted.append(
                                (
                                    float(bbox[0]),
                                    float(bbox[1]),
                                    float(bbox[2]),
                                    float(bbox[3]),
                                    text,
                                    avg_size,
                                )
                            )
                    raw_pages.append((page_num, float(rect.width), float(rect.height), extracted))
        except rebuttal.RebuttalError:
            raise
        except (RuntimeError, ValueError, OSError) as exc:
            raise _error("LOC_FINGERPRINT", f"Could not inspect revised PDF: {exc}") from exc

        # Estimate document-wide body horizontal edges as fallback for sparse pages.
        all_non_digit_x0: list[float] = []
        all_non_digit_x1: list[float] = []
        all_sizes: list[float] = []
        for _, _, height, items in raw_pages:
            for x0, y0, x1, _y1, text, size in items:
                stripped = text.strip()
                if not re.fullmatch(r"\d{1,5}", stripped) and height * 0.06 <= y0 <= height * 0.88:
                    all_non_digit_x0.append(x0)
                    all_non_digit_x1.append(x1)
                    all_sizes.append(size)
        doc_left = min(all_non_digit_x0) if all_non_digit_x0 else 72.0
        doc_right = max(all_non_digit_x1) if all_non_digit_x1 else 540.0
        doc_median_size = sorted(all_sizes)[len(all_sizes) // 2] if all_sizes else 10.0

        ordered_body_lines: list[_PdfBodyLine] = []
        for page_num, width, height, items in raw_pages:
            info = _classify_page_lines(
                page_num, width, height, items, doc_left, doc_right, doc_median_size
            )
            self.pages[page_num] = info
            for body_line in info.body_lines:
                self._line_lookup[(body_line.page, body_line.line_index)] = body_line
                ordered_body_lines.append(body_line)

        self._build_joined_text(ordered_body_lines)

    def _build_joined_text(self, lines: list[_PdfBodyLine]) -> None:
        chunks: list[str] = []
        refs: list[_CharLineRef | None] = []
        for index, line in enumerate(lines):
            text = line.raw_text.strip()
            if not text:
                continue
            ref = _CharLineRef(page=line.page, line_index=line.line_index)
            next_text = lines[index + 1].raw_text.strip() if index + 1 < len(lines) else ""
            soft_hyphen = (
                len(text) >= 2
                and text.endswith("-")
                and text[-2].isalpha()
                and bool(next_text)
                and next_text[0].isalpha()
            )
            emit = text[:-1] if soft_hyphen else text
            chunks.append(emit)
            refs.extend([ref] * len(emit))
            if (
                index + 1 < len(lines)
                and not soft_hyphen
                and not (
                    emit
                    and next_text
                    and _CJK_RE.match(emit[-1])
                    and _CJK_RE.match(next_text[0])
                )
            ):
                chunks.append(" ")
                refs.append(None)
        self._joined_text = "".join(chunks)
        self._char_refs = refs

    def find_visible_matches(self, quote: str) -> list[list[_PdfBodyLine]]:
        pattern = _visible_quote_regex(quote)
        if pattern is None or not self._joined_text:
            return []
        matches: list[list[_PdfBodyLine]] = []
        for hit in pattern.finditer(self._joined_text):
            seen: list[tuple[int, int]] = []
            seen_set: set[tuple[int, int]] = set()
            for pos in range(hit.start(), hit.end()):
                ref = self._char_refs[pos]
                if ref is None:
                    continue
                key = (ref.page, ref.line_index)
                if key not in seen_set:
                    seen_set.add(key)
                    seen.append(key)
            if seen:
                matches.append([self._line_lookup[key] for key in seen])
        return matches


def _classify_page_lines(
    page_num: int,
    width: float,
    height: float,
    items: list[tuple[float, float, float, float, str, float]],
    doc_left: float,
    doc_right: float,
    doc_median_size: float,
) -> _PdfPageInfo:
    # Separate body text lines from potential margin line numbers and page headers/footers.
    sorted_items = sorted(items, key=lambda item: (round(item[1], 1), item[0]))
    non_digit_items = [
        item
        for item in sorted_items
        if not re.fullmatch(r"\d{1,5}", item[4].strip())
    ]
    body_x0_vals = [
        item[0]
        for item in non_digit_items
        if len(item[4].strip()) > 3 and height * 0.06 <= item[1] <= height * 0.88
    ]
    body_x1_vals = [
        item[2]
        for item in non_digit_items
        if len(item[4].strip()) > 3 and height * 0.06 <= item[1] <= height * 0.88
    ]
    page_left = min(body_x0_vals) if body_x0_vals else doc_left
    page_right = max(body_x1_vals) if body_x1_vals else doc_right

    margin_candidates: list[tuple[float, float, float, float, int]] = []
    prelim_body: list[tuple[float, float, float, float, str, float]] = []

    for x0, y0, x1, y1, text, size in sorted_items:
        stripped = text.strip()
        is_pure_int = re.fullmatch(r"\d{1,5}", stripped) is not None
        is_margin_x = (x1 <= page_left - 1.5) or (x0 >= page_right + 1.5)
        is_small_or_body = size <= doc_median_size + 1.5
        if is_pure_int and is_margin_x and is_small_or_body and (x1 - x0) < 45.0:
            margin_candidates.append((x0, y0, x1, y1, int(stripped)))
            continue
        prelim_body.append((x0, y0, x1, y1, text, size))

    # Drop isolated footer/header page numbers outside the non-digit body vertical span.
    body_top = min((it[1] for it in non_digit_items), default=height * 0.1)
    body_bottom = max((it[3] for it in non_digit_items), default=height * 0.85)
    body_candidates: list[tuple[float, float, float, float, str, float]] = []
    for item in prelim_body:
        x0, y0, x1, y1, text, _ = item
        stripped = text.strip()
        is_isolated_page_num = re.fullmatch(r"\d{1,5}", stripped) is not None and (
            y0 >= body_bottom + 12.0 or y1 <= body_top - 12.0
        )
        if is_isolated_page_num:
            continue
        body_candidates.append(item)

    # Detect two-column layout before merging same-y segments: two columns rarely span page center.
    full_width_lines = [
        item
        for item in body_candidates
        if item[0] < width * 0.42 and item[2] > width * 0.58 and len(item[4].strip()) > 10
    ]
    left_lines = [b for b in body_candidates if b[2] < width * 0.48 and len(b[4].strip()) > 3]
    right_lines = [b for b in body_candidates if b[0] > width * 0.52 and len(b[4].strip()) > 3]
    is_two_column = False
    if len(left_lines) >= 3 and len(right_lines) >= 3 and len(full_width_lines) < 3:
        overlapping_pairs = sum(
            1
            for ll in left_lines
            if any(min(ll[3], rl[3]) - max(ll[1], rl[1]) > 0 for rl in right_lines)
        )
        if overlapping_pairs >= 3:
            is_two_column = True

    # On single-column pages, merge horizontal segments belonging to the same visual text line.
    if not is_two_column and body_candidates:
        merged_candidates: list[
            tuple[float, float, float, float, str, float]
        ] = [body_candidates[0]]
        for x0, y0, x1, y1, text, size in body_candidates[1:]:
            px0, py0, px1, py1, ptext, psize = merged_candidates[-1]
            if abs(y0 - py0) <= 2.5 and abs(y1 - py1) <= 2.5 and x0 >= px1 - 2.0:
                sep = "" if (ptext.endswith(" ") or text.startswith(" ")) else " "
                merged_candidates[-1] = (
                    min(px0, x0),
                    min(py0, y0),
                    max(px1, x1),
                    max(py1, y1),
                    f"{ptext}{sep}{text}",
                    (psize + size) / 2.0,
                )
            else:
                merged_candidates.append((x0, y0, x1, y1, text, size))
        body_candidates = merged_candidates

    # Pair each body line with a vertically aligned margin line number, if present.
    matched_numbers: list[tuple[int, int]] = []
    body_lines: list[_PdfBodyLine] = []
    for idx, (x0, y0, x1, y1, text, _) in enumerate(body_candidates):
        line_ymid = (y0 + y1) / 2.0
        line_h = max(y1 - y0, 8.0)
        tol = max(line_h * 0.75, 6.0)
        best_num: int | None = None
        best_dist = float("inf")
        for _mx0, my0, _mx1, my1, num in margin_candidates:
            m_ymid = (my0 + my1) / 2.0
            vert_overlap = min(y1, my1) - max(y0, my0)
            dist = abs(line_ymid - m_ymid)
            if (vert_overlap >= -2.0 or dist <= tol) and dist < best_dist:
                best_dist = dist
                best_num = num
        if best_num is not None:
            matched_numbers.append((idx, best_num))
        body_lines.append(
            _PdfBodyLine(
                page=page_num,
                line_index=idx,
                x0=x0,
                y0=y0,
                x1=x1,
                y1=y1,
                raw_text=text,
                printed_line=best_num,
            )
        )

    # Verify per-page monotonicity of paired printed line numbers (allow pagewise resets).
    line_sequence_invalid = False
    if len(matched_numbers) >= 2:
        prev_num = matched_numbers[0][1]
        for _, cur_num in matched_numbers[1:]:
            # Same-y lines can share a number; strictly decreasing is invalid.
            if cur_num < prev_num:
                line_sequence_invalid = True
                break
            prev_num = cur_num

    return _PdfPageInfo(
        page=page_num,
        width=width,
        height=height,
        body_lines=tuple(body_lines),
        is_two_column=is_two_column,
        line_sequence_invalid=line_sequence_invalid,
    )


def _derive_visible_quote(anchor: RebuttalAnchorRecord) -> str:
    if anchor.visible_quote is not None:
        return anchor.visible_quote
    text = anchor.source_quote
    for _ in range(3):
        updated = _TEX_WRAPPER_RE.sub(r"\1", text)
        if updated == text:
            break
        text = updated
    text = text.replace("``", '"').replace("''", '"').replace("---", "—").replace("--", "\u2013")
    text = text.replace("~", " ").replace(r"\%", "%").replace(r"\&", "&").replace(r"\_", "_")
    return text


def _visible_quote_regex(quote: str) -> re.Pattern[str] | None:
    cleaned = quote.strip()
    if not cleaned:
        return None
    parts: list[str] = []
    tokens = re.split(r"(\s+)", cleaned)
    for token in tokens:
        if not token:
            continue
        if token.isspace():
            parts.append(r"\s+")
            continue
        # Allow hyphenated tokens to match across soft/hard PDF line breaks, and CJK flexibility.
        sub_parts: list[str] = []
        for idx, ch in enumerate(token):
            if ch == "-":
                sub_parts.append(r"-?\s*")
            else:
                sub_parts.append(re.escape(ch))
                if idx + 1 < len(token) and _CJK_RE.match(ch) and _CJK_RE.match(token[idx + 1]):
                    sub_parts.append(r"\s*")
        parts.append("".join(sub_parts))
    return re.compile("".join(parts))


def _line_starts(text: str) -> list[int]:
    starts = [0]
    for index, ch in enumerate(text):
        if ch == "\n":
            starts.append(index + 1)
    return starts


def _offset_to_line(starts: list[int], offset: int) -> int:
    lo, hi = 0, len(starts) - 1
    while lo <= hi:
        mid = (lo + hi) // 2
        if starts[mid] <= offset:
            lo = mid + 1
        else:
            hi = mid - 1
    return hi + 1


def _is_in_tex_comment(text: str, offset: int) -> bool:
    line_start = text.rfind("\n", 0, offset) + 1
    segment = text[line_start:offset]
    i = 0
    while i < len(segment):
        if segment[i] == "\\":
            i += 2
            continue
        if segment[i] == "%":
            return True
        i += 1
    return False


def _context_matches(window: str, context: str, *, before: bool) -> bool:
    norm_ctx = context.replace("\r\n", "\n").replace("\r", "\n").strip()
    if not norm_ctx:
        return True
    if norm_ctx in window:
        return True
    collapsed_ctx = re.sub(r"\s+", " ", norm_ctx)
    collapsed_win = re.sub(r"\s+", " ", window)
    if before:
        return collapsed_ctx in collapsed_win
    return collapsed_ctx in collapsed_win


def _find_source_matches(tex_text: str, anchor: RebuttalAnchorRecord) -> list[_SourceMatch]:
    normalized = tex_text.replace("\r\n", "\n").replace("\r", "\n")
    quote = anchor.source_quote.replace("\r\n", "\n").replace("\r", "\n")
    ignore_comments = not quote.lstrip().startswith("%")
    starts = _line_starts(normalized)

    raw_hits: list[tuple[int, int]] = []
    pos = 0
    while True:
        found = normalized.find(quote, pos)
        if found == -1:
            break
        raw_hits.append((found, found + len(quote)))
        pos = found + max(len(quote), 1)

    if not raw_hits:
        tokens = [re.escape(part) for part in quote.strip().split()]
        if tokens:
            pattern = re.compile(r"\s+".join(tokens))
            raw_hits = [(hit.start(), hit.end()) for hit in pattern.finditer(normalized)]

    filtered: list[_SourceMatch] = []
    for start, end in raw_hits:
        if ignore_comments and _is_in_tex_comment(normalized, start):
            continue
        if anchor.context_before is not None and anchor.context_before.strip():
            win_len = max(len(anchor.context_before.strip()) * 2 + 80, 120)
            if not _context_matches(
                normalized[max(0, start - win_len) : start],
                anchor.context_before,
                before=True,
            ):
                continue
        if anchor.context_after is not None and anchor.context_after.strip():
            win_len = max(len(anchor.context_after.strip()) * 2 + 80, 120)
            if not _context_matches(
                normalized[end : min(len(normalized), end + win_len)],
                anchor.context_after,
                before=False,
            ):
                continue
        line_start = _offset_to_line(starts, start)
        line_end = _offset_to_line(starts, max(start, end - 1))
        filtered.append(
            _SourceMatch(
                tex_line_start=line_start,
                tex_line_end=line_end,
                start_offset=start,
                end_offset=end,
            )
        )
    return filtered


def _probe_synctex() -> str:
    exe = shutil.which("synctex")
    if exe is None:
        raise _error(
            "LOC_TOOL_MISSING",
            "Missing external tool 'synctex'. Install TeX/MiKTeX synctex CLI and retry.",
        )
    return exe


def _parse_synctex_output(stdout: str) -> list[RebuttalPdfSpan]:
    records: list[RebuttalPdfSpan] = []
    current: dict[str, str] = {}
    inside = False

    def flush() -> None:
        if not current:
            return
        try:
            page = int(current["Page"])
            h = float(current.get("h", current.get("x", "0")))
            v = float(current.get("v", current.get("y", "0")))
            w = max(float(current.get("W", "1")), 1.0)
            height = max(float(current.get("H", "4")), 4.0)
        except (KeyError, ValueError):
            current.clear()
            return
        if page >= 1:
            y0 = max(0.0, v - height)
            y1 = max(y0, v)
            records.append(
                RebuttalPdfSpan(
                    page=page,
                    x0=h,
                    y0=y0,
                    x1=h + w,
                    y1=y1,
                )
            )
        current.clear()

    for raw_line in stdout.splitlines():
        line = raw_line.strip()
        if line == "SyncTeX result begin":
            inside = True
            current.clear()
            continue
        if line == "SyncTeX result end":
            flush()
            inside = False
            continue
        if not inside or ":" not in line:
            continue
        key, value = line.split(":", maxsplit=1)
        if key == "Output" and current:
            flush()
        current[key] = value
    flush()
    return records


def _merge_synctex_boxes(boxes: list[RebuttalPdfSpan]) -> list[RebuttalPdfSpan]:
    if not boxes:
        return []
    by_page: dict[int, list[RebuttalPdfSpan]] = {}
    for box in boxes:
        by_page.setdefault(box.page, []).append(box)

    merged: list[RebuttalPdfSpan] = []
    for page in sorted(by_page):
        pending = sorted(by_page[page], key=lambda b: (b.y0, b.x0))
        groups: list[RebuttalPdfSpan] = []
        for box in pending:
            placed = False
            for idx, existing in enumerate(groups):
                y_overlap = min(existing.y1 + 4.0, box.y1 + 4.0) >= max(
                    existing.y0 - 4.0, box.y0 - 4.0
                )
                x_close = min(existing.x1 + 24.0, box.x1 + 24.0) >= max(
                    existing.x0 - 24.0, box.x0 - 24.0
                )
                if y_overlap and x_close:
                    groups[idx] = RebuttalPdfSpan(
                        page=page,
                        x0=min(existing.x0, box.x0),
                        y0=min(existing.y0, box.y0),
                        x1=max(existing.x1, box.x1),
                        y1=max(existing.y1, box.y1),
                    )
                    placed = True
                    break
            if not placed:
                groups.append(box)
        merged.extend(groups)
    return merged


def _synctex_lookup(
    synctex_exe: str,
    run_dir: Path,
    revised_pdf: Path,
    synctex_inputs: dict[str, str],
    target_rel_posix: str,
    line_start: int,
    line_end: int,
) -> tuple[list[RebuttalPdfSpan], str, str]:
    raw_inputs = sorted(
        raw for raw, mapped in synctex_inputs.items() if mapped == target_rel_posix
    )
    if not raw_inputs:
        return (
            [],
            "missing_synctex_input",
            f"SyncTeX has no input mapping for {target_rel_posix}.",
        )
    if line_end - line_start <= _MAX_SYNCTEX_LINE_SPAN:
        lines_to_query = list(range(line_start, line_end + 1))
    else:
        step = max(1, (line_end - line_start) // _MAX_SYNCTEX_LINE_SPAN)
        lines_to_query = sorted({*range(line_start, line_end + 1, step), line_end})

    collected: list[RebuttalPdfSpan] = []
    any_nonzero = False
    last_stderr = ""
    for raw_input in raw_inputs:
        for line_no in lines_to_query:
            try:
                proc = subprocess.run(
                    [
                        synctex_exe,
                        "view",
                        "-i",
                        f"{line_no}:0:{raw_input}",
                        "-o",
                        str(revised_pdf),
                    ],
                    cwd=run_dir,
                    capture_output=True,
                    timeout=_SYNCTEX_TIMEOUT,
                    shell=False,
                )
            except subprocess.TimeoutExpired as exc:
                raise _error(
                    "LOC_TIMEOUT",
                    f"synctex view timed out after {_SYNCTEX_TIMEOUT}s.",
                ) from exc
            except OSError as exc:
                raise _error("LOC_TOOL", f"Could not run synctex: {exc}") from exc
            if proc.returncode != 0:
                any_nonzero = True
                last_stderr = proc.stderr.decode("utf-8", errors="replace").strip()
                continue
            stdout = proc.stdout.decode("utf-8", errors="replace")
            collected.extend(_parse_synctex_output(stdout))

    merged = _merge_synctex_boxes(collected)
    if not merged:
        if any_nonzero:
            return (
                [],
                "synctex_error",
                f"SyncTeX lookup failed for {target_rel_posix}:{line_start}: {last_stderr}",
            )
        return (
            [],
            "synctex_no_records",
            f"SyncTeX returned exit 0 with no valid PDF boxes for {target_rel_posix}:{line_start}.",
        )
    return merged, "", ""


def _lines_overlap_synctex(
    body_lines: list[_PdfBodyLine], synctex_boxes: list[RebuttalPdfSpan]
) -> bool:
    for line in body_lines:
        for box in synctex_boxes:
            if line.page != box.page:
                continue
            y_overlap = min(line.y1 + 6.0, box.y1 + 6.0) >= max(line.y0 - 6.0, box.y0 - 6.0)
            x_overlap = min(line.x1 + 12.0, box.x1 + 20.0) >= max(line.x0 - 12.0, box.x0 - 20.0)
            if y_overlap and x_overlap:
                return True
    return False


def _group_pdf_spans(body_lines: list[_PdfBodyLine]) -> list[RebuttalPdfSpan]:
    by_page: dict[int, list[_PdfBodyLine]] = {}
    for line in body_lines:
        by_page.setdefault(line.page, []).append(line)
    spans: list[RebuttalPdfSpan] = []
    for page in sorted(by_page):
        lines = by_page[page]
        nums = [line.printed_line for line in lines if line.printed_line is not None]
        spans.append(
            RebuttalPdfSpan(
                page=page,
                x0=min(line.x0 for line in lines),
                y0=min(line.y0 for line in lines),
                x1=max(line.x1 for line in lines),
                y1=max(line.y1 for line in lines),
                printed_line_start=min(nums) if nums else None,
                printed_line_end=max(nums) if nums else None,
                matched_text=" ".join(line.raw_text.strip() for line in lines),
            )
        )
    return spans


def _locate_anchor(
    anchor: RebuttalAnchorRecord,
    *,
    report: RebuttalDiffReport,
    run_dir: Path,
    pdf_index: _PdfDocumentIndex,
    synctex_exe: str,
) -> dict[str, Any]:
    assert report.main_file is not None and report.revised_tree is not None
    main_dir = PurePosixPath(report.main_file).parent
    rel_posix = (main_dir / anchor.tex_path).as_posix()
    snapshot_root = run_dir / report.revised_tree
    tex_disk = snapshot_root / Path(*rel_posix.split("/"))

    if rel_posix not in report.revised_files or not tex_disk.is_file():
        return {
            "status": RebuttalLocationStatus.UNRESOLVED,
            "diagnostic_code": "source_file_missing",
            "diagnostic_message": f"Revised snapshot does not contain {rel_posix}.",
        }

    tex_text = tex_disk.read_text(encoding="utf-8", errors="replace")
    source_matches = _find_source_matches(tex_text, anchor)
    if not source_matches:
        return {
            "status": RebuttalLocationStatus.UNRESOLVED,
            "diagnostic_code": "source_quote_not_found",
            "diagnostic_message": (
                f"Could not find source_quote in {anchor.tex_path} with the given context."
            ),
        }

    revised_pdf = run_dir / report.artifacts["revised_pdf"].path
    visible_query = _derive_visible_quote(anchor)
    visible_hits = pdf_index.find_visible_matches(visible_query)

    candidates: list[RebuttalLocationCandidate] = []
    last_diag_code = "visible_quote_not_found"
    last_diag_msg = f"Visible quote was not matched in revised PDF near {anchor.tex_path}."

    for match in source_matches:
        boxes, sync_code, sync_msg = _synctex_lookup(
            synctex_exe,
            run_dir,
            revised_pdf,
            report.synctex_inputs,
            rel_posix,
            match.tex_line_start,
            match.tex_line_end,
        )
        if not boxes:
            last_diag_code, last_diag_msg = sync_code, sync_msg
            continue

        matched_occurrences = [
            occ for occ in visible_hits if _lines_overlap_synctex(occ, boxes)
        ]
        if not matched_occurrences:
            last_diag_code = "visible_quote_not_found"
            last_diag_msg = (
                f"SyncTeX resolved {anchor.tex_path}:{match.tex_line_start}, "
                "but the visible quote was not found in that PDF region."
            )
            continue

        for occ in matched_occurrences:
            spans = _group_pdf_spans(occ)
            page_start, page_end = spans[0].page, spans[-1].page
            excerpt = " ".join(line.raw_text.strip() for line in occ)
            pages_involved = [pdf_index.pages[p] for p in sorted({line.page for line in occ})]
            two_col = any(p.is_two_column for p in pages_involved)
            seq_bad = any(p.line_sequence_invalid for p in pages_involved)

            first_num = occ[0].printed_line
            last_num = occ[-1].printed_line
            all_none = all(line.printed_line is None for line in occ)
            has_valid_lines = (
                not two_col
                and not seq_bad
                and first_num is not None
                and last_num is not None
            )
            reason = ""
            if two_col:
                reason = "two_column_review"
            elif seq_bad:
                reason = "line_sequence_invalid"
            elif not all_none and (first_num is None or last_num is None):
                reason = "partial_line_numbers"

            has_printed_lines_vals = first_num is not None and last_num is not None
            candidates.append(
                RebuttalLocationCandidate(
                    candidate_index=len(candidates) + 1,
                    tex_path=anchor.tex_path,
                    tex_line_start=match.tex_line_start,
                    tex_line_end=match.tex_line_end,
                    pdf_page_start=page_start,
                    pdf_page_end=page_end,
                    printed_line_start=first_num if has_printed_lines_vals else None,
                    printed_line_end=last_num if has_printed_lines_vals else None,
                    has_printed_lines=has_valid_lines,
                    pdf_spans=spans,
                    synctex_boxes=boxes,
                    matched_pdf_excerpt=excerpt,
                    reason=reason,
                )
            )

    if not candidates:
        single_match = source_matches[0] if len(source_matches) == 1 else None
        return {
            "status": RebuttalLocationStatus.UNRESOLVED,
            "tex_line_start": single_match.tex_line_start if single_match is not None else None,
            "tex_line_end": single_match.tex_line_end if single_match is not None else None,
            "diagnostic_code": last_diag_code,
            "diagnostic_message": last_diag_msg,
        }

    if len(candidates) > 1 or len(source_matches) > 1:
        code = "duplicate_source_match" if len(source_matches) > 1 else "multiple_pdf_matches"
        annotated = [
            cand.model_copy(update={"reason": cand.reason or code})
            for cand in candidates
        ]
        return {
            "status": RebuttalLocationStatus.AMBIGUOUS,
            "diagnostic_code": code,
            "diagnostic_message": (
                f"Found {len(annotated)} candidate locations for {anchor.tex_path}; "
                "manual selection is required."
            ),
            "candidates": annotated,
        }

    only = candidates[0]
    if only.reason in {"two_column_review", "line_sequence_invalid", "partial_line_numbers"}:
        return {
            "status": RebuttalLocationStatus.AMBIGUOUS,
            "tex_line_start": only.tex_line_start,
            "tex_line_end": only.tex_line_end,
            "pdf_page_start": only.pdf_page_start,
            "pdf_page_end": only.pdf_page_end,
            "printed_line_start": only.printed_line_start,
            "printed_line_end": only.printed_line_end,
            "pdf_spans": only.pdf_spans,
            "synctex_boxes": only.synctex_boxes,
            "matched_pdf_excerpt": only.matched_pdf_excerpt,
            "diagnostic_code": only.reason,
            "diagnostic_message": (
                f"Candidate at {anchor.tex_path}:{only.tex_line_start} "
                f"requires manual review ({only.reason})."
            ),
            "candidates": [only],
        }

    if only.has_printed_lines:
        return {
            "status": RebuttalLocationStatus.VERIFIED_LINE,
            "tex_line_start": only.tex_line_start,
            "tex_line_end": only.tex_line_end,
            "pdf_page_start": only.pdf_page_start,
            "pdf_page_end": only.pdf_page_end,
            "printed_line_start": only.printed_line_start,
            "printed_line_end": only.printed_line_end,
            "pdf_spans": only.pdf_spans,
            "synctex_boxes": only.synctex_boxes,
            "matched_pdf_excerpt": only.matched_pdf_excerpt,
            "diagnostic_code": "ok",
            "diagnostic_message": (
                "Verified TeX source, PDF page/coordinates, and printed margin line numbers."
            ),
            "candidates": [only],
        }

    return {
        "status": RebuttalLocationStatus.PAGE_ONLY,
        "tex_line_start": only.tex_line_start,
        "tex_line_end": only.tex_line_end,
        "pdf_page_start": only.pdf_page_start,
        "pdf_page_end": only.pdf_page_end,
        "printed_line_start": None,
        "printed_line_end": None,
        "pdf_spans": only.pdf_spans,
        "synctex_boxes": only.synctex_boxes,
        "matched_pdf_excerpt": only.matched_pdf_excerpt,
        "diagnostic_code": "page_only_no_line_numbers",
        "diagnostic_message": (
            "Verified PDF page and visible quote, but no printed margin line numbers were found."
        ),
        "candidates": [only],
    }


def _load_verified_run(root: Path, round_id: UUID, run_id: UUID) -> tuple[Path, RebuttalDiffReport]:
    round_id = rebuttal._UUID4.validate_python(round_id)
    run_id = rebuttal._UUID4.validate_python(run_id)
    try:
        report = rebuttal_diff.show_diff(root, run_id)
    except rebuttal.RebuttalError as exc:
        if exc.code == "ERR_REBUTTAL_DIFF_RECORD":
            raise _error("LOC_FINGERPRINT", str(exc)) from exc
        raise
    if report.round_id != round_id:
        raise _error(
            "LOC_RUN_MISMATCH",
            f"Run {run_id} belongs to round {report.round_id}, not {round_id}.",
        )
    if report.status != "succeeded" or report.failure is not None:
        raise _error(
            "LOC_BUILD_FAILED",
            f"Run {run_id} did not succeed; only succeeded R2 builds can be used.",
        )
    run_dir = root / "rebuttal" / "runs" / str(run_id)
    try:
        rebuttal_diff._check_published(run_dir, report)
    except rebuttal.RebuttalError as exc:
        raise _error("LOC_FINGERPRINT", str(exc)) from exc
    return run_dir, report


def _latest_locations_by_anchor(
    connection: sqlite3.Connection, round_id: UUID
) -> dict[tuple[UUID, UUID], RebuttalLocationRecord]:
    if not rebuttal._table_exists(connection, "anchor_locations"):
        return {}
    rows = connection.execute(
        """
        SELECT record_json FROM anchor_locations
        WHERE round_id = ?
        ORDER BY location_version DESC, created_at DESC
        """,
        (str(round_id),),
    ).fetchall()
    latest: dict[tuple[UUID, UUID], RebuttalLocationRecord] = {}
    for row in rows:
        record = RebuttalLocationRecord.model_validate_json(row["record_json"])
        key = (record.item_id, record.anchor_id)
        if key not in latest:
            latest[key] = record
    return latest


def _next_anchor_version(connection: sqlite3.Connection, anchor_id: UUID) -> int:
    row = connection.execute(
        "SELECT COALESCE(MAX(location_version), 0) FROM anchor_locations WHERE anchor_id = ?",
        (str(anchor_id),),
    ).fetchone()
    return int(row[0]) + 1 if row is not None else 1


def _insert_location(connection: sqlite3.Connection, record: RebuttalLocationRecord) -> None:
    connection.execute(
        """
        INSERT INTO anchor_locations (
            location_id, location_version, round_id, item_id, item_version,
            anchor_id, anchor_fingerprint, run_id, revised_commit, revised_pdf_sha256,
            status, source, page_only_approved, manual_note, selected_candidate_index,
            reviewed_at, tex_path, tex_line_start, tex_line_end,
            pdf_page_start, pdf_page_end, printed_line_start, printed_line_end,
            diagnostic_code, diagnostic_message, matched_pdf_excerpt,
            record_json, created_at
        ) VALUES (
            ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?
        )
        """,
        (
            str(record.location_id),
            record.location_version,
            str(record.round_id),
            str(record.item_id),
            record.item_version,
            str(record.anchor_id),
            record.anchor_fingerprint,
            str(record.run_id),
            record.revised_commit,
            record.revised_pdf_sha256,
            record.status.value,
            record.source.value,
            1 if record.page_only_approved else 0,
            record.manual_note,
            record.selected_candidate_index,
            record.reviewed_at.isoformat() if record.reviewed_at is not None else None,
            record.tex_path,
            record.tex_line_start,
            record.tex_line_end,
            record.pdf_page_start,
            record.pdf_page_end,
            record.printed_line_start,
            record.printed_line_end,
            record.diagnostic_code,
            record.diagnostic_message,
            record.matched_pdf_excerpt,
            record.model_dump_json(),
            record.created_at.isoformat(),
        ),
    )


def _evaluate_staleness(
    record: RebuttalLocationRecord,
    *,
    item: RebuttalItemRecord | None,
    anchor: RebuttalAnchorRecord | None,
    run_report: RebuttalDiffReport | None,
) -> tuple[bool, list[str]]:
    reasons: list[str] = []
    if item is None:
        reasons.append("item_missing")
    elif item.treatment is not RebuttalTreatment.MANUSCRIPT_CHANGE and anchor is None:
        reasons.append("item_explain_only")
    if anchor is None:
        reasons.append("anchor_removed")
    else:
        fp = anchor_fingerprint(anchor)
        if record.anchor_fingerprint != fp:
            reasons.append("anchor_changed")
    if run_report is not None:
        revised_pdf = run_report.artifacts.get("revised_pdf")
        if record.run_id != run_report.run_id:
            reasons.append("build_changed")
        if run_report.revised_commit and record.revised_commit != run_report.revised_commit:
            reasons.append("revised_commit_changed")
        if revised_pdf is not None and record.revised_pdf_sha256 != revised_pdf.sha256:
            reasons.append("pdf_fingerprint_changed")
    return (len(reasons) == 0, reasons)


def _build_view(
    record: RebuttalLocationRecord,
    *,
    item: RebuttalItemRecord | None,
    anchor: RebuttalAnchorRecord | None,
    run_report: RebuttalDiffReport | None,
    fallback_reviewer: str = "(deleted)",
    fallback_order: int = 1,
) -> RebuttalLocationView:
    is_current, reasons = _evaluate_staleness(
        record, item=item, anchor=anchor, run_report=run_report
    )
    return RebuttalLocationView(
        location=record,
        reviewer=item.reviewer if item is not None else fallback_reviewer,
        order=item.order if item is not None else fallback_order,
        is_current=is_current,
        stale_reasons=reasons,
        current_item_version=item.version if item is not None else None,
        current_anchor_fingerprint=anchor_fingerprint(anchor) if anchor is not None else None,
    )


def _same_auto_result(existing: RebuttalLocationRecord, computed: dict[str, Any]) -> bool:
    fields = (
        "status",
        "tex_line_start",
        "tex_line_end",
        "pdf_page_start",
        "pdf_page_end",
        "printed_line_start",
        "printed_line_end",
        "pdf_spans",
        "synctex_boxes",
        "matched_pdf_excerpt",
        "diagnostic_code",
        "diagnostic_message",
        "candidates",
    )
    for field in fields:
        if field in {"pdf_spans", "synctex_boxes", "candidates"}:
            default: Any = []
        elif field in {"matched_pdf_excerpt", "diagnostic_code", "diagnostic_message"}:
            default = ""
        else:
            default = None
        if getattr(existing, field) != computed.get(field, default):
            return False
    return True


def refresh_locations(
    workspace: Path,
    round_id: UUID,
    run_id: UUID,
    *,
    force: bool = False,
    _before_commit: Callable[[], None] | None = None,
) -> RebuttalLocationRefreshResult:
    """Refresh anchor locations against an R2 build while rejecting stale concurrent writes."""

    round_id = rebuttal._UUID4.validate_python(round_id)
    run_id = rebuttal._UUID4.validate_python(run_id)
    root = resolve_workspace(workspace)
    run_dir, report = _load_verified_run(root, round_id, run_id)
    assert report.revised_commit is not None
    revised_pdf_sha256 = report.artifacts["revised_pdf"].sha256
    revised_pdf = run_dir / report.artifacts["revised_pdf"].path
    synctex_exe = _probe_synctex()

    with rebuttal._connection(root) as connection:
        rebuttal._require_round(connection, round_id)
        snapshot_items = rebuttal.list_items(root, round_id)

    pdf_index = _PdfDocumentIndex(revised_pdf)

    # Compute candidate locations outside any SQLite write transaction.
    computed_by_item: dict[UUID, dict[UUID, tuple[RebuttalAnchorRecord, str, dict[str, Any]]]] = {}
    skipped_explain_only = 0
    for item in snapshot_items:
        if item.treatment is RebuttalTreatment.EXPLAIN_ONLY:
            skipped_explain_only += 1
            continue
        per_anchor: dict[UUID, tuple[RebuttalAnchorRecord, str, dict[str, Any]]] = {}
        for anchor in item.anchors:
            fp = anchor_fingerprint(anchor)
            outcome = _locate_anchor(
                anchor,
                report=report,
                run_dir=run_dir,
                pdf_index=pdf_index,
                synctex_exe=synctex_exe,
            )
            per_anchor[anchor.anchor_id] = (anchor, fp, outcome)
        computed_by_item[item.item_id] = per_anchor

    if _before_commit is not None:
        _before_commit()

    abandoned_items: list[RebuttalConcurrentConflict] = []
    preserved_manual: list[UUID] = []
    result_views: list[RebuttalLocationView] = []
    now = datetime.now(UTC)

    with rebuttal._connection(root, write=True) as connection:
        ensure_rebuttal_r3_schema(connection)
        rebuttal._require_round(connection, round_id)
        latest_existing = _latest_locations_by_anchor(connection, round_id)

        for snapshot_item in snapshot_items:
            if snapshot_item.item_id not in computed_by_item:
                continue
            try:
                current_item = rebuttal._get_item(connection, snapshot_item.item_id)
            except rebuttal.RebuttalError:
                abandoned_items.append(
                    RebuttalConcurrentConflict(
                        item_id=snapshot_item.item_id,
                        reviewer=snapshot_item.reviewer,
                        order=snapshot_item.order,
                        expected_version=snapshot_item.version,
                        current_version=None,
                        reason="item_deleted_during_refresh",
                    )
                )
                continue

            if current_item.version != snapshot_item.version:
                abandoned_items.append(
                    RebuttalConcurrentConflict(
                        item_id=snapshot_item.item_id,
                        reviewer=current_item.reviewer,
                        order=current_item.order,
                        expected_version=snapshot_item.version,
                        current_version=current_item.version,
                        reason="concurrent_item_edit",
                    )
                )
                continue

            per_anchor = computed_by_item[snapshot_item.item_id]
            for anchor, fp, outcome in per_anchor.values():
                existing = latest_existing.get((current_item.item_id, anchor.anchor_id))
                matches_binding = (
                    existing is not None
                    and existing.run_id == run_id
                    and existing.revised_commit == report.revised_commit
                    and existing.revised_pdf_sha256 == revised_pdf_sha256
                    and existing.anchor_fingerprint == fp
                )
                if matches_binding and existing is not None:
                    if existing.source is RebuttalLocationSource.MANUAL and not force:
                        preserved_manual.append(anchor.anchor_id)
                        result_views.append(
                            _build_view(
                                existing,
                                item=current_item,
                                anchor=anchor,
                                run_report=report,
                            )
                        )
                        continue
                    if (
                        existing.source is RebuttalLocationSource.AUTO
                        and _same_auto_result(existing, outcome)
                    ):
                        result_views.append(
                            _build_view(
                                existing,
                                item=current_item,
                                anchor=anchor,
                                run_report=report,
                            )
                        )
                        continue

                version = _next_anchor_version(connection, anchor.anchor_id)
                record = RebuttalLocationRecord(
                    location_id=uuid4(),
                    location_version=version,
                    round_id=round_id,
                    item_id=current_item.item_id,
                    item_version=current_item.version,
                    anchor_id=anchor.anchor_id,
                    anchor_fingerprint=fp,
                    run_id=run_id,
                    revised_commit=report.revised_commit,
                    revised_pdf_sha256=revised_pdf_sha256,
                    status=outcome["status"],
                    source=RebuttalLocationSource.AUTO,
                    page_only_approved=False,
                    manual_note=None,
                    selected_candidate_index=None,
                    reviewed_at=None,
                    tex_path=anchor.tex_path,
                    tex_line_start=outcome.get("tex_line_start"),
                    tex_line_end=outcome.get("tex_line_end"),
                    pdf_page_start=outcome.get("pdf_page_start"),
                    pdf_page_end=outcome.get("pdf_page_end"),
                    printed_line_start=outcome.get("printed_line_start"),
                    printed_line_end=outcome.get("printed_line_end"),
                    pdf_spans=outcome.get("pdf_spans", []),
                    synctex_boxes=outcome.get("synctex_boxes", []),
                    matched_pdf_excerpt=outcome.get("matched_pdf_excerpt", ""),
                    diagnostic_code=outcome.get("diagnostic_code", ""),
                    diagnostic_message=outcome.get("diagnostic_message", ""),
                    candidates=outcome.get("candidates", []),
                    created_at=now,
                )
                _insert_location(connection, record)
                result_views.append(
                    _build_view(record, item=current_item, anchor=anchor, run_report=report)
                )

    summary = {
        status.value: sum(1 for view in result_views if view.location.status is status)
        for status in RebuttalLocationStatus
    }
    summary["abandoned"] = len(abandoned_items)
    summary["skipped_explain_only"] = skipped_explain_only
    return RebuttalLocationRefreshResult(
        round_id=round_id,
        run_id=run_id,
        revised_commit=report.revised_commit,
        revised_pdf_sha256=revised_pdf_sha256,
        refreshed_at=now,
        locations=result_views,
        abandoned_items=abandoned_items,
        preserved_manual=preserved_manual,
        summary=summary,
    )


def list_locations(
    workspace: Path,
    round_id: UUID,
    *,
    run_id: UUID | None = None,
    include_stale: bool = False,
) -> list[RebuttalLocationView]:
    """Read stored location records for a round, marking staleness against current anchors/run."""

    round_id = rebuttal._UUID4.validate_python(round_id)
    if run_id is not None:
        run_id = rebuttal._UUID4.validate_python(run_id)
    root = resolve_workspace(workspace)
    run_report: RebuttalDiffReport | None = None
    if run_id is not None:
        _, run_report = _load_verified_run(root, round_id, run_id)

    with rebuttal._connection(root) as connection:
        if not rebuttal._table_exists(connection, "rebuttal_rounds"):
            return []
        rebuttal._require_round(connection, round_id)
        if not rebuttal._table_exists(connection, "anchor_locations"):
            return []
        items = rebuttal.list_items(root, round_id)
        items_by_id = {item.item_id: item for item in items}
        anchors_by_id: dict[tuple[UUID, UUID], tuple[RebuttalItemRecord, RebuttalAnchorRecord]] = {}
        for item in items:
            for anchor in item.anchors:
                anchors_by_id[item.item_id, anchor.anchor_id] = (item, anchor)

        rows = connection.execute(
            """
            SELECT record_json FROM anchor_locations
            WHERE round_id = ?
            ORDER BY location_version DESC, created_at DESC
            """,
            (str(round_id),),
        ).fetchall()

    views: list[RebuttalLocationView] = []
    seen_anchors: set[tuple[UUID, UUID]] = set()
    for row in rows:
        record = RebuttalLocationRecord.model_validate_json(row["record_json"])
        key = (record.item_id, record.anchor_id)
        superseded = key in seen_anchors
        if not include_stale and superseded:
            continue
        seen_anchors.add(key)
        owner_pair = anchors_by_id.get(key)
        owner_item: RebuttalItemRecord | None = (
            owner_pair[0] if owner_pair is not None else items_by_id.get(record.item_id)
        )
        owner_anchor: RebuttalAnchorRecord | None = (
            owner_pair[1] if owner_pair is not None else None
        )
        view = _build_view(
            record,
            item=owner_item,
            anchor=owner_anchor,
            run_report=run_report,
        )
        if superseded:
            view = view.model_copy(update={
                "is_current": False,
                "stale_reasons": [*view.stale_reasons, "location_superseded"],
            })
        if include_stale or view.is_current:
            views.append(view)

    views.sort(
        key=lambda v: (
            v.reviewer,
            v.order,
            str(v.location.anchor_id),
            -v.location.location_version,
        )
    )
    return views


def confirm_location(
    workspace: Path,
    round_id: UUID,
    request: RebuttalLocationConfirmInput,
) -> RebuttalLocationView:
    """Persist a human-verified candidate selection, page-only approval, or manual coordinates."""

    round_id = rebuttal._UUID4.validate_python(round_id)
    root = resolve_workspace(workspace)
    run_dir, report = _load_verified_run(root, round_id, request.run_id)
    assert report.revised_commit is not None
    revised_pdf_sha256 = report.artifacts["revised_pdf"].sha256
    revised_pdf = run_dir / report.artifacts["revised_pdf"].path
    with pymupdf.open(revised_pdf) as doc:  # type: ignore[no-untyped-call]
        total_pages = int(doc.page_count)

    with rebuttal._connection(root) as connection:
        rebuttal._require_round(connection, round_id)
        items = rebuttal.list_items(root, round_id)
        owner: tuple[RebuttalItemRecord, RebuttalAnchorRecord] | None = None
        for item in items:
            for anchor in item.anchors:
                if anchor.anchor_id == request.anchor_id:
                    if owner is not None:
                        raise _error("LOC_CONFLICT", "Multiple items use this anchor ID. "
                                     "Assign distinct IDs before manual confirmation.")
                    owner = (item, anchor)
        if owner is None:
            raise _error(
                "LOC_ANCHOR_NOT_FOUND",
                f"Anchor {request.anchor_id} was not found in round {round_id}.",
            )
        snapshot_item, snapshot_anchor = owner
        fp = anchor_fingerprint(snapshot_anchor)
        latest = _latest_locations_by_anchor(connection, round_id).get(
            (snapshot_item.item_id, snapshot_anchor.anchor_id)
        )

    matching_latest = (
        latest
        if (
            latest is not None
            and latest.run_id == request.run_id
            and latest.revised_commit == report.revised_commit
            and latest.revised_pdf_sha256 == revised_pdf_sha256
            and latest.anchor_fingerprint == fp
        )
        else None
    )

    tex_start = request.tex_line_start
    tex_end = request.tex_line_end
    page_start = request.pdf_page_start
    page_end = request.pdf_page_end
    line_start = request.printed_line_start
    line_end = request.printed_line_end
    pdf_spans: list[RebuttalPdfSpan] = []
    synctex_boxes: list[RebuttalPdfSpan] = []
    excerpt = ""
    candidates: list[RebuttalLocationCandidate] = []

    if request.candidate_index is not None:
        if matching_latest is None or not matching_latest.candidates:
            raise _error(
                "LOC_INVALID",
                "No refreshed candidates for the current anchor and build; run refresh first.",
            )
        if request.candidate_index > len(matching_latest.candidates):
            total_cands = len(matching_latest.candidates)
            raise _error(
                "LOC_INVALID",
                f"Candidate index {request.candidate_index} exceeds {total_cands} candidates.",
            )
        cand = matching_latest.candidates[request.candidate_index - 1]
        tex_start = tex_start or cand.tex_line_start
        tex_end = tex_end or cand.tex_line_end
        page_start = page_start or cand.pdf_page_start
        page_end = page_end or cand.pdf_page_end
        if line_start is None and not request.accept_page_only:
            line_start = cand.printed_line_start
            line_end = cand.printed_line_end
        pdf_spans = cand.pdf_spans
        synctex_boxes = cand.synctex_boxes
        excerpt = cand.matched_pdf_excerpt
        candidates = matching_latest.candidates
    elif matching_latest is not None:
        candidates = matching_latest.candidates
        if page_start is None:
            page_start = matching_latest.pdf_page_start
            page_end = page_end or matching_latest.pdf_page_end
            pdf_spans = matching_latest.pdf_spans
            synctex_boxes = matching_latest.synctex_boxes
            excerpt = matching_latest.matched_pdf_excerpt
        if tex_start is None:
            tex_start = matching_latest.tex_line_start
            tex_end = tex_end or matching_latest.tex_line_end

    if tex_start is not None and tex_end is None:
        tex_end = tex_start
    if page_start is None:
        raise _error(
            "LOC_INVALID",
            "Specify --page-start (or select a refreshed candidate / existing page_only location).",
        )
    if page_end is None:
        page_end = page_start
    if page_end < page_start or page_end > total_pages:
        raise _error(
            "LOC_INVALID",
            f"Physical page range {page_start}-{page_end} is out of bounds (1-{total_pages}).",
        )

    if line_start is not None and request.accept_page_only:
        raise _error(
            "LOC_INVALID",
            "Cannot combine printed line numbers with --accept-page-only.",
        )

    if line_start is not None:
        if line_end is None:
            line_end = line_start
        if line_end < line_start:
            raise _error(
                "LOC_INVALID",
                f"Printed line range {line_start}-{line_end} is invalid.",
            )
        status = RebuttalLocationStatus.VERIFIED_LINE
        page_only_approved = False
        diag_code = "manual_confirmed"
        diag_msg = "Human review confirmed physical page and printed line numbers."
    elif request.accept_page_only:
        status = RebuttalLocationStatus.PAGE_ONLY
        page_only_approved = True
        line_end = None
        diag_code = "page_only_accepted"
        diag_msg = "Author explicitly accepted page-only location without printed line numbers."
    else:
        raise _error(
            "LOC_INVALID",
            "Supply --line-start (and optional --line-end) or --accept-page-only.",
        )

    now = datetime.now(UTC)
    with rebuttal._connection(root, write=True) as connection:
        ensure_rebuttal_r3_schema(connection)
        rebuttal._require_round(connection, round_id)
        current_item = rebuttal._get_item(connection, snapshot_item.item_id)
        current_anchor = next(
            (a for a in current_item.anchors if a.anchor_id == snapshot_anchor.anchor_id),
            None,
        )
        if (
            current_item.version != snapshot_item.version
            or current_anchor is None
            or anchor_fingerprint(current_anchor) != fp
        ):
            raise _error(
                "LOC_CONFLICT",
                "Item or anchor changed during manual review; refresh and re-read first.",
            )
        version = _next_anchor_version(connection, snapshot_anchor.anchor_id)
        record = RebuttalLocationRecord(
            location_id=uuid4(),
            location_version=version,
            round_id=round_id,
            item_id=current_item.item_id,
            item_version=current_item.version,
            anchor_id=current_anchor.anchor_id,
            anchor_fingerprint=fp,
            run_id=request.run_id,
            revised_commit=report.revised_commit,
            revised_pdf_sha256=revised_pdf_sha256,
            status=status,
            source=RebuttalLocationSource.MANUAL,
            page_only_approved=page_only_approved,
            manual_note=request.note,
            selected_candidate_index=request.candidate_index,
            reviewed_at=now,
            tex_path=current_anchor.tex_path,
            tex_line_start=tex_start,
            tex_line_end=tex_end,
            pdf_page_start=page_start,
            pdf_page_end=page_end,
            printed_line_start=line_start,
            printed_line_end=line_end,
            pdf_spans=pdf_spans,
            synctex_boxes=synctex_boxes,
            matched_pdf_excerpt=excerpt,
            diagnostic_code=diag_code,
            diagnostic_message=diag_msg,
            candidates=candidates,
            created_at=now,
        )
        _insert_location(connection, record)

    return _build_view(record, item=current_item, anchor=current_anchor, run_report=report)


def _format_location_citation(
    anchor: RebuttalAnchorRecord,
    loc: RebuttalLocationRecord | None,
    *,
    is_current: bool,
    stale_reasons: list[str],
    mode: RebuttalLetterMode,
) -> str:
    if loc is None:
        return (
            f"- `[UNRESOLVED: location_missing]` `{anchor.tex_path}` — "
            f"`{anchor.source_quote}` (尚未刷新定位)"
        )
    if not is_current:
        reasons_str = ", ".join(stale_reasons)
        return (
            f"- `[STALE: {reasons_str}]` `{anchor.tex_path}` — "
            f"`{anchor.source_quote}` (旧定位版本 v{loc.location_version}, 构建 `{loc.run_id}`)"
        )
    if loc.status is RebuttalLocationStatus.VERIFIED_LINE:
        assert loc.pdf_page_start is not None and loc.pdf_page_end is not None
        assert loc.printed_line_start is not None and loc.printed_line_end is not None
        if loc.pdf_page_start == loc.pdf_page_end:
            line_text = (
                f"line {loc.printed_line_start}"
                if loc.printed_line_start == loc.printed_line_end
                else f"lines {loc.printed_line_start}-{loc.printed_line_end}"
            )
            pdf_ref = f"Revised PDF p. {loc.pdf_page_start}, {line_text}"
        else:
            pdf_ref = (
                f"Revised PDF p. {loc.pdf_page_start} (line {loc.printed_line_start}) - "
                f"p. {loc.pdf_page_end} (line {loc.printed_line_end})"
            )
        tex_ref = (
            f"{loc.tex_path}:{loc.tex_line_start}"
            if loc.tex_line_start is not None and loc.tex_line_start == loc.tex_line_end
            else (
                f"{loc.tex_path}:{loc.tex_line_start}-{loc.tex_line_end}"
                if loc.tex_line_start is not None
                else loc.tex_path
            )
        )
        suffix = " (manual)" if loc.source is RebuttalLocationSource.MANUAL else ""
        quote_display = anchor.visible_quote or anchor.source_quote
        return f"- {pdf_ref}{suffix} [`{tex_ref}`]: \"{quote_display}\""

    if loc.status is RebuttalLocationStatus.PAGE_ONLY:
        assert loc.pdf_page_start is not None and loc.pdf_page_end is not None
        page_ref = (
            f"Revised PDF p. {loc.pdf_page_start}"
            if loc.pdf_page_start == loc.pdf_page_end
            else f"Revised PDF pp. {loc.pdf_page_start}-{loc.pdf_page_end}"
        )
        if loc.page_only_approved:
            note = "page-only, author-approved"
            return (
                f"- {page_ref} ({note}) [`{loc.tex_path}`]: "
                f"\"{anchor.visible_quote or anchor.source_quote}\""
            )
        tag = "[PAGE-ONLY: 待认可]" if mode is RebuttalLetterMode.DRAFT else "[PAGE-ONLY]"
        return (
            f"- `{tag}` {page_ref} (no printed line numbers) [`{loc.tex_path}`]: "
            f"\"{anchor.visible_quote or anchor.source_quote}\""
        )

    tag = loc.status.value.upper()
    return (
        f"- `[{tag}: {loc.diagnostic_code or loc.status.value}]` `{anchor.tex_path}` — "
        f"`{anchor.source_quote}` ({loc.diagnostic_message})"
    )


def _render_letter_markdown(
    *,
    export_id: UUID,
    round_record: RebuttalRoundRecord,
    mode: RebuttalLetterMode,
    run_report: RebuttalDiffReport | None,
    explain_only_batch: bool,
    items: list[RebuttalItemRecord],
    item_entries: list[RebuttalLetterExportItem],
    resolved_views: dict[tuple[UUID, UUID], tuple[RebuttalLocationRecord | None, bool, list[str]]],
    blockers: list[RebuttalExportBlocker],
    exported_at: datetime,
) -> str:
    lines: list[str] = [
        f"# Point-by-Point Rebuttal Letter ({mode.value.title()})",
        "",
        f"- **Export ID:** `{export_id}`",
        f"- **Round:** {round_record.display_name} (`{round_record.round_id}`)",
        f"- **Exported At:** {exported_at.isoformat()}",
    ]
    if run_report is not None:
        revised_sha = run_report.artifacts["revised_pdf"].sha256
        original_sha = run_report.artifacts["original_pdf"].sha256
        changes_sha = run_report.artifacts["changes_pdf"].sha256
        lines.extend(
            [
                f"- **R2 Build Run:** `{run_report.run_id}`",
                (
                    f"- **Base Commit:** `{run_report.base_commit}` "
                    f"(`original.pdf` sha256 `{original_sha[:12]}...`)"
                ),
                (
                    f"- **Revised Commit:** `{run_report.revised_commit}` "
                    f"(`revised.pdf` sha256 `{revised_sha}`)"
                ),
                f"- **Marked Diff PDF:** `changes.pdf` (sha256 `{changes_sha[:12]}...`)",
            ]
        )
    elif explain_only_batch:
        lines.append(
            "- **Scope:** Explanation-only batch (no manuscript revisions or R2 build required)."
        )
    lines.append("")

    if mode is RebuttalLetterMode.DRAFT and blockers:
        lines.extend(
            [
                "## Draft Action Items (Unresolved / Incomplete)",
                "",
                "The following items or anchors must be resolved before `--mode final` export:",
                "",
            ]
        )
        for blocker in blockers:
            anchor_part = f" / anchor `{blocker.anchor_id}`" if blocker.anchor_id else ""
            lines.append(
                f"- **{blocker.reviewer} #{blocker.order}** (`{blocker.reason}`){anchor_part}: "
                f"{blocker.message}"
            )
        lines.append("")

    if not items:
        lines.extend(["*No reviewer items recorded in this round.*", ""])
    else:
        current_reviewer: str | None = None
        for item, _entry in zip(items, item_entries, strict=True):
            if item.reviewer != current_reviewer:
                current_reviewer = item.reviewer
                lines.extend([f"## {current_reviewer}", ""])
            status_badge = (
                f" [{item.status.value} / {item.treatment.value}]"
                if mode is RebuttalLetterMode.DRAFT
                else ""
            )
            quoted_comment = [
                f"> {raw_line}" if raw_line else ">" for raw_line in item.comment.splitlines()
            ]
            lines.extend(
                [
                    f"### {item.reviewer} — Comment {item.order}{status_badge}",
                    "",
                    "**Reviewer Comment:**",
                    "",
                    *quoted_comment,
                    "",
                    "**Author Response:**",
                    "",
                    item.reply if item.reply.strip() else "*[待补充回复 / Reply pending]*",
                    "",
                ]
            )
            if item.treatment is RebuttalTreatment.MANUSCRIPT_CHANGE and item.anchors:
                lines.extend(["**Revised Manuscript Locations:**", ""])
                for anchor in item.anchors:
                    loc, is_current, stale_reasons = resolved_views[item.item_id, anchor.anchor_id]
                    lines.append(
                        _format_location_citation(
                            anchor,
                            loc,
                            is_current=is_current,
                            stale_reasons=stale_reasons,
                            mode=mode,
                        )
                    )
                lines.append("")
            elif item.treatment is RebuttalTreatment.EXPLAIN_ONLY:
                lines.extend(["*No manuscript change required (explanation only).*", ""])

    lines.extend(
        [
            "---",
            "",
            "## Reproducibility Manifest",
            "",
        ]
    )
    for entry in item_entries:
        anchor_desc = ", ".join(
            f"`{a.anchor_id}`@loc_v{a.location_version or 0}" for a in entry.anchors
        ) or "none"
        lines.append(
            f"- {entry.reviewer} #{entry.order}: item `{entry.item_id}` v{entry.item_version} "
            f"(anchors: {anchor_desc})"
        )
    lines.append("")
    return "\n".join(lines)


def export_letter(
    workspace: Path,
    round_id: UUID,
    mode: RebuttalLetterMode,
    *,
    run_id: UUID | None = None,
    output: Path | None = None,
) -> RebuttalLetterExportRecord:
    """Export a UTF-8 Markdown point-by-point rebuttal letter in draft or final mode."""

    round_id = rebuttal._UUID4.validate_python(round_id)
    if run_id is not None:
        run_id = rebuttal._UUID4.validate_python(run_id)
    root = resolve_workspace(workspace)

    with rebuttal._connection(root) as connection:
        round_rows = [r for r in rebuttal.list_rounds(root) if r.round_id == round_id]
        if not round_rows:
            raise _error("ROUND_NOT_FOUND", f"Round {round_id} was not found.")
        round_record = round_rows[0]
        items = rebuttal.list_items(root, round_id)
        latest_locs = _latest_locations_by_anchor(connection, round_id)

    has_manuscript_changes = any(
        item.treatment is RebuttalTreatment.MANUSCRIPT_CHANGE or bool(item.anchors)
        for item in items
    )
    explain_only_batch = not has_manuscript_changes

    if run_id is None and not explain_only_batch:
        raise _error(
            "EXPORT_RUN_REQUIRED",
            "A verified R2 build --run is required when any item has changes or anchors.",
        )

    run_report: RebuttalDiffReport | None = None
    if run_id is not None:
        _, run_report = _load_verified_run(root, round_id, run_id)

    blockers: list[RebuttalExportBlocker] = []
    if mode is RebuttalLetterMode.FINAL and not items:
        raise _error(
            "EXPORT_BLOCKED",
            "Cannot export a final letter for a round with no reviewer items.",
            details={"blockers": []},
        )

    item_entries: list[RebuttalLetterExportItem] = []
    resolved_views: dict[
        tuple[UUID, UUID], tuple[RebuttalLocationRecord | None, bool, list[str]]
    ] = {}

    for item in items:
        if item.status is not RebuttalStatus.COMPLETED:
            blockers.append(
                RebuttalExportBlocker(
                    item_id=item.item_id,
                    reviewer=item.reviewer,
                    order=item.order,
                    reason="item_not_completed",
                    message=(
                        f"Item status is '{item.status.value}'; "
                        "mark completed before final export."
                    ),
                )
            )
        if item.treatment is RebuttalTreatment.MANUSCRIPT_CHANGE and not item.anchors:
            blockers.append(
                RebuttalExportBlocker(
                    item_id=item.item_id,
                    reviewer=item.reviewer,
                    order=item.order,
                    reason="missing_anchors",
                    message="Manuscript-change item has no anchors.",
                )
            )

        anchor_entries: list[RebuttalLetterExportAnchor] = []
        applicable = item.anchors if item.treatment is RebuttalTreatment.MANUSCRIPT_CHANGE else []
        for anchor in applicable:
            fp = anchor_fingerprint(anchor)
            loc = latest_locs.get((item.item_id, anchor.anchor_id))
            if loc is None:
                is_current = False
                stale_reasons = ["location_missing"]
                blockers.append(
                    RebuttalExportBlocker(
                        item_id=item.item_id,
                        reviewer=item.reviewer,
                        order=item.order,
                        anchor_id=anchor.anchor_id,
                        reason="location_missing",
                        message=(
                            f"Anchor {anchor.anchor_id} ({anchor.tex_path}) "
                            "has not been located."
                        ),
                    )
                )
            else:
                is_current, stale_reasons = _evaluate_staleness(
                    loc, item=item, anchor=anchor, run_report=run_report
                )
                if not is_current:
                    blockers.append(
                        RebuttalExportBlocker(
                            item_id=item.item_id,
                            reviewer=item.reviewer,
                            order=item.order,
                            anchor_id=anchor.anchor_id,
                            reason=stale_reasons[0],
                            message=(
                                f"Location v{loc.location_version} for anchor {anchor.anchor_id} "
                                f"is stale ({', '.join(stale_reasons)}); refresh locations."
                            ),
                        )
                    )
                elif loc.status is RebuttalLocationStatus.VERIFIED_LINE:
                    pass
                elif loc.status is RebuttalLocationStatus.PAGE_ONLY:
                    if not loc.page_only_approved:
                        blockers.append(
                            RebuttalExportBlocker(
                                item_id=item.item_id,
                                reviewer=item.reviewer,
                                order=item.order,
                                anchor_id=anchor.anchor_id,
                                reason="page_only_unapproved",
                                message=(
                                    f"Anchor {anchor.anchor_id} is page-only "
                                    f"(p. {loc.pdf_page_start}); explicit author confirmation "
                                    "is required for final export."
                                ),
                            )
                        )
                else:
                    blockers.append(
                        RebuttalExportBlocker(
                            item_id=item.item_id,
                            reviewer=item.reviewer,
                            order=item.order,
                            anchor_id=anchor.anchor_id,
                            reason=f"location_{loc.status.value}",
                            message=(
                                f"Anchor {anchor.anchor_id} is {loc.status.value} "
                                f"({loc.diagnostic_code or loc.diagnostic_message})."
                            ),
                        )
                    )
            resolved_views[item.item_id, anchor.anchor_id] = (loc, is_current, stale_reasons)
            anchor_entries.append(
                RebuttalLetterExportAnchor(
                    anchor_id=anchor.anchor_id,
                    anchor_fingerprint=fp,
                    tex_path=anchor.tex_path,
                    source_quote=anchor.source_quote,
                    location_id=loc.location_id if loc is not None else None,
                    location_version=loc.location_version if loc is not None else None,
                    location_status=loc.status if loc is not None else None,
                    location_source=loc.source if loc is not None else None,
                    page_only_approved=loc.page_only_approved if loc is not None else False,
                    is_stale=not is_current,
                    stale_reasons=stale_reasons,
                )
            )

        item_entries.append(
            RebuttalLetterExportItem(
                item_id=item.item_id,
                item_version=item.version,
                reviewer=item.reviewer,
                order=item.order,
                status=item.status,
                treatment=item.treatment,
                anchors=anchor_entries,
            )
        )

    if mode is RebuttalLetterMode.FINAL and blockers:
        summary = "; ".join(
            f"{b.reviewer} #{b.order} ({b.reason})" for b in blockers[:5]
        )
        raise _error(
            "EXPORT_BLOCKED",
            f"Final rebuttal letter export blocked ({len(blockers)} issue(s)): {summary}",
            details={"blockers": [b.model_dump(mode="json") for b in blockers]},
        )

    export_id = uuid4()
    exported_at = datetime.now(UTC)
    markdown = _render_letter_markdown(
        export_id=export_id,
        round_record=round_record,
        mode=mode,
        run_report=run_report,
        explain_only_batch=explain_only_batch,
        items=items,
        item_entries=item_entries,
        resolved_views=resolved_views,
        blockers=blockers,
        exported_at=exported_at,
    )
    markdown_bytes = markdown.encode("utf-8")
    markdown_sha256 = hashlib.sha256(markdown_bytes).hexdigest()

    letters_dir = root / "rebuttal" / "letters"
    letters_dir.mkdir(parents=True, exist_ok=True)
    rel_output = f"rebuttal/letters/{export_id}.md"
    canonical_md = letters_dir / f"{export_id}.md"

    record = RebuttalLetterExportRecord(
        export_id=export_id,
        round_id=round_id,
        round_name=round_record.display_name,
        mode=mode,
        run_id=run_id,
        base_commit=run_report.base_commit if run_report is not None else None,
        revised_commit=run_report.revised_commit if run_report is not None else None,
        original_pdf_sha256=(
            run_report.artifacts["original_pdf"].sha256 if run_report is not None else None
        ),
        revised_pdf_sha256=(
            run_report.artifacts["revised_pdf"].sha256 if run_report is not None else None
        ),
        changes_pdf_sha256=(
            run_report.artifacts["changes_pdf"].sha256 if run_report is not None else None
        ),
        explain_only_batch=explain_only_batch,
        output_path=rel_output,
        markdown_sha256=markdown_sha256,
        markdown=markdown,
        exported_at=exported_at,
        items=item_entries,
        unresolved_items=blockers,
    )

    canonical_json = letters_dir / f"{export_id}.json"
    canonical_md.write_bytes(markdown_bytes)
    canonical_json.write_text(record.model_dump_json(indent=2) + "\n", encoding="utf-8")
    if output is not None:
        output.parent.mkdir(parents=True, exist_ok=True)
        output.write_bytes(markdown_bytes)

    try:
        with rebuttal._connection(root, write=True) as connection:
            ensure_rebuttal_r3_schema(connection)
            rebuttal._require_round(connection, round_id)
            connection.execute(
                """
                INSERT INTO letter_exports (
                    export_id, round_id, mode, run_id, output_path,
                    markdown_sha256, record_json, exported_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    str(record.export_id),
                    str(record.round_id),
                    record.mode.value,
                    str(record.run_id) if record.run_id is not None else None,
                    record.output_path,
                    record.markdown_sha256,
                    record.model_dump_json(),
                    record.exported_at.isoformat(),
                ),
            )
    except BaseException:
        canonical_md.unlink(missing_ok=True)
        canonical_json.unlink(missing_ok=True)
        raise

    return record


def list_exports(workspace: Path, round_id: UUID) -> list[RebuttalLetterExportRecord]:
    """List persisted rebuttal letter exports for one round."""

    round_id = rebuttal._UUID4.validate_python(round_id)
    root = resolve_workspace(workspace)
    with rebuttal._connection(root) as connection:
        if not rebuttal._table_exists(connection, "rebuttal_rounds"):
            return []
        rebuttal._require_round(connection, round_id)
        if not rebuttal._table_exists(connection, "letter_exports"):
            return []
        rows = connection.execute(
            """
            SELECT record_json FROM letter_exports
            WHERE round_id = ?
            ORDER BY exported_at DESC
            """,
            (str(round_id),),
        ).fetchall()
    return [RebuttalLetterExportRecord.model_validate_json(row["record_json"]) for row in rows]


def show_export(workspace: Path, export_id: UUID) -> RebuttalLetterExportRecord:
    """Load one persisted rebuttal letter export record by ID."""

    export_id = rebuttal._UUID4.validate_python(export_id)
    root = resolve_workspace(workspace)
    with rebuttal._connection(root) as connection:
        if not rebuttal._table_exists(connection, "letter_exports"):
            raise _error("EXPORT_NOT_FOUND", f"Letter export {export_id} was not found.")
        row = connection.execute(
            "SELECT record_json FROM letter_exports WHERE export_id = ?",
            (str(export_id),),
        ).fetchone()
    if row is None:
        raise _error("EXPORT_NOT_FOUND", f"Letter export {export_id} was not found.")
    return RebuttalLetterExportRecord.model_validate_json(row["record_json"])


def read_export_markdown_path(
    workspace: Path, export_id: UUID
) -> tuple[RebuttalLetterExportRecord, Path]:
    """Return a persisted export record and its verified UTF-8 Markdown file path."""

    root = resolve_workspace(workspace)
    record = show_export(root, export_id)
    letters_dir = (root / "rebuttal" / "letters").resolve()
    target = (root / rebuttal_diff._relative(record.output_path)).resolve()
    if not target.is_relative_to(letters_dir) or not target.is_file():
        raise _error("EXPORT_NOT_FOUND", f"Export file {record.output_path} is missing.")
    if rebuttal_diff._fingerprint(target) != record.markdown_sha256:
        raise _error(
            "EXPORT_CORRUPT",
            f"Export file {record.output_path} does not match recorded SHA-256.",
        )
    return record, target
