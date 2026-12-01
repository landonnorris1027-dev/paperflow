"""W1 read-only workbench API tests using the real engine entry points."""

from __future__ import annotations

import hashlib
import shutil
import sqlite3
from collections.abc import Callable
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from typer.testing import CliRunner

from paperflow.api.app import create_app
from paperflow.cli import app as cli_app
from paperflow.core.db import database_path, init_workspace
from paperflow.core.doctor import CheckStatus, run_doctor
from paperflow.core.models import DoctorResponse
from paperflow.engines import outline as outline_engine
from paperflow.engines.outline import compile_outline, write_outline_baseline

FIXTURES = Path(__file__).parent / "fixtures"
E1_FIXTURE = FIXTURES / "e1"
BROKEN_FENCE_FIXTURE = FIXTURES / "web" / "broken_fence"

ENGLISH_HASH = "8c7c0264feed55db7047b4c652eb24407ffb226eaf3549999c444855d1c176a5"
CHINESE_HASH = "7b9895dcd1392d4a46b3b64d0d2e530744a67cfb21043ec8928311fb668e2780"
BASELINE_URL = "/api/outline/baseline"
COMPILE_URL = "/api/outline/compile"


def _approval(preview: dict[str, object]) -> dict[str, object]:
    return {
        "confirm": "REFRESH",
        "draft_file": preview["draft_file"],
        "force": True,
        "protected_text_sha256": preview["protected_text_sha256"],
    }


def test_w2_baseline_approval(tmp_path: Path) -> None:
    workspace = _prepare_workspace(tmp_path)
    draft = workspace / "draft_md/draft.md"
    outline = workspace / "prewrite/outline.yaml"
    baseline = workspace / ".paperflow/outline_baseline.json"
    original = draft.read_bytes()
    outline_before = outline.read_bytes()
    business_before = _business_rows(workspace)
    with _client(workspace) as client:
        first = client.get(BASELINE_URL).json()
        assert first["approved_protected_text_sha256"] is None
        assert "中文首句" in first["protected_text"]
        assert "measured effect" not in first["protected_text"]
        assert first["protected_text_sha256"] == hashlib.sha256(
            first["protected_text"].encode("utf-8")
        ).hexdigest()
        assert not baseline.exists()
        assert client.post(BASELINE_URL).status_code == 400
        for missing in ("confirm", "force", "draft_file", "protected_text_sha256"):
            payload = _approval(first)
            del payload[missing]
            response = client.post(BASELINE_URL, json=payload)
            assert response.status_code == 400
            assert response.json()["error_code"] == "ERR_BASELINE_CONFIRMATION_REQUIRED"
        assert not baseline.exists()
        response = client.post(BASELINE_URL, json=_approval(first))
        assert response.status_code == 200
        assert response.json()["baseline"]["protected_text_sha256"] == (
            first["protected_text_sha256"]
        )
        assert draft.read_bytes() == original
        assert outline.read_bytes() == outline_before

        before = baseline.read_bytes()
        edited = original.replace(b"# Results", b"# Edited results")
        draft.write_bytes(edited)
        response = client.post(BASELINE_URL, json=_approval(first))
        assert response.status_code == 409
        assert response.json()["error_code"] == "ERR_BASELINE_PREVIEW_STALE"
        assert baseline.read_bytes() == before
        assert draft.read_bytes() == edited
        refresh = client.get(BASELINE_URL).json()
        assert refresh["approved_protected_text_sha256"] == first["protected_text_sha256"]
        assert refresh["protected_text_sha256"] != first["protected_text_sha256"]
        response = client.post(BASELINE_URL, json=_approval(refresh))
        assert response.status_code == 200
        assert client.get("/api/workspace").json()["outline"]["baseline"]["status"] == "match"
        assert baseline.read_bytes() != before
        assert draft.read_bytes() == edited
        assert outline.read_bytes() == outline_before
        assert _business_rows(workspace) == business_before


def test_w2_approval_is_bound_to_previewed_draft_but_allows_body_edits(tmp_path: Path) -> None:
    workspace = _prepare_workspace(tmp_path)
    draft = workspace / "draft_md/draft.md"
    outline = workspace / "prewrite/outline.yaml"
    original = outline.read_bytes()
    with _client(workspace) as client:
        first = client.get(BASELINE_URL).json()
        shutil.copyfile(draft, draft.with_name("alternate.md"))
        outline.write_bytes(original.replace(b"draft_md/draft.md", b"draft_md/alternate.md"))
        response = client.post(BASELINE_URL, json=_approval(first))
        assert response.status_code == 409
        assert response.json()["error_code"] == "ERR_BASELINE_PREVIEW_STALE"
        assert not (workspace / ".paperflow/outline_baseline.json").exists()

        outline.write_bytes(original)
        draft.write_bytes(draft.read_bytes().replace(b"measured effect", b"measured result"))
        response = client.post(BASELINE_URL, json=_approval(first))
        assert response.status_code == 200
        assert response.json()["baseline"]["draft_file"] == "draft_md/draft.md"


def test_w2_compile_uses_e1_limits_and_never_writes(tmp_path: Path) -> None:
    workspace = _prepare_workspace(tmp_path)
    draft = workspace / "draft_md/draft.md"
    outline = workspace / "prewrite/outline.yaml"
    baseline, _ = write_outline_baseline(workspace)
    template = draft.read_text(encoding="utf-8")
    en = "The measured effect was stable across the primary window [@alpha2020]."
    zh = "月均温度在主要窗口内保持稳定。"
    exact = template.replace(en, " ".join(["word"] * 280)).replace(zh, "字" * 450)
    business_before = _business_rows(workspace)

    with _client(workspace) as client:
        def checked_compile() -> tuple[int, dict[str, object]]:
            paths = (draft, outline, baseline)
            before = [(path.read_bytes(), path.stat().st_mtime_ns) for path in paths]
            response = client.post(COMPILE_URL)
            assert [(path.read_bytes(), path.stat().st_mtime_ns) for path in paths] == before
            return response.status_code, response.json()

        for newline in ("\n", "\r\n"):
            draft.write_bytes(exact.replace("\n", newline).encode("utf-8"))
            status, payload = checked_compile()
            assert status == 200
            assert payload == compile_outline(workspace).to_dict()

        draft.write_bytes(exact.replace("word\n", "word word\n", 1).encode("utf-8"))
        status, payload = checked_compile()
        assert status == 422
        assert payload["error_code"] == "ERR_SLOT_BUDGET_EXCEEDED"
        assert payload["details"] == {"slots": [{
            "slot_id": "english_slot", "language": "en",
            "count": 281, "budget": 280, "limit": 280, "unit": "words",
        }]}
        draft.write_bytes(exact.replace("字\n", "字字\n", 1).encode("utf-8"))
        status, payload = checked_compile()
        assert status == 422
        assert payload["details"] == {"slots": [{
            "slot_id": "chinese_slot", "language": "zh",
            "count": 451, "budget": 450, "limit": 450, "unit": "characters",
        }]}
        draft.write_bytes(exact.replace("# Results", "# Edited results").encode("utf-8"))
        assert checked_compile()[1]["error_code"] == "ERR_PROTECTED_BASELINE_MISMATCH"
        draft.write_bytes(template.replace(en, "Combined [@beta2021; @gamma2022].").encode("utf-8"))
        status, payload = checked_compile()
        assert status == 422
        assert payload["error_code"] == "ERR_REF_NOT_WHITELISTED"
        assert payload["details"] == {
            "unauthorized_citations": ["beta2021", "gamma2022"],
            "slots": {"english_slot": ["beta2021", "gamma2022"]},
        }
        draft.write_bytes(template.replace(en, "").encode("utf-8"))
        assert checked_compile()[1]["error_code"] == "ERR_SLOT_EMPTY"
        draft.write_bytes(template.encode("utf-8"))
        outline.write_bytes(outline.read_bytes().replace(b"450", b"451"))
        assert checked_compile()[1]["error_code"] == "ERR_SLOT_BUDGET_CONFIG"
        baseline.unlink()
        assert client.post(COMPILE_URL).json()["error_code"] == "ERR_OUTLINE_BASELINE_MISSING"
        assert not baseline.exists()
        assert _business_rows(workspace) == business_before


def test_w2_rechecks_preview_before_baseline_replacement(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    workspace = _prepare_workspace(tmp_path)
    draft = workspace / "draft_md/draft.md"
    baseline, _ = write_outline_baseline(workspace)
    before = baseline.read_bytes()
    atomic_write = outline_engine._atomic_write_text

    def edit_during_write(
        path: Path, content: str, *, force: bool, before_replace: Callable[[], None] | None
    ) -> None:
        assert before_replace is not None

        def edit_then_recheck() -> None:
            draft.write_bytes(draft.read_bytes().replace(b"# Results", b"# Edited results"))
            before_replace()

        atomic_write(path, content, force=force, before_replace=edit_then_recheck)

    monkeypatch.setattr(outline_engine, "_atomic_write_text", edit_during_write)
    with _client(workspace) as client:
        preview = client.get(BASELINE_URL).json()
        response = client.post(BASELINE_URL, json=_approval(preview))
        assert response.status_code == 409
        assert response.json()["error_code"] == "ERR_BASELINE_PREVIEW_STALE"
        assert baseline.read_bytes() == before
        assert not list(baseline.parent.glob(".pf-outline-*.tmp"))


def test_w2_doctor_reports_real_missing_tools(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    workspace = _prepare_workspace(tmp_path)
    monkeypatch.setenv("PATH", str(tmp_path))
    with _client(workspace) as client:
        for strict in (False, True):
            response = client.get("/api/doctor", params={"strict": strict})
            assert response.status_code == 200
            result = response.json()
            report = run_doctor(workspace, strict=strict)
            assert result["passed"] == report.ok == (not strict)
            assert result["exit_code"] == report.exit_code
            assert result["strict"] == strict
            for tool in result["tools"]:
                assert tool["status"] == CheckStatus.MISSING
                assert tool["detail"]


def test_desktop_doctor_probes_the_explicit_papilot_source(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    workspace = _prepare_workspace(tmp_path)
    source = tmp_path / "Papilot" / "resources" / "server"
    launcher = source / "bin" / "papilot.mjs"
    launcher.parent.mkdir(parents=True)
    launcher.touch()
    runtime = source.parent / "runtime" / "bin"
    runtime.mkdir(parents=True)
    for name in ("node.exe", "node"):
        (runtime / name).touch()
    monkeypatch.setenv("PAPERFLOW_PAPILOT_SOURCE", str(tmp_path / "wrong"))
    monkeypatch.setenv("PATH", str(tmp_path))
    app = create_app(workspace, desktop_mode=True, papilot_source=source)
    with TestClient(app, base_url="http://127.0.0.1:8765") as client:
        response = client.get("/api/doctor")
        assert response.status_code == 200
        report = DoctorResponse.model_validate(response.json())
        feature = next(check for check in report.features if check.name == "Papilot launcher")
        assert feature.status is CheckStatus.OK
        assert str(launcher) in feature.detail
        assert not feature.required
        path_probe = next(tool for tool in report.tools if tool.name == "papilot")
        assert path_probe.status is CheckStatus.MISSING


def test_w2_retains_same_origin_and_workspace_binding(tmp_path: Path) -> None:
    workspace = _prepare_workspace(tmp_path)
    with _client(workspace) as client:
        preview = client.get(BASELINE_URL).json()
        payload = _approval(preview)
        response = client.post(
            BASELINE_URL, json=payload, headers={"Origin": "http://127.0.0.1:9999"}
        )
        assert response.status_code == 403
        assert response.json()["error_code"] == "ERR_ORIGIN_FORBIDDEN"
        response = client.post(BASELINE_URL, json={**payload, "workspace": str(tmp_path)})
        assert response.status_code == 422
        assert not (workspace / ".paperflow/outline_baseline.json").exists()
        response = client.post(
            BASELINE_URL,
            json=payload,
            params={"workspace": str(tmp_path)},
            headers={"Origin": "http://127.0.0.1:8765"},
        )
        assert response.status_code == 200
        assert (workspace / ".paperflow/outline_baseline.json").is_file()


def _prepare_workspace(tmp_path: Path, fixture: Path = E1_FIXTURE) -> Path:
    workspace = tmp_path / "论文 workspace"
    init_workspace(workspace)
    shutil.copytree(fixture / "prewrite", workspace / "prewrite", dirs_exist_ok=True)
    shutil.copytree(fixture / "draft_md", workspace / "draft_md", dirs_exist_ok=True)
    return workspace


def _client(workspace: Path) -> TestClient:
    return TestClient(
        create_app(workspace, port=8765),
        base_url="http://127.0.0.1:8765",
    )


def _slots(client: TestClient) -> dict[str, dict[str, object]]:
    response = client.get("/api/slots")
    assert response.status_code == 200, response.text
    payload = response.json()
    assert payload["ok"] is True
    return {slot["slot_id"]: slot for slot in payload["slots"]}


def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _business_rows(workspace: Path) -> dict[str, list[tuple[object, ...]]]:
    path = database_path(workspace)
    connection = sqlite3.connect(f"{path.as_uri()}?mode=ro", uri=True)
    try:
        result: dict[str, list[tuple[object, ...]]] = {}
        for table in (
            "system_meta",
            "references_meta",
            "ref_pages",
            "ref_chunks",
            "slot_audits",
            "evidence_cards",
        ):
            result[table] = [
                tuple(row) for row in connection.execute(f"SELECT * FROM {table} ORDER BY 1")
            ]
        result["journal_mode"] = [
            tuple(row) for row in connection.execute("PRAGMA journal_mode")
        ]
        return result
    finally:
        connection.close()


def _aux_files(workspace: Path) -> dict[str, tuple[bool, int | None]]:
    path = database_path(workspace)
    result: dict[str, tuple[bool, int | None]] = {}
    for suffix in ("-wal", "-shm"):
        candidate = path.with_name(path.name + suffix)
        result[suffix] = (
            candidate.exists(),
            candidate.stat().st_size if candidate.exists() else None,
        )
    return result


def test_health_and_workspace_snapshot(tmp_path: Path) -> None:
    workspace = _prepare_workspace(tmp_path)
    write_outline_baseline(workspace)
    with _client(workspace) as client:
        health = client.get("/api/health")
        assert health.status_code == 200
        assert health.json()["read_only"] is True
        assert health.json()["workspace"] == str(workspace.resolve())
        assert health.headers["cache-control"] == "no-store"
        assert health.headers["x-content-type-options"] == "nosniff"

        payload = client.get("/api/workspace").json()
    assert payload["initialized"] is True
    assert payload["name"] == workspace.name
    assert payload["database"]["status"] == "ok"
    assert payload["database"]["schema_version"] == "1"
    assert payload["database"]["journal_mode"] == "wal"
    assert payload["database"]["integrity"] == "ok"
    assert payload["outline"]["status"] == "ok"
    assert payload["outline"]["slot_count"] == 2
    assert payload["outline"]["draft_file"] == "draft_md/draft.md"
    assert payload["outline"]["baseline"]["status"] == "match"
    assert payload["warnings"] == []


def test_slots_match_engine_values(tmp_path: Path) -> None:
    workspace = _prepare_workspace(tmp_path)
    write_outline_baseline(workspace)
    with _client(workspace) as client:
        slots = _slots(client)

        english = slots["english_slot"]
        assert english["language"] == "en"
        assert english["unit"] == "words"
        assert english["count"] == 10
        assert english["budget"] == 280
        assert english["limit"] == 280
        assert english["content_hash"] == ENGLISH_HASH
        assert english["citations"] == ["alpha2020"]
        assert english["citations_outside_allowed_refs"] == []
        assert english["fence_ok"] is True
        assert english["error"] is None
        assert "measured effect" in str(english["body"])

        chinese = slots["chinese_slot"]
        assert chinese["language"] == "zh"
        assert chinese["unit"] == "characters"
        assert chinese["count"] == 15
        assert chinese["budget"] == 450
        assert chinese["limit"] == 450
        assert chinese["content_hash"] == CHINESE_HASH
        assert chinese["citations"] == []
        assert chinese["fence_ok"] is True

        detail = client.get("/api/slots/english_slot")
        assert detail.status_code == 200
        assert detail.json()["slot"]["content_hash"] == ENGLISH_HASH

        missing = client.get("/api/slots/not_declared")
        assert missing.status_code == 404
        assert missing.json()["error_code"] == "ERR_SLOT_NOT_FOUND"

        invalid = client.get("/api/slots/%2E%2E%2Fescape")
        assert invalid.status_code in {404, 422}
        assert invalid.json()["ok"] is False


def test_slots_match_compile_contract(tmp_path: Path) -> None:
    workspace = _prepare_workspace(tmp_path)
    write_outline_baseline(workspace)
    compiled = compile_outline(workspace)
    with _client(workspace) as client:
        slots = _slots(client)
    for compiled_slot in compiled.slots:
        snapshot = slots[compiled_slot.slot_id]
        assert snapshot["count"] == compiled_slot.count
        assert snapshot["budget"] == compiled_slot.budget
        assert snapshot["limit"] == compiled_slot.limit
        assert snapshot["content_hash"] == compiled_slot.content_hash
        assert snapshot["citations"] == list(compiled_slot.citations)


def test_read_only_keeps_draft_outline_baseline_and_rows(tmp_path: Path) -> None:
    workspace = _prepare_workspace(tmp_path)
    write_outline_baseline(workspace)
    database = database_path(workspace)
    with sqlite3.connect(database) as connection:
        connection.execute(
            "INSERT INTO system_meta(key, value) VALUES ('w1_probe', 'keep')"
        )
        connection.execute(
            "INSERT INTO slot_audits(audit_id, slot_id, content_hash, status) "
            "VALUES ('audit-w1', 'english_slot', 'probe-hash', 'failed')"
        )

    watched = [
        workspace / "draft_md" / "draft.md",
        workspace / "prewrite" / "outline.yaml",
        workspace / ".paperflow" / "outline_baseline.json",
    ]
    before_bytes = {path: path.read_bytes() for path in watched}
    before_mtimes = {path: path.stat().st_mtime_ns for path in watched}
    before_rows = _business_rows(workspace)
    before_aux = _aux_files(workspace)

    with _client(workspace) as client:
        for _ in range(2):
            assert client.get("/api/health").status_code == 200
            assert client.get("/api/workspace").status_code == 200
            assert client.get("/api/slots").status_code == 200
            assert client.get("/api/slots/english_slot").status_code == 200
            assert client.get("/api/slots/chinese_slot").status_code == 200
            assert client.get("/api/slots/not_declared").status_code == 404

    for path, content in before_bytes.items():
        assert path.read_bytes() == content, f"GET changed {path.name}"
        assert path.stat().st_mtime_ns == before_mtimes[path], f"GET touched {path.name}"
    after_rows = _business_rows(workspace)
    assert after_rows == before_rows
    assert after_rows["journal_mode"][0][0] == "wal"
    # WAL/SHM are SQLite-owned helpers.  Record them explicitly; their existence
    # or size may legitimately change while the business rows stay identical.
    assert set(_aux_files(workspace)) == set(before_aux)


def test_missing_baseline_is_reported_without_failure(tmp_path: Path) -> None:
    workspace = _prepare_workspace(tmp_path)
    with _client(workspace) as client:
        payload = client.get("/api/workspace").json()
        slots = client.get("/api/slots").json()
    assert payload["outline"]["baseline"]["status"] == "missing"
    assert payload["outline"]["baseline"]["exists"] is False
    assert len(slots["slots"]) == 2


def test_uninitialized_workspace_is_a_readable_empty_state(tmp_path: Path) -> None:
    workspace = tmp_path / "空 工作区"
    workspace.mkdir()
    with _client(workspace) as client:
        payload = client.get("/api/workspace").json()
        slots = client.get("/api/slots").json()
        page = client.get("/")
    assert payload["initialized"] is False
    assert payload["database"]["status"] == "missing"
    assert payload["database"]["exists"] is False
    assert payload["outline"]["status"] == "missing"
    assert payload["warnings"]
    assert slots["outline_status"] == "missing"
    assert slots["slots"] == []
    assert page.status_code == 200
    assert page.headers["content-type"].startswith("text/html")


def test_outline_missing_after_init_reports_missing(tmp_path: Path) -> None:
    workspace = tmp_path / "已初始化 但无大纲"
    init_workspace(workspace)
    with _client(workspace) as client:
        payload = client.get("/api/workspace").json()
        slots = client.get("/api/slots").json()
    assert payload["initialized"] is True
    assert payload["outline"]["status"] == "missing"
    assert slots["outline_status"] == "missing"
    assert slots["slots"] == []


def test_broken_slot_keeps_other_slots_and_marks_baseline_unavailable(
    tmp_path: Path,
) -> None:
    workspace = _prepare_workspace(tmp_path, BROKEN_FENCE_FIXTURE)
    with _client(workspace) as client:
        payload = client.get("/api/workspace").json()
        slots = _slots(client)
        broken_detail = client.get("/api/slots/broken_slot")
    assert payload["outline"]["status"] == "ok"
    assert payload["outline"]["baseline"]["status"] == "unavailable"
    assert "围栏" in payload["outline"]["baseline"]["reason"]

    assert slots["ok_slot"]["fence_ok"] is True
    assert slots["ok_slot"]["body"] is not None
    assert slots["ok_slot"]["citations"] == ["alpha2020"]

    broken = slots["broken_slot"]
    assert broken["fence_ok"] is False
    assert broken["body"] is None
    assert broken["count"] is None
    assert broken["content_hash"] is None
    assert broken["error"]["error_code"] == "ERR_SLOT_FENCE"
    assert broken_detail.status_code == 200
    assert broken_detail.json()["slot"]["fence_ok"] is False


def test_invalid_outline_is_reported_as_structured_error(tmp_path: Path) -> None:
    workspace = _prepare_workspace(tmp_path)
    (workspace / "prewrite" / "outline.yaml").write_text(
        "slots: [unterminated\n", encoding="utf-8"
    )
    with _client(workspace) as client:
        payload = client.get("/api/workspace").json()
        slots = client.get("/api/slots").json()
        detail = client.get("/api/slots/english_slot")
    assert payload["outline"]["status"] == "error"
    assert payload["outline"]["error"]["error_code"] == "ERR_OUTLINE_INVALID"
    assert slots["outline_status"] == "error"
    assert slots["outline_error"]["error_code"] == "ERR_OUTLINE_INVALID"
    assert detail.status_code == 422
    assert detail.json()["error_code"] == "ERR_OUTLINE_INVALID"


def test_corrupt_database_is_reported_without_500(tmp_path: Path) -> None:
    workspace = _prepare_workspace(tmp_path)
    database_path(workspace).write_bytes(b"not a sqlite database")
    with _client(workspace) as client:
        response = client.get("/api/workspace")
    assert response.status_code == 200
    payload = response.json()
    assert payload["initialized"] is False
    assert payload["database"]["status"] == "error"
    assert payload["database"]["error"]["error_code"] == "ERR_WORKSPACE_DB"


def test_in_body_refresh_changes_count_and_hash_but_not_baseline(
    tmp_path: Path,
) -> None:
    workspace = _prepare_workspace(tmp_path)
    write_outline_baseline(workspace)
    draft = workspace / "draft_md" / "draft.md"
    original = draft.read_text(encoding="utf-8")
    with _client(workspace) as client:
        before = _slots(client)["english_slot"]
        changed = original.replace(
            "primary window [@alpha2020]",
            "primary window now [@alpha2020]",
        )
        assert changed != original
        draft.write_text(changed, encoding="utf-8")

        after = _slots(client)["english_slot"]
        baseline = client.get("/api/workspace").json()["outline"]["baseline"]
        draft.write_text(original, encoding="utf-8")
        restored = _slots(client)["english_slot"]

    assert before["count"] == 10
    assert after["count"] == 11
    assert after["content_hash"] != before["content_hash"]
    assert baseline["status"] == "match"
    assert restored["count"] == 10
    assert restored["content_hash"] == before["content_hash"]


def test_crlf_draft_keeps_normalized_counts_and_hashes(tmp_path: Path) -> None:
    workspace = _prepare_workspace(tmp_path)
    write_outline_baseline(workspace)
    draft = workspace / "draft_md" / "draft.md"
    with _client(workspace) as client:
        before = _slots(client)["english_slot"]
        lf_text = (
            draft.read_text(encoding="utf-8").replace("\r\n", "\n").replace("\r", "\n")
        )
        draft.write_bytes(lf_text.replace("\n", "\r\n").encode("utf-8"))
        after = _slots(client)["english_slot"]
        baseline = client.get("/api/workspace").json()["outline"]["baseline"]
    assert after["count"] == before["count"] == 10
    assert after["content_hash"] == before["content_hash"]
    assert after["citations"] == before["citations"]
    assert baseline["status"] == "match"


def test_protected_refresh_changes_only_baseline_status(tmp_path: Path) -> None:
    workspace = _prepare_workspace(tmp_path)
    write_outline_baseline(workspace)
    draft = workspace / "draft_md" / "draft.md"
    original = draft.read_text(encoding="utf-8")
    with _client(workspace) as client:
        before = _slots(client)["english_slot"]
        changed = original.replace(
            "English topic sentence outside the fence.",
            "English topic sentence outside the fence, revised.",
        )
        assert changed != original
        draft.write_text(changed, encoding="utf-8")

        after = _slots(client)["english_slot"]
        baseline = client.get("/api/workspace").json()["outline"]["baseline"]
        detail = client.get("/api/slots/english_slot").json()["slot"]
        draft.write_text(original, encoding="utf-8")
        restored = client.get("/api/workspace").json()["outline"]["baseline"]

    assert after["count"] == before["count"]
    assert after["content_hash"] == before["content_hash"]
    assert baseline["status"] == "mismatch"
    assert baseline["protected_text_sha256"] != baseline[
        "approved_protected_text_sha256"
    ]
    assert detail["content_hash"] == before["content_hash"]
    assert restored["status"] == "match"


def test_loopback_host_and_origin_guards(tmp_path: Path) -> None:
    workspace = _prepare_workspace(tmp_path)
    with _client(workspace) as client:
        cross_origin = client.get(
            "/api/health", headers={"Origin": "http://evil.example"}
        )
        null_origin = client.get("/api/health", headers={"Origin": "null"})
        local_origin = client.get(
            "/api/health", headers={"Origin": "http://127.0.0.1:8765"}
        )
        other_local_port = client.get(
            "/api/health", headers={"Origin": "http://127.0.0.1:5173"}
        )
        other_scheme = client.get(
            "/api/health", headers={"Origin": "https://127.0.0.1:8765"}
        )
        malformed = client.get("/api/health", headers={"Origin": "http://["})
        vite_proxy = client.get(
            "/api/health",
            headers={"Host": "127.0.0.1:5173", "Origin": "http://127.0.0.1:5173"},
        )
        bad_host = client.get("/api/health", headers={"Host": "evil.example"})
        normal = client.get("/api/health")

    assert cross_origin.status_code == 403
    assert cross_origin.json()["error_code"] == "ERR_ORIGIN_FORBIDDEN"
    assert null_origin.status_code == 403
    assert local_origin.status_code == vite_proxy.status_code == 200
    assert other_local_port.status_code == other_scheme.status_code == malformed.status_code == 403
    assert "access-control-allow-origin" not in local_origin.headers
    assert bad_host.status_code == 403
    assert bad_host.json()["error_code"] == "ERR_HOST_FORBIDDEN"
    assert "access-control-allow-origin" not in normal.headers


def test_workspace_cannot_be_switched_by_request(tmp_path: Path) -> None:
    workspace = _prepare_workspace(tmp_path)
    other = tmp_path / "other workspace"
    other.mkdir()
    with _client(workspace) as client:
        payload = client.get(f"/api/workspace?workspace={other}").json()
        unknown_api = client.get("/api/does-not-exist")
        method_not_allowed = client.post("/api/workspace")
    assert payload["path"] == str(workspace.resolve())
    assert unknown_api.status_code == 404
    assert unknown_api.json()["error_code"] == "ERR_NOT_FOUND"
    assert method_not_allowed.status_code == 405


def test_w1_never_instantiates_the_embedding_backend(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from paperflow.engines import search

    def _forbidden(*_args: object, **_kwargs: object) -> None:
        raise AssertionError("W1 must not start the embedding model")

    monkeypatch.setattr(search.FastEmbedBackend, "__init__", _forbidden)
    workspace = _prepare_workspace(tmp_path)
    write_outline_baseline(workspace)
    with _client(workspace) as client:
        assert client.get("/api/workspace").status_code == 200
        assert client.get("/api/slots").status_code == 200
        assert client.get("/api/slots/english_slot").status_code == 200


def test_web_serve_reports_missing_optional_dependencies(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import builtins

    workspace = tmp_path / "optional deps"
    workspace.mkdir()
    real_import = builtins.__import__

    def _blocked_import(
        name: str,
        globals: object = None,
        locals: object = None,
        fromlist: tuple[str, ...] = (),
        level: int = 0,
    ) -> object:
        if name == "paperflow.api":
            raise ModuleNotFoundError("No module named 'fastapi'", name="fastapi")
        return real_import(name, globals, locals, fromlist, level)

    monkeypatch.setattr(builtins, "__import__", _blocked_import)
    result = CliRunner().invoke(
        cli_app,
        ["web", "serve", "--workspace", str(workspace), "--port", "8799"],
    )
    assert result.exit_code == 1
    assert "uv sync --extra web" in result.output


def test_web_serve_reports_missing_uvicorn_at_startup(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import paperflow.api

    workspace = tmp_path / "optional uvicorn"
    workspace.mkdir()

    def _raise(*_args: object, **_kwargs: object) -> None:
        raise ModuleNotFoundError("No module named 'uvicorn'", name="uvicorn")

    monkeypatch.setattr(paperflow.api, "serve", _raise)
    result = CliRunner().invoke(
        cli_app,
        ["web", "serve", "--workspace", str(workspace), "--port", "8799"],
    )
    assert result.exit_code == 1
    assert "uv sync --extra web" in result.output
