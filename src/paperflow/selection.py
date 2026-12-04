"""Preserve Markdown outside a Document-First text selection during replacement."""

from __future__ import annotations

import re
from dataclasses import dataclass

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
