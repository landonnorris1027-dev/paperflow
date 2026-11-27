"""W7 Web adapter contracts over the real D1/D2 fixtures."""

from __future__ import annotations

import json
import shutil
import zipfile
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from httpx import Response

from paperflow.api.app import create_app
from paperflow.engines.outline import read_slot_body, write_outline_baseline
from test_word_bridge import requires_pandoc
from test_word_review import FIXTURE, prepare

BASE = "/api/word"


def prepare_w7(root: Path) -> tuple[Path, ...]:
    _, baseline = prepare(root)
    for name in ("exported.docx", "reviewed_no_bookmarks.docx"):
        shutil.copyfile(FIXTURE / name, root / "submissions" / name)
    outline_baseline, _ = write_outline_baseline(root)
    return root / "draft_md/draft.md", root / "prewrite/outline.yaml", baseline, outline_baseline


@pytest.mark.parametrize("part", ["word/document.xml", "word/comments.xml"])
def test_w7_import_rejects_malformed_xml_without_creating_proposals(
    tmp_path: Path, part: str
) -> None:
    root = tmp_path / "W7 中文 损坏审阅稿"
    paths = prepare_w7(root)
    before = [path.read_bytes() for path in paths]
    with (
        zipfile.ZipFile(root / "submissions/reviewed.docx") as source,
        zipfile.ZipFile(root / "submissions/broken.docx", "w") as output,
    ):
        for name in source.namelist():
            output.writestr(name, b"<broken" if name == part else source.read(name))
    with TestClient(create_app(root), base_url="http://127.0.0.1:8765") as client:
        response = client.post(BASE + "/import", json={"docx_path": "submissions/broken.docx"})
        assert response.status_code == 422
        assert response.json()["error_code"] == "ERR_WORD_REVIEW_INVALID"
        assert part in response.json()["message"]
        assert client.get(BASE + "/proposals").json()["proposals"] == []
    assert [path.read_bytes() for path in paths] == before


@pytest.mark.parametrize("newline", [b"\n", b"\r\n"], ids=["lf", "crlf"])
def test_w7_import_review_and_explicit_decisions(tmp_path: Path, newline: bytes) -> None:
    root = tmp_path / "W7 中文 审阅"
    draft, outline, baseline, independent_baseline = watched = prepare_w7(root)
    for path in (draft, outline):
        path.write_bytes(path.read_bytes().replace(b"\r\n", b"\n").replace(b"\n", newline))
    original = [path.read_bytes() for path in watched]
    with TestClient(create_app(root), base_url="http://127.0.0.1:8765") as client:
        def import_file(name: str) -> Response:
            return client.post(BASE + "/import", json={"docx_path": "submissions/" + name})

        assert client.get(BASE + "/proposals").json()["proposals"] == []
        untouched = import_file("exported.docx")
        assert untouched.status_code == 200 and untouched.json()["inserted"] == 0
        review = import_file("reviewed.docx")
        assert review.status_code == 200, review.text
        assert review.json()["inserted"] == 8
        duplicate = import_file("reviewed.docx").json()
        assert (duplicate["inserted"], duplicate["skipped"]) == (0, 8)
        fuzzy = import_file("reviewed_no_bookmarks.docx").json()
        assert (fuzzy["inserted"], fuzzy["unmapped"]) == (8, 4)
        assert [path.read_bytes() for path in watched] == original

        proposals = review.json()["proposals"]
        cross = next(item for item in proposals if len(item["affected_slots"]) == 2)
        assert set(cross["affected_slots"]) == {"results_a", "results_b"}
        assert client.get(BASE + "/proposals/" + cross["proposal_id"]).json()["proposal"] == cross
        assert len(client.get(BASE + "/proposals?status=pending").json()["proposals"]) == 16
        def decision(item: dict[str, Any], action: str, body: dict[str, Any]) -> Response:
            return client.post(f"{BASE}/proposals/{item['proposal_id']}/{action}", json=body)

        assert decision(cross, "approve", {"acknowledge": True}).json()["draft_changed"] is False
        rejected = next(item for item in proposals if item["kind"] == "delete")
        assert decision(rejected, "reject", {}).json()["proposal"]["status"] == "rejected"
        assert [path.read_bytes() for path in watched] == original
        assert decision(rejected, "reject", {}).status_code == 409
        a = next(item for item in proposals if item["original_text"] == "12%")
        b_before = read_slot_body(root, "results_b")
        assert decision(a, "approve", {}).json()["draft_changed"] is True
        assert draft.read_bytes() == original[0].replace(b"12%", b"15%", 1)
        assert read_slot_body(root, "results_b") == b_before
        assert [path.read_bytes() for path in watched[1:]] == original[1:]

        comment = next(item for item in proposals if item["original_text"] == "stable")
        assert decision(comment, "approve", {"replacement": "unchanged"}).json()["draft_changed"]
        assert b"remained unchanged in the second year." in draft.read_bytes()

        protected = next(
            item for item in proposals if item["original_text"] == "primary test region"
        )
        before_protected = [path.read_bytes() for path in watched]
        denied = decision(protected, "approve", {})
        assert denied.json()["error_code"] == "ERR_WORD_BASELINE_REFRESH_REQUIRED"
        assert decision(protected, "approve", {"refresh_baseline": "true"}).status_code == 422
        assert [path.read_bytes() for path in watched] == before_protected
        approved = decision(protected, "approve", {"refresh_baseline": True})
        assert approved.status_code == 200 and approved.json()["baseline_refreshed"] is True
        assert draft.read_bytes() == before_protected[0].replace(
            b"primary test region", b"primary validation region", 1
        )
        assert outline.read_bytes() == original[1].replace(
            b"primary test region", b"primary validation region", 1
        )
        assert json.loads(baseline.read_bytes())["protected_text_sha256"] != (
            json.loads(original[2])["protected_text_sha256"]
        )
        assert independent_baseline.read_bytes() == original[3]


@requires_pandoc
def test_w7_export_and_path_boundary(tmp_path: Path) -> None:
    root = tmp_path / "W7 中文 导出"
    paths = prepare_w7(root)
    original = [path.read_bytes() for path in paths]
    with TestClient(create_app(root), base_url="http://127.0.0.1:8765") as client:
        for route in ("export", "import"):
            url = f"{BASE}/{route}"
            assert client.post(url, json={"docx_path": "../escape.docx"}).json()["error_code"] == (
                "ERR_WORD_PATH_OUTSIDE"
            )
            absolute = str(root / "submissions" / "exported.docx")
            assert client.post(url, json={"docx_path": absolute}).json()["error_code"] == (
                "ERR_WORD_PATH_RELATIVE_REQUIRED"
            )
            foreign_root = client.post(url, json={"docx_path": "x.docx", "workspace": str(root)})
            assert foreign_root.status_code == 422
        payload = {"docx_path": "submissions/中文 导出.docx"}
        denied = client.post(
            BASE + "/export", json=payload, headers={"Origin": "http://127.0.0.1:9999"}
        )
        assert denied.status_code == 403
        result = client.post(BASE + "/export", json=payload)
        assert result.status_code == 200, result.text
        assert result.json()["docx_path"] == payload["docx_path"]
        assert (root / result.json()["docx_path"]).is_file()
        assert (root / result.json()["baseline_path"]).is_file()
        assert client.post(BASE + "/export", json=payload).status_code == 409
        report = client.post(BASE + "/import", json={
            "docx_path": "submissions/exported.docx",
            "exported_docx_path": "submissions/draft_advisor.docx",
        })
        assert report.status_code == 200 and report.json()["inserted"] == 0
        assert [path.read_bytes() for path in paths] == original
