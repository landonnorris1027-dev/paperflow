"""M3 tests for 150 DPI PDF trace, 90-degree rotation + CropBox highlight boxes, and cold cache."""

from __future__ import annotations

import time
from pathlib import Path

import pymupdf
from fastapi.testclient import TestClient

from paperflow.api.app import create_app
from paperflow.audit_async import compute_pdf_highlight_boxes
from paperflow.core.db import init_workspace
from paperflow.engines.refs import import_library
from paperflow.worktree import ensure_git_workspace


def test_highlight_boxes_match_90deg_rotated_nonzero_cropbox_pixels(tmp_path: Path) -> None:
    pdf_path = tmp_path / "rotated_cropped.pdf"
    doc = pymupdf.open()
    page = doc.new_page(width=200, height=400)
    page.insert_text((60, 120), "TargetWord", fontsize=11)
    page.set_cropbox(pymupdf.Rect(10, 20, 190, 380))
    page.set_rotation(90)
    doc.save(str(pdf_path))
    doc.close()

    boxes = compute_pdf_highlight_boxes(pdf_path, 1, "TargetWord")
    assert len(boxes) == 1
    box = boxes[0]
    assert 0.0 <= box.x0 < box.x1 <= 1.0
    assert 0.0 <= box.y0 < box.y1 <= 1.0

    # Compare normalized box against actual rendered pixmap ink bounds
    check_doc = pymupdf.open(str(pdf_path))
    try:
        pix = check_doc.load_page(0).get_pixmap(dpi=72, alpha=False)
        xs = [
            x
            for y in range(pix.height)
            for x in range(pix.width)
            if pix.pixel(x, y) != (255, 255, 255)
        ]
        ys = [
            y
            for y in range(pix.height)
            for x in range(pix.width)
            if pix.pixel(x, y) != (255, 255, 255)
        ]
        ink_x0 = min(xs) / pix.width
        ink_x1 = (max(xs) + 1) / pix.width
        ink_y0 = min(ys) / pix.height
        ink_y1 = (max(ys) + 1) / pix.height
        assert box.x0 <= ink_x0 + 0.02 and box.x1 >= ink_x1 - 0.02
        assert box.y0 <= ink_y0 + 0.02 and box.y1 >= ink_y1 - 0.02
    finally:
        check_doc.close()


def test_pdf_cached_read_under_500ms_and_cold_cache_missing_pdf_degradation(
    tmp_path: Path,
) -> None:
    init_workspace(tmp_path)
    ms = tmp_path / "manuscript"
    ms.mkdir(parents=True, exist_ok=True)
    (ms / "paper.md").write_text(
        "<!-- pf:sec=sec-1 -->\n## 1. Intro\n\n"
        "Multi-scale encoders reach 94.2% detection accuracy [@Hulse2009].\n"
        "Missing literature claim remains unverified [@Missing2024].\n",
        encoding="utf-8",
        newline="\n",
    )
    ensure_git_workspace(tmp_path)

    ext = tmp_path / "ext"
    ext.mkdir(parents=True, exist_ok=True)
    pdf_path = ext / "Hulse2009.pdf"
    doc = pymupdf.open()
    p1 = doc.new_page(width=595, height=842)
    p1.insert_text((72, 120), "Multi-scale encoders reach 94.2% detection accuracy.", fontsize=11)
    p2 = doc.new_page(width=595, height=842)
    p2.insert_text((72, 120), "Second page cold cache test text.", fontsize=11)
    doc.save(str(pdf_path))
    doc.close()

    bib = ext / "lib.bib"
    bib.write_text(
        f"@article{{Hulse2009,\n  title={{Wind Study}},\n  year={{2009}},\n"
        f"  file={{{pdf_path}}}\n}}\n",
        encoding="utf-8",
    )
    import_library(tmp_path, source="dir", bib_path=bib, pdf_dir=ext)

    with TestClient(create_app(tmp_path), base_url="http://127.0.0.1") as client:
        run_res = client.post(
            "/api/audit/run",
            json={"file_path": "manuscript/paper.md", "mode": "fact_check"},
        )
        assert run_res.status_code == 202

        deadline = time.monotonic() + 3.0
        items = []
        while time.monotonic() < deadline:
            items = client.get("/api/audit/annotations").json()["annotations"]
            if len(items) >= 2:
                break
            time.sleep(0.05)

        by_cite = {item["cite_key"]: item for item in items}
        # Hit page pre-rendered; reading 150 DPI PNG + annotation must complete < 500ms
        hulse = by_cite["Hulse2009"]
        assert hulse["status"] == "verified"
        assert hulse["page_image_cached"] is True
        assert len(hulse["highlight_boxes"]) >= 1

        t0 = time.monotonic()
        img_res = client.get(hulse["page_image_url"])
        elapsed = time.monotonic() - t0
        assert img_res.status_code == 200
        assert img_res.headers["content-type"] == "image/png"
        assert img_res.content.startswith(b"\x89PNG\r\n\x1a\n")
        assert elapsed < 0.5

        # Cold-cache page (page 2): image returns 404 until POST /render
        cold_info = client.get("/api/refs/Hulse2009/pages/2").json()
        assert cold_info["image_cached"] is False
        assert client.get("/api/refs/Hulse2009/pages/2/image").status_code == 404
        assert client.post("/api/refs/Hulse2009/pages/2/render").status_code == 200
        assert client.get("/api/refs/Hulse2009/pages/2/image").status_code == 200

        # Missing PDF degrades cleanly to non-blocking warning
        missing = by_cite["Missing2024"]
        assert missing["status"] == "warning"
        assert missing["page_image_cached"] is False
