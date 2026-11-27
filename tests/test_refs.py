from __future__ import annotations

import json
import shutil
from contextlib import closing
from pathlib import Path

import pymupdf
import pytest

from paperflow.core.db import connect_database, init_workspace
from paperflow.engines.refs import (
    LibrarySourceError,
    PageNotFound,
    PdfChanged,
    ReferenceNotFound,
    import_library,
    normalize_text,
    read_ref_page,
    render_ref_page,
    sha256_file,
)

FIXTURE = Path(__file__).resolve().parent / "fixtures" / "bbt_export"
CITE_KEY = "Hulse2009"


def prepare_bbt(workspace: Path) -> Path:
    init_workspace(workspace)
    shutil.copytree(FIXTURE, workspace / "refs", dirs_exist_ok=True)
    return workspace


def test_import_bbt_and_read_both_physical_pages(workspace: Path) -> None:
    prepare_bbt(workspace)
    source_pdf = workspace / "refs" / "attachments" / f"{CITE_KEY}.pdf"
    source_bytes = source_pdf.read_bytes()
    source_hash = sha256_file(source_pdf)
    source_stat = source_pdf.stat()

    report = import_library(workspace)

    assert report.entries_seen == 1
    assert report.imported == 1
    assert report.parsed_pages == 2
    assert report.pages_written == 2
    assert report.missing_pdf == 0
    assert report.warnings == []

    with closing(connect_database(workspace / ".paperflow" / "state.sqlite")) as connection:
        meta = connection.execute(
            "SELECT * FROM references_meta WHERE cite_key = ?", (CITE_KEY,)
        ).fetchone()
        pages = connection.execute(
            "SELECT page_num, raw_text, normalized_text, pdf_sha256, image_cache_path "
            "FROM ref_pages WHERE cite_key = ? ORDER BY page_num",
            (CITE_KEY,),
        ).fetchall()
        cache_files = list((workspace / ".paperflow" / "cache" / "pages").glob("*.png"))

    assert meta is not None
    assert meta["title"] == "Feature Selection with High-Dimensional Imbalanced Data."
    assert meta["authors_json"] == (
        '["Hulse, Jason Van", "Khoshgoftaar, Taghi M.", '
        '"Napolitano, Amri", "Wald, Randall"]'
    )
    assert meta["year"] == 2010
    assert meta["venue"] == "ICDM Workshops"
    assert meta["doi"] is None
    assert meta["pdf_sha256"] == source_hash
    assert meta["page_count"] == 2
    assert meta["parser_engine"] == "pymupdf"
    assert meta["pdf_path"] == f"refs/attachments/{CITE_KEY}.pdf"
    assert meta["bibtex_raw"].startswith(f"@inproceedings{{{CITE_KEY},")
    assert "Hulse, Jason Van" in meta["bibtex_raw"]

    assert len(pages) == 2
    assert "PAGE-ONE-TOKEN" in pages[0]["raw_text"]
    assert "PAGE-TWO-TOKEN" not in pages[0]["raw_text"]
    assert "PAGE-TWO-TOKEN" in pages[1]["raw_text"]
    assert "PAGE-ONE-TOKEN" not in pages[1]["raw_text"]
    assert "\n" not in pages[0]["normalized_text"]
    assert pages[0]["pdf_sha256"] == source_hash
    assert all(page["image_cache_path"] is None for page in pages)
    assert cache_files == []

    page_one = read_ref_page(workspace, CITE_KEY, 1)
    page_two = read_ref_page(workspace, CITE_KEY, 2)
    assert page_one.page_num == 1 and page_one.total_pages == 2
    assert page_two.page_num == 2 and page_two.total_pages == 2
    assert "PAGE-ONE-TOKEN" in page_one.normalized_text
    assert "PAGE-TWO-TOKEN" in page_two.normalized_text

    assert source_pdf.read_bytes() == source_bytes
    assert sha256_file(source_pdf) == source_hash
    assert source_pdf.stat().st_mtime_ns == source_stat.st_mtime_ns


def test_duplicate_import_reuses_pages_without_parsing(
    workspace: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    prepare_bbt(workspace)
    first = import_library(workspace)
    assert first.imported == 1
    with closing(connect_database(workspace / ".paperflow" / "state.sqlite")) as connection:
        before = connection.execute(
            "SELECT indexed_at FROM references_meta WHERE cite_key = ?", (CITE_KEY,)
        ).fetchone()
        assert before is not None
        indexed_at = str(before[0])

    def fail_if_parsed(*args: object, **kwargs: object) -> object:
        raise AssertionError("duplicate import must not reopen the PDF")

    library_path = workspace / "refs" / "library.json"
    library = json.loads(library_path.read_text(encoding="utf-8"))
    library["items"][0]["title"] = "Feature Selection, metadata refreshed"
    library_path.write_text(
        json.dumps(library, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
        newline="\n",
    )

    monkeypatch.setattr("paperflow.engines.refs.pymupdf.open", fail_if_parsed)
    second = import_library(workspace)

    assert second.imported == 0
    assert second.updated == 0
    assert second.reused == 1
    assert second.parsed_pages == 0
    assert second.pages_written == 0
    with closing(connect_database(workspace / ".paperflow" / "state.sqlite")) as connection:
        page_count = connection.execute(
            "SELECT count(*) FROM ref_pages WHERE cite_key = ?", (CITE_KEY,)
        ).fetchone()
        after = connection.execute(
            "SELECT indexed_at, title FROM references_meta WHERE cite_key = ?", (CITE_KEY,)
        ).fetchone()
    assert page_count is not None and int(page_count[0]) == 2
    assert after is not None and str(after[0]) == indexed_at
    assert after[1] == "Feature Selection, metadata refreshed"


def test_read_page_and_render_png(workspace: Path) -> None:
    prepare_bbt(workspace)
    import_library(workspace)

    page = read_ref_page(workspace, CITE_KEY, 1, render_image=True)
    assert page.image_path is not None
    assert page.image_path.is_file()
    assert page.image_path.read_bytes().startswith(b"\x89PNG\r\n\x1a\n")
    assert page.image_path.is_relative_to(workspace / ".paperflow" / "cache" / "pages")
    pixmap = pymupdf.Pixmap(str(page.image_path))
    assert (pixmap.width, pixmap.height) == (1275, 1650)

    with closing(connect_database(workspace / ".paperflow" / "state.sqlite")) as connection:
        stored = connection.execute(
            "SELECT image_cache_path FROM ref_pages "
            "WHERE cite_key = ? AND page_num = 1",
            (CITE_KEY,),
        ).fetchone()
    assert stored is not None
    assert stored[0] == page.image_path.relative_to(workspace).as_posix()

    first_mtime = page.image_path.stat().st_mtime_ns
    again = render_ref_page(workspace, CITE_KEY, 1)
    assert again == page.image_path
    assert again.stat().st_mtime_ns == first_mtime

    page_two = read_ref_page(workspace, CITE_KEY, 2, render_image=True)
    assert page_two.image_path is not None
    assert page_two.image_path != page.image_path
    assert page_two.image_path.read_bytes() != page.image_path.read_bytes()

    with pytest.raises(PageNotFound, match="2 physical page"):
        read_ref_page(workspace, CITE_KEY, 3)
    with pytest.raises(ReferenceNotFound):
        read_ref_page(workspace, "missing_key", 1)


def test_directory_mode_uses_bib_and_pdf_directory(workspace: Path) -> None:
    init_workspace(workspace)
    refs = workspace / "refs"
    refs.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(FIXTURE / "references.bib", refs / "references.bib")
    (refs / "pdfs").mkdir(parents=True, exist_ok=True)
    shutil.copyfile(
        FIXTURE / "attachments" / f"{CITE_KEY}.pdf",
        refs / "pdfs" / f"{CITE_KEY}.pdf",
    )

    report = import_library(workspace, source="auto")

    assert report.source == "dir"
    assert report.imported == 1
    assert report.pages_written == 2
    assert "PAGE-TWO-TOKEN" in read_ref_page(workspace, CITE_KEY, 2).normalized_text


def test_pdf_change_replaces_pages_and_removes_old_cache(workspace: Path) -> None:
    prepare_bbt(workspace)
    import_library(workspace)
    old_page = read_ref_page(workspace, CITE_KEY, 1, render_image=True)
    assert old_page.image_path is not None
    old_image = old_page.image_path
    assert old_image.is_file()

    source_pdf = workspace / "refs" / "attachments" / f"{CITE_KEY}.pdf"
    document = pymupdf.open(str(source_pdf))
    try:
        page_three = document.new_page(width=612, height=792)
        page_three.insert_text((72, 120), "Unique token: PAGE-THREE-TOKEN", fontsize=13)
        changed = source_pdf.with_name("changed.pdf")
        document.save(str(changed), garbage=4, deflate=True)
    finally:
        document.close()
    changed.replace(source_pdf)

    with pytest.raises(PdfChanged):
        render_ref_page(workspace, CITE_KEY, 1)

    report = import_library(workspace)

    assert report.updated == 1
    assert report.parsed_pages == 3
    assert report.pages_written == 3
    assert not old_image.exists()
    with closing(connect_database(workspace / ".paperflow" / "state.sqlite")) as connection:
        meta = connection.execute(
            "SELECT page_count FROM references_meta WHERE cite_key = ?", (CITE_KEY,)
        ).fetchone()
        pages = connection.execute(
            "SELECT count(*) FROM ref_pages WHERE cite_key = ?", (CITE_KEY,)
        ).fetchone()
    assert meta is not None and int(meta[0]) == 3
    assert pages is not None and int(pages[0]) == 3
    assert "PAGE-THREE-TOKEN" in read_ref_page(workspace, CITE_KEY, 3).normalized_text


def test_missing_pdf_imports_metadata_only(workspace: Path) -> None:
    prepare_bbt(workspace)
    (workspace / "refs" / "attachments" / f"{CITE_KEY}.pdf").unlink()

    report = import_library(workspace)

    assert report.imported == 1
    assert report.metadata_only == 1
    assert report.missing_pdf == 1
    assert report.pages_written == 0
    assert report.warnings
    with closing(connect_database(workspace / ".paperflow" / "state.sqlite")) as connection:
        meta = connection.execute(
            "SELECT page_count, pdf_sha256 FROM references_meta WHERE cite_key = ?",
            (CITE_KEY,),
        ).fetchone()
    assert meta is not None and int(meta[0]) == 0 and meta[1] is None
    with pytest.raises(PageNotFound, match="0 physical page"):
        read_ref_page(workspace, CITE_KEY, 1)


def test_bbt_without_bib_generates_raw_entry_with_warning(workspace: Path) -> None:
    prepare_bbt(workspace)
    (workspace / "refs" / "references.bib").unlink()

    report = import_library(workspace)

    assert report.pages_written == 2
    assert any("no BibTeX entry" in warning for warning in report.warnings)
    with closing(connect_database(workspace / ".paperflow" / "state.sqlite")) as connection:
        raw = connection.execute(
            "SELECT bibtex_raw FROM references_meta WHERE cite_key = ?", (CITE_KEY,)
        ).fetchone()
    assert raw is not None
    assert raw[0].startswith(f"@inproceedings{{{CITE_KEY},")


def test_normalize_text_handles_cross_line_and_unicode_variants() -> None:
    raw = "Temperature 1.2 %\r\n tempera-\nture\u3000and\u2013range \u201cquote\u201d"

    assert normalize_text(raw) == 'Temperature 1.2% temperature and-range "quote"'


def test_bibtex_raw_is_preserved_exactly(workspace: Path) -> None:
    prepare_bbt(workspace)
    import_library(workspace)
    source = (FIXTURE / "references.bib").read_bytes().decode("utf-8")
    with closing(connect_database(workspace / ".paperflow" / "state.sqlite")) as connection:
        raw = connection.execute(
            "SELECT bibtex_raw FROM references_meta WHERE cite_key = ?", (CITE_KEY,)
        ).fetchone()
    assert raw is not None
    assert raw[0] == source.strip()



def test_bbt_resolves_windows_file_uri(workspace: Path) -> None:
    prepare_bbt(workspace)
    refs = workspace / "refs"
    library = refs / "library.json"
    export = json.loads(library.read_text(encoding="utf-8"))
    export["items"][0]["attachments"][0]["path"] = next(refs.rglob("*.pdf")).as_uri()
    library.write_text(json.dumps(export), encoding="utf-8")

    assert import_library(workspace).pages_written == 2


def test_directory_import_preserves_biblatex_entry_and_literal_author(workspace: Path) -> None:
    init_workspace(workspace)
    bib = workspace / "refs" / "references.bib"
    entry = (
        '@online(website,\r\n\ttitle="A closing ) sign",\r\n'
        '  author={{Research and Development Council} and Doe, Jane})'
    )
    bib.write_text(entry + "\r\n", encoding="utf-8", newline="")
    assert import_library(workspace, source="dir").entries_seen == 1
    with closing(connect_database(workspace / ".paperflow" / "state.sqlite")) as connection:
        raw = connection.execute("SELECT bibtex_raw, authors_json FROM references_meta").fetchone()
    assert raw[0] == entry
    assert json.loads(raw[1]) == ["Research and Development Council", "Doe, Jane"]


def test_directory_import_rejects_key_that_escapes_pdf_folder(workspace: Path) -> None:
    init_workspace(workspace)
    (workspace / "refs" / "references.bib").write_text(
        "@article{../outside, title={Outside}}", encoding="utf-8"
    )
    shutil.copyfile(
        FIXTURE / "attachments" / f"{CITE_KEY}.pdf", workspace / "refs" / "outside.pdf"
    )
    with pytest.raises(LibrarySourceError, match="cannot be used as a PDF filename"):
        import_library(workspace, source="dir")


def test_import_rejects_pdf_replaced_after_hash(
    workspace: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    prepare_bbt(workspace)

    def replace_after_hash(path: Path) -> str:
        digest = sha256_file(path)
        with pymupdf.open() as document:
            document.new_page().insert_text((72, 72), "Replacement")
            changed = path.with_name("changed.pdf")
            document.save(changed)
        changed.replace(path)
        return digest

    monkeypatch.setattr("paperflow.engines.refs.sha256_file", replace_after_hash)
    with pytest.raises(PdfChanged, match="changed since its fingerprint"):
        import_library(workspace)
    with closing(connect_database(workspace / ".paperflow" / "state.sqlite")) as connection:
        assert connection.execute("SELECT COUNT(*) FROM references_meta").fetchone()[0] == 0
        assert connection.execute("SELECT COUNT(*) FROM ref_pages").fetchone()[0] == 0


def test_reimport_refreshes_generated_bibtex_title(workspace: Path) -> None:
    prepare_bbt(workspace)
    refs = workspace / "refs"
    (refs / "references.bib").unlink()
    import_library(workspace)
    library = refs / "library.json"
    export = json.loads(library.read_text(encoding="utf-8"))
    export["items"][0]["title"] = "Refreshed JSON title"
    library.write_text(json.dumps(export), encoding="utf-8")
    assert import_library(workspace).parsed_pages == 0
    with closing(connect_database(workspace / ".paperflow" / "state.sqlite")) as connection:
        raw = connection.execute("SELECT bibtex_raw FROM references_meta").fetchone()[0]
    assert "title = {Refreshed JSON title}" in raw



def test_refresh_keeps_cache_for_another_key_with_same_pdf(workspace: Path) -> None:
    prepare_bbt(workspace)
    refs = workspace / "refs"
    library = refs / "library.json"
    export = json.loads(library.read_text(encoding="utf-8"))
    source = export["items"][0]
    export["items"].append({**source, "citationKey": "DuplicatePdf"})
    library.write_text(json.dumps(export), encoding="utf-8")

    assert import_library(workspace).pages_written == 4
    shared_cache = render_ref_page(workspace, "DuplicatePdf", 1)
    with pymupdf.open() as document:
        document.new_page().insert_text((72, 72), "Replacement with only one page")
        document.save(refs / "changed.pdf")
    source["attachments"] = [{"contentType": "application/pdf", "path": "changed.pdf"}]
    library.write_text(json.dumps(export), encoding="utf-8")

    assert import_library(workspace).updated == 1
    assert shared_cache.is_file()
    assert read_ref_page(workspace, "DuplicatePdf", 1).image_path == shared_cache
    assert read_ref_page(workspace, CITE_KEY, 1).image_path is None
