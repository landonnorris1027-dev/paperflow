"""M4 tests for Paper Figure Library, metadata honesty, dynamic Fig. N, export mappers, and MCP."""

from __future__ import annotations

import asyncio
import io
from contextlib import closing
from pathlib import Path

import pymupdf  # type: ignore[import-untyped]
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from PIL import Image

import paperflow.figures as figures_mod
from paperflow.api.binding import WorkspaceBinding
from paperflow.api.errors import install_error_handlers
from paperflow.api.figures import figures_router
from paperflow.core.db import connect_database, database_path, init_workspace
from paperflow.core.events import WorkspaceEventBus
from paperflow.figures import (
    FigureError,
    get_figure,
    initialize_gallery_order_from_manuscript,
    list_figures,
    map_figures_for_latex,
    map_figures_for_word,
    render_markdown_figure_references,
    resolve_figure_references,
    upload_figure,
    validate_figure_rel_path,
)


def _make_png_bytes(
    width: int = 320,
    height: int = 200,
    *,
    dpi: tuple[int, int] | None = None,
) -> bytes:
    buf = io.BytesIO()
    img = Image.new("RGB", (width, height), color=(37, 99, 235))
    kwargs: dict[str, object] = {}
    if dpi is not None:
        kwargs["dpi"] = dpi
    img.save(buf, format="PNG", **kwargs)
    return buf.getvalue()


def _make_jpg_bytes(
    width: int = 400,
    height: int = 240,
    *,
    dpi: tuple[int, int] | None = None,
) -> bytes:
    buf = io.BytesIO()
    img = Image.new("RGB", (width, height), color=(22, 163, 74))
    kwargs: dict[str, object] = {}
    if dpi is not None:
        kwargs["dpi"] = dpi
    img.save(buf, format="JPEG", **kwargs)
    return buf.getvalue()


def _make_svg_bytes(
    *,
    width_attr: str | None = "640px",
    height_attr: str | None = "480px",
    viewbox: str | None = "0 0 640 480",
) -> bytes:
    attrs: list[str] = ['xmlns="http://www.w3.org/2000/svg"']
    if width_attr is not None:
        attrs.append(f'width="{width_attr}"')
    if height_attr is not None:
        attrs.append(f'height="{height_attr}"')
    if viewbox is not None:
        attrs.append(f'viewBox="{viewbox}"')
    svg = (
        f"<svg {' '.join(attrs)}>"
        '<rect x="10" y="10" width="100" height="80" fill="#2563EB"/>'
        "</svg>"
    )
    return svg.encode("utf-8")


def _make_pdf_bytes(width_pt: float = 360.0, height_pt: float = 240.0) -> bytes:
    doc = pymupdf.open()
    try:
        page = doc.new_page(width=width_pt, height=height_pt)
        rect = pymupdf.Rect(10, 10, width_pt - 10, height_pt - 10)
        page.draw_rect(rect, color=(0.15, 0.39, 0.92))
        return bytes(doc.tobytes())
    finally:
        doc.close()


def _make_figures_app(root: Path) -> tuple[FastAPI, WorkspaceEventBus]:
    app = FastAPI()
    install_error_handlers(app)
    binding = WorkspaceBinding.create(root)
    event_bus = WorkspaceEventBus(root)
    app.include_router(figures_router(binding, event_bus))
    return app, event_bus


def test_upload_all_formats_and_honest_metadata(workspace: Path) -> None:
    init_workspace(workspace)
    app, _bus = _make_figures_app(workspace)
    with TestClient(app, base_url="http://127.0.0.1") as client:
        # 1. PNG without DPI -> dpi_x/dpi_y MUST stay None
        png_no_dpi = _make_png_bytes(640, 360, dpi=None)
        r1 = client.post(
            "/api/figures",
            files={"file": ("arch_overview.png", png_no_dpi, "image/png")},
            data={"caption": "System architecture overview."},
        )
        assert r1.status_code == 201
        f1 = r1.json()["figure"]
        assert f1["fig_key"] == "fig:arch_overview"
        assert f1["file_path"] == "figures/arch_overview.png"
        assert f1["original_filename"] == "arch_overview.png"
        assert f1["mime_type"] == "image/png"
        assert f1["width"] == 640
        assert f1["height"] == 360
        assert f1["dpi_x"] is None
        assert f1["dpi_y"] is None
        assert f1["file_size"] == len(png_no_dpi)
        assert f1["gallery_order"] == 0
        assert f1["display_number"] == 1
        assert (workspace / "figures" / "arch_overview.png").is_file()

        # 2. PNG with 300 DPI -> real DPI extracted
        png_300 = _make_png_bytes(1200, 800, dpi=(300, 300))
        r2 = client.post(
            "/api/figures",
            files={"file": ("arch_overview.png", png_300, "image/png")},
            data={"caption": "High-res version."},
        )
        assert r2.status_code == 201
        f2 = r2.json()["figure"]
        # Duplicate filename without explicit key auto-disambiguates
        assert f2["fig_key"] == "fig:arch_overview-2"
        assert f2["file_path"] == "figures/arch_overview-2.png"
        assert f2["width"] == 1200
        assert f2["height"] == 800
        assert f2["dpi_x"] is not None and 299.0 <= f2["dpi_x"] <= 301.0
        assert f2["dpi_y"] is not None and 299.0 <= f2["dpi_y"] <= 301.0
        assert f2["display_number"] == 2

        # 3. JPG without DPI and JPG with 300 DPI
        jpg_no_dpi = _make_jpg_bytes(500, 300, dpi=None)
        r3 = client.post(
            "/api/figures",
            files={"file": ("sample_photo.jpeg", jpg_no_dpi, "image/jpeg")},
        )
        assert r3.status_code == 201
        f3 = r3.json()["figure"]
        assert f3["mime_type"] == "image/jpeg"
        assert f3["width"] == 500
        assert f3["height"] == 300
        assert f3["dpi_x"] is None
        assert f3["dpi_y"] is None

        jpg_300 = _make_jpg_bytes(900, 600, dpi=(300, 300))
        r4 = client.post(
            "/api/figures",
            files={"file": ("plot.jpg", jpg_300, "image/jpeg")},
            data={"slug": "loss-curve"},
        )
        assert r4.status_code == 201
        f4 = r4.json()["figure"]
        assert f4["fig_key"] == "fig:loss-curve"
        assert f4["dpi_x"] == 300.0
        assert f4["dpi_y"] == 300.0

        # 4. SVG (viewBox fallback when width/height attrs omitted, dpi stays None)
        svg_bytes = _make_svg_bytes(width_attr=None, height_attr=None, viewbox="0 0 800 450")
        r5 = client.post(
            "/api/figures",
            files={"file": ("pipeline.svg", svg_bytes, "image/svg+xml")},
        )
        assert r5.status_code == 201
        f5 = r5.json()["figure"]
        assert f5["mime_type"] == "image/svg+xml"
        assert f5["width"] == 800
        assert f5["height"] == 450
        assert f5["dpi_x"] is None
        assert f5["dpi_y"] is None

        # SVG without dimensions or viewBox -> width/height/dpi all None (never fabricated)
        svg_bare = _make_svg_bytes(width_attr=None, height_attr=None, viewbox=None)
        r5b = client.post(
            "/api/figures",
            files={"file": ("bare.svg", svg_bare, "image/svg+xml")},
        )
        assert r5b.status_code == 201
        f5b = r5b.json()["figure"]
        assert f5b["width"] is None
        assert f5b["height"] is None
        assert f5b["dpi_x"] is None
        assert f5b["dpi_y"] is None

        # 5. PDF vector figure via PyMuPDF -> width/height in pt, dpi stays None
        pdf_bytes = _make_pdf_bytes(420.0, 280.0)
        r6 = client.post(
            "/api/figures",
            files={"file": ("ablation.pdf", pdf_bytes, "application/pdf")},
        )
        assert r6.status_code == 201
        f6 = r6.json()["figure"]
        assert f6["mime_type"] == "application/pdf"
        assert f6["width"] == 420
        assert f6["height"] == 280
        assert f6["dpi_x"] is None
        assert f6["dpi_y"] is None

        # Stream raw file checks
        for fig, raw_bytes in (
            (f1, png_no_dpi),
            (f4, jpg_300),
            (f5, svg_bytes),
            (f6, pdf_bytes),
        ):
            res_file = client.get(f"/api/figures/{fig['fig_key']}/file")
            assert res_file.status_code == 200
            assert res_file.headers["content-type"].startswith(fig["mime_type"])
            assert res_file.content == raw_bytes


def test_path_traversal_reserved_names_and_validation_errors(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    init_workspace(tmp_path)
    app, _bus = _make_figures_app(tmp_path)
    png_bytes = _make_png_bytes()

    with TestClient(app, base_url="http://127.0.0.1") as client:
        # Wrong Content-Type -> 415 ERR_FIGURE_CONTENT_TYPE
        bad_ct = client.post("/api/figures", json={"file": "nope"})
        assert bad_ct.status_code == 415
        assert bad_ct.json()["error_code"] == "ERR_FIGURE_CONTENT_TYPE"

        # Path traversal & Windows reserved filenames -> 422 ERR_FIGURE_INVALID
        for bad_name in (
            "../evil.png",
            "..\\evil.png",
            "sub/evil.png",
            "C:evil.png",
            "CON.png",
            "nul.pdf",
            "COM1.svg",
            "LPT9.jpg",
            "script.exe",
            "notes.txt",
        ):
            resp = client.post(
                "/api/figures",
                files={"file": (bad_name, png_bytes, "image/png")},
            )
            assert resp.status_code == 422, bad_name
            assert resp.json()["error_code"] == "ERR_FIGURE_INVALID"

        # Direct engine filename check for Windows drive-prefixed path (multipart strips C:\)
        with pytest.raises(FigureError) as drive_exc:
            upload_figure(tmp_path, filename="C:\\evil.png", data=png_bytes)
        assert drive_exc.value.code == "ERR_FIGURE_INVALID"

        # Corrupt / mismatched file content -> 422 ERR_FIGURE_INVALID
        bad_png = client.post(
            "/api/figures",
            files={"file": ("fake.png", b"not a real png", "image/png")},
        )
        assert bad_png.status_code == 422
        assert bad_png.json()["error_code"] == "ERR_FIGURE_INVALID"

        bad_svg = client.post(
            "/api/figures",
            files={"file": ("bad.svg", b"<html><body>nope</body></html>", "image/svg+xml")},
        )
        assert bad_svg.status_code == 422
        assert bad_svg.json()["error_code"] == "ERR_FIGURE_INVALID"

        bad_pdf = client.post(
            "/api/figures",
            files={"file": ("bad.pdf", b"%PDF-1.4 broken", "application/pdf")},
        )
        assert bad_pdf.status_code == 422
        assert bad_pdf.json()["error_code"] == "ERR_FIGURE_INVALID"

        # Traversal on GET /file and invalid key
        trav = client.get("/api/figures/..%2F..%2Fetc%2Fpasswd/file")
        assert trav.status_code == 422
        assert trav.json()["error_code"] == "ERR_FIGURE_INVALID"

        # Explicit fig_key conflict -> 409 ERR_FIGURE_CONFLICT
        ok_res = client.post(
            "/api/figures",
            files={"file": ("arch.png", png_bytes, "image/png")},
            data={"fig_key": "fig:arch"},
        )
        assert ok_res.status_code == 201
        dup_res = client.post(
            "/api/figures",
            files={"file": ("arch2.png", png_bytes, "image/png")},
            data={"fig_key": "fig:arch"},
        )
        assert dup_res.status_code == 409
        assert dup_res.json()["error_code"] == "ERR_FIGURE_CONFLICT"

        # Oversized upload -> 422 ERR_FIGURE_TOO_LARGE
        monkeypatch.setattr(figures_mod, "MAX_FIGURE_BYTES", 64)
        too_big = client.post(
            "/api/figures",
            files={"file": ("big.png", png_bytes, "image/png")},
        )
        assert too_big.status_code == 422
        assert too_big.json()["error_code"] == "ERR_FIGURE_TOO_LARGE"

    # Direct path boundary helper checks
    for escape in ("../outside.png", "figures/../outside.png", "figures\\a.png", "figures/CON.png"):
        with pytest.raises(FigureError) as exc_info:
            validate_figure_rel_path(tmp_path, escape)
        assert exc_info.value.code == "ERR_FIGURE_INVALID"


def test_reorder_dynamic_numbering_delete_and_unresolved_references(tmp_path: Path) -> None:
    init_workspace(tmp_path)
    app, bus = _make_figures_app(tmp_path)
    png_bytes = _make_png_bytes()

    with TestClient(app, base_url="http://127.0.0.1") as client:
        for key, fname, cap in (
            ("fig:arch", "arch.png", "Encoder architecture"),
            ("fig:ablation", "ablation.png", "Ablation study"),
            ("fig:case", "case.png", "Qualitative case"),
        ):
            r = client.post(
                "/api/figures",
                files={"file": (fname, png_bytes, "image/png")},
                data={"fig_key": key, "caption": cap},
            )
            assert r.status_code == 201

        listed = client.get("/api/figures")
        assert listed.status_code == 200
        body = listed.json()
        assert body["ok"] is True
        assert "event_cursor" in body
        assert [(f["fig_key"], f["display_number"]) for f in body["figures"]] == [
            ("fig:arch", 1),
            ("fig:ablation", 2),
            ("fig:case", 3),
        ]

        manuscript = (
            "# Method\n\n"
            "As shown in [Fig:fig:arch], our encoder aggregates windows.\n\n"
            "Results in [Fig:fig:ablation] and [Fig:fig:case] confirm gains.\n"
        )
        rendered_before = render_markdown_figure_references(tmp_path, manuscript)
        assert "Fig. 1" in rendered_before
        assert "Fig. 2" in rendered_before
        assert "Fig. 3" in rendered_before

        # Invalid reorder (missing key / duplicate) -> 422 and preserves existing order
        bad_reorder = client.put("/api/figures/reorder", json={"fig_keys": ["fig:arch"]})
        assert bad_reorder.status_code == 422
        assert bad_reorder.json()["error_code"] == "ERR_FIGURE_INVALID"

        # Atomic reorder -> fig:case becomes Fig. 1, fig:arch -> Fig. 2, fig:ablation -> Fig. 3
        reordered = client.put(
            "/api/figures/reorder",
            json={"fig_keys": ["fig:case", "fig:arch", "fig:ablation"]},
        )
        assert reordered.status_code == 200
        assert [(f["fig_key"], f["display_number"]) for f in reordered.json()["figures"]] == [
            ("fig:case", 1),
            ("fig:arch", 2),
            ("fig:ablation", 3),
        ]

        refs_after = resolve_figure_references(tmp_path, manuscript)
        assert [(r.fig_key, r.display_number, r.display_label) for r in refs_after] == [
            ("fig:arch", 2, "Fig. 2"),
            ("fig:ablation", 3, "Fig. 3"),
            ("fig:case", 1, "Fig. 1"),
        ]
        rendered_after = render_markdown_figure_references(tmp_path, manuscript)
        assert "As shown in Fig. 2" in rendered_after
        assert "Results in Fig. 3 and Fig. 1 confirm gains." in rendered_after

        # Update caption and ai_summary via PATCH
        patched = client.patch(
            "/api/figures/fig:arch",
            json={
                "caption": "Updated encoder caption",
                "ai_summary": "Key trend: +18% peak capture.",
            },
        )
        assert patched.status_code == 200
        assert patched.json()["figure"]["caption"] == "Updated encoder caption"
        assert patched.json()["figure"]["ai_summary"] == "Key trend: +18% peak capture."
        assert patched.json()["figure"]["display_number"] == 2

        # Delete fig:arch -> file removed, remaining renumbered, manuscript ref becomes unresolved
        deleted = client.delete("/api/figures/fig:arch")
        assert deleted.status_code == 200
        del_body = deleted.json()
        assert del_body["deleted_key"] == "fig:arch"
        assert [(f["fig_key"], f["display_number"]) for f in del_body["figures"]] == [
            ("fig:case", 1),
            ("fig:ablation", 2),
        ]
        assert not (tmp_path / "figures" / "arch.png").exists()

        refs_deleted = resolve_figure_references(tmp_path, manuscript)
        assert refs_deleted[0].fig_key == "fig:arch"
        assert refs_deleted[0].resolved is False
        assert refs_deleted[0].display_number is None
        assert refs_deleted[0].display_label == "[Unresolved: fig:arch]"
        assert refs_deleted[1].display_label == "Fig. 2"
        assert refs_deleted[2].display_label == "Fig. 1"

        # Missing figure -> 404 ERR_FIGURE_NOT_FOUND
        missing = client.delete("/api/figures/fig:arch")
        assert missing.status_code == 404
        assert missing.json()["error_code"] == "ERR_FIGURE_NOT_FOUND"

        # Event cursor advanced for create(3) + reorder(1) + patch(1) + delete(1) = 6 events
        assert bus.current_cursor().event_id == 6


def test_initialize_gallery_order_from_manuscript(tmp_path: Path) -> None:
    init_workspace(tmp_path)
    (tmp_path / "manuscript").mkdir(parents=True, exist_ok=True)
    (tmp_path / "manuscript" / "paper.md").write_text(
        "# Paper\n\nFirst [Fig:fig:gamma], then [Fig:fig:alpha], repeat [Fig:fig:gamma].\n",
        encoding="utf-8",
    )
    png_bytes = _make_png_bytes()
    upload_figure(tmp_path, filename="alpha.png", data=png_bytes, fig_key="fig:alpha")
    upload_figure(tmp_path, filename="beta.png", data=png_bytes, fig_key="fig:beta")
    upload_figure(tmp_path, filename="gamma.png", data=png_bytes, fig_key="fig:gamma")

    # Simulate gallery_order not yet set (all 0)
    db_file = database_path(tmp_path)
    with closing(connect_database(db_file, load_vector=False, must_exist=True)) as conn:
        conn.execute("UPDATE figures SET gallery_order = 0")

    ordered = initialize_gallery_order_from_manuscript(tmp_path)
    assert [(f.fig_key, f.display_number) for f in ordered] == [
        ("fig:gamma", 1),
        ("fig:alpha", 2),
        ("fig:beta", 3),
    ]


def test_word_and_latex_fixture_mapping(tmp_path: Path) -> None:
    init_workspace(tmp_path)
    png_bytes = _make_png_bytes()
    upload_figure(
        tmp_path,
        filename="arch.png",
        data=png_bytes,
        fig_key="fig:arch",
        caption="Multi-scale encoder (10/30/60 min) & 95% CI",
    )
    upload_figure(
        tmp_path,
        filename="ablation.png",
        data=png_bytes,
        fig_key="fig:ablation",
        caption="Window ablation results",
    )

    markdown = (
        "## Method\n\n"
        "See [Fig:fig:arch] and [Fig:fig:ablation] (missing [Fig:fig:ghost]).\n"
    )

    word_map = map_figures_for_word(tmp_path, markdown)
    assert "See Fig. 1 and Fig. 2 (missing [Unresolved: fig:ghost])." in word_map.rendered_markdown
    assert word_map.unresolved_keys == ["fig:ghost"]
    assert [(c.fig_key, c.display_number, c.label) for c in word_map.captions] == [
        ("fig:arch", 1, "Fig. 1"),
        ("fig:ablation", 2, "Fig. 2"),
    ]
    assert word_map.captions[0].formatted_caption == (
        "Fig. 1: Multi-scale encoder (10/30/60 min) & 95% CI"
    )

    latex_map = map_figures_for_latex(tmp_path, markdown)
    assert r"See Fig.~\ref{fig:arch} and Fig.~\ref{fig:ablation}" in latex_map.latex_text
    assert "[Unresolved: fig:ghost]" in latex_map.latex_text
    assert latex_map.unresolved_keys == ["fig:ghost"]
    assert latex_map.labels["fig:arch"] == r"\label{fig:arch}"
    assert latex_map.refs["fig:ablation"] == r"\ref{fig:ablation}"
    assert r"\includegraphics[width=0.9\linewidth]{figures/arch.png}" in (
        latex_map.figure_blocks[0].latex_snippet
    )
    assert r"\label{fig:arch}" in latex_map.figure_blocks[0].latex_snippet
    assert r"\& 95\% CI" in latex_map.figure_blocks[0].latex_snippet

    # Reorder flips Word Fig. N numbers while LaTeX \label/\ref stay keyed by immutable fig_key
    figures_mod.reorder_figures(tmp_path, ["fig:ablation", "fig:arch"])
    word_reordered = map_figures_for_word(tmp_path, markdown)
    assert "See Fig. 2 and Fig. 1" in word_reordered.rendered_markdown
    assert word_reordered.captions[0].formatted_caption == "Fig. 1: Window ablation results"


def test_mcp_readonly_list_and_get_figure_and_sse_events(tmp_path: Path) -> None:
    # Uninitialized workspace -> list_figures returns empty safely without creating DB
    empty = list_figures(tmp_path)
    assert empty == {"ok": True, "figures": []}
    assert not database_path(tmp_path).exists()

    init_workspace(tmp_path)
    bus = WorkspaceEventBus(tmp_path)

    async def _run_sse_check() -> None:
        loop = asyncio.get_running_loop()
        sub = bus.subscribe(loop)
        first_frame = await asyncio.wait_for(sub.queue.get(), timeout=2.0)
        assert "stream.connected" in first_frame

        rec = upload_figure(
            tmp_path,
            filename="arch.png",
            data=_make_png_bytes(800, 600, dpi=(300, 300)),
            fig_key="fig:arch",
            caption="Architecture",
            ai_summary="Encoder beats baseline by 18.4%.",
            event_bus=bus,
        )
        assert rec.display_number == 1
        assert bus.current_cursor().event_id == 1

    try:
        asyncio.run(_run_sse_check())

        listed = list_figures(tmp_path)
        assert listed["ok"] is True
        assert len(listed["figures"]) == 1
        item = listed["figures"][0]
        assert item["fig_key"] == "fig:arch"
        assert item["fig_num"] == 1
        assert item["display_number"] == 1
        resolved_p = Path(item["resolved_file_path"])
        assert resolved_p.is_file()
        assert resolved_p.resolve().is_relative_to((tmp_path / "figures").resolve())

        fetched = get_figure(tmp_path, "fig:arch")
        assert fetched["ok"] is True
        assert fetched["fig_key"] == "fig:arch"
        assert fetched["fig_num"] == 1
        assert fetched["caption"] == "Architecture"
        assert fetched["ai_summary"] == "Encoder beats baseline by 18.4%."
        assert Path(fetched["resolved_file_path"]) == resolved_p

        with pytest.raises(FigureError) as missing_exc:
            get_figure(tmp_path, "fig:missing")
        assert missing_exc.value.code == "ERR_FIGURE_NOT_FOUND"
    finally:
        bus.close_all()


def test_p0_bounded_figure_upload_and_metadata_limits_and_svg_sandbox(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    init_workspace(tmp_path)
    bus = WorkspaceEventBus(tmp_path)
    app = FastAPI()
    install_error_handlers(app)
    app.include_router(figures_router(WorkspaceBinding.create(tmp_path), bus))

    # Bound check at route layer: read stops at MAX_FIGURE_BYTES + 1 bytes
    from starlette.datastructures import UploadFile as StarletteUploadFile

    read_sizes: list[int] = []
    orig_read = StarletteUploadFile.read

    async def _spy_read(self: StarletteUploadFile, size: int = -1) -> bytes:
        read_sizes.append(size)
        return await orig_read(self, size)

    monkeypatch.setattr(figures_mod, "MAX_FIGURE_BYTES", 64)
    monkeypatch.setattr(StarletteUploadFile, "read", _spy_read)
    with TestClient(app) as client:
        too_big = client.post(
            "/api/figures",
            files={"file": ("big.png", b"A" * 1024, "image/png")},
        )
        assert too_big.status_code == 422
        assert too_big.json()["error_code"] == "ERR_FIGURE_TOO_LARGE"
    assert read_sizes == [65]

    monkeypatch.undo()
    try:
        with TestClient(app) as client:
            long_caption = "c" * (figures_mod.MAX_FIGURE_TEXT_CHARS + 1)
            bad_cap = client.post(
                "/api/figures",
                files={"file": ("ok.png", _make_png_bytes(), "image/png")},
                data={"caption": long_caption},
            )
            assert bad_cap.status_code == 422
            assert bad_cap.json()["error_code"] == "ERR_FIGURE_INVALID"

            svg_payload = b'<svg xmlns="http://www.w3.org/2000/svg"><script>alert(1)</script></svg>'
            svg_up = client.post(
                "/api/figures",
                files={"file": ("chart.svg", svg_payload, "image/svg+xml")},
                data={"fig_key": "fig:svg_chart", "caption": "SVG figure"},
            )
            assert svg_up.status_code == 201
            svg_file_resp = client.get("/api/figures/fig:svg_chart/file")
            assert svg_file_resp.status_code == 200
            assert svg_file_resp.headers.get("content-security-policy") == "sandbox"
    finally:
        bus.close_all()


def test_p2_16_figure_delete_oserror_and_startup_temp_cleanup(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    init_workspace(tmp_path)
    bus = WorkspaceEventBus(tmp_path)
    try:
        rec = upload_figure(
            tmp_path,
            filename="orphan.png",
            data=_make_png_bytes(),
            fig_key="fig:orphan",
            caption="To delete",
            event_bus=bus,
        )
        fig_path = tmp_path / rec.file_path
        stale_tmp = tmp_path / "figures" / ".orphan.png.1234.a1b2c3.tmp"
        stale_tmp.write_bytes(b"partial")
        author_backup = tmp_path / "figures" / ".original.bak"
        author_backup.write_bytes(b"author backup")

        orig_unlink = Path.unlink

        def _failing_unlink(self: Path, missing_ok: bool = False) -> None:
            if self.resolve() == fig_path.resolve():
                raise PermissionError("locked on windows")
            orig_unlink(self, missing_ok=missing_ok)

        monkeypatch.setattr(Path, "unlink", _failing_unlink)
        clean_key, remaining_records = figures_mod.delete_figure(
            tmp_path, "fig:orphan", event_bus=bus
        )
        assert clean_key == "fig:orphan"
        assert remaining_records == []
        assert list_figures(tmp_path)["figures"] == []
        assert fig_path.exists()

        monkeypatch.undo()
        figures_mod.cleanup_stale_figure_files(tmp_path)
        assert not stale_tmp.exists()
        assert not fig_path.exists()
        assert author_backup.read_bytes() == b"author backup"
    finally:
        bus.close_all()
