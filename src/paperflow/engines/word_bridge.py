"""Pandoc DOCX export with hidden PaperFlow slot bookmarks.

D1 deliberately keeps the Markdown draft as the source of truth.  The exporter
builds a temporary Pandoc Markdown file, wraps each fenced slot body in a
custom-style Div, asks Pandoc for a DOCX, then inserts and verifies OOXML
bookmarks.  A baseline JSON records the protected-text hash, the exact slot
bodies and the visible text in the generated document for D2.
"""

# ruff: noqa: RUF001

from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import string
import subprocess
import tempfile
import zipfile
from collections import Counter
from collections.abc import Iterator, Mapping
from contextlib import ExitStack, contextmanager, suppress
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path, PurePosixPath, PureWindowsPath
from typing import Any
from uuid import uuid4

from docx import Document
from docx.oxml import OxmlElement
from docx.oxml.ns import qn
from lxml import etree  # type: ignore[import-untyped]

from paperflow.core.db import PaperFlowError, resolve_workspace
from paperflow.core.models import (
    FigureRecord,
    WordExportBaseline,
    WordExportEmbeddedFigure,
    WordExportFigureLocation,
    WordExportMissingFigure,
    WordExportSlot,
    WordExportV2Anchor,
)
from paperflow.drafting import (
    DocumentError,
    _content_sha256,
    list_manuscript_paths,
    parse_file_sections,
    workspace_publish_lock,
)
from paperflow.engines.export_text import mask_markdown_examples
from paperflow.engines.outline import (
    Outline,
    OutlineError,
    SlotSpan,
    load_outline,
    protected_text_sha256,
    read_slot_spans,
)
from paperflow.figures import (
    FigureError,
    extract_figure_references,
    inspect_figure_file,
    inspect_image_path,
    list_figure_records,
    upload_figure,  # noqa: F401
    validate_figure_rel_path,
)

BOOKMARK_PREFIX = "pf_slot_"
V2_BOOKMARK_PREFIX = "pf_v2_"
MAX_BOOKMARK_LENGTH = 40
PANDOC_TIMEOUT_SECONDS = 120
DEFAULT_OUTPUT_DIRECTORY = Path("submissions")
DEFAULT_BASELINE_DIRECTORY = Path(".paperflow") / "word_baselines"

_W_NS = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
_W = f"{{{_W_NS}}}"
_A_NS = "http://schemas.openxmlformats.org/drawingml/2006/main"
_A = f"{{{_A_NS}}}"
_R_NS = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
_R = f"{{{_R_NS}}}"
_V_NS = "urn:schemas-microsoft-com:vml"
_V = f"{{{_V_NS}}}"
_PKG_REL_NS = "http://schemas.openxmlformats.org/package/2006/relationships"
_MATH_TEXT = "{http://schemas.openxmlformats.org/officeDocument/2006/math}t"
_BOOKMARK_NAME_RE = re.compile(r"pf_slot_[A-Za-z0-9_]+")
_V2_BOOKMARK_NAME_RE = re.compile(r"pf_v2_[A-Za-z0-9_]+")
_V2_ANCHOR_COMMENT_RE = re.compile(r"^\s*<!--\s*pf:[A-Za-z0-9_=-]+\s*-->\s*$")
_V2_SEC_COMMENT_RE = re.compile(r"^\s*<!--\s*pf:sec=([A-Za-z0-9_.-]+)\s*-->\s*$")
_HEADING_LINE_RE = re.compile(r"^(#{1,6})\s+(.+?)\s*$")
_FENCE_LINE_RE = re.compile(r"^\s*(```|~~~)")
_MD_IMAGE_RE = re.compile(r"!\[([^\]]*)\]\(([^)\s]+(?:\s+\"[^\"]*\")?)\)")
_FIG_TOKEN_RE = re.compile(r"(?<!\\)\[Fig:(fig:[a-z0-9][a-z0-9_-]*)\]")
_CAPTION_ESCAPE = str.maketrans({char: "\\" + char for char in string.punctuation})


class WordBridgeError(PaperFlowError):
    """A Word export/verify step failed with a user-facing error code."""

    def __init__(
        self,
        code: str,
        message: str,
        hint: str = "",
        *,
        details: Mapping[str, object] | None = None,
    ) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.hint = hint
        self.details = dict(details) if details is not None else None


@dataclass(frozen=True)
class WordExportResult:
    docx_path: Path
    baseline_path: Path
    baseline: WordExportBaseline

    def to_dict(self) -> dict[str, Any]:
        return {
            "ok": True,
            "mode": self.baseline.mode,
            "export_status": (
                "partial_with_placeholders"
                if self.baseline.has_missing_figures
                else "complete"
            ),
            "docx_path": str(self.docx_path),
            "baseline_path": str(self.baseline_path),
            "docx_sha256": self.baseline.docx_sha256,
            "doc_sha256": self.baseline.doc_sha256 or self.baseline.source_sha256,
            "source_sha256": self.baseline.source_sha256,
            "protected_text_sha256": self.baseline.protected_text_sha256,
            "pandoc_version": self.baseline.pandoc_version,
            "source_files": list(self.baseline.source_files),
            "has_missing_figures": self.baseline.has_missing_figures,
            "missing_figures": [
                item.model_dump(mode="json") for item in self.baseline.missing_figures
            ],
            "embedded_figures": [
                item.model_dump(mode="json") for item in self.baseline.embedded_figures
            ],
            "slots": [slot.model_dump(mode="json") for slot in self.baseline.slots],
            "anchors": [anchor.model_dump(mode="json") for anchor in self.baseline.anchors],
        }


def export_word_docx(
    workspace: str | Path | None,
    *,
    draft: str | Path | None = None,
    output: str | Path | None = None,
    baseline: str | Path | None = None,
    pandoc: str | Path | None = None,
    force: bool = False,
    expected_doc_sha256: str | None = None,
    allow_missing_figures: bool = False,
) -> WordExportResult:
    """Export a Markdown draft (v1 slots or v2 manuscript) and write a verified DOCX baseline."""

    root = resolve_workspace(workspace)
    mode, source_paths, outline = _resolve_export_sources(root, draft)

    default_output = (
        DEFAULT_OUTPUT_DIRECTORY / "manuscript.docx"
        if mode == "v2_manuscript" and len(source_paths) > 1
        else _default_output_path(source_paths[0])
        if mode == "v1_slot"
        else DEFAULT_OUTPUT_DIRECTORY / f"{source_paths[0].stem}.docx"
    )
    output_path = _resolve_workspace_path(
        root,
        output if output is not None else default_output,
        label="output",
    )
    if output_path.suffix.lower() != ".docx":
        raise WordBridgeError(
            "ERR_WORD_OUTPUT_INVALID",
            f"Output must be a .docx file: {output_path}",
            "Use --output submissions/<name>.docx.",
        )
    baseline_path = _resolve_workspace_path(
        root,
        baseline if baseline is not None else _default_baseline_path(output_path),
        label="baseline",
    )
    if baseline_path.suffix.lower() != ".json":
        raise WordBridgeError(
            "ERR_WORD_OUTPUT_INVALID",
            f"Baseline must be a .json file: {baseline_path}",
            "Use --baseline .paperflow/word_baselines/<name>.json.",
        )
    _ensure_distinct_paths(
        protected_paths=[
            *source_paths,
            *( [outline.path] if outline is not None else [] ),
        ],
        output_path=output_path,
        baseline_path=baseline_path,
    )
    if not force:
        if output_path.exists():
            raise WordBridgeError(
                "ERR_WORD_OUTPUT_EXISTS",
                f"DOCX already exists: {output_path}",
                "Choose another --output or pass --force to replace it.",
            )
        if baseline_path.exists():
            raise WordBridgeError(
                "ERR_WORD_BASELINE_EXISTS",
                f"Baseline already exists: {baseline_path}",
                "Choose another --baseline or pass --force to replace it.",
            )

    if mode == "v2_manuscript":
        return _export_v2_manuscript_docx(
            root=root,
            source_paths=source_paths,
            output_path=output_path,
            baseline_path=baseline_path,
            pandoc=pandoc,
            force=force,
            expected_doc_sha256=expected_doc_sha256,
            allow_missing_figures=allow_missing_figures,
        )

    assert outline is not None
    draft_path = source_paths[0]
    with workspace_publish_lock(root):
        text = _read_draft_text(draft_path)
    rel_draft = _relative_path(root, draft_path)
    doc_sha256 = _content_sha256({rel_draft: text})
    if expected_doc_sha256 is not None and doc_sha256 != expected_doc_sha256:
        raise WordBridgeError(
            "ERR_DOC_VERSION_CONFLICT",
            "导出前检测到磁盘文稿版本已变化，已停止导出以免生成旧版本。",
            "请核对最新文稿版本后重新导出。",
            details={
                "expected_doc_sha256": expected_doc_sha256,
                "actual_doc_sha256": doc_sha256,
            },
        )
    spans = _read_spans(text, outline)
    export_markdown = _build_export_markdown(text, spans)
    source_sha256 = _sha256_text(text)
    protected_sha256 = protected_text_sha256(text, spans.values())
    pandoc_path = resolve_pandoc(pandoc)
    pandoc_version = _pandoc_version(pandoc_path)
    with _temporary_directory(root) as temporary:
        export_markdown_path = temporary / "export.md"
        export_markdown_path.write_text(
            export_markdown,
            encoding="utf-8",
            newline="\n",
        )
        pandoc_docx = temporary / "pandoc.docx"
        _run_pandoc(pandoc_path, export_markdown_path, pandoc_docx)
        bookmarked_docx = temporary / "bookmarked.docx"
        _insert_bookmarks(pandoc_docx, bookmarked_docx, spans)
        visible_slots = _verify_docx(bookmarked_docx, spans)
        docx_sha256 = _sha256_file(bookmarked_docx)

        slot_models = [
            WordExportSlot(
                slot_id=span.slot_id,
                bookmark_name=_bookmark_name(span.slot_id),
                body=text[span.body_start : span.body_end],
                body_sha256=_sha256_text(text[span.body_start : span.body_end]),
                visible_text=visible_slots[span.slot_id].text,
                paragraph_count=visible_slots[span.slot_id].paragraph_count,
            )
            for span in sorted(spans.values(), key=lambda item: item.body_start)
        ]
        baseline_model = WordExportBaseline(
            baseline_id=uuid4(),
            mode="v1_slot",
            docx_path=_relative_path(root, output_path),
            docx_sha256=docx_sha256,
            source_draft=_relative_path(root, draft_path),
            source_sha256=source_sha256,
            doc_sha256=doc_sha256,
            outline_path=_relative_path(root, outline.path),
            protected_text_sha256=protected_sha256,
            pandoc_version=pandoc_version,
            exported_at=datetime.now(UTC),
            slots=slot_models,
        )
        baseline_bytes = (
            json.dumps(
                baseline_model.model_dump(mode="json"),
                ensure_ascii=False,
                indent=2,
            )
            + "\n"
        ).encode("utf-8")

        _write_output_and_baseline(
            output_path=output_path,
            output_bytes=bookmarked_docx.read_bytes(),
            baseline_path=baseline_path,
            baseline_bytes=baseline_bytes,
            force=force,
        )

    return WordExportResult(
        docx_path=output_path,
        baseline_path=baseline_path,
        baseline=baseline_model,
    )


def resolve_pandoc(pandoc: str | Path | None = None) -> Path:
    """Locate Pandoc through PATH or an explicit --pandoc path."""

    if pandoc is None:
        found = shutil.which("pandoc")
        if found is not None:
            return Path(found)
        for candidate in _pandoc_install_candidates():
            if candidate.is_file():
                return candidate
        raise _pandoc_missing()

    candidate = Path(pandoc).expanduser()
    if not candidate.is_absolute():
        found = shutil.which(str(candidate))
        if found is not None:
            candidate = Path(found)
    if not candidate.is_file():
        raise _pandoc_missing(candidate)
    return candidate


@dataclass(frozen=True)
class _VisibleSlot:
    text: str
    paragraph_count: int


def _load_outline(root: Path) -> Outline:
    try:
        return load_outline(root)
    except OutlineError as exc:
        raise WordBridgeError(
            "ERR_WORD_SLOT_CONTEXT",
            str(exc),
            "Fix prewrite/outline.yaml and the slot fences before exporting.",
        ) from exc


def _read_spans(text: str, outline: Outline) -> dict[str, SlotSpan]:
    try:
        spans = read_slot_spans(text, outline)
    except OutlineError as exc:
        raise WordBridgeError(
            "ERR_WORD_SLOT_CONTEXT",
            str(exc),
            "Fix the slot fences or remove unknown slot ids before exporting.",
        ) from exc
    if set(spans) != set(outline.slots):
        missing = sorted(set(outline.slots) - set(spans))
        raise WordBridgeError(
            "ERR_WORD_SLOT_CONTEXT",
            f"Draft is missing slot fences for: {', '.join(missing)}",
            "Add exactly one matching fence pair for every outline slot.",
        )
    for span in spans.values():
        body = text[span.body_start : span.body_end]
        if not body.strip():
            raise WordBridgeError(
                "ERR_WORD_EMPTY_SLOT",
                f"Slot {span.slot_id!r} has an empty body.",
                "Put at least one paragraph inside the slot fences.",
            )
        if any(line.lstrip().startswith(":::") for line in body.splitlines()):
            raise WordBridgeError(
                "ERR_WORD_UNSUPPORTED_CONTENT",
                f"Slot {span.slot_id!r} contains a line starting with ':::'.",
                "D1 does not support nested Pandoc fenced Divs inside a slot.",
            )
    return spans


def _build_export_markdown(text: str, spans: dict[str, SlotSpan]) -> str:
    pieces: list[str] = []
    cursor = 0
    for span in sorted(spans.values(), key=lambda item: item.body_start):
        style_name = _bookmark_name(span.slot_id)
        body = text[span.body_start : span.body_end].strip("\n")
        pieces.append(text[cursor : span.start_marker_start])
        pieces.append(f'\n::: {{custom-style="{style_name}"}}\n{body}\n:::\n\n')
        cursor = span.end_marker_end
    pieces.append(text[cursor:])
    return "".join(pieces)


def _insert_bookmarks(source: Path, target: Path, spans: dict[str, SlotSpan]) -> None:
    document = Document(str(source))
    existing_names = {
        element.get(qn("w:name"))
        for element in document.element.body.iter(qn("w:bookmarkStart"))
    }
    existing_ids: list[int] = []
    for element in document.element.body.iter(qn("w:bookmarkStart")):
        raw_id = element.get(qn("w:id"))
        if raw_id is not None and raw_id.isdigit():
            existing_ids.append(int(raw_id))
    next_id = max(existing_ids, default=0) + 1

    for span in sorted(spans.values(), key=lambda item: item.body_start):
        bookmark_name = _bookmark_name(span.slot_id)
        if bookmark_name in existing_names:
            raise WordBridgeError(
                "ERR_WORD_BOOKMARK_INVALID",
                f"DOCX already contains bookmark {bookmark_name!r}.",
                "Export from a fresh draft; do not reuse an already bookmarked DOCX.",
            )
        paragraphs = [
            paragraph
            for paragraph in document.paragraphs
            if _style_matches(paragraph, bookmark_name)
        ]
        while paragraphs and not paragraphs[0].text.strip():
            paragraphs.pop(0)
        while paragraphs and not paragraphs[-1].text.strip():
            paragraphs.pop()
        if not paragraphs:
            raise WordBridgeError(
                "ERR_WORD_SLOT_NOT_FOUND",
                f"Pandoc DOCX has no styled paragraph for slot {span.slot_id!r}.",
                "Keep slot bodies as ordinary paragraphs or check the outline/draft.",
            )

        start = OxmlElement("w:bookmarkStart")
        start.set(qn("w:id"), str(next_id))
        start.set(qn("w:name"), bookmark_name)
        end = OxmlElement("w:bookmarkEnd")
        end.set(qn("w:id"), str(next_id))

        first_paragraph = paragraphs[0]._p
        paragraph_properties = first_paragraph.find(qn("w:pPr"))
        if paragraph_properties is not None:
            paragraph_properties.addnext(start)
        else:
            first_paragraph.insert(0, start)
        paragraphs[-1]._p.append(end)
        existing_names.add(bookmark_name)
        next_id += 1

    document.save(str(target))


def _verify_docx(path: Path, spans: dict[str, SlotSpan]) -> dict[str, _VisibleSlot]:
    document = Document(str(path))
    full_text = "\n".join(paragraph.text for paragraph in document.paragraphs)
    if BOOKMARK_PREFIX in full_text:
        raise WordBridgeError(
            "ERR_WORD_BOOKMARK_INVALID",
            "The exported DOCX contains a visible pf_slot bookmark name.",
            "Do not print slot ids or bookmark names in the draft body.",
        )

    visible: dict[str, _VisibleSlot] = {}
    for span in sorted(spans.values(), key=lambda item: item.body_start):
        bookmark_name = _bookmark_name(span.slot_id)
        paragraphs = [
            paragraph
            for paragraph in document.paragraphs
            if _style_matches(paragraph, bookmark_name)
        ]
        while paragraphs and not paragraphs[0].text.strip():
            paragraphs.pop(0)
        while paragraphs and not paragraphs[-1].text.strip():
            paragraphs.pop()
        if not paragraphs:
            raise WordBridgeError(
                "ERR_WORD_SLOT_NOT_FOUND",
                f"No visible paragraph found for slot {span.slot_id!r}.",
                "Check Pandoc custom-style rendering for this draft.",
            )
        text = "\n".join(paragraph.text for paragraph in paragraphs)
        if not text.strip():
            raise WordBridgeError(
                "ERR_WORD_SLOT_NOT_FOUND",
                f"Slot {span.slot_id!r} has no visible text in the DOCX.",
                "D1 requires visible paragraph text in every slot.",
            )
        visible[span.slot_id] = _VisibleSlot(
            text=text,
            paragraph_count=len(paragraphs),
        )

    with zipfile.ZipFile(path) as archive:
        try:
            xml = archive.read("word/document.xml")
        except KeyError as exc:
            raise WordBridgeError(
                "ERR_WORD_BOOKMARK_INVALID",
                "The DOCX has no word/document.xml part.",
                "Re-export the document with Pandoc.",
            ) from exc
    root = etree.fromstring(xml)
    body = root.find(f"{_W}body")
    if body is None:
        raise WordBridgeError(
            "ERR_WORD_BOOKMARK_INVALID",
            "The DOCX body is missing.",
            "Re-export the document with Pandoc.",
        )
    elements = list(body.iter())
    starts = [element for element in elements if element.tag == f"{_W}bookmarkStart"]
    ends = [element for element in elements if element.tag == f"{_W}bookmarkEnd"]

    start_by_name: dict[str, Any] = {}
    start_by_id: dict[str, Any] = {}
    end_by_id: dict[str, Any] = {}
    for start in starts:
        name = start.get(f"{_W}name")
        bookmark_id = start.get(f"{_W}id")
        if name is None or bookmark_id is None:
            raise WordBridgeError(
                "ERR_WORD_BOOKMARK_INVALID",
                "A bookmark is missing its name or id.",
                "Re-export the document with Pandoc.",
            )
        if name in start_by_name or bookmark_id in start_by_id:
            raise WordBridgeError(
                "ERR_WORD_BOOKMARK_INVALID",
                f"Duplicate bookmark name or id in DOCX: {name!r}/{bookmark_id!r}.",
                "Re-export from a fresh draft.",
            )
        start_by_name[name] = start
        start_by_id[bookmark_id] = start
    for end in ends:
        bookmark_id = end.get(f"{_W}id")
        if bookmark_id is None or bookmark_id in end_by_id:
            raise WordBridgeError(
                "ERR_WORD_BOOKMARK_INVALID",
                "A bookmark end is missing its id or is duplicated.",
                "Re-export the document with Pandoc.",
            )
        end_by_id[bookmark_id] = end
    if set(start_by_id) != set(end_by_id):
        raise WordBridgeError(
            "ERR_WORD_BOOKMARK_INVALID",
            "DOCX bookmark starts and ends do not pair up.",
            "Re-export the document with Pandoc.",
        )

    expected_names = {
        _bookmark_name(span.slot_id)
        for span in spans.values()
    }
    actual_pf_names = {
        name for name in start_by_name if name.startswith(BOOKMARK_PREFIX)
    }
    if actual_pf_names != expected_names:
        raise WordBridgeError(
            "ERR_WORD_BOOKMARK_INVALID",
            "DOCX pf_slot bookmark set does not match the outline.",
            "Re-export from a fresh draft and check every slot fence.",
        )

    for span in sorted(spans.values(), key=lambda item: item.body_start):
        bookmark_name = _bookmark_name(span.slot_id)
        start = start_by_name[bookmark_name]
        bookmark_id = start.get(f"{_W}id")
        end = end_by_id[bookmark_id]
        start_index = elements.index(start)
        end_index = elements.index(end)
        if start_index >= end_index:
            raise WordBridgeError(
                "ERR_WORD_BOOKMARK_INVALID",
                f"Bookmark {bookmark_name!r} ends before it starts.",
                "Re-export the document with Pandoc.",
            )
        range_text = _bookmark_range_text(body, start, end)
        expected_text = visible[span.slot_id].text
        if _normalise_visible(range_text) != _normalise_visible(expected_text):
            raise WordBridgeError(
                "ERR_WORD_BOOKMARK_INVALID",
                f"Bookmark {bookmark_name!r} range does not match its styled paragraph text.",
                "Re-export from a fresh draft; do not reuse a Word-edited DOCX.",
            )

    return visible


def _style_matches(paragraph: Any, style_name: str) -> bool:
    style = getattr(paragraph, "style", None)
    if style is None:
        return False
    names = {
        str(getattr(style, "name", "")),
        str(getattr(style, "style_id", "")),
    }
    return style_name.casefold() in {name.casefold() for name in names if name}


def _bookmark_range_text(body: Any, start: Any, end: Any, *, include_math: bool = False) -> str:
    pieces: list[str] = []
    collecting = False
    for element in body.iter():
        if element is start:
            collecting = True
            continue
        if element is end:
            break
        if not collecting:
            continue
        if element.tag == f"{_W}p":
            if pieces:
                pieces.append("\n")
            continue
        if element.tag == f"{_W}t" or (include_math and element.tag == _MATH_TEXT):
            pieces.append(element.text or "")
        elif element.tag == f"{_W}tab":
            pieces.append("\t")
        elif element.tag == f"{_W}br":
            pieces.append("\n")
    return "".join(pieces)


def _normalise_visible(text: str) -> str:
    return " ".join(text.split())


def _bookmark_name(slot_id: str) -> str:
    name = f"{BOOKMARK_PREFIX}{slot_id}"
    if len(name) > MAX_BOOKMARK_LENGTH or _BOOKMARK_NAME_RE.fullmatch(name) is None:
        raise WordBridgeError(
            "ERR_INVALID_BOOKMARK_NAME",
            f"Slot id {slot_id!r} cannot form a valid Word bookmark.",
            "Use ASCII letters, digits and underscores; keep pf_slot_<id> <= 40 chars.",
        )
    return name


def _run_pandoc(
    pandoc: Path,
    source: Path,
    target: Path,
    *,
    lua_filter: Path | None = None,
) -> None:
    cmd = [
        str(pandoc),
        str(source),
        "--from=markdown-smart",
        "--to=docx",
    ]
    if lua_filter is not None:
        cmd.extend(["--lua-filter", str(lua_filter)])
    cmd.extend(["--output", str(target)])
    completed = _run_process(
        cmd,
        cwd=source.parent,
        missing_hint="Install Pandoc or pass --pandoc <path>.",
    )
    if completed.returncode != 0:
        detail = (completed.stderr or completed.stdout or "").strip()
        raise WordBridgeError(
            "ERR_PANDOC_FAILED",
            f"Pandoc exited with code {completed.returncode}: {detail}",
            "Check the Markdown/outline and run `pandoc --version`.",
        )
    if not target.is_file() or target.stat().st_size == 0:
        raise WordBridgeError(
            "ERR_PANDOC_FAILED",
            "Pandoc did not produce a non-empty DOCX.",
            "Check the Pandoc installation and retry.",
        )


def _pandoc_version(pandoc: Path) -> str:
    completed = _run_process(
        [str(pandoc), "--version"],
        cwd=pandoc.parent,
        missing_hint="Install Pandoc or pass --pandoc <path>.",
    )
    if completed.returncode != 0:
        detail = (completed.stderr or completed.stdout or "").strip()
        raise WordBridgeError(
            "ERR_PANDOC_FAILED",
            f"Pandoc --version failed: {detail}",
            "Repair the Pandoc installation or pass another --pandoc executable.",
        )
    first_line = (completed.stdout or "").splitlines()
    if not first_line or not first_line[0].strip():
        raise WordBridgeError(
            "ERR_PANDOC_FAILED",
            "Pandoc --version returned no version line.",
            "Repair the Pandoc installation.",
        )
    return first_line[0].strip()


def _run_process(
    args: list[str],
    *,
    cwd: Path,
    missing_hint: str,
) -> subprocess.CompletedProcess[str]:
    try:
        return subprocess.run(
            args,
            shell=False,
            cwd=str(cwd),
            capture_output=True,
            text=True,
            encoding="utf-8",
            timeout=PANDOC_TIMEOUT_SECONDS,
        )
    except FileNotFoundError as exc:
        raise WordBridgeError(
            "ERR_PANDOC_MISSING",
            f"Pandoc executable was not found: {args[0]}",
            missing_hint,
        ) from exc
    except subprocess.TimeoutExpired as exc:
        raise WordBridgeError(
            "ERR_PANDOC_FAILED",
            f"Pandoc timed out after {PANDOC_TIMEOUT_SECONDS} seconds.",
            "Simplify the draft or retry with a working Pandoc build.",
        ) from exc
    except OSError as exc:
        raise WordBridgeError(
            "ERR_PANDOC_FAILED",
            f"Could not start Pandoc: {exc}",
            missing_hint,
        ) from exc


def _read_draft_text(path: Path) -> str:
    try:
        text = path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as exc:
        raise WordBridgeError(
            "ERR_WORD_DRAFT_NOT_FOUND",
            f"Could not read draft {path}: {exc}",
            "Save the draft as UTF-8 Markdown and retry.",
        ) from exc
    return text.replace("\r\n", "\n").replace("\r", "\n")


def _resolve_workspace_path(root: Path, value: str | Path, *, label: str) -> Path:
    candidate = Path(value).expanduser()
    path = candidate if candidate.is_absolute() else root / candidate
    path = path.resolve()
    try:
        path.relative_to(root)
    except ValueError as exc:
        raise WordBridgeError(
            "ERR_WORD_PATH_OUTSIDE",
            f"{label.capitalize()} path must be inside the workspace: {path}",
            "Use a path under the current PaperFlow workspace.",
        ) from exc
    return path


def resolve_relative_docx(root: Path, value: str) -> Path:
    """Validate a workspace-relative Word path from a Web client."""
    candidate = Path(value)
    windows = PureWindowsPath(value)
    if candidate.is_absolute() or windows.anchor or value.startswith("~"):
        raise WordBridgeError(
            "ERR_WORD_PATH_RELATIVE_REQUIRED", "Use a workspace-relative DOCX path."
        )
    path = _resolve_workspace_path(root, candidate, label="DOCX")
    if candidate.suffix.lower() != ".docx" or path.suffix.lower() != ".docx":
        raise WordBridgeError("ERR_WORD_DOCX_PATH", "The path must name a .docx file.")
    return path


def _default_output_path(draft_path: Path) -> Path:
    return DEFAULT_OUTPUT_DIRECTORY / f"{draft_path.stem}_advisor.docx"


def _default_baseline_path(output_path: Path) -> Path:
    return DEFAULT_BASELINE_DIRECTORY / f"{output_path.stem}.json"


def _ensure_distinct_paths(
    *,
    protected_paths: list[Path],
    output_path: Path,
    baseline_path: Path,
) -> None:
    protected = set(protected_paths)
    if output_path in protected or baseline_path in protected or output_path == baseline_path:
        raise WordBridgeError(
            "ERR_WORD_OUTPUT_INVALID",
            "Output and baseline must not overwrite the draft, outline or each other.",
            "Choose separate paths under submissions/ and .paperflow/word_baselines/.",
        )


@dataclass(frozen=True)
class _V2Block:
    file_path: str
    section_id: str
    block_id: str
    block_type: str
    bookmark_name: str
    before_markdown: str
    leading_comments: tuple[str, ...]
    start_line: int
    end_line: int


def _resolve_export_sources(
    root: Path, draft: str | Path | None
) -> tuple[str, list[Path], Outline | None]:
    manuscript_root = (root / "manuscript").resolve()
    outline_file = root / "prewrite" / "outline.yaml"

    if draft is not None:
        draft_path = _resolve_workspace_path(root, draft, label="draft")
        if not draft_path.is_file():
            raise WordBridgeError(
                "ERR_WORD_DRAFT_NOT_FOUND",
                f"Draft file not found: {draft_path}",
                "Pass --draft with an existing Markdown file inside the workspace.",
            )
        if draft_path.suffix.lower() not in {".md", ".markdown"}:
            raise WordBridgeError(
                "ERR_WORD_DRAFT_INVALID",
                f"Draft must be a Markdown file: {draft_path}",
                "Use a .md draft such as manuscript/paper.md or draft_md/draft.md.",
            )
        is_in_manuscript = False
        try:
            draft_path.relative_to(manuscript_root)
            is_in_manuscript = True
        except ValueError:
            is_in_manuscript = False
        if is_in_manuscript or not outline_file.is_file():
            return "v2_manuscript", [draft_path], None
        return "v1_slot", [draft_path], _load_outline(root)

    try:
        ms_files = list_manuscript_paths(root)
    except DocumentError as exc:
        raise WordBridgeError("ERR_WORD_PATH_OUTSIDE", exc.message, exc.hint) from exc
    if ms_files:
        return "v2_manuscript", ms_files, None

    outline = _load_outline(root)
    draft_path = _resolve_workspace_path(root, outline.draft_file, label="draft")
    if not draft_path.is_file():
        raise WordBridgeError(
            "ERR_WORD_DRAFT_NOT_FOUND",
            f"Draft file not found: {draft_path}",
            "Pass --draft with an existing Markdown file inside the workspace.",
        )
    if draft_path.suffix.lower() not in {".md", ".markdown"}:
        raise WordBridgeError(
            "ERR_WORD_DRAFT_INVALID",
            f"Draft must be a Markdown file: {draft_path}",
            "Use a .md draft such as draft_md/draft.md.",
        )
    return "v1_slot", [draft_path], outline


def _split_v2_file_blocks(rel_path: str, normalized_text: str) -> list[_V2Block]:
    """Segment a v2 Markdown file into stable block units tracking section IDs."""

    sections = parse_file_sections(rel_path, normalized_text)
    sec_by_line: dict[int, str] = {}
    for sec in sections:
        for ln in range(sec.start_line, sec.end_line + 1):
            sec_by_line[ln] = sec.section_id

    lines = normalized_text.split("\n")
    raw_chunks: list[tuple[int, int, list[str]]] = []
    buf: list[str] = []
    chunk_start = 1
    in_fence = False

    for idx, line in enumerate(lines, start=1):
        if _FENCE_LINE_RE.match(line):
            in_fence = not in_fence
            if not buf:
                chunk_start = idx
            buf.append(line)
            continue
        if not in_fence and not line.strip():
            if buf:
                raw_chunks.append((chunk_start, idx - 1, buf))
                buf = []
            continue
        if not buf:
            chunk_start = idx
        buf.append(line)
    if buf:
        raw_chunks.append((chunk_start, len(lines), buf))

    blocks: list[_V2Block] = []
    block_counts: dict[str, int] = {}
    for c_start, c_end, chunk_lines in raw_chunks:
        leading_comments: list[str] = []
        body_start_offset = 0
        while body_start_offset < len(chunk_lines) and _V2_ANCHOR_COMMENT_RE.match(
            chunk_lines[body_start_offset]
        ):
            leading_comments.append(chunk_lines[body_start_offset])
            body_start_offset += 1

        body_lines = chunk_lines[body_start_offset:]
        if not any(ln.strip() for ln in body_lines):
            # Pure comment/blank chunk (e.g. standalone <!-- pf:sec=... -->)
            continue

        actual_start = c_start + body_start_offset
        section_id = sec_by_line.get(actual_start, sec_by_line.get(c_start, "__preamble__"))
        idx_in_sec = block_counts.get(section_id, 0)
        block_counts[section_id] = idx_in_sec + 1

        first_line = body_lines[0].lstrip()
        if _HEADING_LINE_RE.match(first_line):
            block_type = "heading"
        elif first_line.startswith("|"):
            block_type = "table"
        elif _FENCE_LINE_RE.match(first_line):
            block_type = "code"
        elif first_line.startswith(">"):
            block_type = "blockquote"
        elif re.match(r"^(?:[-*+]|\d+\.)\s+", first_line):
            block_type = "list"
        else:
            block_type = "paragraph"

        block_id = f"{rel_path}:{section_id}:b{idx_in_sec}"
        digest = hashlib.sha256(block_id.encode("utf-8")).hexdigest()[:16]
        bookmark_name = f"{V2_BOOKMARK_PREFIX}{digest}"
        blocks.append(
            _V2Block(
                file_path=rel_path,
                section_id=section_id,
                block_id=block_id,
                block_type=block_type,
                bookmark_name=bookmark_name,
                before_markdown="\n".join(body_lines),
                leading_comments=tuple(leading_comments),
                start_line=actual_start,
                end_line=c_end,
            )
        )
    return blocks


@dataclass(frozen=True)
class _PreparedMediaAsset:
    rel_path: str
    disk_path: Path
    sha256: str


@dataclass(frozen=True)
class _ExpectedMediaEmbed:
    fig_key: str
    name: str
    file_path: str
    display_number: int | None
    media_rel: str
    location: WordExportFigureLocation
    media_sha256: str


def _prepare_word_media_asset(
    source_path: Path,
    media_dir: Path,
    *,
    cache: dict[Path, _PreparedMediaAsset | None],
    display_path: str | None = None,
) -> tuple[_PreparedMediaAsset | None, str, str]:
    """Validate, copy or rasterize a local image into ``media/`` and return asset + status."""

    resolved = source_path.resolve()
    cached = cache.get(resolved)
    if resolved in cache:
        if cached is not None:
            return cached, "ok", ""
        return None, "invalid_or_missing", f"图片不可用：{display_path or resolved.name}"

    ok, reason, msg = inspect_image_path(resolved, display_path)
    if not ok:
        cache[resolved] = None
        return None, reason, msg

    media_dir.mkdir(parents=True, exist_ok=True)
    suffix = resolved.suffix.lower()
    stem_hash = hashlib.sha256(resolved.as_posix().encode("utf-8")).hexdigest()[:8]
    if suffix in {".png", ".jpg", ".jpeg"}:
        dest_name = f"{resolved.stem}_{stem_hash}{suffix}"
        dest = media_dir / dest_name
        shutil.copy2(resolved, dest)
        asset = _PreparedMediaAsset(
            rel_path=f"media/{dest_name}",
            disk_path=dest,
            sha256=_sha256_file(dest),
        )
        cache[resolved] = asset
        return asset, "ok", ""
    if suffix in {".svg", ".pdf"}:
        try:
            import pymupdf
        except Exception as exc:
            cache[resolved] = None
            return None, "rasterize_unavailable", f"缺少 SVG/PDF 栅格化引擎：{exc}"
        mupdf_mod: Any = pymupdf
        try:
            doc = mupdf_mod.open(str(resolved))
            try:
                if len(doc) == 0:
                    cache[resolved] = None
                    return (
                        None,
                        "corrupted",
                        f"图片文件不包含有效页面：{display_path or resolved.name}",
                    )
                pix = doc[0].get_pixmap(dpi=150)
                dest_name = f"{resolved.stem}_{stem_hash}.png"
                dest = media_dir / dest_name
                pix.save(str(dest))
            finally:
                doc.close()
        except Exception as exc:
            cache[resolved] = None
            return None, "corrupted", f"无法渲染图片 {display_path or resolved.name}：{exc}"
        if not dest.is_file() or dest.stat().st_size <= 0:
            cache[resolved] = None
            return None, "corrupted", f"图片栅格化产物为空：{display_path or resolved.name}"
        asset = _PreparedMediaAsset(
            rel_path=f"media/{dest_name}",
            disk_path=dest,
            sha256=_sha256_file(dest),
        )
        cache[resolved] = asset
        return asset, "ok", ""
    cache[resolved] = None
    return None, "invalid_format", f"不支持的图片格式：{suffix or '无扩展名'}"


def _build_missing_figure_placeholder(
    *,
    fig_key: str,
    name: str,
    display_number: int | None,
    caption_text: str,
    reason_message: str,
) -> str:
    number_label = f"Fig. {display_number}" if display_number is not None else name
    key_note = fig_key or name
    return (
        f"\n> **[缺图占位符 | MISSING FIGURE PLACEHOLDER]** {number_label}"
        f"（引用键 `{key_note}`，文件 `{name}`）导出时不可用：{reason_message}\n"
        f">\n"
        f"> *{caption_text}*\n\n"
    )


def _render_v2_export_markdown(
    root: Path,
    frozen_sources: list[tuple[Path, str, str]],
    media_dir: Path,
    *,
    allow_missing_figures: bool = False,
) -> tuple[
    str,
    list[_V2Block],
    dict[str, str],
    str,
    dict[str, str],
    list[WordExportMissingFigure],
    list[WordExportEmbeddedFigure],
    list[_ExpectedMediaEmbed],
]:
    """Build combined Pandoc Markdown, anchors, and figure audit metadata from frozen sources."""

    records = list_figure_records(root)
    records_by_key = {rec.fig_key: rec for rec in records}
    records_by_path: dict[Path, FigureRecord] = {}
    for rec in records:
        with suppress(FigureError):
            records_by_path[validate_figure_rel_path(root, rec.file_path).resolve()] = rec

    media_cache: dict[Path, _PreparedMediaAsset | None] = {}
    all_blocks: list[_V2Block] = []
    file_snapshots: dict[str, str] = {}
    raw_sources: dict[str, str] = {}
    file_blobs: list[str] = []
    out_parts: list[str] = []
    explicit_figure_paths: set[Path] = set()
    referenced_fig_keys: set[str] = set()

    # Collect per-figure diagnostics keyed by fig_key or path, preserving appearance order.
    missing_order: list[str] = []
    missing_meta: dict[str, dict[str, Any]] = {}
    missing_locations: dict[str, list[WordExportFigureLocation]] = {}

    embedded_order: list[str] = []
    embedded_meta: dict[str, dict[str, Any]] = {}
    embedded_counts: Counter[str] = Counter()
    expected_embeds: list[_ExpectedMediaEmbed] = []

    def caption_for(key: str) -> str:
        rec = records_by_key[key]
        number = rec.display_number or 1
        caption = rec.caption.strip().translate(_CAPTION_ESCAPE)
        return f"Fig. {number}: {caption}" if caption else f"Fig. {number}."

    def record_missing(
        issue_id: str,
        *,
        fig_key: str,
        name: str,
        file_path: str,
        display_number: int | None,
        reason: str,
        message: str,
        location: WordExportFigureLocation,
        has_record: bool,
    ) -> None:
        normalized_reason = {
            "missing_file": "missing_file",
            "invalid_path": "invalid_path",
            "corrupted": "corrupted",
            "unreadable": "corrupted",
            "invalid_format": "convert_failed",
            "rasterize_unavailable": "convert_failed",
            "not_registered": "unregistered_key",
            "ooxml_missing": "ooxml_missing",
        }.get(reason, "corrupted")
        if issue_id not in missing_meta:
            missing_order.append(issue_id)
            missing_meta[issue_id] = {
                "fig_key": fig_key or None,
                "figure_name": name,
                "file_path": file_path,
                "display_number": display_number,
                "reason": normalized_reason,
                "message": message,
                "has_record": has_record,
                "placeholder_inserted": allow_missing_figures,
            }
            missing_locations[issue_id] = []
        missing_locations[issue_id].append(location)

    def record_embedded_occurrence(
        embed_id: str,
        *,
        fig_key: str,
        name: str,
        file_path: str,
        display_number: int | None,
        asset: _PreparedMediaAsset,
        location: WordExportFigureLocation,
        emit_now: bool,
    ) -> None:
        if embed_id not in embedded_meta:
            embedded_order.append(embed_id)
            embedded_meta[embed_id] = {
                "fig_key": fig_key or None,
                "figure_name": name,
                "file_path": file_path,
                "display_number": display_number,
                "media_sha256": asset.sha256,
            }
        embedded_counts[embed_id] += 1
        if emit_now:
            expected_embeds.append(
                _ExpectedMediaEmbed(
                    fig_key=fig_key,
                    name=name,
                    file_path=file_path,
                    display_number=display_number,
                    media_rel=asset.rel_path,
                    location=location,
                    media_sha256=asset.sha256,
                )
            )

    # Pre-scan frozen sources to detect explicit Markdown images and registered figure references.
    for src, _rel_path, normalized in frozen_sources:
        masked = mask_markdown_examples(normalized)
        referenced_fig_keys.update(ref.fig_key for ref in extract_figure_references(masked))
        for m in _MD_IMAGE_RE.finditer(masked):
            raw_target = m.group(2).strip().split()[0]
            cand_from_file = (src.parent / raw_target).resolve()
            cand_from_root = (root / raw_target).resolve()
            chosen = cand_from_file if cand_from_file.exists() else cand_from_root
            if chosen.is_relative_to(root):
                explicit_figure_paths.add(chosen)
            elif cand_from_root.is_relative_to(root):
                explicit_figure_paths.add(cand_from_root)

    emitted_fig_keys: set[str] = set()

    for src, rel_path, normalized in frozen_sources:
        file_snapshots[rel_path] = _sha256_text(normalized)
        raw_sources[rel_path] = normalized
        file_blobs.append(f"{rel_path}\n{normalized}")
        blocks = _split_v2_file_blocks(rel_path, normalized)
        all_blocks.extend(blocks)

        for blk in blocks:
            if blk.leading_comments:
                out_parts.append("\n".join(blk.leading_comments) + "\n")

            rendered_body = blk.before_markdown
            masked = mask_markdown_examples(rendered_body)

            def _line_for_offset(
                offset: int, text: str = rendered_body, start: int = blk.start_line
            ) -> int:
                return start + text.count("\n", 0, offset)

            # Rewrite explicit Markdown images after validating workspace path + file integrity.
            image_edits: list[tuple[int, int, str]] = []
            for match in _MD_IMAGE_RE.finditer(rendered_body):
                if masked[match.start()] != "!":
                    continue
                alt_txt = match.group(1)
                raw_spec = match.group(2).strip()
                parts_spec = raw_spec.split(maxsplit=1)
                raw_target = parts_spec[0]
                title_part = f" {parts_spec[1]}" if len(parts_spec) > 1 else ""
                cand_from_file = (src.parent / raw_target).resolve()
                cand_from_root = (root / raw_target).resolve()
                if cand_from_file.is_file():
                    candidate = cand_from_file
                elif cand_from_root.is_file():
                    candidate = cand_from_root
                elif cand_from_file.is_relative_to(root):
                    candidate = cand_from_file
                else:
                    candidate = cand_from_root
                if not candidate.is_relative_to(root):
                    raise WordBridgeError(
                        "ERR_WORD_PATH_OUTSIDE",
                        f"Image source must stay inside the workspace: {alt_txt}",
                    )
                img_rec: FigureRecord | None = records_by_path.get(candidate)
                if img_rec is None:
                    # Also match registered figure paths even when the file was moved/deleted!
                    for known_path, known_rec in records_by_path.items():
                        if cand_from_file == known_path or cand_from_root == known_path:
                            img_rec = known_rec
                            break

                loc = WordExportFigureLocation(
                    file_path=blk.file_path,
                    section_id=blk.section_id,
                    line=_line_for_offset(match.start()),
                )
                if img_rec is not None:
                    ok, reason, msg = inspect_figure_file(root, img_rec)
                    asset, asset_reason, asset_msg = (
                        _prepare_word_media_asset(
                            candidate, media_dir, cache=media_cache, display_path=img_rec.file_path
                        )
                        if ok
                        else (None, reason, msg)
                    )
                    if asset is None:
                        record_missing(
                            img_rec.fig_key,
                            fig_key=img_rec.fig_key,
                            name=img_rec.original_filename,
                            file_path=img_rec.file_path,
                            display_number=img_rec.display_number,
                            reason=asset_reason,
                            message=asset_msg,
                            location=loc,
                            has_record=True,
                        )
                        cap = caption_for(img_rec.fig_key)
                        placeholder = _build_missing_figure_placeholder(
                            fig_key=img_rec.fig_key,
                            name=img_rec.original_filename,
                            display_number=img_rec.display_number,
                            caption_text=cap,
                            reason_message=asset_msg,
                        )
                        image_edits.append((match.start(), match.end(), placeholder.strip()))
                        continue
                    final_alt = (
                        caption_for(img_rec.fig_key)
                        if img_rec.fig_key in referenced_fig_keys
                        else alt_txt
                    )
                    record_embedded_occurrence(
                        img_rec.fig_key,
                        fig_key=img_rec.fig_key,
                        name=img_rec.original_filename,
                        file_path=img_rec.file_path,
                        display_number=img_rec.display_number,
                        asset=asset,
                        location=loc,
                        emit_now=True,
                    )
                    image_edits.append(
                        (
                            match.start(),
                            match.end(),
                            f"![{final_alt}]({asset.rel_path}{title_part})",
                        )
                    )
                else:
                    disp_name = Path(raw_target).name or raw_target
                    asset, asset_reason, asset_msg = _prepare_word_media_asset(
                        candidate, media_dir, cache=media_cache, display_path=raw_target
                    )
                    if asset is None:
                        issue_id = f"path:{raw_target}"
                        record_missing(
                            issue_id,
                            fig_key="",
                            name=disp_name,
                            file_path=raw_target,
                            display_number=None,
                            reason=asset_reason,
                            message=asset_msg,
                            location=loc,
                            has_record=False,
                        )
                        placeholder = _build_missing_figure_placeholder(
                            fig_key="",
                            name=disp_name,
                            display_number=None,
                            caption_text=alt_txt or disp_name,
                            reason_message=asset_msg,
                        )
                        image_edits.append((match.start(), match.end(), placeholder.strip()))
                        continue
                    record_embedded_occurrence(
                        f"path:{asset.sha256}",
                        fig_key="",
                        name=disp_name,
                        file_path=raw_target,
                        display_number=None,
                        asset=asset,
                        location=loc,
                        emit_now=True,
                    )
                    image_edits.append(
                        (match.start(), match.end(), f"![{alt_txt}]({asset.rel_path}{title_part})")
                    )

            referenced_keys: list[tuple[str, WordExportFigureLocation]] = []
            edits = image_edits.copy()
            for match in _FIG_TOKEN_RE.finditer(masked):
                if any(start <= match.start() < end for start, end, _ in image_edits):
                    continue
                key = match[1]
                loc = WordExportFigureLocation(
                    file_path=blk.file_path,
                    section_id=blk.section_id,
                    line=_line_for_offset(match.start()),
                )
                referenced_keys.append((key, loc))
                reg_rec: FigureRecord | None = records_by_key.get(key)
                if reg_rec is None:
                    record_missing(
                        key,
                        fig_key=key,
                        name=key,
                        file_path="",
                        display_number=None,
                        reason="unregistered_key",
                        message=f"图库中未找到引用键 {key}。",
                        location=loc,
                        has_record=False,
                    )
                    edits.append((match.start(), match.end(), f"[Unresolved: {key}]"))
                    continue

                value = f"Fig. {reg_rec.display_number or 1}"
                edits.append((match.start(), match.end(), value))

                ok, reason, msg = inspect_figure_file(root, reg_rec)
                fig_abs: Path | None = None
                if ok:
                    with suppress(FigureError):
                        fig_abs = validate_figure_rel_path(root, reg_rec.file_path).resolve()
                if fig_abs is None or not ok:
                    record_missing(
                        key,
                        fig_key=key,
                        name=reg_rec.original_filename,
                        file_path=reg_rec.file_path,
                        display_number=reg_rec.display_number,
                        reason=reason,
                        message=msg,
                        location=loc,
                        has_record=True,
                    )
                else:
                    asset, asset_reason, asset_msg = _prepare_word_media_asset(
                        fig_abs, media_dir, cache=media_cache, display_path=reg_rec.file_path
                    )
                    if asset is None:
                        record_missing(
                            key,
                            fig_key=key,
                            name=reg_rec.original_filename,
                            file_path=reg_rec.file_path,
                            display_number=reg_rec.display_number,
                            reason=asset_reason,
                            message=asset_msg,
                            location=loc,
                            has_record=True,
                        )

            for start, end, value in sorted(edits, reverse=True):
                rendered_body = rendered_body[:start] + value + rendered_body[end:]

            # Guard against fence collision inside block body
            fence = ":" * 8
            while fence in rendered_body:
                fence += ":"
            out_parts.append(
                f"\n{fence} {{#{blk.bookmark_name}}}\n{rendered_body.strip('\n')}\n{fence}\n\n"
            )

            # Embed referenced registered figures (or visible placeholder if missing) once per key
            for key, location in referenced_keys:
                key_rec: FigureRecord | None = records_by_key.get(key)
                if key_rec is None:
                    if key not in emitted_fig_keys:
                        emitted_fig_keys.add(key)
                        issue = missing_meta.get(key)
                        reason_msg = (
                            str(issue["message"]) if issue else f"图库中未找到引用键 {key}。"
                        )
                        out_parts.append(
                            _build_missing_figure_placeholder(
                                fig_key=key,
                                name=key,
                                display_number=None,
                                caption_text=key,
                                reason_message=reason_msg,
                            )
                        )
                    continue

                fig_abs_opt: Path | None = None
                with suppress(FigureError):
                    fig_abs_opt = validate_figure_rel_path(root, key_rec.file_path).resolve()
                if fig_abs_opt is not None and fig_abs_opt in explicit_figure_paths:
                    # Explicit image already handles embedding (or placeholder) in its own block.
                    continue

                cached_asset = media_cache.get(fig_abs_opt) if fig_abs_opt is not None else None
                first_emit = key not in emitted_fig_keys
                emitted_fig_keys.add(key)
                if cached_asset is not None:
                    record_embedded_occurrence(
                        key,
                        fig_key=key,
                        name=key_rec.original_filename,
                        file_path=key_rec.file_path,
                        display_number=key_rec.display_number,
                        asset=cached_asset,
                        location=location,
                        emit_now=first_emit,
                    )
                    if first_emit:
                        cap_text = caption_for(key)
                        out_parts.append(f"\n![{cap_text}]({cached_asset.rel_path})\n\n")
                elif first_emit:
                    cap_text = caption_for(key)
                    issue = missing_meta.get(key)
                    reason_msg = (
                        str(issue["message"]) if issue else f"图片文件不可用：{key_rec.file_path}"
                    )
                    out_parts.append(
                        _build_missing_figure_placeholder(
                            fig_key=key,
                            name=key_rec.original_filename,
                            display_number=key_rec.display_number,
                            caption_text=cap_text,
                            reason_message=reason_msg,
                        )
                    )

    if not all_blocks:
        raise WordBridgeError(
            "ERR_WORD_EMPTY_SLOT",
            "Manuscript has no non-empty content blocks to export.",
            "Add at least one heading or paragraph under manuscript/ before exporting.",
        )

    missing_models = [
        WordExportMissingFigure(
            **missing_meta[issue_id],
            locations=missing_locations[issue_id],
        )
        for issue_id in missing_order
    ]
    embedded_models = [
        WordExportEmbeddedFigure(
            **{
                **embedded_meta[embed_id],
                "occurrence_count": embedded_counts[embed_id],
            }
        )
        for embed_id in embedded_order
    ]

    combined_sha256 = _sha256_text("\n---\n".join(file_blobs))
    if missing_models and not allow_missing_figures:
        summary_keys = ", ".join(m.fig_key or m.figure_name for m in missing_models)
        raise WordBridgeError(
            "ERR_WORD_MISSING_FIGURES",
            f"检测到 {len(missing_models)} 张引用图片缺失、损坏或无法嵌入：{summary_keys}。",
            "请在图库重新关联原图，或明确确认导出带缺图占位符的版本。",
            details={
                "doc_sha256": _content_sha256(raw_sources),
                "missing_figures": [m.model_dump(mode="json") for m in missing_models],
            },
        )

    return (
        "".join(out_parts),
        all_blocks,
        file_snapshots,
        combined_sha256,
        raw_sources,
        missing_models,
        embedded_models,
        expected_embeds,
    )


def _write_v2_anchor_lua_filter(path: Path) -> None:
    lua_code = """local next_id = 100000
function Div(el)
  if FORMAT ~= "docx" then return nil end
  local id = el.identifier
  if id ~= nil and string.sub(id, 1, 6) == "pf_v2_" then
    next_id = next_id + 1
    local bid = tostring(next_id)
    local start_xml = pandoc.RawBlock(
      "openxml",
      '<w:bookmarkStart w:id="' .. bid .. '" w:name="' .. id .. '"/>'
    )
    local end_xml = pandoc.RawBlock(
      "openxml",
      '<w:bookmarkEnd w:id="' .. bid .. '"/>'
    )
    local out = { start_xml }
    for _, blk in ipairs(el.content) do
      table.insert(out, blk)
    end
    table.insert(out, end_xml)
    return out
  end
end
"""
    path.write_text(lua_code, encoding="utf-8", newline="\n")


def _verify_v2_docx(
    path: Path, blocks: list[_V2Block]
) -> dict[str, _VisibleSlot]:
    with zipfile.ZipFile(path) as archive:
        try:
            xml = archive.read("word/document.xml")
        except KeyError as exc:
            raise WordBridgeError(
                "ERR_WORD_BOOKMARK_INVALID",
                "The DOCX has no word/document.xml part.",
                "Re-export the document with Pandoc.",
            ) from exc
    root = etree.fromstring(xml)
    body = root.find(f"{_W}body")
    if body is None:
        raise WordBridgeError(
            "ERR_WORD_BOOKMARK_INVALID",
            "The DOCX body is missing.",
            "Re-export the document with Pandoc.",
        )

    elements = list(body.iter())
    starts = [el for el in elements if el.tag == f"{_W}bookmarkStart"]
    ends = [el for el in elements if el.tag == f"{_W}bookmarkEnd"]
    start_by_name: dict[str, Any] = {}
    start_by_id: dict[str, Any] = {}
    end_by_id: dict[str, Any] = {}
    for start in starts:
        name = start.get(f"{_W}name")
        bid = start.get(f"{_W}id")
        if name is None or bid is None:
            continue
        start_by_name[name] = start
        start_by_id[bid] = start
    for end in ends:
        bid = end.get(f"{_W}id")
        if bid is not None:
            end_by_id[bid] = end

    result: dict[str, _VisibleSlot] = {}
    for blk in blocks:
        start = start_by_name.get(blk.bookmark_name)
        if start is None:
            raise WordBridgeError(
                "ERR_WORD_BOOKMARK_INVALID",
                f"DOCX is missing bookmark {blk.bookmark_name!r} for block {blk.block_id}.",
                "Re-export the manuscript with Pandoc.",
            )
        bid = start.get(f"{_W}id")
        end = end_by_id.get(bid or "")
        if end is None:
            raise WordBridgeError(
                "ERR_WORD_BOOKMARK_INVALID",
                f"DOCX bookmark {blk.bookmark_name!r} has no matching end tag.",
                "Re-export the manuscript with Pandoc.",
            )
        text = _bookmark_range_text(body, start, end, include_math=True)
        p_count = 0
        collecting = False
        for el in body.iter():
            if el is start:
                collecting = True
                continue
            if el is end:
                break
            if collecting and el.tag == f"{_W}p":
                p_count += 1
        result[blk.bookmark_name] = _VisibleSlot(
            text=text,
            paragraph_count=max(1, p_count),
        )
    return result


def _verify_v2_docx_images(
    docx_path: Path,
    expected_embeds: list[_ExpectedMediaEmbed],
) -> None:
    """Verify OOXML drawing/image relationships and SHA-256 embed counts inside ``docx_path``."""

    if not expected_embeds:
        return

    with zipfile.ZipFile(docx_path) as archive:
        names = set(archive.namelist())
        if "word/_rels/document.xml.rels" not in names:
            raise WordBridgeError(
                "ERR_WORD_MISSING_FIGURES",
                "Pandoc 导出的 Word 文档缺少 word/_rels/document.xml.rels 图片关系表。",
                "请检查图片格式与路径后重试导出。",
            )
        doc_root = etree.fromstring(archive.read("word/document.xml"))
        rels_root = etree.fromstring(archive.read("word/_rels/document.xml.rels"))

        rels_map: dict[str, str] = {}
        for rel in rels_root.findall(f"{{{_PKG_REL_NS}}}Relationship"):
            rid = rel.get("Id")
            target = rel.get("Target")
            if (
                not rid or not target
                or rel.get("TargetMode", "Internal") != "Internal"
                or rel.get("Type") != f"{_R_NS}/image"
            ):
                continue
            normalized_target = target.replace("\\", "/").lstrip("/")
            if not normalized_target.startswith("word/"):
                normalized_target = PurePosixPath("word", normalized_target).as_posix()
            rels_map[rid] = normalized_target

        media_hashes: dict[str, str] = {}
        for entry_name in names:
            if not entry_name.startswith("word/media/"):
                continue
            payload = archive.read(entry_name)
            if not payload:
                raise WordBridgeError(
                    "ERR_WORD_MISSING_FIGURES",
                    f"Word 文档中的媒体资源为空：{entry_name}",
                )
            media_hashes[entry_name] = hashlib.sha256(payload).hexdigest()

    actual_counts_by_sha: Counter[str] = Counter()
    for blip in doc_root.iter(f"{_A}blip"):
        rid = blip.get(f"{_R}embed")
        if not rid:
            continue
        target = rels_map.get(rid)
        if not target or target not in media_hashes:
            continue
        actual_counts_by_sha[media_hashes[target]] += 1
    for imgdata in doc_root.iter(f"{_V}imagedata"):
        rid = imgdata.get(f"{_R}id")
        if not rid:
            continue
        target = rels_map.get(rid)
        if not target or target not in media_hashes:
            continue
        actual_counts_by_sha[media_hashes[target]] += 1

    expected_counts_by_sha: Counter[str] = Counter(e.media_sha256 for e in expected_embeds)
    missing_embeds: list[WordExportMissingFigure] = []
    seen_missing_keys: set[str] = set()
    for embed in expected_embeds:
        actual_n = actual_counts_by_sha.get(embed.media_sha256, 0)
        expected_n = expected_counts_by_sha[embed.media_sha256]
        if actual_n < expected_n:
            key_id = embed.fig_key or f"path:{embed.file_path}"
            if key_id in seen_missing_keys:
                continue
            seen_missing_keys.add(key_id)
            missing_embeds.append(
                WordExportMissingFigure(
                    fig_key=embed.fig_key or None,
                    figure_name=embed.name,
                    file_path=embed.file_path,
                    display_number=embed.display_number,
                    reason="ooxml_missing",
                    message=(
                        f"Pandoc 转换后实际嵌入数量（{actual_n}）少于预期引用数量（{expected_n}）。"
                    ),
                    locations=[
                        e.location for e in expected_embeds
                        if (e.fig_key or f"path:{e.file_path}") == key_id
                    ],
                    has_record=bool(embed.fig_key),
                    placeholder_inserted=False,
                )
            )
    if missing_embeds:
        summary = ", ".join(m.fig_key or m.figure_name for m in missing_embeds)
        raise WordBridgeError(
            "ERR_WORD_MISSING_FIGURES",
            f"Word 文档图片嵌入校验未通过，以下图片未按预期写入 OOXML：{summary}。",
            "请检查图片文件并在图库中重新关联有效图片后导出。",
            details={"missing_figures": [m.model_dump(mode="json") for m in missing_embeds]},
        )


def _export_v2_manuscript_docx(
    *,
    root: Path,
    source_paths: list[Path],
    output_path: Path,
    baseline_path: Path,
    pandoc: str | Path | None,
    force: bool,
    expected_doc_sha256: str | None = None,
    allow_missing_figures: bool = False,
) -> WordExportResult:
    pandoc_path = resolve_pandoc(pandoc)
    pandoc_version = _pandoc_version(pandoc_path)

    with workspace_publish_lock(root):
        frozen_sources: list[tuple[Path, str, str]] = []
        raw_map: dict[str, str] = {}
        for src in source_paths:
            rel_path = _relative_path(root, src)
            normalized = _read_draft_text(src)
            frozen_sources.append((src, rel_path, normalized))
            raw_map[rel_path] = normalized
        doc_sha256 = _content_sha256(raw_map)

    if expected_doc_sha256 is not None and doc_sha256 != expected_doc_sha256:
        raise WordBridgeError(
            "ERR_DOC_VERSION_CONFLICT",
            "导出前检测到磁盘文稿版本已变化，已停止导出以免生成旧版本。",
            "请核对最新文稿版本后重新导出。",
            details={
                "expected_doc_sha256": expected_doc_sha256,
                "actual_doc_sha256": doc_sha256,
            },
        )

    with _temporary_directory(root) as temporary:
        media_dir = temporary / "media"
        (
            export_markdown,
            blocks,
            file_snapshots,
            source_sha256,
            raw_sources,
            missing_figures,
            embedded_figures,
            expected_embeds,
        ) = _render_v2_export_markdown(
            root,
            frozen_sources,
            media_dir,
            allow_missing_figures=allow_missing_figures,
        )
        export_md_path = temporary / "export.md"
        export_md_path.write_text(export_markdown, encoding="utf-8", newline="\n")
        lua_filter_path = temporary / "pf_v2_anchors.lua"
        _write_v2_anchor_lua_filter(lua_filter_path)

        bookmarked_docx = temporary / "bookmarked.docx"
        _run_pandoc(
            pandoc_path,
            export_md_path,
            bookmarked_docx,
            lua_filter=lua_filter_path,
        )
        visible_blocks = _verify_v2_docx(bookmarked_docx, blocks)
        _verify_v2_docx_images(bookmarked_docx, expected_embeds)
        docx_sha256 = _sha256_file(bookmarked_docx)

        anchors = [
            WordExportV2Anchor(
                anchor_id=blk.block_id,
                bookmark_name=blk.bookmark_name,
                file_path=blk.file_path,
                section_id=blk.section_id,
                block_id=blk.block_id,
                kind="heading" if blk.block_type == "heading" else "block",
                start_line=blk.start_line,
                end_line=blk.end_line,
                body=blk.before_markdown,
                body_sha256=_sha256_text(blk.before_markdown),
                visible_text=visible_blocks[blk.bookmark_name].text,
                paragraph_count=visible_blocks[blk.bookmark_name].paragraph_count,
            )
            for blk in blocks
        ]
        source_files = [_relative_path(root, p) for p in source_paths]
        baseline_model = WordExportBaseline(
            baseline_id=uuid4(),
            mode="v2_manuscript",
            docx_path=_relative_path(root, output_path),
            docx_sha256=docx_sha256,
            source_draft=source_files[0],
            source_sha256=source_sha256,
            doc_sha256=doc_sha256,
            outline_path="",
            protected_text_sha256=source_sha256,
            pandoc_version=pandoc_version,
            exported_at=datetime.now(UTC),
            slots=[],
            source_files=source_files,
            anchors=anchors,
            file_snapshots=file_snapshots,
            has_missing_figures=bool(missing_figures),
            missing_figures=missing_figures,
            embedded_figures=embedded_figures,
        )
        baseline_bytes = (
            json.dumps(
                baseline_model.model_dump(mode="json"),
                ensure_ascii=False,
                indent=2,
            )
            + "\n"
        ).encode("utf-8")

        sources_snapshot_path = baseline_path.parent / "sources" / f"{baseline_path.stem}.json"
        if sources_snapshot_path.resolve() != sources_snapshot_path:
            raise WordBridgeError("ERR_WORD_PATH_OUTSIDE", "Invalid Word source snapshot path.")
        _write_output_and_baseline(
            output_path=output_path,
            output_bytes=bookmarked_docx.read_bytes(),
            baseline_path=baseline_path,
            baseline_bytes=baseline_bytes,
            force=force,
            source_snapshot=(
                sources_snapshot_path,
                (json.dumps(raw_sources, ensure_ascii=False, indent=2) + "\n").encode("utf-8"),
            ),
        )

    return WordExportResult(
        docx_path=output_path,
        baseline_path=baseline_path,
        baseline=baseline_model,
    )


def _relative_path(root: Path, path: Path) -> str:
    return path.relative_to(root).as_posix()


def _sha256_text(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


@contextmanager
def _temporary_directory(root: Path) -> Iterator[Path]:
    cache_root = root / ".paperflow" / "cache" / "word"
    cache_root.mkdir(parents=True, exist_ok=True)
    path = Path(tempfile.mkdtemp(prefix="export-", dir=cache_root))
    try:
        yield path
    finally:
        shutil.rmtree(path, ignore_errors=True)


def _write_output_and_baseline(
    *,
    output_path: Path,
    output_bytes: bytes,
    baseline_path: Path,
    baseline_bytes: bytes,
    force: bool,
    source_snapshot: tuple[Path, bytes] | None = None,
) -> None:
    published: list[tuple[Path, Path | None]] = []
    destination = output_path
    with ExitStack() as staging:
        try:
            staged_files: list[tuple[Path, Path, Path | None]] = []
            outputs = [(output_path, output_bytes), (baseline_path, baseline_bytes)]
            if source_snapshot is not None:
                outputs.insert(1, source_snapshot)
            for destination, content in outputs:
                destination.parent.mkdir(parents=True, exist_ok=True)
                directory = Path(staging.enter_context(
                    tempfile.TemporaryDirectory(prefix=".pf-word-", dir=destination.parent)
                ))
                staged = directory / "new"
                staged.write_bytes(content)
                backup = None
                if force and destination.exists():
                    backup = directory / "original"
                    shutil.copy2(destination, backup)
                staged_files.append((staged, destination, backup))

            for staged, destination, backup in staged_files:
                if force:
                    staged.replace(destination)
                else:
                    # Publish without replacing a file created during conversion.
                    if os.name == "nt":
                        staged.rename(destination)
                    else:
                        os.link(staged, destination)
                published.append((destination, backup))
        except OSError as exc:
            for path, backup in reversed(published):
                if backup is None:
                    path.unlink(missing_ok=True)
                else:
                    backup.replace(path)
            if not force and isinstance(exc, FileExistsError):
                kind = "BASELINE" if destination == baseline_path else "OUTPUT"
                raise WordBridgeError(
                    f"ERR_WORD_{kind}_EXISTS",
                    f"Destination already exists: {destination}",
                    "Choose another path or pass --force to replace it.",
                ) from exc
            raise WordBridgeError(
                "ERR_WORD_WRITE_FAILED",
                f"Could not write the DOCX or baseline: {exc}",
                "Close the file in Word, check folder permissions, and retry.",
            ) from exc


def _pandoc_missing(candidate: Path | None = None) -> WordBridgeError:
    detail = f": {candidate}" if candidate is not None else ""
    return WordBridgeError(
        "ERR_PANDOC_MISSING",
        f"Pandoc was not found{detail}.",
        "Install Pandoc 3.x, add it to PATH, or pass --pandoc <path>.",
    )


def _pandoc_install_candidates() -> list[Path]:
    """Common Windows install locations checked when PATH is stale."""

    candidates: list[Path] = []
    local_app_data = os.environ.get("LOCALAPPDATA")
    if local_app_data:
        candidates.append(Path(local_app_data) / "Pandoc" / "pandoc.exe")
    program_files = os.environ.get("PROGRAMFILES")
    if program_files:
        candidates.append(Path(program_files) / "Pandoc" / "pandoc.exe")
    return candidates


__all__ = [
    "BOOKMARK_PREFIX",
    "DEFAULT_BASELINE_DIRECTORY",
    "DEFAULT_OUTPUT_DIRECTORY",
    "MAX_BOOKMARK_LENGTH",
    "V2_BOOKMARK_PREFIX",
    "WordBridgeError",
    "WordExportResult",
    "export_word_docx",
    "resolve_pandoc",
]
