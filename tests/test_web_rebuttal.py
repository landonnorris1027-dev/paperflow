"""HTTP API and integration tests for R4 Web rebuttal workbench routes."""

from __future__ import annotations

import hashlib
import threading
import time
from pathlib import Path
from typing import Any
from uuid import uuid4

import pytest

from paperflow.core.db import init_workspace
from test_migrator import git
from test_rebuttal_locations import RebuttalCli, _prepare_r3_repo, requires_tools
from test_web_migrations import client_for, wait_for_job

_HEADERS = {"Content-Type": "application/json"}


def _sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def test_rebuttal_web_validation_conflicts_and_restart(tmp_path: Path) -> None:
    """Fast API tests covering round/item CRUD, 409/415/403/404, and restart persistence."""

    ws = tmp_path / "中文 工作区"
    ws.mkdir()

    # Uninitialized workspace fails explicitly with ERR_REBUTTAL_WORKSPACE (422).
    with client_for(ws) as uninit_client:
        assert uninit_client.get("/api/rebuttal/rounds").status_code == 422
        assert (
            uninit_client.get("/api/rebuttal/rounds").json()["error_code"]
            == "ERR_REBUTTAL_WORKSPACE"
        )

    init_workspace(ws)

    with client_for(ws) as client:
        # 0. SPA /rebuttal route serves index.html with CSP when built.
        spa = client.get("/rebuttal")
        assert spa.status_code == 200
        assert "text/html" in spa.headers["content-type"]
        assert "default-src 'none'" in spa.headers["content-security-policy"]

        # 1. Options & empty rounds.
        opt = client.get("/api/rebuttal/options")
        assert opt.status_code == 200
        assert opt.json()["ok"] is True
        assert opt.json()["migrations"] == []
        assert client.get("/api/rebuttal/rounds").json()["rounds"] == []

        # 2. Cross-origin guard & content-type guard.
        bad_origin = client.post(
            "/api/rebuttal/rounds",
            headers={**_HEADERS, "Origin": "https://evil.example"},
            json={"display_name": "R1"},
        )
        assert bad_origin.status_code == 403

        bad_ct = client.post(
            "/api/rebuttal/rounds",
            headers={"Content-Type": "text/plain"},
            content='{"display_name":"R1"}',
        )
        assert bad_ct.status_code == 415
        assert bad_ct.json()["error_code"] == "ERR_REBUTTAL_CONTENT_TYPE"

        # 3. Create round & validation on unknown field.
        bad_extra = client.post(
            "/api/rebuttal/rounds",
            headers=_HEADERS,
            json={"display_name": "Major Revision", "unknown": 1},
        )
        assert bad_extra.status_code == 422

        created_round = client.post(
            "/api/rebuttal/rounds",
            headers=_HEADERS,
            json={"display_name": "Major Revision"},
        )
        assert created_round.status_code == 200
        round_id = created_round.json()["round"]["round_id"]

        # 4. Add items & test duplicate order 409 conflict.
        item1_resp = client.post(
            f"/api/rebuttal/rounds/{round_id}/items",
            headers=_HEADERS,
            json={
                "reviewer": "Reviewer 1",
                "order": 1,
                "comment": "Please clarify equation (1).",
                "reply": "Initial draft reply.",
                "treatment": "explain_only",
                "anchors": [],
            },
        )
        assert item1_resp.status_code == 200
        item1 = item1_resp.json()["item"]
        assert item1["version"] == 1

        dup_order = client.post(
            f"/api/rebuttal/rounds/{round_id}/items",
            headers=_HEADERS,
            json={
                "reviewer": "Reviewer 1",
                "order": 1,
                "comment": "Duplicate order.",
                "treatment": "explain_only",
                "anchors": [],
            },
        )
        assert dup_order.status_code == 409
        assert dup_order.json()["error_code"] == "ERR_REBUTTAL_DUPLICATE_ORDER"

        # 5. Concurrent update (409 ERR_REBUTTAL_VERSION_CONFLICT + current_version).
        upd_ok = client.patch(
            f"/api/rebuttal/items/{item1['item_id']}",
            headers=_HEADERS,
            json={"expected_version": 1, "reply": "Updated by tab A.", "status": "drafting"},
        )
        assert upd_ok.status_code == 200
        assert upd_ok.json()["item"]["version"] == 2

        upd_conflict = client.patch(
            f"/api/rebuttal/items/{item1['item_id']}",
            headers=_HEADERS,
            json={"expected_version": 1, "reply": "Stale edit by tab B."},
        )
        assert upd_conflict.status_code == 409
        conflict_body = upd_conflict.json()
        assert conflict_body["error_code"] == "ERR_REBUTTAL_VERSION_CONFLICT"
        assert conflict_body["details"]["current_version"] == 2

        # History endpoint stays chronological and untouched.
        hist_resp = client.get(f"/api/rebuttal/items/{item1['item_id']}/history")
        assert hist_resp.status_code == 200
        assert [h["version"] for h in hist_resp.json()["history"]] == [1, 2]

        # 6. 404 envelopes for missing resources.
        missing_uuid = str(uuid4())
        assert client.get(f"/api/rebuttal/items/{missing_uuid}").status_code == 404
        assert client.get(f"/api/rebuttal/runs/{missing_uuid}").status_code == 404
        assert client.get(f"/api/rebuttal/exports/{missing_uuid}").status_code == 404
        assert client.get(f"/api/rebuttal/runs/{missing_uuid}/logs?path=../secret").status_code in {
            404,
            422,
        }

    # 7. Simulated server restart: persisted state survives.
    with client_for(ws) as restarted:
        rounds_after = restarted.get("/api/rebuttal/rounds")
        assert rounds_after.status_code == 200
        assert len(rounds_after.json()["rounds"]) == 1
        item_after = restarted.get(f"/api/rebuttal/items/{item1['item_id']}")
        assert item_after.status_code == 200
        assert item_after.json()["item"]["version"] == 2
        assert item_after.json()["item"]["reply"] == "Updated by tab A."


def test_rebuttal_busy_job_conflict_returns_409(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Submitting a second diff while one is running for the same round returns 409."""

    ws = tmp_path / "busy-ws"
    init_workspace(ws)
    started = threading.Event()
    release = threading.Event()

    def slow_build_diff(*args: Any, **kwargs: Any) -> Any:
        started.set()
        release.wait(timeout=5.0)
        raise RuntimeError("cancelled")

    from paperflow.engines import rebuttal as rebuttal_engine

    monkeypatch.setattr(rebuttal_engine, "build_diff", slow_build_diff)

    with client_for(ws) as client:
        round_id = client.post(
            "/api/rebuttal/rounds",
            headers=_HEADERS,
            json={"display_name": "Busy Round"},
        ).json()["round"]["round_id"]

        body = {
            "migration_id": str(uuid4()),
            "base_ref": "HEAD~1",
            "revised_ref": "HEAD",
        }
        first = client.post(f"/api/rebuttal/rounds/{round_id}/diff", headers=_HEADERS, json=body)
        assert first.status_code == 202
        assert started.wait(timeout=3.0)
        other = client.post(
            "/api/rebuttal/rounds", headers=_HEADERS, json={"display_name": "Other round"}
        ).json()["round"]["round_id"]
        assert client.get(f"/api/rebuttal/rounds/{other}/runs").json()["last_diff_job"] is None

        second = client.post(f"/api/rebuttal/rounds/{round_id}/diff", headers=_HEADERS, json=body)
        assert second.status_code == 409
        assert second.json()["error_code"] == "ERR_REBUTTAL_DIFF_BUSY"
        release.set()
        time.sleep(0.1)


@requires_tools
def test_rebuttal_web_e2e_cli_parity_and_restart(tmp_path: Path) -> None:
    """Real Git + LaTeX E2E flow via FastAPI matching CLI outputs, retry, and restart."""

    ws = tmp_path / "中文 工作区"
    versions = _prepare_r3_repo(ws)

    # Create a real broken commit so we exercise build failure + log viewing + retry.
    sub_dir = ws / versions["submission_dir"]
    methods_path = sub_dir / "sections" / "methods.tex"
    broken_tex = (
        "\\section{Methods}\n"
        "Broken command for R4 test: \\definitelyUndefinedMacroForRFour.\n"
    )
    methods_path.write_text(broken_tex, encoding="utf-8")
    git(ws, "add", "--", versions["submission_dir"])
    git(ws, "commit", "-m", "R4 broken latex commit")
    broken_sha = git(ws, "rev-parse", "HEAD")

    target_quote = (
        "The coastal threshold calibrates seasonal runoff across all monitored basins "
        "and remains stable under extended multi-year validation windows."
    )
    repeated_quote = "The repeated calibration phrase"

    with client_for(ws) as client:
        # 1. Options show R3/F1 migration handoff.
        opts = client.get("/api/rebuttal/options")
        assert opts.status_code == 200
        migs = opts.json()["migrations"]
        assert any(m["migration_id"] == versions["migration"] for m in migs)

        # 2. Create round & items (unique + ambiguous anchors, plus explain_only).
        round_resp = client.post(
            "/api/rebuttal/rounds",
            headers=_HEADERS,
            json={"display_name": "R4 E2E 批次"},
        )
        assert round_resp.status_code == 200
        round_id = round_resp.json()["round"]["round_id"]

        item_a = client.post(
            f"/api/rebuttal/rounds/{round_id}/items",
            headers=_HEADERS,
            json={
                "reviewer": "Reviewer 1",
                "order": 1,
                "comment": "Clarify coastal threshold and disambiguate shared sentence.",
                "reply": "We updated the Methods section and resolved ambiguity.",
                "treatment": "manuscript_change",
                "anchors": [
                    {
                        "tex_path": "sections/methods.tex",
                        "source_quote": target_quote,
                        "source_line_hint": 5,
                    },
                    {
                        "tex_path": "sections/methods.tex",
                        "source_quote": repeated_quote,
                    },
                ],
            },
        ).json()["item"]

        item_b = client.post(
            f"/api/rebuttal/rounds/{round_id}/items",
            headers=_HEADERS,
            json={
                "reviewer": "Reviewer 2",
                "order": 1,
                "comment": "Explain lake exclusions.",
                "reply": "Scope is coastal catchments only.",
                "treatment": "explain_only",
                "anchors": [],
            },
        ).json()["item"]

        # 3. Failed build -> verify failure reason & compile log readable via HTTP.
        failed_diff = client.post(
            f"/api/rebuttal/rounds/{round_id}/diff",
            headers=_HEADERS,
            json={
                "migration_id": versions["migration"],
                "base_ref": versions["base"],
                "revised_ref": broken_sha,
            },
        )
        assert failed_diff.status_code == 202
        failed_job = wait_for_job(client, failed_diff.json()["job"]["job_id"])
        assert failed_job["status"] == "failed"
        failed_run = failed_job["error"]["details"]["run"]
        assert failed_run["status"] == "failed"
        assert failed_run["failure"]["stage"] is not None

        runs_list = client.get(f"/api/rebuttal/rounds/{round_id}/runs").json()["runs"]
        assert any(
            r["run_id"] == failed_run["run_id"] and r["status"] == "failed" for r in runs_list
        )

        log_path = failed_run["compiles"]["revised"]["log_path"]
        log_resp = client.get(
            f"/api/rebuttal/runs/{failed_run['run_id']}/logs",
            params={"path": log_path},
        )
        assert log_resp.status_code == 200
        assert "Undefined control sequence" in log_resp.json()["content"]

        # 4. Retry diff build with valid revised commit (base -> inserted).
        ok_diff = client.post(
            f"/api/rebuttal/rounds/{round_id}/diff",
            headers=_HEADERS,
            json={
                "migration_id": versions["migration"],
                "base_ref": versions["base"],
                "revised_ref": versions["inserted"],
            },
        )
        assert ok_diff.status_code == 202
        ok_job = wait_for_job(client, ok_diff.json()["job"]["job_id"])
        assert ok_job["status"] == "succeeded", ok_job
        run_inserted = ok_job["result"]["run"]
        run_inserted_id = run_inserted["run_id"]

        # Download revised_pdf via Web API & verify hash matches recorded artifact.
        pdf_download = client.get(f"/api/rebuttal/runs/{run_inserted_id}/artifacts/revised_pdf")
        assert pdf_download.status_code == 200
        assert pdf_download.headers["content-type"].startswith("application/pdf")
        expected_pdf_sha = run_inserted["artifacts"]["revised_pdf"]["sha256"]
        assert _sha256_bytes(pdf_download.content) == expected_pdf_sha

        # Path traversal rejection on logs.
        assert (
            client.get(
                f"/api/rebuttal/runs/{run_inserted_id}/logs",
                params={"path": "../../etc/passwd"},
            ).status_code
            in {404, 422}
        )

        # 5. Refresh locations on run_inserted & verify current locations.
        ref_resp = client.post(
            f"/api/rebuttal/rounds/{round_id}/locations/refresh",
            headers=_HEADERS,
            json={"run_id": run_inserted_id, "force": False},
        )
        assert ref_resp.status_code == 202
        ref_job = wait_for_job(client, ref_resp.json()["job"]["job_id"])
        assert ref_job["status"] == "succeeded", ref_job

        locs_1 = client.get(
            f"/api/rebuttal/rounds/{round_id}/locations",
            params={"run_id": run_inserted_id, "include_stale": "true"},
        ).json()["locations"]
        assert len(locs_1) == 2
        assert all(v["is_current"] is True for v in locs_1)
        by_anchor = {v["location"]["anchor_id"]: v for v in locs_1}
        anchor_target_id = item_a["anchors"][0]["anchor_id"]
        anchor_shared_id = item_a["anchors"][1]["anchor_id"]
        assert by_anchor[anchor_target_id]["location"]["status"] == "verified_line"
        assert by_anchor[anchor_shared_id]["location"]["status"] == "ambiguous"

        # 6a. Manual confirmation selecting candidate 1 on ambiguous anchor in run_inserted.
        candidate = by_anchor[anchor_shared_id]["location"]["candidates"][0]
        confirmed_ins = client.post(
            f"/api/rebuttal/rounds/{round_id}/locations/confirm",
            headers=_HEADERS,
            json={
                "anchor_id": anchor_shared_id,
                "run_id": run_inserted_id,
                "candidate_index": candidate["candidate_index"],
                "note": "Web manual confirm candidate",
            },
        )
        assert confirmed_ins.status_code == 200, confirmed_ins.json()
        assert confirmed_ins.json()["location"]["location"]["status"] == "verified_line"
        assert confirmed_ins.json()["location"]["location"]["source"] == "manual"
        after_confirm = client.get(
            f"/api/rebuttal/rounds/{round_id}/locations",
            params={"run_id": run_inserted_id, "include_stale": "true"},
        ).json()["locations"]
        assert sum(view["is_current"] for view in after_confirm) == 2
        assert any("location_superseded" in view["stale_reasons"] for view in after_confirm)

        # Build a second valid diff (inserted -> deleted) and inspect stale vs current locations!
        diff_del = client.post(
            f"/api/rebuttal/rounds/{round_id}/diff",
            headers=_HEADERS,
            json={
                "migration_id": versions["migration"],
                "base_ref": versions["inserted"],
                "revised_ref": versions["deleted"],
            },
        )
        run_deleted_id = wait_for_job(client, diff_del.json()["job"]["job_id"])["result"]["run"][
            "run_id"
        ]
        ref_del = client.post(
            f"/api/rebuttal/rounds/{round_id}/locations/refresh",
            headers=_HEADERS,
            json={"run_id": run_deleted_id, "force": False},
        )
        assert wait_for_job(client, ref_del.json()["job"]["job_id"])["status"] == "succeeded"

        locs_2 = client.get(
            f"/api/rebuttal/rounds/{round_id}/locations",
            params={"run_id": run_deleted_id, "include_stale": "true"},
        ).json()["locations"]
        current_locs = [v for v in locs_2 if v["is_current"]]
        stale_locs = [v for v in locs_2 if not v["is_current"]]
        assert len(current_locs) == 2
        assert len(stale_locs) >= 2
        assert all(v["location"]["run_id"] == run_deleted_id for v in current_locs)
        assert all(v["location"]["run_id"] == run_inserted_id for v in stale_locs)

        # 6b. Manually resolve the unresolved anchor on run_deleted using explicit coordinates.
        cur_shared = next(v for v in current_locs if v["location"]["anchor_id"] == anchor_shared_id)
        assert cur_shared["location"]["status"] == "unresolved"
        confirmed = client.post(
            f"/api/rebuttal/rounds/{round_id}/locations/confirm",
            headers=_HEADERS,
            json={
                "anchor_id": anchor_shared_id,
                "run_id": run_deleted_id,
                "pdf_page_start": 1,
                "pdf_page_end": 1,
                "printed_line_start": 1,
                "printed_line_end": 1,
                "note": "Web manual confirm deleted excerpt reference",
            },
        )
        assert confirmed.status_code == 200, confirmed.json()
        assert confirmed.json()["location"]["location"]["status"] == "verified_line"
        assert confirmed.json()["location"]["location"]["source"] == "manual"

        # 7. Blocked final export surfaces specific item blockers; draft export succeeds.
        blocked_final = client.post(
            f"/api/rebuttal/rounds/{round_id}/exports",
            headers=_HEADERS,
            json={"mode": "final", "run_id": run_deleted_id},
        )
        assert blocked_final.status_code == 422
        assert blocked_final.json()["error_code"] == "ERR_REBUTTAL_EXPORT_BLOCKED"
        assert len(blocked_final.json()["details"]["blockers"]) >= 1

        draft_export = client.post(
            f"/api/rebuttal/rounds/{round_id}/exports",
            headers=_HEADERS,
            json={"mode": "draft", "run_id": run_deleted_id},
        )
        assert draft_export.status_code == 200
        assert draft_export.json()["export"]["mode"] == "draft"

        # Complete both items then export final.
        for it in (item_a, item_b):
            res_patch = client.patch(
                f"/api/rebuttal/items/{it['item_id']}",
                headers=_HEADERS,
                json={"expected_version": it["version"], "status": "completed"},
            )
            assert res_patch.status_code == 200

        final_export_resp = client.post(
            f"/api/rebuttal/rounds/{round_id}/exports",
            headers=_HEADERS,
            json={"mode": "final", "run_id": run_deleted_id},
        )
        assert final_export_resp.status_code == 200, final_export_resp.json()
        final_export = final_export_resp.json()["export"]
        export_id = final_export["export_id"]

        dl_md = client.get(f"/api/rebuttal/exports/{export_id}/download")
        assert dl_md.status_code == 200
        assert "Reviewer 1" in dl_md.content.decode("utf-8")

        # Compare Web final export markdown & metadata parity with CLI export on same run!
        assert _sha256_bytes(dl_md.content) == final_export["markdown_sha256"]
        assert (ws / final_export["output_path"]).read_bytes() == dl_md.content

        cli = RebuttalCli(ws)
        cli_export = cli.ok(
            "letter", "export", "--round", round_id, "--mode", "final", "--run", run_deleted_id
        )["export"]
        assert final_export["items"] == cli_export["items"]
        assert final_export["revised_pdf_sha256"] == cli_export["revised_pdf_sha256"]
        assert (ws / cli_export["output_path"]).read_bytes() == cli_export["markdown"].encode(
            "utf-8"
        )

        def _strip_export_header(md: str) -> list[str]:
            return [
                line
                for line in md.splitlines()
                if not line.startswith(("- **Export ID:**", "- **Exported At:**"))
            ]

        assert _strip_export_header(dl_md.content.decode("utf-8")) == _strip_export_header(
            cli_export["markdown"]
        )

        # Compare Web diff PDF & CLI diff show artifact.
        cli_run = cli.ok("diff", "show", run_deleted_id)["run"]
        web_del_pdf = client.get(
            f"/api/rebuttal/runs/{run_deleted_id}/artifacts/revised_pdf"
        ).content
        assert _sha256_bytes(web_del_pdf) == cli_run["artifacts"]["revised_pdf"]["sha256"]

    # 8. Server restart: persisted runs/locations/exports stay readable; jobs 404.
    with client_for(ws) as restarted:
        assert restarted.get(f"/api/jobs/{ok_job['job_id']}").status_code == 404
        assert restarted.get(f"/api/rebuttal/runs/{run_deleted_id}").status_code == 200
        assert (
            restarted.get(
                f"/api/rebuttal/rounds/{round_id}/locations",
                params={"run_id": run_deleted_id, "include_stale": "true"},
            ).status_code
            == 200
        )
        assert restarted.get(f"/api/rebuttal/exports/{export_id}/download").content == dl_md.content
