"""Read-only W6 contracts over real B4 and C1 records."""

from __future__ import annotations

import json
import shutil
import sqlite3
from contextlib import closing
from pathlib import Path

from fastapi.testclient import TestClient

from paperflow.api.app import create_app
from paperflow.core.db import database_path, load_sqlite_vec
from paperflow.engines.assets import register_results_manifest
from paperflow.engines.audit import finalize_slot_audit, read_slot_audits
from paperflow.engines.outline import load_outline, read_slot_body, write_outline_baseline
from paperflow.engines.verifier import emit_evidence_card
from test_b4 import literature_card, prepare, synthesis_card
from test_c1 import C1_FIXTURE, artifact_card

SLOT = "discussion_1"
BASE = f"/api/slots/{SLOT}/audits"


def prepare_w6(root: Path) -> tuple[str, str]:
    key = prepare(root)
    shutil.copytree(C1_FIXTURE / "artifacts", root / "artifacts", dirs_exist_ok=True)
    register_results_manifest(root)
    draft = root / "draft_md" / "draft.md"
    outline = root / "prewrite" / "outline.yaml"
    slot = load_outline(root).slots[SLOT]
    original = slot.topic_sentence + "\n\n" + draft.read_text(encoding="utf-8")
    original += "\n" + slot.closing_bridge + "\n"
    outline.write_text(outline.read_text(encoding="utf-8") + "  empty_slot: {}\n", encoding="utf-8")
    original += "\n<!-- SLOT_START: empty_slot -->\nAnother slot.\n<!-- SLOT_END: empty_slot -->\n"
    draft.write_text(original.replace("[@trap2024]", "[@trap2024; @outside2026]"), encoding="utf-8")
    failed = finalize_slot_audit(root, SLOT, read_slot_body(root, SLOT).content_hash)
    assert failed.audit_status == "failed" and failed.audit_id

    template = artifact_card(root, slot=SLOT)
    current = original.replace(
        "<!-- SLOT_END: discussion_1 -->",
        template["claim_text"] + "\n<!-- SLOT_END: discussion_1 -->",
    )
    draft.write_text(current, encoding="utf-8")
    digest = read_slot_body(root, SLOT).content_hash
    green = literature_card(key, digest)
    assert emit_evidence_card(root, green).ok
    assert emit_evidence_card(root, {**green, "status": "yellow", "error_category": "scope"}).ok
    assert emit_evidence_card(root, {**green, "status": "red", "error_category": "scope"}).ok
    assert emit_evidence_card(root, artifact_card(root, slot=SLOT)).ok
    assert emit_evidence_card(root, synthesis_card(digest)).ok
    passed = finalize_slot_audit(root, SLOT, digest)
    assert passed.ok and passed.audit_id
    write_outline_baseline(root)
    return str(passed.audit_id), str(failed.audit_id)


def business_snapshot(root: Path) -> tuple[dict[str, bytes], dict[str, list[tuple[object, ...]]]]:
    files = {
        p.relative_to(root).as_posix(): p.read_bytes()
        for p in root.rglob("*") if p.is_file() and not p.name.endswith(("-shm", "-wal"))
    }
    uri = f"{database_path(root).as_uri()}?mode=ro"
    with closing(sqlite3.connect(uri, uri=True)) as db:
        load_sqlite_vec(db)
        db.execute("BEGIN")
        names = (
            "system_meta", "references_meta", "ref_pages", "ref_chunks", "ref_chunks_fts",
            "ref_chunks_vec", "slot_audits", "evidence_cards", "word_proposals",
        )
        rows = {name: db.execute(f"SELECT * FROM {name}").fetchall() for name in names}
    return files, rows


def sql_rows(root: Path, table: str, audit_id: str) -> list[dict[str, object]]:
    uri = f"{database_path(root).as_uri()}?mode=ro"
    with closing(sqlite3.connect(uri, uri=True)) as db:
        db.row_factory = sqlite3.Row
        sql = (
            "SELECT * FROM slot_audits WHERE audit_id = ?" if table == "slot_audits"
            else "SELECT * FROM evidence_cards WHERE audit_id = ? ORDER BY created_at, rowid"
        )
        return [
            {
                name.removesuffix("_json"): json.loads(value)
                if name.endswith("_json") and value is not None else value
                for name, value in dict(row).items()
            }
            for row in db.execute(sql, (audit_id,))
        ]


def test_w6_audit_and_card_routes_are_exact_read_only_snapshots(tmp_path: Path) -> None:
    root = tmp_path / "W6 中文 核验"
    passed, failed = prepare_w6(root)
    path = f"{BASE}/{passed}/cards"
    failed_path = f"{BASE}/{failed}/cards"
    old_hash = read_slot_body(root, SLOT).content_hash
    expected_cards = sql_rows(root, "evidence_cards", passed)
    with TestClient(create_app(root), base_url="http://127.0.0.1:8765") as client:
        def get(url: str, status: int = 200) -> dict[str, object]:
            before = business_snapshot(root)
            response = client.get(url)
            assert business_snapshot(root) == before
            assert response.status_code == status, response.text
            return response.json()

        history = get(BASE)
        assert history["current_content_hash"] == old_hash
        rounds = {item["audit_id"]: item for item in history["audits"]}
        assert rounds[passed] == {**sql_rows(root, "slot_audits", passed)[0], "stale": False}
        assert rounds[failed] == {**sql_rows(root, "slot_audits", failed)[0], "stale": True}
        assert rounds[failed]["missing_citations"] == ["outside2026", "trap2024"]
        assert rounds[failed]["unauthorized_citations"] == ["outside2026"]
        assert len(rounds[failed]["failure_reasons"]) == 3
        detail = get(path)
        assert detail["audit"] == rounds[passed]
        assert detail["cards"] == expected_cards
        assert get(failed_path)["cards"] == []
        assert get(BASE + "?content_hash=" + old_hash)["audits"] == [rounds[passed]]
        assert get("/api/slots/empty_slot/audits")["audits"] == []
        assert get("/api/slots/unknown/audits", 404)["error_code"] == "ERR_SLOT_NOT_FOUND"
        assert get(f"/api/slots/empty_slot/audits/{passed}/cards", 404)["error_code"] == (
            "ERR_AUDIT_NOT_FOUND"
        )
        assert get(BASE + "?content_hash=invalid", 422)["error_code"] == "ERR_REQUEST_INVALID"
        engine = read_slot_audits(root, SLOT, old_hash)
        assert engine.audits == [{**rounds[passed], "cards": expected_cards}]

        draft = root / "draft_md" / "draft.md"
        text = draft.read_text(encoding="utf-8")
        draft.write_text(text.replace("primary window", "revised window"), encoding="utf-8")
        changed = get(path)
        assert changed["current_content_hash"] != old_hash
        assert changed["audit"] == {**rounds[passed], "stale": True}
        assert changed["cards"] == expected_cards

        draft.write_text("围栏缺失", encoding="utf-8")
        unreadable = get(path)
        assert unreadable["current_content_hash"] is None
        assert unreadable["body_error"]
        assert unreadable["audit"] == {**rounds[passed], "stale": None}
