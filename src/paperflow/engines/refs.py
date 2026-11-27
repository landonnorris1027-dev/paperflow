"""Read-only literature import, physical-page text access and page rendering.

B1 deliberately stops at bibliography metadata, PDF fingerprints and page text.
Chunking, FastEmbed vectors and hybrid search are B2; evidence-card verification
is B3/B4.  Nothing in this module writes to a source `.bib` or `.pdf` file.

Inputs supported by the A1 specification:

* Better BibTeX JSON auto-export (``refs/library.json``) plus its paired
  ``refs/references.bib``; PDFs are resolved from the item's ``attachments``.
* Local folder mode (``refs/references.bib`` + ``refs/pdfs/<cite_key>.pdf``).
"""

from __future__ import annotations

import hashlib
import json
import re
import sqlite3
from collections.abc import Iterator
from contextlib import closing, contextmanager
from dataclasses import dataclass, field
from datetime import UTC, datetime
from importlib import import_module
from io import BytesIO
from pathlib import Path
from tempfile import NamedTemporaryFile
from typing import Any, Literal, cast
from urllib.parse import urlparse
from urllib.request import url2pathname

import bibtexparser  # type: ignore[import-untyped]
import pymupdf
import pyparsing as pp
from bibtexparser.bibtexexpression import BibtexExpression  # type: ignore[import-untyped]
from bibtexparser.bparser import BibTexParser  # type: ignore[import-untyped]

from paperflow.core.db import (
    PAGE_CACHE_DIR,
    PAPERFLOW_DIR,
    SCHEMA_VERSION,
    PaperFlowError,
    connect_database,
    database_path,
    resolve_workspace,
)

DEFAULT_LIBRARY_PATH = Path("refs") / "library.json"
BIB_SOURCE_META_PREFIX = "bib_source:"
DEFAULT_BIB_PATH = Path("refs") / "references.bib"
DEFAULT_PDF_DIR = Path("refs") / "pdfs"
DEFAULT_PARSER = "pymupdf"
RENDER_DPI = 150

SourceMode = Literal["auto", "bbt", "dir"]


class RefsError(PaperFlowError):
    """Base class for literature import and page-read failures."""


class LibrarySourceError(RefsError):
    """The BBT JSON or BibTeX source cannot be read."""

    code = "ERR_LIBRARY_SOURCE"
    hint = "Check the read-only import source paths and file formats."


class ReferenceNotFound(RefsError):
    """The requested cite_key is not in references_meta."""

    code = "ERR_REF_NOT_FOUND"
    hint = "Import the reference or choose a cite_key from the library."


class PageNotFound(RefsError):
    """The requested physical page is outside the imported PDF."""

    code = "ERR_PAGE_NOT_FOUND"
    hint = "Use a 1-based physical page within the imported PDF."


class PageImageNotFound(RefsError):
    """The requested physical page has no readable cached PNG."""

    code = "ERR_PAGE_IMAGE_NOT_FOUND"
    hint = "Render this physical page first."


class PdfUnavailable(RefsError):
    """The PDF is missing, unreadable, encrypted or has no pages."""

    code = "ERR_PDF_UNAVAILABLE"
    hint = "Check the PDF source and import it again if needed."


class PdfChanged(RefsError):
    """The PDF on disk no longer matches the fingerprint stored in SQLite."""

    code = "ERR_PDF_CHANGED"
    hint = "Re-import the reference to update its PDF fingerprint."


@dataclass(frozen=True)
class _BibRecord:
    cite_key: str
    entry_type: str
    title: str
    authors: tuple[str, ...]
    year: int | None
    venue: str | None
    doi: str | None
    raw: str
    generated: bool


@dataclass(frozen=True)
class _LibraryEntry:
    cite_key: str
    title: str
    authors: tuple[str, ...]
    year: int | None
    venue: str | None
    doi: str | None
    bibtex_raw: str
    bibtex_generated: bool
    pdf_path: Path | None
    missing_pdf_hint: str | None
    item_type: str


@dataclass
class ImportReport:
    workspace: Path
    source: str
    source_path: Path
    entries_seen: int = 0
    imported: int = 0
    updated: int = 0
    reused: int = 0
    metadata_only: int = 0
    missing_pdf: int = 0
    parsed_pages: int = 0
    pages_written: int = 0
    warnings: list[str] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        return self.entries_seen > 0


@dataclass(frozen=True)
class ReferenceSummary:
    cite_key: str
    title: str
    year: int | None
    page_count: int
    pdf_sha256: str | None
    pdf_path: str | None
    indexed_at: str | None


@dataclass(frozen=True)
class PageContent:
    cite_key: str
    page_num: int
    total_pages: int
    pdf_sha256: str
    raw_text: str
    normalized_text: str
    image_path: Path | None


def normalize_text(text: str) -> str:
    """Normalise page text for deterministic verification.

    This follows A1 §2.2: unify line endings, join English words broken by a
    hyphen at a line break, unify full-width spaces and dash/quote variants,
    collapse whitespace and remove a space before a percent sign.  The raw text
    is stored separately and is never modified.
    """

    normalized = text.replace("\r\n", "\n").replace("\r", "\n")
    normalized = re.sub(r"([A-Za-z])-\n([A-Za-z])", r"\1\2", normalized)
    translation: dict[str, str | int | None] = {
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
    normalized = normalized.translate(str.maketrans(translation))
    normalized = re.sub(r"\s+", " ", normalized)
    normalized = re.sub(r"\s+%", "%", normalized)
    return normalized.strip()


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    try:
        with path.open("rb") as stream:
            for block in iter(lambda: stream.read(1024 * 1024), b""):
                digest.update(block)
    except OSError as exc:
        raise RefsError(f"Could not read file {path}: {exc}") from exc
    return digest.hexdigest()


def import_library(
    workspace: str | Path | None = None,
    *,
    source: SourceMode | str = "auto",
    library_path: str | Path | None = None,
    bib_path: str | Path | None = None,
    pdf_dir: str | Path | None = None,
    parser: str = DEFAULT_PARSER,
) -> ImportReport:
    """Import bibliography records and page text from a read-only source."""

    root = resolve_workspace(workspace)
    _require_workspace(root)
    if parser not in {DEFAULT_PARSER, "docling"}:
        raise RefsError(f"Unsupported PDF parser {parser!r}; use pymupdf or docling.")
    converter = _docling_converter() if parser == "docling" else None

    mode = source.lower()
    if mode not in {"auto", "bbt", "dir"}:
        raise RefsError(f"Unknown import source {source!r}; use auto, bbt or dir.")

    library = _input_path(root, library_path, DEFAULT_LIBRARY_PATH)
    bib = _input_path(root, bib_path, DEFAULT_BIB_PATH)
    pdfs = _input_path(root, pdf_dir, DEFAULT_PDF_DIR)

    if mode == "auto":
        mode = "bbt" if library.is_file() else "dir"

    if mode == "bbt":
        if not library.is_file():
            raise LibrarySourceError(
                f"Better BibTeX JSON not found: {library}. "
                "Export the collection to refs/library.json or use --source dir."
            )
        entries = _load_bbt_entries(library, bib, root, pdfs)
        source_label = "bbt"
    else:
        if not bib.is_file():
            raise LibrarySourceError(
                f"BibTeX source not found: {bib}. "
                "Use refs/references.bib or pass --bib."
            )
        if not pdfs.is_dir():
            raise LibrarySourceError(f"PDF directory not found: {pdfs}.")
        entries = _load_directory_entries(bib, pdfs)
        source_label = "dir"

    report = ImportReport(
        workspace=root,
        source=source_label,
        source_path=library if source_label == "bbt" else bib,
        entries_seen=len(entries),
    )

    try:
        with _open_workspace_db(root) as connection:
            if bib.is_file():
                connection.execute(
                    "INSERT OR IGNORE INTO system_meta(key, value) VALUES (?, ?)",
                    (f"{BIB_SOURCE_META_PREFIX}{bib.as_posix()}", str(bib)),
                )
            for entry in entries:
                if entry.bibtex_generated:
                    report.warnings.append(
                        f"{entry.cite_key}: no BibTeX entry found; using generated bibtex_raw."
                    )
                connection.execute("BEGIN IMMEDIATE")
                try:
                    obsolete_sha = _import_entry(connection, root, entry, parser, report, converter)
                    connection.execute("COMMIT")
                except BaseException:
                    if connection.in_transaction:
                        connection.execute("ROLLBACK")
                    raise
                if obsolete_sha is not None:
                    _cleanup_page_cache(connection, root, obsolete_sha)
    except sqlite3.Error as exc:
        raise RefsError(f"Could not import literature into {database_path(root)}: {exc}") from exc

    return report


def read_ref_page(
    workspace: str | Path | None,
    cite_key: str,
    page_num: int,
    *,
    render_image: bool = False,
) -> PageContent:
    """Return both raw and normalised text for one 1-based physical page."""

    root = resolve_workspace(workspace)
    _require_workspace(root)
    with _open_workspace_db(root, read_only=not render_image) as connection:
        row = _fetch_page_row(connection, cite_key, page_num)
        image_path = _cached_image_path(root, row)
        if render_image:
            image_path = _render_page(connection, root, row)
        return PageContent(
            cite_key=cite_key,
            page_num=page_num,
            total_pages=int(row["total_pages"]),
            pdf_sha256=str(row["pdf_sha256"]),
            raw_text=str(row["raw_text"]),
            normalized_text=str(row["normalized_text"]),
            image_path=image_path,
        )


def read_ref_page_image(workspace: str | Path | None, cite_key: str, page_num: int) -> bytes:
    """Read the existing PNG for one imported page, without rendering or updating SQLite."""

    page = read_ref_page(workspace, cite_key, page_num)
    if page.image_path is not None:
        data = _read_cached_png(page.image_path)
        if data is not None:
            return data
    raise PageImageNotFound(f"No cached PNG for {cite_key} page {page_num}.")


def render_ref_page(
    workspace: str | Path | None,
    cite_key: str,
    page_num: int,
) -> Path:
    """Render one page to a lazily-created 150 DPI PNG and return its path."""

    root = resolve_workspace(workspace)
    _require_workspace(root)
    with _open_workspace_db(root) as connection:
        row = _fetch_page_row(connection, cite_key, page_num)
        return _render_page(connection, root, row)


def list_references(workspace: str | Path | None = None) -> list[ReferenceSummary]:
    root = resolve_workspace(workspace)
    _require_workspace(root)
    with _open_workspace_db(root, read_only=True) as connection:
        rows = connection.execute(
            "SELECT cite_key, title, year, page_count, pdf_sha256, pdf_path, indexed_at "
            "FROM references_meta ORDER BY cite_key"
        ).fetchall()
    return [
        ReferenceSummary(
            cite_key=str(row["cite_key"]),
            title=str(row["title"]),
            year=int(row["year"]) if row["year"] is not None else None,
            page_count=int(row["page_count"] or 0),
            pdf_sha256=str(row["pdf_sha256"]) if row["pdf_sha256"] else None,
            pdf_path=str(row["pdf_path"]) if row["pdf_path"] else None,
            indexed_at=str(row["indexed_at"]) if row["indexed_at"] else None,
        )
        for row in rows
    ]


def _require_workspace(root: Path) -> None:
    path = database_path(root)
    if not path.is_file():
        raise RefsError(
            f"Workspace is not initialized: {root}. Run `pf init --workspace` first."
        )


@contextmanager
def _open_workspace_db(root: Path, *, read_only: bool = False) -> Iterator[sqlite3.Connection]:
    path = database_path(root)
    connection = (
        sqlite3.connect(f"{path.as_uri()}?mode=ro", uri=True)
        if read_only
        else connect_database(path)
    )
    with closing(connection):
        connection.row_factory = sqlite3.Row
        try:
            version = connection.execute(
                "SELECT value FROM system_meta WHERE key = 'schema_version'"
            ).fetchone()
        except sqlite3.Error as exc:
            raise RefsError(f"Workspace database is not initialized: {exc}") from exc
        if version is None or version[0] != SCHEMA_VERSION:
            found = version[0] if version is not None else None
            raise RefsError(f"Workspace schema version is {found!r}; expected {SCHEMA_VERSION!r}.")
        yield connection


def _input_path(root: Path, value: str | Path | None, default: Path) -> Path:
    path = Path(value).expanduser() if value is not None else (root / default).expanduser()
    if not path.is_absolute():
        path = root / path
    return path.resolve()


def _load_bbt_entries(
    library_path: Path,
    bib_path: Path,
    workspace: Path,
    pdf_dir: Path,
) -> list[_LibraryEntry]:
    data = _read_json(library_path)
    if not isinstance(data, dict) or not isinstance(data.get("items"), list):
        raise LibrarySourceError(
            f"{library_path} is not a Better BibTeX JSON export: expected an object "
            "with an items array."
        )

    bib_records = _load_bib_records(bib_path) if bib_path.is_file() else {}
    entries: list[_LibraryEntry] = []
    for item in data["items"]:
        if not isinstance(item, dict):
            continue
        if str(item.get("itemType", "")).lower() in {"attachment", "note"}:
            continue

        cite_key = _first_string(item, ("citationKey", "citekey", "cite_key"))
        if not cite_key:
            cite_key = _citation_key_from_extra(item.get("extra"))
        if not cite_key:
            continue

        bib = bib_records.get(cite_key)
        title = _first_string(item, ("title",)) or (bib.title if bib else "") or cite_key
        authors = _authors_from_creators(item.get("creators"))
        if not authors and bib is not None:
            authors = bib.authors
        year = _year_from_date(item.get("date")) or (bib.year if bib else None)
        venue = _venue_from_item(item) or (bib.venue if bib else None)
        doi = _doi_from_item(item) or (bib.doi if bib else None)
        item_type = str(item.get("itemType") or (bib.entry_type if bib else "misc"))
        raw = bib.raw if bib is not None else _fallback_bibtex(
            cite_key, item_type, title, authors, year, venue, doi
        )
        pdf_path, missing_hint = _pick_pdf(item, cite_key, library_path, workspace, pdf_dir)
        entries.append(
            _LibraryEntry(
                cite_key=cite_key,
                title=title,
                authors=authors,
                year=year,
                venue=venue,
                doi=doi,
                bibtex_raw=raw,
                bibtex_generated=bib is None,
                pdf_path=pdf_path,
                missing_pdf_hint=missing_hint,
                item_type=item_type,
            )
        )

    if not entries:
        raise LibrarySourceError(f"No usable items found in Better BibTeX export: {library_path}")
    return entries


def _load_directory_entries(bib_path: Path, pdf_dir: Path) -> list[_LibraryEntry]:
    records = _load_bib_records(bib_path)
    entries: list[_LibraryEntry] = []
    for record in records.values():
        pdf_path = _directory_pdf(pdf_dir, record.cite_key)
        entries.append(
            _LibraryEntry(
                cite_key=record.cite_key,
                title=record.title,
                authors=record.authors,
                year=record.year,
                venue=record.venue,
                doi=record.doi,
                bibtex_raw=record.raw,
                bibtex_generated=record.generated,
                pdf_path=pdf_path if pdf_path.is_file() else None,
                missing_pdf_hint=None if pdf_path.is_file() else str(pdf_path),
                item_type=record.entry_type,
            )
        )
    if not entries:
        raise LibrarySourceError(f"No entries found in BibTeX source: {bib_path}")
    return entries


def _load_bib_records(path: Path) -> dict[str, _BibRecord]:
    try:
        with path.open(encoding="utf-8", newline="") as stream:
            text = stream.read()
    except OSError as exc:
        raise LibrarySourceError(f"Could not read BibTeX source {path}: {exc}") from exc
    except UnicodeDecodeError as exc:
        raise LibrarySourceError(f"BibTeX source is not UTF-8: {path}") from exc

    try:
        library = bibtexparser.loads(text, parser=BibTexParser(ignore_nonstandard_types=False))
        raw_entries = split_bibtex_entries(text)
    except Exception as exc:
        raise LibrarySourceError(f"Could not parse BibTeX source {path}: {exc}") from exc

    records: dict[str, _BibRecord] = {}
    for raw_entry in library.entries:
        if not isinstance(raw_entry, dict):
            continue
        cite_key = str(raw_entry.get("ID") or "").strip()
        if not cite_key:
            continue
        entry_type = str(raw_entry.get("ENTRYTYPE") or "misc").strip() or "misc"
        fields = {
            str(key).lower(): str(value)
            for key, value in raw_entry.items()
            if key not in {"ID", "ENTRYTYPE"}
        }
        raw = raw_entries.get(cite_key)
        generated = raw is None
        if raw is None:
            raw = _render_bibtex(cite_key, entry_type, fields)
        records[cite_key] = _BibRecord(
            cite_key=cite_key,
            entry_type=entry_type,
            title=_clean_bib_value(fields.get("title")) or cite_key,
            authors=_bib_authors(fields.get("author")),
            year=_year_from_date(fields.get("year") or fields.get("date")),
            venue=_bib_venue(fields),
            doi=_clean_bib_value(fields.get("doi")) or None,
            raw=raw,
            generated=generated,
        )
    if not records:
        raise LibrarySourceError(f"No BibTeX entries found in {path}")
    return records


def split_bibtex_entries(text: str) -> dict[str, str]:
    """Preserve each top-level BibTeX entry exactly, keyed by citation key."""

    raw_entries: dict[str, str] = {}
    grammar = BibtexExpression()

    def record(source: str, location: int, result: pp.ParseResults) -> None:
        raw_entries[result.value["Key"]] = source[location : result.locn_end]

    located_entry = pp.Located(grammar.entry).add_parse_action(record)
    pp.ZeroOrMore(
        grammar.string_def
        | grammar.preamble_decl
        | grammar.explicit_comment
        | located_entry
        | grammar.implicit_comment
    ).parse_with_tabs().parse_string(text, parse_all=True)
    return raw_entries


def _fallback_bibtex(
    cite_key: str,
    item_type: str,
    title: str,
    authors: tuple[str, ...],
    year: int | None,
    venue: str | None,
    doi: str | None,
) -> str:
    return _render_bibtex(
        cite_key,
        _bib_type(item_type),
        {
            "author": " and ".join(authors),
            "title": title,
            "year": str(year) if year is not None else "",
            "journal": venue or "",
            "doi": doi or "",
        },
    )


def _render_bibtex(cite_key: str, entry_type: str, fields: dict[str, str]) -> str:
    lines = [f"@{entry_type or 'misc'}{{{cite_key},"]
    for key, value in fields.items():
        if value:
            lines.append(f"  {key} = {{{value}}},")
    if lines[-1].endswith(","):
        lines[-1] = lines[-1][:-1]
    lines.append("}")
    return "\n".join(lines) + "\n"


def _clean_bib_value(value: object) -> str:
    if value is None:
        return ""
    text = str(value)
    text = text.replace("{", "").replace("}", "")
    return re.sub(r"\s+", " ", text).strip()


def _bib_authors(value: object) -> tuple[str, ...]:
    if not value:
        return ()
    separator = pp.Regex(r"\s+(?i:and)\s+").leave_whitespace()
    braced = pp.nested_expr("{", "}", ignore_expr=pp.Regex(r"\\."))
    name = pp.SkipTo(separator | pp.StringEnd(), ignore=braced)
    parts = pp.DelimitedList(name, delim=separator).parse_string(str(value), parse_all=True)
    return tuple(cleaned for part in parts if (cleaned := _clean_bib_value(part)))


def _bib_venue(fields: dict[str, str]) -> str | None:
    for key in (
        "journal",
        "journaltitle",
        "booktitle",
        "proceedings",
        "publisher",
        "school",
        "institution",
    ):
        value = _clean_bib_value(fields.get(key))
        if value:
            return value
    return None


def _read_json(path: Path) -> Any:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except OSError as exc:
        raise LibrarySourceError(f"Could not read JSON source {path}: {exc}") from exc
    except UnicodeDecodeError as exc:
        raise LibrarySourceError(f"JSON source is not UTF-8: {path}") from exc
    except json.JSONDecodeError as exc:
        raise LibrarySourceError(f"Invalid JSON in {path}: {exc}") from exc


def _first_string(item: dict[str, Any], keys: tuple[str, ...]) -> str:
    for key in keys:
        value = item.get(key)
        if isinstance(value, str) and value.strip():
            return value.strip()
    return ""


def _authors_from_creators(value: object) -> tuple[str, ...]:
    if not isinstance(value, list):
        return ()
    authors: list[str] = []
    for creator in value:
        if not isinstance(creator, dict):
            continue
        if str(creator.get("creatorType", "author")).lower() != "author":
            continue
        last = str(creator.get("lastName") or "").strip()
        first = str(creator.get("firstName") or "").strip()
        single = str(creator.get("name") or "").strip()
        if last and first:
            authors.append(f"{last}, {first}")
        elif last:
            authors.append(last)
        elif single:
            authors.append(single)
    return tuple(authors)


def _year_from_date(value: object) -> int | None:
    if value is None:
        return None
    match = re.search(r"\b(1[89]\d{2}|20\d{2}|21\d{2})\b", str(value))
    return int(match.group(1)) if match else None


def _venue_from_item(item: dict[str, Any]) -> str | None:
    for key in (
        "publicationTitle",
        "bookTitle",
        "proceedingsTitle",
        "conferenceName",
        "publisher",
        "university",
        "institution",
    ):
        value = item.get(key)
        if isinstance(value, str) and value.strip():
            return value.strip()
    return None


def _doi_from_item(item: dict[str, Any]) -> str | None:
    for key in ("DOI", "doi"):
        value = item.get(key)
        if isinstance(value, str) and value.strip():
            return value.strip()
    extra = item.get("extra")
    if isinstance(extra, list):
        extra = "\n".join(str(part) for part in extra)
    if isinstance(extra, str):
        match = re.search(r"(?im)^\s*DOI\s*:\s*(\S+)\s*$", extra)
        if match:
            return match.group(1)
    return None


def _citation_key_from_extra(value: object) -> str:
    if isinstance(value, list):
        value = "\n".join(str(part) for part in value)
    if not isinstance(value, str):
        return ""
    match = re.search(r"(?im)^\s*Citation Key\s*:\s*(\S+)\s*$", value)
    return match.group(1) if match else ""


def _bib_type(item_type: str) -> str:
    return {
        "journalArticle": "article",
        "conferencePaper": "inproceedings",
        "book": "book",
        "bookSection": "incollection",
        "thesis": "phdthesis",
        "report": "techreport",
        "manuscript": "unpublished",
        "webpage": "misc",
    }.get(item_type, "misc")


def _pick_pdf(
    item: dict[str, Any],
    cite_key: str,
    library_path: Path,
    workspace: Path,
    pdf_dir: Path,
) -> tuple[Path | None, str | None]:
    hints: list[str] = []
    attachments = item.get("attachments")
    if isinstance(attachments, list):
        for attachment in attachments:
            if not isinstance(attachment, dict):
                continue
            raw_path = str(attachment.get("path") or attachment.get("url") or "").strip()
            content_type = str(
                attachment.get("contentType") or attachment.get("mimeType") or ""
            ).lower()
            if not raw_path:
                continue
            if "pdf" not in content_type and not raw_path.lower().endswith(".pdf"):
                continue
            for candidate in _attachment_candidates(raw_path, library_path, workspace):
                if candidate.is_file():
                    return candidate.resolve(), None
            hints.append(raw_path)

    fallback = _directory_pdf(pdf_dir, cite_key)
    if fallback.is_file():
        return fallback.resolve(), None
    return None, "; ".join(hints) if hints else None


def _directory_pdf(pdf_dir: Path, cite_key: str) -> Path:
    name = f"{cite_key}.pdf"
    if Path(name).name != name:
        raise LibrarySourceError(f"Citation key cannot be used as a PDF filename: {cite_key!r}")
    path = (pdf_dir / name).resolve()
    if not path.is_relative_to(pdf_dir):
        raise LibrarySourceError(f"PDF for {cite_key!r} is outside the designated directory.")
    return path


def _attachment_candidates(raw_path: str, library_path: Path, workspace: Path) -> list[Path]:
    if "://" in raw_path:
        parsed = urlparse(raw_path)
        if parsed.scheme != "file":
            return []
        host = "" if parsed.netloc.lower() in {"", "localhost"} else f"//{parsed.netloc}"
        raw_path = url2pathname(f"{host}{parsed.path}")

    path = Path(raw_path)
    if path.is_absolute():
        return [path]
    return [
        library_path.parent / path,
        workspace / path,
        library_path.parent / "attachments" / path.name,
        workspace / "refs" / path,
    ]


def _import_entry(
    connection: sqlite3.Connection,
    root: Path,
    entry: _LibraryEntry,
    parser: str,
    report: ImportReport,
    converter: Any,
) -> str | None:
    existing = connection.execute(
        "SELECT * FROM references_meta WHERE cite_key = ?", (entry.cite_key,)
    ).fetchone()

    pdf_path = entry.pdf_path if entry.pdf_path is not None and entry.pdf_path.is_file() else None
    if pdf_path is None:
        report.missing_pdf += 1
        report.metadata_only += 1
        if entry.missing_pdf_hint:
            report.warnings.append(
                f"{entry.cite_key}: PDF not found ({entry.missing_pdf_hint})"
            )
        if existing is None:
            _upsert_reference(
                connection,
                entry,
                pdf_path=None,
                pdf_sha256=None,
                page_count=0,
                parser=parser,
                indexed_at=None,
                existing=None,
            )
            report.imported += 1
        else:
            _upsert_reference(
                connection,
                entry,
                pdf_path=str(existing["pdf_path"]) if existing["pdf_path"] else None,
                pdf_sha256=str(existing["pdf_sha256"]) if existing["pdf_sha256"] else None,
                page_count=int(existing["page_count"] or 0),
                parser=str(existing["parser_engine"] or parser),
                indexed_at=str(existing["indexed_at"]) if existing["indexed_at"] else None,
                existing=existing,
            )
            report.reused += 1
        return None

    pdf_sha = sha256_file(pdf_path)
    stored_pdf = _stored_path(root, pdf_path)
    stored_pages = int(existing["page_count"] or 0) if existing is not None else 0
    can_reuse = (
        existing is not None
        and existing["pdf_sha256"] == pdf_sha
        and str(existing["parser_engine"] or "") == parser
        and stored_pages > 0
    )
    if can_reuse:
        actual_pages = connection.execute(
            "SELECT count(*) FROM ref_pages WHERE cite_key = ?", (entry.cite_key,)
        ).fetchone()
        if actual_pages is not None and int(actual_pages[0]) == stored_pages:
            _upsert_reference(
                connection,
                entry,
                pdf_path=stored_pdf,
                pdf_sha256=pdf_sha,
                page_count=stored_pages,
                parser=parser,
                indexed_at=str(existing["indexed_at"]) if existing["indexed_at"] else None,
                existing=existing,
            )
            report.reused += 1
            return None

    pages = _extract_pdf(pdf_path, _pdf_snapshot(pdf_path, pdf_sha), converter)
    if not any(raw.strip() for _, raw, _ in pages):
        report.warnings.append(f"{entry.cite_key}: PDF has no extractable text.")
    indexed_at = datetime.now(UTC).isoformat(timespec="seconds")

    _upsert_reference(
        connection,
        entry,
        pdf_path=stored_pdf,
        pdf_sha256=pdf_sha,
        page_count=len(pages),
        parser=parser,
        indexed_at=indexed_at,
        existing=existing,
    )
    _invalidate_search_chunks(connection, entry.cite_key)
    connection.execute("DELETE FROM ref_pages WHERE cite_key = ?", (entry.cite_key,))
    connection.executemany(
        "INSERT INTO ref_pages"
        "(cite_key, pdf_sha256, page_num, raw_text, normalized_text, image_cache_path) "
        "VALUES (?, ?, ?, ?, ?, NULL)",
        [
            (entry.cite_key, pdf_sha, page_num, raw_text, normalized)
            for page_num, raw_text, normalized in pages
        ],
    )

    report.parsed_pages += len(pages)
    report.pages_written += len(pages)
    if existing is None:
        report.imported += 1
    else:
        report.updated += 1
        old_sha = str(existing["pdf_sha256"]) if existing["pdf_sha256"] else None
        if old_sha and old_sha != pdf_sha:
            return old_sha
    return None


def _invalidate_search_chunks(connection: sqlite3.Connection, cite_key: str) -> None:
    chunk_ids = connection.execute(
        "SELECT id FROM ref_chunks WHERE cite_key = ?", (cite_key,)
    ).fetchall()
    if chunk_ids:
        connection.executemany("DELETE FROM ref_chunks_vec WHERE chunk_id = ?", chunk_ids)
        connection.execute("DELETE FROM ref_chunks WHERE cite_key = ?", (cite_key,))
        connection.execute("INSERT INTO ref_chunks_fts(ref_chunks_fts) VALUES('rebuild')")


def _upsert_reference(
    connection: sqlite3.Connection,
    entry: _LibraryEntry,
    *,
    pdf_path: str | None,
    pdf_sha256: str | None,
    page_count: int,
    parser: str,
    indexed_at: str | None,
    existing: sqlite3.Row | None,
) -> None:
    raw = entry.bibtex_raw
    if entry.bibtex_generated and existing is not None:
        previous_fallback = _fallback_bibtex(
            entry.cite_key,
            entry.item_type,
            existing["title"],
            tuple(json.loads(existing["authors_json"])),
            existing["year"],
            existing["venue"],
            existing["doi"],
        )
        if existing["bibtex_raw"] and existing["bibtex_raw"] != previous_fallback:
            raw = existing["bibtex_raw"]
    authors_json = json.dumps(list(entry.authors), ensure_ascii=False)
    connection.execute(
        """
        INSERT INTO references_meta
            (cite_key, title, authors_json, year, venue, doi, bibtex_raw,
             pdf_path, pdf_sha256, page_count, parser_engine, indexed_at)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        ON CONFLICT(cite_key) DO UPDATE SET
            title = excluded.title,
            authors_json = excluded.authors_json,
            year = excluded.year,
            venue = excluded.venue,
            doi = excluded.doi,
            bibtex_raw = excluded.bibtex_raw,
            pdf_path = excluded.pdf_path,
            pdf_sha256 = excluded.pdf_sha256,
            page_count = excluded.page_count,
            parser_engine = excluded.parser_engine,
            indexed_at = excluded.indexed_at
        """,
        (
            entry.cite_key,
            entry.title,
            authors_json,
            entry.year,
            entry.venue,
            entry.doi,
            raw,
            pdf_path,
            pdf_sha256,
            page_count,
            parser,
            indexed_at,
        ),
    )


def _pdf_snapshot(pdf_path: Path, expected_sha: str) -> bytes:
    try:
        data = pdf_path.read_bytes()
    except OSError as exc:
        raise PdfUnavailable(f"Could not read PDF {pdf_path}: {exc}") from exc
    if hashlib.sha256(data).hexdigest() != expected_sha:
        raise PdfChanged(
            f"PDF changed since its fingerprint was recorded: {pdf_path}. Re-run import."
        )
    return data


def _docling_converter() -> Any:
    try:
        converter = import_module("docling.document_converter")
        options = import_module("docling.datamodel.pipeline_options")
        formats = import_module("docling.datamodel.base_models")
        return converter.DocumentConverter(
            allowed_formats=[formats.InputFormat.PDF],
            format_options={
                formats.InputFormat.PDF: converter.PdfFormatOption(
                    pipeline_options=options.PdfPipelineOptions(
                        enable_remote_services=False,
                        do_ocr=False,
                        do_formula_enrichment=True,
                        accelerator_options=options.AcceleratorOptions(device="cpu"),
                    ),
                ),
            },
        )
    except (ImportError, OSError) as exc:
        raise RefsError(
            "Docling could not initialize. Install its optional dependencies with "
            "`uv sync --extra docling` and check the local runtime."
        ) from exc


def _extract_pdf(
    pdf_path: Path, data: bytes, converter: Any
) -> list[tuple[int, str, str]]:
    try:
        document = pymupdf.open(stream=data, filetype="pdf")  # type: ignore[no-untyped-call]
    except Exception as exc:
        raise PdfUnavailable(f"Could not open PDF {pdf_path}: {exc}") from exc
    try:
        if document.needs_pass:
            raise PdfUnavailable(f"PDF is encrypted and cannot be read: {pdf_path}")
        if document.page_count < 1:
            raise PdfUnavailable(f"PDF has no pages: {pdf_path}")
        if converter is not None:
            return _extract_with_docling(pdf_path, data, document.page_count, converter)
        pages: list[tuple[int, str, str]] = []
        for index in range(document.page_count):
            page = document.load_page(index)  # type: ignore[no-untyped-call]
            raw_text = page.get_text("text", sort=True)
            pages.append((index + 1, raw_text, normalize_text(raw_text)))
        return pages
    finally:
        document.close()  # type: ignore[no-untyped-call]


def _extract_with_docling(
    pdf_path: Path, data: bytes, page_count: int, converter: Any
) -> list[tuple[int, str, str]]:
    try:
        io_types = import_module("docling_core.types.io")
        snapshot = io_types.DocumentStream(name=pdf_path.name, stream=BytesIO(data))
        result = converter.convert(snapshot)
        if result.status.value != "success" or set(result.document.pages) != set(
            range(1, page_count + 1)
        ):
            raise ValueError("conversion did not produce every physical page")
        pages = []
        for page_num in range(1, page_count + 1):
            raw = str(result.document.export_to_markdown(page_no=page_num))
            pages.append((page_num, raw, normalize_text(raw)))
        return pages
    except Exception as exc:
        raise PdfUnavailable(f"Docling could not parse {pdf_path}: {exc}") from exc


def _fetch_page_row(
    connection: sqlite3.Connection,
    cite_key: str,
    page_num: int,
) -> sqlite3.Row:
    if page_num < 1:
        raise PageNotFound(f"Page numbers are 1-based; got {page_num} for {cite_key}.")
    if page_num > 2**63 - 1:
        raise PageNotFound(f"Page {page_num} is outside the imported PDF for {cite_key}.")
    row = connection.execute(
        """
        SELECT p.cite_key, p.page_num, p.raw_text, p.normalized_text, p.image_cache_path,
               p.pdf_sha256, r.page_count AS total_pages, r.pdf_path,
               r.pdf_sha256 AS reference_sha, r.title AS title
        FROM ref_pages AS p
        JOIN references_meta AS r ON r.cite_key = p.cite_key
        WHERE p.cite_key = ? AND p.page_num = ?
        """,
        (cite_key, page_num),
    ).fetchone()
    if row is not None:
        return cast(sqlite3.Row, row)

    reference = connection.execute(
        "SELECT page_count FROM references_meta WHERE cite_key = ?", (cite_key,)
    ).fetchone()
    if reference is None:
        raise ReferenceNotFound(f"Reference not found in workspace: {cite_key}")
    total = int(reference["page_count"] or 0)
    raise PageNotFound(
        f"Page {page_num} not found for {cite_key}; imported PDF has {total} physical page(s)."
    )


def _page_cache_target(root: Path, row: sqlite3.Row) -> Path | None:
    sha = str(row["pdf_sha256"])
    if sha != row["reference_sha"] or re.fullmatch(r"[a-f0-9]{64}", sha) is None:
        return None
    path = root / PAPERFLOW_DIR / PAGE_CACHE_DIR / f"{sha[:12]}_p{int(row['page_num'])}.png"
    return path if path.resolve() == path else None


def _cached_image_path(root: Path, row: sqlite3.Row) -> Path | None:
    target = _page_cache_target(root, row)
    stored = row["image_cache_path"]
    if target is not None and stored and _resolve_stored_path(root, str(stored)) == target:
        return target if target.is_file() else None
    return None


def _read_cached_png(path: Path) -> bytes | None:
    try:
        data = path.read_bytes()
    except OSError:
        return None
    if not data.startswith(b"\x89PNG\r\n\x1a\n"):
        return None
    try:
        pymupdf.Pixmap(data)  # type: ignore[no-untyped-call]
    except (pymupdf.mupdf.FzErrorBase, RuntimeError, ValueError):
        return None
    return data


def _render_page(connection: sqlite3.Connection, root: Path, row: sqlite3.Row) -> Path:
    pdf_path = _resolve_stored_path(root, str(row["pdf_path"] or ""))
    if not str(row["pdf_path"] or "").strip() or not pdf_path.is_file():
        raise PdfUnavailable(f"PDF file is missing for {row['cite_key']}: {pdf_path}")

    expected_sha = str(row["pdf_sha256"])
    if expected_sha != row["reference_sha"]:
        raise PdfChanged(f"Page and reference fingerprints disagree for {row['cite_key']}.")
    data = _pdf_snapshot(pdf_path, expected_sha)

    cached = _cached_image_path(root, row)
    if cached is not None and _read_cached_png(cached) is not None:
        return cached

    final_path = _page_cache_target(root, row)
    if final_path is None:
        raise PdfUnavailable("Page cache must use the standard workspace path without redirects.")
    cache_dir = final_path.parent
    cache_dir.mkdir(parents=True, exist_ok=True)
    tmp_path = None

    try:
        document = pymupdf.open(stream=data, filetype="pdf")  # type: ignore[no-untyped-call]
    except Exception as exc:
        raise PdfUnavailable(f"Could not open PDF {pdf_path}: {exc}") from exc
    try:
        if document.needs_pass:
            raise PdfUnavailable(f"PDF is encrypted and cannot be rendered: {pdf_path}")
        if document.page_count != int(row["total_pages"]):
            raise PdfChanged(
                f"PDF page count changed for {row['cite_key']}; re-run `pf refs import`."
            )
        page_index = int(row["page_num"]) - 1
        if page_index < 0 or page_index >= document.page_count:
            raise PageNotFound(f"Page {row['page_num']} is outside {pdf_path}.")
        try:
            page = document.load_page(page_index)  # type: ignore[no-untyped-call]
            pixmap = page.get_pixmap(dpi=RENDER_DPI, alpha=False)
            with NamedTemporaryFile(dir=cache_dir, suffix=".png", delete=False) as stream:
                tmp_path = Path(stream.name)
                stream.write(pixmap.tobytes("png"))
            tmp_path.replace(final_path)
        except Exception as exc:
            raise PdfUnavailable(
                f"Could not render page {row['page_num']} of {pdf_path}: {exc}"
            ) from exc
        finally:
            if tmp_path is not None:
                tmp_path.unlink(missing_ok=True)
    finally:
        document.close()  # type: ignore[no-untyped-call]

    updated = connection.execute(
        "UPDATE ref_pages SET image_cache_path = ? "
        "WHERE cite_key = ? AND page_num = ? AND pdf_sha256 = ?",
        (_stored_path(root, final_path), row["cite_key"], row["page_num"], expected_sha),
    )
    if updated.rowcount != 1:
        _cleanup_page_cache(connection, root, expected_sha)
        raise PdfChanged(f"Page changed during rendering for {row['cite_key']}.")
    return final_path


def _stored_path(root: Path, path: Path) -> str:
    resolved = path.resolve()
    try:
        return resolved.relative_to(root.resolve()).as_posix()
    except ValueError:
        return str(resolved)


def _resolve_stored_path(root: Path, stored: str) -> Path:
    path = Path(stored)
    return path if path.is_absolute() else root / path


def _cleanup_page_cache(connection: sqlite3.Connection, root: Path, old_sha: str) -> None:
    if connection.execute(
        "SELECT 1 FROM ref_pages WHERE substr(pdf_sha256, 1, 12) = ? LIMIT 1",
        (old_sha[:12],),
    ).fetchone() is not None:
        return
    cache_dir = root / PAPERFLOW_DIR / PAGE_CACHE_DIR
    if not cache_dir.is_dir():
        return
    for path in cache_dir.glob(f"{old_sha[:12]}_p*.png"):
        try:
            path.unlink(missing_ok=True)
        except OSError:
            # A stale cache must never make a committed import fail.
            continue


__all__ = [
    "DEFAULT_BIB_PATH",
    "DEFAULT_LIBRARY_PATH",
    "DEFAULT_PDF_DIR",
    "ImportReport",
    "LibrarySourceError",
    "PageContent",
    "PageImageNotFound",
    "PageNotFound",
    "PdfChanged",
    "PdfUnavailable",
    "ReferenceNotFound",
    "ReferenceSummary",
    "RefsError",
    "import_library",
    "list_references",
    "normalize_text",
    "read_ref_page",
    "read_ref_page_image",
    "render_ref_page",
    "sha256_file",
]

