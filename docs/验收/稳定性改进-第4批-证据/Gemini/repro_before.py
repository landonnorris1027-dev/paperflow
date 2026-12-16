from __future__ import annotations

import hashlib
import json
import tempfile
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pymupdf
from fastapi.testclient import TestClient

from paperflow.api.app import create_app
from paperflow.core.db import init_workspace
from paperflow.engines.refs import import_library
from paperflow.engines.search import index_library


def _make_pdf(path: Path, pages: list[str]) -> None:
    doc = pymupdf.open()
    for text in pages:
        page = doc.new_page()
        page.insert_text((72, 72), text, fontsize=11)
    doc.save(path)
    doc.close()


def _make_png(path: Path, rgb: tuple[int, int, int]) -> bytes:
    pix = pymupdf.Pixmap(pymupdf.csRGB, pymupdf.IRect(0, 0, 32, 32), 0)
    pix.set_rect(pix.irect, rgb)
    data = pix.tobytes("png")
    path.write_bytes(data)
    return data


def _run_audit_sync(client: TestClient) -> None:
    r = client.post("/api/audit/run", json={"mode": "fact_check"})
    assert r.status_code == 202, r.text
    tid = r.json()["task"]["task_id"]
    deadline = time.monotonic() + 15.0
    while time.monotonic() < deadline:
        st = client.get(f"/api/tasks/{tid}").json()["task"]["status"]
        if st in {"succeeded", "failed", "aborted"}:
            break
        time.sleep(0.05)


def main() -> None:
    report: dict[str, object] = {}

    # 17: Pure v2 manuscript workspace search failure
    with tempfile.TemporaryDirectory(prefix="pf-repro17-") as tmp:
        ws = Path(tmp)
        init_workspace(ws)
        ms_dir = ws / "manuscript"
        ms_dir.mkdir(parents=True, exist_ok=True)
        (ms_dir / "paper.md").write_text(
            "<!-- pf:sec=sec-results -->\n# Results\n\nOur method improves runoff accuracy [@chen2022].\n",
            encoding="utf-8",
            newline="\n",
        )
        refs_dir = ws / "refs"
        pdfs_dir = refs_dir / "pdfs"
        pdfs_dir.mkdir(parents=True, exist_ok=True)
        _make_pdf(
            pdfs_dir / "chen2022.pdf",
            [
                "Page one introduction to hydrological modeling.",
                "Page two demonstrates monthly temperature threshold 1.2 C and runoff accuracy gains.",
            ],
        )
        (refs_dir / "references.bib").write_text(
            "@article{chen2022,\n  title={Hydrological Thresholds},\n  author={Chen, X.},\n  year={2022}\n}\n",
            encoding="utf-8",
        )
        import_library(ws, source="dir")
        index_library(ws)

        with TestClient(create_app(ws), base_url="http://127.0.0.1") as client:
            doc_outline = client.get("/api/document/outline").json()
            slots_resp = client.get("/api/slots").json()
            search_no_slot = client.post("/api/search", json={"query": "runoff accuracy"})
            search_sec_id = client.post(
                "/api/search", json={"slot_id": "sec-results", "query": "runoff accuracy"}
            )
            report["task17"] = {
                "doc_outline_sections": [s["section_id"] for s in doc_outline.get("sections", [])],
                "slots_count": len(slots_resp.get("slots", [])),
                "outline_status": slots_resp.get("outline_status"),
                "search_without_slot_status": search_no_slot.status_code,
                "search_without_slot_body": search_no_slot.json(),
                "search_with_sec_id_status": search_sec_id.status_code,
                "search_with_sec_id_body": search_sec_id.json(),
            }

    # 18: Plain CSV zero coverage + Chinese adjacent English boundary
    with tempfile.TemporaryDirectory(prefix="pf-repro18-") as tmp:
        ws = Path(tmp)
        init_workspace(ws)
        ms_dir = ws / "manuscript"
        ms_dir.mkdir(parents=True, exist_ok=True)
        (ms_dir / "paper.md").write_text(
            "<!-- pf:sec=sec-results -->\n# Results\n\n"
            "Alpha Accuracy为92%。\n\n"
            "Alpha Accuracy 为 92%。\n\n"
            "Alpha准确率Accuracy为92%。\n\n"
            "For Alpha, the accuracy was 92%.\n\n"
            "Alpha Accuracy = 0.92.\n\n"
            "Alpha Accuracy = 92.\n",
            encoding="utf-8",
            newline="\n",
        )
        csv_bytes = b"Model,Accuracy\nAlpha,92\nBeta,71\n"
        with TestClient(create_app(ws), base_url="http://127.0.0.1") as client:
            imp_plain = client.post(
                "/api/metrics/import",
                files={"file": ("bench.csv", csv_bytes, "text/csv")},
                data={"primary_key_column": "Model"},
            ).json()
            _run_audit_sync(client)
            audits_plain = client.get("/api/audit/annotations").json()

            # Now patch metadata
            sha = imp_plain["manifest_sha256"]
            patch_resp = client.patch(
                f"/api/metrics/tables/{imp_plain['table']['table_id']}",
                json={
                    "expected_manifest_sha256": sha,
                    "updates": [
                        {
                            "row_id": "Alpha",
                            "column": "Accuracy",
                            "value": 92,
                            "unit": "%",
                            "stat_method": "mean",
                        }
                    ],
                },
            ).json()
            _run_audit_sync(client)
            audits_after_meta = client.get("/api/audit/annotations").json()

            report["task18"] = {
                "plain_import_keys": sorted(imp_plain.keys()),
                "plain_affected_count": len(imp_plain.get("affected_references", [])),
                "plain_audit_metric_count": sum(
                    1 for a in audits_plain.get("annotations", []) if a["kind"] == "metric"
                ),
                "after_meta_affected_count": len(patch_resp.get("affected_references", [])),
                "after_meta_audit_targets": [
                    {"target": a["target_text"], "status": a["status"], "summary": a["summary"]}
                    for a in audits_after_meta.get("annotations", [])
                    if a["kind"] == "metric"
                ],
            }

    # 19: Multimodal figure input missing
    captured_bodies: list[dict[str, object]] = []

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, format: str, *args: object) -> None:
            return

        def do_POST(self) -> None:
            length = int(self.headers.get("Content-Length", "0"))
            raw = self.rfile.read(length)
            captured_bodies.append(json.loads(raw.decode("utf-8")))
            resp = {
                "choices": [
                    {
                        "message": {
                            "content": "<!-- pf:sec=sec-results -->\n# Results\n\nDescribed figure [Fig:fig:alpha].\n"
                        }
                    }
                ]
            }
            out = json.dumps(resp).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(out)))
            self.end_headers()
            self.wfile.write(out)

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        port = server.server_address[1]
        with tempfile.TemporaryDirectory(prefix="pf-repro19-") as tmp:
            ws = Path(tmp)
            init_workspace(ws)
            ms_dir = ws / "manuscript"
            ms_dir.mkdir(parents=True, exist_ok=True)
            (ms_dir / "paper.md").write_text(
                "<!-- pf:sec=sec-results -->\n# Results\n\nInitial text.\n",
                encoding="utf-8",
                newline="\n",
            )
            png_a = _make_png(ws / "a.png", (255, 0, 0))
            png_b = _make_png(ws / "b.png", (0, 0, 255))

            with TestClient(create_app(ws), base_url="http://127.0.0.1") as client:
                r1 = client.post(
                    "/api/figures",
                    files={"file": ("a.png", png_a, "image/png")},
                    data={"fig_key": "fig:alpha", "caption": "Same Caption", "ai_summary": "Same Summary"},
                )
                r2 = client.post(
                    "/api/figures",
                    files={"file": ("b.png", png_b, "image/png")},
                    data={"fig_key": "fig:beta", "caption": "Same Caption", "ai_summary": "Same Summary"},
                )
                assert r1.status_code == 201 and r2.status_code == 201
                client.put(
                    "/api/agent/options",
                    json={
                        "runner": "openai_compat",
                        "scope": "workspace",
                        "openai_compat": {
                            "base_url": f"http://127.0.0.1:{port}/v1",
                            "model": "vision-demo",
                            "api_key": "",
                        },
                    },
                )
                opts = client.get("/api/agent/options").json()
                prev = client.post(
                    "/api/tasks/preview",
                    json={
                        "skill": "custom",
                        "instruction": "/describe-figure Describe Fig:fig:alpha",
                        "runner": "openai_compat",
                        "scope": {"file_path": "manuscript/paper.md", "figure_keys": ["fig:alpha"]},
                    },
                ).json()
                created = client.post(
                    "/api/tasks",
                    json={
                        "skill": "custom",
                        "instruction": "/describe-figure Describe Fig:fig:alpha",
                        "runner": "openai_compat",
                        "scope": {"file_path": "manuscript/paper.md", "figure_keys": ["fig:alpha"]},
                        "preview_sha256": prev["preview_sha256"],
                    },
                ).json()
                tid = created["task"]["task_id"]
                deadline = time.monotonic() + 10.0
                while time.monotonic() < deadline:
                    st = client.get(f"/api/tasks/{tid}").json()["task"]["status"]
                    if st in {"succeeded", "failed", "aborted"}:
                        break
                    time.sleep(0.05)

                msg_content = (
                    captured_bodies[0]["messages"][0]["content"]  # type: ignore[index]
                    if captured_bodies
                    else None
                )
                report["task19"] = {
                    "png_a_sha256": hashlib.sha256(png_a).hexdigest(),
                    "png_b_sha256": hashlib.sha256(png_b).hexdigest(),
                    "runner_image_capabilities": {
                        r["runner"]: r["capabilities"]["image"] for r in opts.get("runners", [])
                    },
                    "preview_figures": prev.get("figures"),
                    "captured_message_content_type": type(msg_content).__name__,
                    "has_image_url_part": isinstance(msg_content, list),
                }
    finally:
        server.shutdown()
        server.server_close()

    print(json.dumps(report, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
