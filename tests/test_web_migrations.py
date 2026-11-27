"""W9 routes, report persistence, and non-blocking job polling."""

from __future__ import annotations

import shutil
import threading
import time
from pathlib import Path
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient

from paperflow.api.app import create_app
from paperflow.core.db import init_workspace
from paperflow.engines import migrator

F1 = Path(__file__).parent / "fixtures" / "f1"
URL = "/api/migrations"


@pytest.fixture
def paper(workspace: Path) -> Path:
    init_workspace(workspace)
    shutil.copytree(F1 / "workspace", workspace, dirs_exist_ok=True)
    templates = workspace / "templates"
    templates.mkdir()
    shutil.copyfile(F1 / "elsarticle-pandoc.tex", templates / "test.tex")
    return workspace


def client_for(paper: Path) -> TestClient:
    return TestClient(create_app(paper), base_url="http://127.0.0.1:8765")


def wait_for_job(client: TestClient, job_id: str) -> dict:
    deadline = time.monotonic() + 40
    while time.monotonic() < deadline:
        job = client.get(f"/api/jobs/{job_id}").json()["job"]
        if job["status"] in {"succeeded", "failed"}:
            return job
        time.sleep(0.05)
    pytest.fail(f"Job {job_id} did not finish")


def test_migration_rejects_unapproved_options(paper: Path) -> None:
    payload = {"branch": "submission/w9", "template": "test.tex"}
    with client_for(paper) as client:
        assert client.get(f"{URL}/options").json() == {
            "ok": True, "templates": ["test.tex"], "papilot_source_bound": False,
            "force_confirmation": "FORCE", "last_job": None,
        }
        for override in ({"force": True}, {"force": True, "confirm": "force"}):
            response = client.post(URL, json=payload | override)
            assert response.status_code == 400
            assert response.json()["error_code"] == "ERR_MIGRATION_CONFIRMATION_REQUIRED"
        for extra in ("papilot_source", "workspace", "draft", "submission_dir", "document_class"):
            assert client.post(URL, json=payload | {extra: "unexpected"}).status_code == 422
        assert client.get(f"{URL}/options").json()["last_job"] is None
        for template in ("missing.tex", "../templates/test.tex", str(paper / "templates/test.tex")):
            response = client.post(URL, json=payload | {"template": template})
            assert response.status_code == 202
            job = wait_for_job(client, response.json()["job"]["job_id"])
            assert job["status"] == "failed"
            assert job["error"]["error_code"] == "ERR_MIGRATION_TEMPLATE"
        assert client.get(URL).json()["migrations"] == []
        assert client.get(f"{URL}/{uuid4()}").status_code == 404
        assert client.get(f"{URL}/not-a-uuid").status_code == 422
    assert not (paper / ".git").exists()


def test_migration_failure_reports_line_and_allows_reads(
    paper: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    draft = paper / "draft_md" / "draft.md"
    with draft.open("ab") as stream:
        stream.write(b"\nUnresolved figure \\ref{fig:independent_missing}.\n")
    before = draft.read_bytes()
    compiling = threading.Event()
    release = threading.Event()
    compile_latex = migrator._compile_latex

    def pause_compile(*args, **kwargs):
        compiling.set()
        assert release.wait(10)
        return compile_latex(*args, **kwargs)

    monkeypatch.setattr(migrator, "_compile_latex", pause_compile)
    payload = {
        "branch": "submission/w9", "template": "test.tex", "force": True, "confirm": "FORCE",
    }
    with client_for(paper) as client:
        response = client.post(URL, json=payload)
        assert response.status_code == 202
        job_id = response.json()["job"]["job_id"]
        try:
            assert compiling.wait(10)
            running = client.get(f"/api/jobs/{job_id}").json()["job"]
            assert running["status"] == "running"
            assert any("compiling main.tex" in line for line in running["logs"])
            assert client.get("/api/workspace").json()["ok"]
            assert client.get("/submission").status_code == 200
            conflict = client.post(URL, json=payload)
            assert conflict.status_code == 409
            assert conflict.json()["details"]["job_id"] == job_id
        finally:
            release.set()
        job = wait_for_job(client, job_id)
        assert job["status"] == "failed"
        report = job["error"]["details"]["report"]
        report_id = report["migration_id"]
        assert report["markdown_source_of_truth"]
        assert not report["latex_source_of_truth"]
        assert report["handoff_commit"] is None
        issue, = report["compile"]["undefined_references"]
        assert issue["key"] == "fig:independent_missing"
        assert issue["file"].endswith("main.tex") and issue["line"] > 0
        assert client.get(URL).json()["migrations"][0]["migration_id"] == report_id
    assert draft.read_bytes() == before
    with client_for(paper) as restarted:
        assert restarted.get(f"/api/jobs/{job_id}").status_code == 404
        assert restarted.get(f"{URL}/{report_id}").json()["report"] == report
