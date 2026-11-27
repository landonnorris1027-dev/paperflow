"""W5 lock and history contracts against the C1 fixture."""

from __future__ import annotations

import json
import sqlite3
from contextlib import closing
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from paperflow.api.app import create_app
from paperflow.core.db import database_path
from paperflow.engines import assets as asset_engine
from paperflow.engines.assets import manifest_digest, register_results_manifest
from paperflow.engines.verifier import emit_evidence_card
from test_c1 import STAT_METHOD, artifact_card, prepare

BASE = "/api/assets"
REGISTER = BASE + "/register"
DETAIL = BASE + "/tbl_threshold_metrics"


def _client(root: Path) -> TestClient:
    return TestClient(create_app(root), base_url="http://127.0.0.1:8765")


def _lock_rows(root: Path) -> list[tuple[str, str, str]]:
    with closing(sqlite3.connect(database_path(root))) as db:
        return db.execute(
            "SELECT key, value, updated_at FROM system_meta "
            "WHERE key LIKE 'results_manifest_%' ORDER BY key"
        ).fetchall()


def test_asset_registration_queries_drift_and_card_history(tmp_path: Path) -> None:
    root = tmp_path / "W5 中文 工作区"
    prepare(root, lock=False)
    path = root / "artifacts/results_manifest.json"
    source_path = root / "artifacts/threshold_summary.csv"
    asset_source = source_path.read_bytes()
    before = path.read_bytes()
    with _client(root) as client:
        unlocked = client.get(BASE)
        assert unlocked.status_code == 409
        assert unlocked.json()["error_code"] == "ERR_MANIFEST_NOT_LOCKED"
        first = client.post(REGISTER, json={})
        assert first.status_code == 200, first.text
        original = first.json()
        assert original["already_locked"] is False
        assert (original["asset_count"], original["metric_count"]) == (1, 4)
        lock_rows = _lock_rows(root)
        again = client.post(REGISTER, json={}).json()
        assert again["already_locked"] is True
        assert again["manifest_sha256"] == original["manifest_sha256"]
        assert _lock_rows(root) == lock_rows

        by_id = client.get(DETAIL).json()["asset"]
        by_query = client.get(BASE, params={"query": "monthly composite temperature"}).json()
        assert by_query["assets"] == [by_id]
        assert by_query["manifest_path"] == "artifacts/results_manifest.json"
        assert by_query["manifest_version"] == 1
        assert by_id["metrics"][0]["value"] == 0.68
        assert client.get(BASE + "/missing").json()["error_code"] == "ERR_ASSET_NOT_FOUND"
        assert path.read_bytes() == before

        signed = emit_evidence_card(root, artifact_card(root))
        assert signed.ok and signed.artifact_ref is not None
        with closing(sqlite3.connect(database_path(root))) as db:
            statement = "SELECT * FROM evidence_cards WHERE card_id = ?"
            card_id = (str(signed.card_id),)
            stored = db.execute(statement, card_id).fetchone()
            assert stored is not None
            history = db.execute(
                "SELECT artifact_ref_json FROM evidence_cards WHERE card_id = ?", card_id
            ).fetchone()[0]
            changed = path.read_text(encoding="utf-8").replace('"value": 0.68', '"value": 0.69')
            path.write_text(changed, encoding="utf-8")
            new_bytes = path.read_bytes()
            digest = manifest_digest(changed)

            for response in (client.get(BASE), client.get(DETAIL), client.post(REGISTER, json={})):
                assert response.status_code == 409
                fault = response.json()
                assert fault["error_code"] == "ERR_MANIFEST_CHANGED"
                assert fault["details"]["locked_sha256"] == original["manifest_sha256"]
                assert fault["details"]["current_sha256"] == digest
            for payload in ({"force": True}, {"force": True, "confirm": "relock"}):
                denied = client.post(REGISTER, json=payload)
                assert denied.status_code == 400
                assert denied.json()["error_code"] == "ERR_MANIFEST_CONFIRMATION_REQUIRED"
            wrong_type = client.post(REGISTER, json={"force": "true", "confirm": "RELOCK"})
            assert wrong_type.status_code == 422
            approval = {"force": True, "confirm": "RELOCK"}
            stale = client.post(
                REGISTER, json={**approval, "expected_manifest_sha256": original["manifest_sha256"]}
            )
            assert stale.status_code == 409
            assert _lock_rows(root) == lock_rows

            relock = client.post(REGISTER, json={**approval, "expected_manifest_sha256": digest})
            assert relock.status_code == 200
            assert relock.json()["relocked"] is True
            assert relock.json()["manifest_sha256"] == digest
            assert client.get(DETAIL).json()["asset"]["metrics"][0]["value"] == 0.69
            assert db.execute(statement, card_id).fetchone() == stored
            historical_fact = json.loads(history)
            assert historical_fact["manifest_value"] == 0.68
            assert historical_fact["manifest_unit"] == "dimensionless"
            assert historical_fact["manifest_stat_method"] == STAT_METHOD
        assert path.read_bytes() == new_bytes
        assert source_path.read_bytes() == asset_source


def test_asset_registration_keeps_binding_and_an_existing_alternate_path(tmp_path: Path) -> None:
    root = tmp_path / "W5 中文 既有清单"
    prepare(root, lock=False)
    original = root / "artifacts/results_manifest.json"
    alternate = original.with_name("alternate.json")
    alternate.write_bytes(original.read_bytes())
    lock = register_results_manifest(root, alternate)
    with _client(root) as client:
        assert client.post(
            REGISTER, json={"force": True, "confirm": "RELOCK"},
            headers={"Origin": "http://127.0.0.1:9999"},
        ).status_code == 403
        assert client.post(REGISTER, json={"workspace": str(tmp_path)}).status_code == 422
        assert client.post(REGISTER, json={}).json()["already_locked"] is True
        changed = alternate.read_text(encoding="utf-8").replace('"value": 0.68', '"value": 0.69')
        alternate.write_text(changed, encoding="utf-8")
        refused = client.post(REGISTER, json={"confirm": "RELOCK"})
        assert refused.status_code == 409
        assert refused.json()["details"]["locked_sha256"] == lock.manifest_sha256
        approved = client.post(REGISTER, json={"force": True, "confirm": "RELOCK"})
        assert approved.status_code == 200
        assert approved.json()["manifest_path"] == "artifacts/alternate.json"
        assert client.get(DETAIL).json()["asset"]["metrics"][0]["value"] == 0.69
        assert b'"value": 0.68' in original.read_bytes()


def test_relock_rolls_back_if_reviewed_manifest_changes_during_write(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    root = tmp_path / "W5 中文 过期摘要"
    prepare(root)
    manifest = root / "artifacts/results_manifest.json"
    reviewed = manifest.read_text(encoding="utf-8").replace('"value": 0.68', '"value": 0.69')
    later = reviewed.replace('"value": 0.69', '"value": 0.70')
    manifest.write_text(reviewed, encoding="utf-8")
    before = _lock_rows(root)
    write_meta = asset_engine._write_lock_meta

    def edit_during_write(connection: sqlite3.Connection, **kwargs: Any) -> None:
        write_meta(connection, **kwargs)
        manifest.write_text(later, encoding="utf-8")

    monkeypatch.setattr(asset_engine, "_write_lock_meta", edit_during_write)
    with _client(root) as client:
        response = client.post(REGISTER, json={
            "force": True,
            "confirm": "RELOCK",
            "expected_manifest_sha256": manifest_digest(reviewed),
        })
    assert response.status_code == 409
    assert response.json()["error_code"] == "ERR_MANIFEST_CHANGED"
    assert response.json()["details"]["current_sha256"] == manifest_digest(later)
    assert _lock_rows(root) == before
