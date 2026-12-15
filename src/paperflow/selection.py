"""Preserve Markdown outside a Document-First text selection during replacement."""

# ruff: noqa: RUF001

from __future__ import annotations

import re
from dataclasses import dataclass

from rapidfuzz import fuzz

_CODE = re.compile(r"(?<!`)(`+)(.+?)\1(?!`)")
_BOLD_ITALIC = re.compile(r"(?<!\*)(\*{3})([^*]+)\1(?!\*)")
_BOLD = re.compile(r"(\*\*)([^*]+)\1")
_ITALIC = re.compile(r"(?<!\*)(\*)([^*]+)\1(?!\*)")
_FENCE = re.compile(r"^[ \t]*(`{3,}|~{3,})")
_ANCHOR = re.compile(r"^[ \t]*<!--\s*pf:sec=([A-Za-z0-9_.:-]+)\s*-->[ \t]*$", re.M)
_CONTAINER = re.compile(
    r"^[ \t]*(?:(?:>[ \t]*)+(?:(?:[-*+]|\d+\.|#{1,6})[ \t]+)?"
    r"|(?:[-*+]|\d+\.|#{1,6})[ \t]+)"
)


@dataclass(frozen=True)
class _Mark:
    start: int
    text_start: int
    text_end: int
    end: int
    delimiter: str
    opening_line: str | None = None
    closing_line: str | None = None


@dataclass(frozen=True)
class MarkdownSelection:
    start: int
    end: int
    prefix: str
    suffix: str
    anchors: tuple[str, ...]

    def replace(self, candidate: str) -> str:
        if tuple(_ANCHOR.findall(candidate)) != self.anchors:
            raise ValueError("Candidate must preserve the selected section anchors in order.")
        if self.prefix and candidate and self.prefix[-1] == candidate[0] in {"*", "`"}:
            candidate = " " + candidate
        if self.suffix and candidate and self.suffix[0] == candidate[-1] in {"*", "`"}:
            candidate += " "
        return self.prefix + candidate + self.suffix

    def extract_direct(self, original: str, edited: str, start: int, end: int) -> str | None:
        """Recover the changed span without treating leftover source delimiters as new text."""
        options = {
            (self.prefix, self.suffix),
            (original[:self.start], original[self.end:]),
            (original[:start], original[end:]),
        }
        matches = [
            (before, after) for before, after in options
            if len(before) + len(after) <= len(edited)
            and edited.startswith(before) and edited.endswith(after)
        ]
        if not matches:
            return None
        before, after = max(matches, key=lambda pair: (len(pair[0]) + len(pair[1]), pair))

        # If the edit deliberately starts or ends with new balanced markup, keep it.
        if (self.prefix, self.suffix) in matches:
            left, right = len(self.prefix), len(edited) - len(self.suffix)
            marks = _marks(edited[left:right])
            if len(before) > left and any(
                mark.start == 0 and mark.end >= len(before) - left for mark in marks
            ):
                before = self.prefix
            if len(after) > len(self.suffix) and any(
                mark.end == right - left and mark.start <= len(edited) - len(after) - left
                for mark in marks
            ):
                after = self.suffix
        return edited[len(before):len(edited) - len(after)]


def _inline_code(text: str) -> str:
    length = max((len(run) for run in re.findall(r"`+", text)), default=0) + 1
    fence = "`" * length
    padded = text.startswith("`") or text.endswith("`")
    padded = padded or bool(text.startswith(" ") and text.endswith(" ") and text.strip())
    return f"{fence} {text} {fence}" if padded else f"{fence}{text}{fence}"


def _marks(text: str) -> list[_Mark]:
    marks = []
    offset = 0
    fence: tuple[int, int, str, str] | None = None
    for line in text.splitlines(keepends=True):
        start = offset
        offset += len(line)
        block_fence = _FENCE.match(line)
        if block_fence:
            token = block_fence[1]
            if fence is None:
                fence = (start, offset, token, line.rstrip("\r\n"))
            elif (
                token[0] == fence[2][0] and len(token) >= len(fence[2])
                and not line[block_fence.end():].strip()
            ):
                opening_start, content_start, delimiter, opening = fence
                closing = line.rstrip("\r\n")
                marks.append(_Mark(
                    opening_start, content_start, max(content_start, start - 1),
                    start + len(closing), delimiter, opening, closing,
                ))
                fence = None
            continue
        if fence is not None:
            continue
        content = line.rstrip("\r\n")
        for match in _CODE.finditer(content):
            code = match[2]
            padding = int(bool(code.startswith(" ") and code.endswith(" ") and code.strip()))
            marks.append(_Mark(
                start + match.start(), start + match.start(2) + padding,
                start + match.end(2) - padding, start + match.end(), match[1],
            ))
        visible = _CODE.sub(lambda match: "\0" * len(match[0]), content)
        for pattern in (_BOLD_ITALIC, _BOLD, _ITALIC):
            for match in pattern.finditer(visible):
                marks.append(_Mark(
                    start + match.start(), start + match.start(2),
                    start + match.end(2), start + match.end(), match[1],
                ))
            visible = pattern.sub(lambda match: "\0" * len(match[0]), visible)
    if fence is not None:
        start, content_start, delimiter, opening = fence
        marks.append(_Mark(start, content_start, len(text), len(text), delimiter, opening))
    return marks


def _container_line(text: str, point: int) -> tuple[int, int, str]:
    first = text.rfind("\n", 0, point) + 1
    last = text.find("\n", point)
    if last < 0:
        last = len(text)
    match = _CONTAINER.match(text[first:last])
    return first, last, match[0] if match else ""


def _detach_container(source: str, indentation: int) -> str:
    if indentation == 0:
        return source
    lines = source.splitlines(keepends=True)
    for index, line in enumerate(lines):
        if not line.strip():
            continue
        if len(line) - len(line.lstrip(" \t")) < indentation:
            break
        lines[index] = line[indentation:]
    return "".join(lines)


@dataclass(frozen=True)
class SelectionResolution:
    """Resolved selection range and status against the current document version."""

    start: int
    end: int
    selected_text: str
    context_before: str
    context_after: str
    doc_sha256: str
    file_sha256: str
    reanchored: bool
    status: str  # "unchanged" | "reanchored"


class SelectionRelocationError(Exception):
    """Raised when a saved selection cannot be uniquely and safely re-anchored."""

    def __init__(
        self,
        reason: str,
        message: str,
        hint: str = "",
        *,
        details: dict[str, object] | None = None,
    ) -> None:
        super().__init__(message)
        self.reason = reason
        self.message = message
        self.hint = hint
        self.details = details or {}


def capture_selection_context(
    text: str,
    start: int,
    end: int,
    *,
    context_window: int = 120,
) -> tuple[str, str, str]:
    """Extract ``(selected_text, context_before, context_after)`` from LF text."""

    if start < 0 or end <= start or end > len(text):
        raise SelectionRelocationError(
            "invalid_range",
            "选区起止范围无效或超出当前文稿长度。",
            "请在编辑器中重新划选目标文本。",
            details={"start": start, "end": end, "text_length": len(text)},
        )
    return (
        text[start:end],
        text[max(0, start - context_window) : start],
        text[end : min(len(text), end + context_window)],
    )


def _find_all_occurrences(haystack: str, needle: str) -> list[int]:
    if not needle:
        return []
    positions: list[int] = []
    pos = 0
    while True:
        idx = haystack.find(needle, pos)
        if idx < 0:
            break
        positions.append(idx)
        pos = idx + 1
    return positions


def _context_similarity(
    text: str,
    idx: int,
    length: int,
    expected_before: str,
    expected_after: str,
) -> float:
    cand_before = text[max(0, idx - 120) : idx]
    cand_after = text[idx + length : min(len(text), idx + length + 120)]

    scores: list[float] = []
    weights: list[float] = []
    if expected_before:
        near_exp = expected_before[-40:]
        near_cand = cand_before[-40:]
        near_score = fuzz.ratio(near_exp, near_cand)
        full_score = fuzz.ratio(expected_before, cand_before)
        scores.append(0.65 * near_score + 0.35 * full_score)
        weights.append(1.0)
    if expected_after:
        near_exp = expected_after[:40]
        near_cand = cand_after[:40]
        near_score = fuzz.ratio(near_exp, near_cand)
        full_score = fuzz.ratio(expected_after, cand_after)
        scores.append(0.65 * near_score + 0.35 * full_score)
        weights.append(1.0)

    if not scores:
        return 0.0
    return sum(s * w for s, w in zip(scores, weights, strict=True)) / sum(weights)


def resolve_selection_anchor(
    *,
    current_text: str,
    current_doc_sha256: str,
    current_file_sha256: str,
    file_path: str,
    start: int,
    end: int,
    expected_doc_sha256: str | None = None,
    occurrence_count: int | None = None,
    selected_text: str | None = None,
    context_before: str | None = None,
    context_after: str | None = None,
) -> SelectionResolution:
    """Verify or deterministically re-anchor a selection against ``current_text``."""

    # Case 1: Document version unchanged -> verify offset matches original text
    if expected_doc_sha256 is not None and expected_doc_sha256 == current_doc_sha256:
        if start < 0 or end <= start or end > len(current_text):
            raise SelectionRelocationError(
                "offset_out_of_bounds",
                "原选区偏移超出当前文稿范围，请重新划选。",
                "请在文稿编辑器中重新选中需要改写的文本。",
                details={"reason": "offset_out_of_bounds", "file_path": file_path},
            )
        actual_slice = current_text[start:end]
        if selected_text is not None and actual_slice != selected_text:
            raise SelectionRelocationError(
                "offset_mismatch",
                "原选区偏移对应的文字与记录不一致，请重新划选。",
                "请在编辑器中重新选中目标文段后再试。",
                details={
                    "reason": "offset_mismatch",
                    "file_path": file_path,
                    "original_selected_text": selected_text,
                    "current_slice": actual_slice,
                },
            )
        ctx_b, ctx_a = (
            current_text[max(0, start - 120) : start],
            current_text[end : min(len(current_text), end + 120)],
        )
        return SelectionResolution(
            start=start,
            end=end,
            selected_text=actual_slice,
            context_before=ctx_b,
            context_after=ctx_a,
            doc_sha256=current_doc_sha256,
            file_sha256=current_file_sha256,
            reanchored=False,
            status="unchanged",
        )

    # Case 2: Version changed (or legacy call without expected_doc_sha256)
    if selected_text is None or not selected_text:
        raise SelectionRelocationError(
            "missing_snapshot",
            "文稿版本已变化且缺少原选区原文快照，无法自动重定位。",
            "请在当前文稿中重新划选目标文字后发起任务。",
            details={"reason": "missing_snapshot", "file_path": file_path},
        )

    # An unchanged numeric offset does not prove identity after a document edit.
    matches = _find_all_occurrences(current_text, selected_text)
    if not matches:
        raise SelectionRelocationError(
            "not_found_or_modified",
            f"文稿已修改，原选区内容（{selected_text[:48]!r}）在 {file_path} 中已不存在或变动。",
            "已暂停自动重试，请回到文稿重新选区后再试。",
            details={
                "reason": "not_found_or_modified",
                "file_path": file_path,
                "original_selected_text": selected_text,
                "can_reselect": True,
            },
        )

    exp_before = context_before or ""
    exp_after = context_after or ""

    # Even identical local contexts cannot distinguish which copy disappeared.
    if occurrence_count is not None and current_text.count(selected_text) < occurrence_count:
        raise SelectionRelocationError(
            "occurrence_removed",
            "原文中有多处相同文字，其中一处已被删除或修改，无法确认原选区。",
            "请回到文稿重新选区后再试。",
            details={"reason": "occurrence_removed", "file_path": file_path, "can_reselect": True},
        )

    if len(matches) == 1:
        idx = matches[0]
        new_end = idx + len(selected_text)
        # A surviving long sentence can belong to another paragraph, too.
        if exp_before or exp_after:
            before_sim = (
                fuzz.ratio(exp_before[-24:], current_text[max(0, idx - 24) : idx])
                if exp_before
                else 0.0
            )
            after_slice = current_text[new_end : min(len(current_text), new_end + 24)]
            after_sim = fuzz.ratio(exp_after[:24], after_slice) if exp_after else 0.0
            if max(before_sim, after_sim) < 70.0:
                raise SelectionRelocationError(
                    "context_changed",
                    "选区前后上下文均已变化，无法确认是否仍为原目标。",
                    "请在编辑器中重新选中目标文本后再重试。",
                    details={
                        "reason": "context_changed",
                        "file_path": file_path,
                        "original_selected_text": selected_text,
                        "can_reselect": True,
                    },
                )
        return SelectionResolution(
            start=idx,
            end=new_end,
            selected_text=selected_text,
            context_before=current_text[max(0, idx - 120) : idx],
            context_after=current_text[new_end : min(len(current_text), new_end + 120)],
            doc_sha256=current_doc_sha256,
            file_sha256=current_file_sha256,
            reanchored=(idx != start or new_end != end),
            status="reanchored" if (idx != start or new_end != end) else "unchanged",
        )

    # Multiple exact matches -> disambiguate with surrounding context
    scored = sorted(
        (
            (_context_similarity(current_text, idx, len(selected_text), exp_before, exp_after), idx)
            for idx in matches
        ),
        key=lambda item: (-item[0], abs(item[1] - start)),
    )
    best_score, best_idx = scored[0]
    second_score, _ = scored[1]
    if best_score >= 70.0 and (best_score - second_score) >= 15.0:
        new_end = best_idx + len(selected_text)
        return SelectionResolution(
            start=best_idx,
            end=new_end,
            selected_text=selected_text,
            context_before=current_text[max(0, best_idx - 120) : best_idx],
            context_after=current_text[new_end : min(len(current_text), new_end + 120)],
            doc_sha256=current_doc_sha256,
            file_sha256=current_file_sha256,
            reanchored=(best_idx != start or new_end != end),
            status="reanchored" if (best_idx != start or new_end != end) else "unchanged",
        )

    raise SelectionRelocationError(
        "ambiguous",
        f"当前文件 {file_path} 中存在 {len(matches)} 处相同的原选区文本，上下文无法唯一区分。",
        "已暂停重试，请回到文稿手动重新选区后再试。",
        details={
            "reason": "ambiguous",
            "file_path": file_path,
            "candidate_count": len(matches),
            "original_selected_text": selected_text,
            "can_reselect": True,
        },
    )


def prepare_markdown_selection(text: str, start: int, end: int) -> MarkdownSelection:
    """Expand fully selected marks and retain balanced formatting on partial ones."""
    start = min(start, len(text))
    end = min(max(start, end), len(text))
    marks = _marks(text)
    left_line, left_line_end, left_container = _container_line(text, start)
    right_line, right_line_end, right_container = _container_line(text, end)
    if any(mark.opening_line is not None and mark.start <= start < mark.end for mark in marks):
        left_container = ""
    if any(mark.opening_line is not None and mark.start < end <= mark.end for mark in marks):
        right_container = ""
    left = [mark for mark in marks if mark.start <= start < mark.text_end < end]
    right = [mark for mark in marks if start < mark.text_start < end <= mark.end]

    closes = ""
    left_code: _Mark | None = None
    left_fence: _Mark | None = None
    for mark in sorted(left, key=lambda item: item.start, reverse=True):
        if mark.start <= start <= mark.text_start:
            start = mark.start
        elif mark.opening_line is not None:
            left_fence = mark
        elif mark.delimiter.startswith("`"):
            left_code = mark
        else:
            closes += mark.delimiter

    opens = ""
    right_code: _Mark | None = None
    right_fence: _Mark | None = None
    for mark in sorted(right, key=lambda item: item.end):
        if mark.text_end <= end <= mark.end:
            end = mark.end
        elif mark.opening_line is not None:
            right_fence = mark
        elif mark.delimiter.startswith("`"):
            right_code = mark
        else:
            opens = mark.delimiter + opens

    prefix = text[:start]
    if left_code is not None:
        prefix = text[:left_code.start] + _inline_code(text[left_code.text_start:start])
    if left_fence is not None:
        if not prefix.endswith("\n"):
            prefix += "\n"
        prefix += (left_fence.closing_line or left_fence.delimiter) + "\n\n"
    if closes:
        trimmed = prefix.rstrip(" \t")
        prefix = trimmed + closes + prefix[len(trimmed):]
    if left_container and end > left_line_end:
        if start <= left_line + len(left_container):
            start = left_line
            prefix = text[:start]
            if prefix and not prefix.endswith("\n\n"):
                prefix += "\n"
        else:
            prefix = prefix.rstrip(" \t") + "\n\n"
    suffix = text[end:]
    if right_code is not None:
        suffix = _inline_code(text[end:right_code.text_end]) + text[right_code.end:]
    if right_fence is not None:
        suffix = f"\n\n{right_fence.opening_line}\n" + suffix
    if opens:
        trimmed = suffix.lstrip(" \t")
        suffix = suffix[:len(suffix) - len(trimmed)] + opens + trimmed
    if (
        right_container and start < right_line
        and right_line + len(right_container) <= end < right_line_end
    ):
        indentation = len(right_container) - len(right_container.lstrip(" \t"))
        suffix = "\n\n" + _detach_container(right_container + suffix.lstrip(" \t"), indentation)
    elif not right_fence and start < right_line and end == right_line_end:
        subsequent = suffix.lstrip("\n")
        next_container = _CONTAINER.match(subsequent.split("\n", 1)[0])
        if next_container and subsequent.startswith((" ", "\t")):
            indentation = len(next_container[0]) - len(next_container[0].lstrip(" \t"))
            suffix = "\n\n" + _detach_container(subsequent, indentation)
    anchors = tuple(_ANCHOR.findall(text[start:end]))
    return MarkdownSelection(start, end, prefix, suffix, anchors)
