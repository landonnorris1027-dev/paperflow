"""Position-preserving masks for syntax scans during manuscript export."""

from __future__ import annotations

import re
from itertools import accumulate

from markdown_it import MarkdownIt

_MARKDOWN = MarkdownIt()
_REVIEW_MARKDOWN = MarkdownIt().enable("table")
_REVIEW_TEXT_TOKENS = {"inline", "text", "paragraph_open", "paragraph_close", "softbreak"}
_MANUSCRIPT_MARKERS = re.compile(r"\[Fig:fig:[^\]\n]+\]|(?<!\\)\$+|(?<!\\)\\[()\[\]]")
_INLINE_EXAMPLE = re.compile(
    r"<!--.*?(?:-->|\Z)"
    r"|(?<![`\\])(?P<ticks>`+)(?!`)(?P<body>(?:(?!\n[ \t]*\n).)*?)"
    r"(?<!`)(?P=ticks)(?!`)(?P<raw>\{=(?:latex|tex)\})?",
    re.S,
)
_RAW_LATEX_FENCES = {"{=latex}", "{=tex}"}
_LATEX_EXAMPLE = re.compile(
    r"(?<!\\)\\begin\{(?P<env>verbatim\*?|Verbatim|Highlighting|lstlisting|minted)\}"
    r".*?\\end\{(?P=env)\}"
    r"|(?<!\\)\\verb\*?(?P<delimiter>[^\sA-Za-z])[^\n]*?(?P=delimiter)"
    r"|(?<!\\)(?:\\\\)*%[^\n]*",
    re.S,
)
_NON_NEWLINE = re.compile(r"[^\n]")


def _blank(text: str) -> str:
    return _NON_NEWLINE.sub(" ", text)


def mask_latex_examples(text: str) -> str:
    """Exclude comments and literal code from LaTeX command counts."""
    return _LATEX_EXAMPLE.sub(lambda match: _blank(match[0]), text)


def markdown_review_structure(text: str) -> tuple[list[tuple[object, ...]], list[str]]:
    """Identify manuscript markup that an automatic Word text edit must preserve."""
    blocks = _REVIEW_MARKDOWN.parse(text)
    tokens = (item for block in blocks for item in (block, *(block.children or ())))
    structure: list[tuple[object, ...]] = [
        (token.type, token.tag, token.markup, token.info, token.attrs,
         token.content if token.type.startswith("html_") else "")
        for token in tokens if token.type not in _REVIEW_TEXT_TOKENS
    ]
    return structure, _MANUSCRIPT_MARKERS.findall(mask_markdown_examples(text))


def mask_markdown_examples(text: str, *, preserve_raw_latex: bool = False) -> str:
    """Exclude examples and comments without moving lines or character offsets."""
    line_offsets = [0, *accumulate(len(line) + 1 for line in text.split("\n"))]
    parts: list[str] = []
    raw_blocks: list[tuple[int, int]] = []
    offset = 0
    for token in _MARKDOWN.parse(text):
        if token.type not in {"code_block", "fence"} or token.map is None:
            continue
        first, last = token.map
        if token.type == "fence":
            content_end = first + 1 + len(token.content.splitlines())
            # Pandoc requires a closing fence. CommonMark also accepts an open fence at EOF.
            if content_end == last:
                continue
            if preserve_raw_latex and token.info.strip() in _RAW_LATEX_FENCES:
                raw_blocks.append((line_offsets[first + 1], line_offsets[content_end]))
        start, end = line_offsets[first], min(len(text), line_offsets[last])
        parts.extend((text[offset:start], _blank(text[start:end])))
        offset = end
    parts.append(text[offset:])

    def mask_inline(match: re.Match[str]) -> str:
        if preserve_raw_latex and match["raw"]:
            body = mask_latex_examples(match["body"])
            return _blank(match["ticks"]) + body + _blank(match["ticks"] + match["raw"])
        return _blank(match[0])

    masked = _INLINE_EXAMPLE.sub(mask_inline, "".join(parts))
    if not raw_blocks:
        return masked
    parts = []
    offset = 0
    for start, end in raw_blocks:
        parts.extend((masked[offset:start], mask_latex_examples(text[start:end])))
        offset = end
    parts.append(masked[offset:])
    return "".join(parts)
