"""W3 HTTP contracts exercised with the real BBT/PDF fixture and engine."""

from __future__ import annotations

import shutil
import sqlite3
from contextlib import closing
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from paperflow.api.app import create_app
from paperflow.core.db import database_path, init_workspace
from paperflow.engines.refs import sha256_file

FIXTURE = Path(__file__).parent / "fixtures" / "bbt_export"
REFS = "/api/refs"
IMPORT = REFS + "/import"
PAGES = REFS + "/Hulse2009/pages"


@pytest.fixture
def library_root(tmp_path: Path) -> Path:
    root = tmp_path / "W3 中文 工作区"
    init_workspace(root)
    shutil.copytree(FIXTURE, root / "refs", dirs_exist_ok=True)
    return root


def _client(root: Path) -> TestClient:
    return TestClient(create_app(root), base_url="http://127.0.0.1:8765")


def _source_hashes(root: Path) -> dict[Path, str]:
    return {p.relative_to(root): sha256_file(p) for p in (root / "refs").rglob("*") if p.is_file()}


def test_bbt_import_filter_read_and_render(library_root: Path) -> None:
    before = _source_hashes(library_root)
    with _client(library_root) as client:
        assert client.get(REFS).json()["references"] == []
        payload = {
            "source": "bbt",
            "library_path": str(library_root / "refs/library.json"),
            "bib_path": "refs/references.bib",
        }
        first = client.post(IMPORT, json=payload)
        assert first.status_code == 200, first.text
        report = first.json()["report"]
        assert (report["imported"], report["reused"], report["parsed_pages"]) == (1, 0, 2)
        report = client.post(IMPORT, json=payload).json()["report"]
        assert (report["imported"], report["reused"], report["parsed_pages"]) == (0, 1, 0)
        matched = client.get(REFS, params={"cite_key": "hUlSe"}).json()["references"]
        assert len(matched) == 1
        assert matched[0]["cite_key"] == "Hulse2009"
        assert matched[0]["page_count"] == 2
        assert client.get(REFS, params={"cite_key": "missing"}).json()["references"] == []

        p1 = client.get(PAGES + "/1").json()
        p2 = client.get(PAGES + "/2").json()
        assert "PAGE-ONE-TOKEN" in p1["raw_text"]
        assert "PAGE-TWO-TOKEN" in p2["raw_text"]
        assert p1["raw_text"] != p2["raw_text"]
        assert p1["image_cached"] is False
        assert "image_path" not in p1
        response = client.get(PAGES + "/1/image")
        assert response.status_code == 404
        assert response.json()["error_code"] == "ERR_PAGE_IMAGE_NOT_FOUND"
        cache = library_root / ".paperflow/cache/pages"
        assert list(cache.glob("*.png")) == []

        assert client.post(PAGES + "/1/render").status_code == 200
        image = client.get(PAGES + "/1/image")
        assert image.status_code == 200
        assert image.headers["content-type"] == "image/png"
        assert image.content.startswith(b"\x89PNG\r\n\x1a\n")
        expected = cache / (p1["pdf_sha256"][:12] + "_p1.png")
        assert list(cache.glob("*.png")) == [expected]
        assert image.content == expected.read_bytes()
        assert client.get(PAGES + "/1").json()["image_cached"] is True
        stat = expected.stat()
        assert client.post(PAGES + "/1/render").status_code == 200
        assert expected.stat().st_mtime_ns == stat.st_mtime_ns

        expected.write_bytes(b"\x89PNG\r\n\x1a\n" + b"truncated")
        assert client.get(PAGES + "/1/image").status_code == 404
        assert client.post(PAGES + "/1/render").status_code == 200
        assert client.get(PAGES + "/1/image").content == image.content

        for method, suffix in (("GET", ""), ("POST", "/render"), ("GET", "/image")):
            response = client.request(method, PAGES + "/3" + suffix)
            assert response.status_code == 404
            assert response.json()["error_code"] == "ERR_PAGE_NOT_FOUND"
        assert client.get(REFS + "/unknown/pages/1").json()["error_code"] == "ERR_REF_NOT_FOUND"
        assert client.get(PAGES + "/0").status_code == 404
    assert _source_hashes(library_root) == before


def test_directory_import_and_request_binding(library_root: Path, tmp_path: Path) -> None:
    before = _source_hashes(library_root)
    other = tmp_path / "other"
    init_workspace(other)
    payload = {"source": "dir", "pdf_dir": "refs/attachments"}
    with _client(library_root) as client:
        rejected = client.post(IMPORT, json=payload, headers={"Origin": "http://127.0.0.1:9999"})
        assert rejected.status_code == 403
        assert rejected.json()["error_code"] == "ERR_ORIGIN_FORBIDDEN"
        assert client.post(IMPORT, json={**payload, "workspace": str(other)}).status_code == 422
        assert client.get(REFS).json()["references"] == []
        missing = client.post(IMPORT, json={**payload, "pdf_dir": "missing"})
        assert missing.status_code == 422
        assert missing.json()["error_code"] == "ERR_LIBRARY_SOURCE"
        imported = client.post(
            IMPORT, json=payload, headers={"Origin": "http://127.0.0.1:8765"},
        )
        assert imported.status_code == 200
        report = imported.json()["report"]
        assert (report["source"], report["imported"], report["parsed_pages"]) == ("dir", 1, 2)
        assert client.get(PAGES + "/2").status_code == 200
    with _client(other) as other_client:
        assert other_client.get(REFS).json()["references"] == []
    assert _source_hashes(library_root) == before


def test_image_never_uses_client_or_redirected_cache_paths(
    library_root: Path, tmp_path: Path,
) -> None:
    unrelated = tmp_path / "unrelated.png"
    unrelated.write_bytes(b"\x89PNG\r\n\x1a\n" + b"outside the cache")
    with _client(library_root) as client:
        assert client.post(IMPORT, json={"source": "bbt"}).status_code == 200
        with closing(sqlite3.connect(database_path(library_root))) as db, db:
            db.execute("UPDATE ref_pages SET image_cache_path = ?", (str(unrelated),))
        response = client.get(PAGES + "/1/image", params={"path": str(unrelated)})
        assert response.status_code == 404
        assert response.json()["error_code"] == "ERR_PAGE_IMAGE_NOT_FOUND"
        assert client.post(PAGES + "/1/render").status_code == 200
        response = client.get(PAGES + "/1/image", params={"path": str(unrelated)})
        assert response.status_code == 200
        assert response.content != unrelated.read_bytes()
        assert client.get(
            PAGES + "/1/image", headers={"Origin": "http://localhost:8765"}
        ).status_code == 403
