"""Milestone 5 tests for zero-dep Demo bootstrap, doctor scopes, CLI demo, and Papilot route."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

from fastapi.testclient import TestClient

from paperflow.api.app import create_app
from paperflow.core.doctor import run_doctor
from paperflow.demo import bootstrap_demo_workspace


def test_demo_bootstrap_fast_zero_external_deps_and_isolated_force(
    tmp_path: Path, monkeypatch: Any
) -> None:
    # Simulate clean machine without TeX / Pandoc / Papilot / Git in PATH for core demo bootstrap
    monkeypatch.setenv("PATH", "")

    empty_dir = tmp_path / "empty_demo"
    empty_dir.mkdir()

    t0 = time.monotonic()
    res = bootstrap_demo_workspace(empty_dir)
    elapsed = time.monotonic() - t0
    assert elapsed < 10.0
    assert res.isolated_subdir is False
    assert (empty_dir / "manuscript" / "paper.md").is_file()
    assert (empty_dir / ".paperflow" / "demo_meta.json").is_file()

    client = TestClient(create_app(workspace=empty_dir), base_url="http://127.0.0.1")
    health = client.get("/api/health")
    assert health.status_code == 200
    h_json = health.json()
    assert h_json["mode"] == "demo"
    assert isinstance(h_json["capabilities"], dict)
    assert "word_export" in h_json["capabilities"]
    assert "latex_migrate" in h_json["capabilities"]

    # Document, audit annotations, user comments, PDF page image, figures, metrics, rebuttal
    doc_resp = client.get("/api/document")
    assert doc_resp.status_code == 200
    assert "vaswani2023" in doc_resp.json()["content"]

    ann_resp = client.get("/api/annotations")
    assert ann_resp.status_code == 200
    assert len(ann_resp.json()["annotations"]) >= 1

    audit_resp = client.get("/api/audit/annotations")
    assert audit_resp.status_code == 200
    statuses = {item["status"] for item in audit_resp.json()["annotations"]}
    assert {"verified", "mismatch", "risk"}.issubset(statuses)

    img_resp = client.get("/api/refs/vaswani2023/pages/1/image")
    assert img_resp.status_code == 200
    assert img_resp.headers["content-type"] == "image/png"

    fig_resp = client.get("/api/figures")
    assert fig_resp.status_code == 200
    assert len(fig_resp.json()["figures"]) == 2

    met_resp = client.get("/api/metrics/tables")
    assert met_resp.status_code == 200
    assert len(met_resp.json()["tables"]) >= 1

    reb_resp = client.get("/api/rebuttal/rounds")
    assert reb_resp.status_code == 200
    assert len(reb_resp.json()["rounds"]) == 1

    # Doctor scopes: core passes even without optional tools
    core_doc = client.get("/api/doctor", params={"scope": "core"})
    assert core_doc.status_code == 200
    assert core_doc.json()["tools"] == []
    assert core_doc.json()["passed"] is True

    opt_doc = client.get("/api/doctor", params={"scope": "optional"})
    assert opt_doc.status_code == 200
    assert opt_doc.json()["checks"] == []
    assert any(t["name"] == "latexmk" for t in opt_doc.json()["tools"])


def test_demo_bootstrap_non_empty_guard_and_force_isolation(tmp_path: Path) -> None:
    user_ws = tmp_path / "user_paper"
    (user_ws / "manuscript").mkdir(parents=True)
    user_file = user_ws / "manuscript" / "paper.md"
    user_file.write_text("# My Real Paper\n\nDo not overwrite!\n", encoding="utf-8")

    client = TestClient(create_app(workspace=user_ws), base_url="http://127.0.0.1")
    conflict = client.post(
        "/api/demo/bootstrap",
        json={"force": False},
        headers={"Origin": "http://127.0.0.1"},
    )
    assert conflict.status_code == 409
    assert conflict.json()["error_code"] == "ERR_DEMO_WORKSPACE_NOT_EMPTY"
    assert "Do not overwrite!" in user_file.read_text(encoding="utf-8")

    forced = client.post(
        "/api/demo/bootstrap",
        json={"force": True},
        headers={"Origin": "http://127.0.0.1"},
    )
    assert forced.status_code == 200
    payload = forced.json()
    assert payload["isolated_subdir"] is True
    demo_ws = Path(payload["workspace"])
    assert demo_ws.parent == user_ws
    assert (demo_ws / "manuscript" / "paper.md").is_file()
    # Original user manuscript completely untouched
    assert user_file.read_text(encoding="utf-8") == "# My Real Paper\n\nDo not overwrite!\n"


def test_papilot_open_missing_returns_structured_422(tmp_path: Path, monkeypatch: Any) -> None:
    ws = tmp_path / "ws"
    ws.mkdir()
    monkeypatch.setattr("paperflow.core.papilot_session._launcher", lambda *_a, **_kw: (None, None))
    monkeypatch.setattr("paperflow.api.app.find_papilot_launcher", lambda *_a, **_kw: (None, None))

    # Even if migration ID is unknown or Papilot is absent, validate missing Papilot / report
    client = TestClient(create_app(workspace=ws), base_url="http://127.0.0.1")
    resp = client.post(
        "/api/papilot/open",
        json={"migration_id": "11111111-1111-4111-8111-111111111111"},
        headers={"Origin": "http://127.0.0.1"},
    )
    assert resp.status_code == 422
    assert resp.json()["error_code"] in {"ERR_PAPILOT_OPEN_FAILED", "ERR_PAPILOT_NOT_INSTALLED"}

    rep = run_doctor(ws, scope="optional")
    assert any(t.name == "latexmk" for t in rep.tools)


def test_cli_pf_demo_no_serve(tmp_path: Path) -> None:
    target = tmp_path / "cli_demo"
    target.mkdir()
    env = dict(os.environ)
    env["PYTHONPATH"] = str(Path(__file__).resolve().parents[1] / "src")
    proc = subprocess.run(
        [
            sys.executable,
            "-m",
            "paperflow",
            "demo",
            "--workspace",
            str(target),
            "--no-serve",
            "--json",
        ],
        capture_output=True,
        text=True,
        encoding="utf-8",
        env=env,
        timeout=30,
        check=False,
    )
    assert proc.returncode == 0, proc.stderr + proc.stdout
    data = json.loads(proc.stdout)
    assert data["ok"] is True
    assert data["mode"] == "demo"
    assert Path(data["workspace"]) == target.resolve()
