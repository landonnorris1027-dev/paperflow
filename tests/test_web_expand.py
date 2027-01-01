"""W8 runs actual child processes and checks the bounded Web job projection."""

from __future__ import annotations

import os
import sys
import time
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from paperflow.api.app import create_app
from paperflow.engines.outline import read_slot_body
from test_expand import BODY, baseline_bytes, body_command, draft_bytes, prepare, write_runtime

RUNTIME = "/api/agent/runtime"
EXPAND = "/api/slots/english_slot/expand"
SENTINEL = "fixture-do-not-disclose-76a01"


def _wait(client: TestClient, job_id: str) -> dict[str, Any]:
    deadline = time.monotonic() + 15
    while time.monotonic() < deadline:
        response = client.get(f"/api/jobs/{job_id}")
        assert response.status_code == 200
        assert SENTINEL not in response.text
        job = response.json()["job"]
        if job["status"] in {"succeeded", "failed"}:
            return job
        time.sleep(0.03)
    raise AssertionError(f"Job {job_id} did not finish.")


def _start(client: TestClient, *, dry_run: bool = True) -> str:
    response = client.post(EXPAND, json={"dry_run": dry_run})
    assert response.status_code == 202, response.text
    job = response.json()["job"]
    assert job["status"] == "queued"
    return job["job_id"]


_HOST_SENSITIVE_PARTS = (
    "TOKEN",
    "SECRET",
    "PASSWORD",
    "PASSWD",
    "COOKIE",
    "CREDENTIAL",
    "CRED",
    "AUTH",
    "KEY",
    "PASS",
    "SESSION",
    "PROXY",
    "CONNECTION",
    "CONN_STR",
    "CONNSTRING",
)


def _clear_host_credentials(monkeypatch: pytest.MonkeyPatch) -> None:
    for name in list(os.environ):
        upper = name.upper()
        value = os.environ.get(name, "")
        sensitive_name = (
            upper.startswith(("GITHUB_", "XDG_SESSION_", "GIT_AUTHOR_", "GIT_COMMITTER_"))
            or upper.endswith("_PAT")
            or "_PAT_" in upper
            or any(part in upper for part in _HOST_SENSITIVE_PARTS)
        )
        embedded = ("@" in value and "://" in value) or any(
            marker in value.lower()
            for marker in ("accountkey=", "sharedaccesssignature=", "password=", "pwd=")
        )
        if sensitive_name or embedded:
            monkeypatch.delenv(name, raising=False)


@pytest.fixture(autouse=True)
def _isolated_host_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    _clear_host_credentials(monkeypatch)


def test_web_expansion_runtime_success_and_publish(tmp_path: Path) -> None:
    root = tmp_path / "W8 中文 成功"
    prepare(root)
    write_runtime(
        root, [*body_command(), "--echo-env", "PF_TEST_VALUE"], env={"PF_TEST_VALUE": SENTINEL},
    )
    before, baseline = draft_bytes(root), baseline_bytes(root)
    other = read_slot_body(root, "chinese_slot")
    with TestClient(create_app(root), base_url="http://127.0.0.1:8765") as client:
        runtime = client.get(RUNTIME)
        assert runtime.status_code == 200
        assert set(runtime.json()) == {
            "ok", "version", "timeout_seconds", "prompt_mode", "output_mode",
            "delivery_mode", "output_format",
        }
        assert client.post(EXPAND, json={"workspace": str(root)}).status_code == 422
        foreign_origin = client.post(EXPAND, json={}, headers={"Origin": "http://localhost:8765"})
        assert foreign_origin.status_code == 403
        assert client.post("/api/slots/missing/expand", json={}).status_code == 404
        blocked = client.post(EXPAND, json={}, headers={"Sec-Fetch-Mode": "cors"})
        assert blocked.status_code == 409
        preview = client.post(EXPAND, json={"preview_only": True}).json()
        assert SENTINEL not in str(preview)
        assert preview["prompt"] and preview["boundary"] == "cli_input"
        proof = {"preview_sha256": preview["preview_sha256"]}
        drift = client.post(EXPAND, json={**proof, "dry_run": False})
        assert drift.status_code == 409
        assert drift.json()["error_code"] == "ERR_TASK_PREVIEW_CHANGED"
        submitted = client.post(EXPAND, json=proof)
        assert submitted.status_code == 202 and submitted.json()["job"]["status"] == "queued"
        dry = _wait(client, submitted.json()["job"]["job_id"])
        assert dry["status"] == "succeeded"
        result = dry["result"]
        assert result["published"] is False and result["candidate_body"].strip() == BODY
        assert result["validation"]["status"] == "passed"
        assert result["validation"]["citations"] == ["alpha2020"]
        assert result["agent"]["exit_code"] == 0
        assert result["agent"]["stderr_tail"].strip() == "[redacted]"
        assert "command" not in result["agent"]
        assert (root / result["agent"]["run_dir"] / "candidate.md").is_file()
        assert draft_bytes(root) == before and baseline_bytes(root) == baseline

        full = _wait(client, _start(client, dry_run=False))
        assert full["status"] == "succeeded" and full["result"]["published"] is True
    assert read_slot_body(root, "english_slot").body.strip() == BODY
    assert read_slot_body(root, "chinese_slot") == other
    assert baseline_bytes(root) == baseline


def test_web_expansion_ignores_github_metadata_environment(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    for name in ("GITHUB_BASE_REF", "GITHUB_REF_NAME", "GITHUB_HEAD_REF"):
        monkeypatch.setenv(name, "main")
    root = tmp_path / "W8 env main"
    prepare(root)
    write_runtime(root, body_command())
    with TestClient(create_app(root), base_url="http://127.0.0.1:8765") as client:
        job = _wait(client, _start(client, dry_run=True))
        assert job["status"] == "succeeded"
        assert job["result"]["candidate_body"].strip() == BODY


def test_web_expansion_keeps_prose_with_session_keyboard_and_author_metadata(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    for name, value in (
        ("XDG_SESSION_TYPE", "tty"),
        ("XDG_SESSION_CLASS", "user"),
        ("GIT_AUTHOR_NAME", "Li"),
        ("KEYBOARD", "main"),
    ):
        monkeypatch.setenv(name, value)
    body = "A pretty Linear user remained [@alpha2020]."
    script = tmp_path / "metadata_prose_agent.py"
    script.write_text(
        "print('<<<PAPERFLOW_BODY>>>')\n"
        f"print({body!r})\n"
        "print('<<<END_PAPERFLOW_BODY>>>')\n",
        encoding="utf-8",
        newline="\n",
    )
    root = tmp_path / "W8 metadata prose"
    prepare(root)
    write_runtime(root, [sys.executable, str(script)])
    with TestClient(create_app(root), base_url="http://127.0.0.1:8765") as client:
        job = _wait(client, _start(client, dry_run=True))
        assert job["status"] == "succeeded", job
        assert job["result"]["candidate_body"].strip() == body


def test_web_expansion_redacts_combined_credential_in_diagnostic_tail(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    combined = "sk-fixture1234567890:fixture-private-4935"
    root = tmp_path / "W8 combined credential"
    prepare(root)
    write_runtime(
        root,
        [*body_command(), "--echo-env", "PF_TEST_VALUE"],
        env={"PF_TEST_VALUE": combined},
    )
    with TestClient(create_app(root), base_url="http://127.0.0.1:8765") as client:
        job = _wait(client, _start(client, dry_run=True))
        assert job["status"] == "succeeded", job
        assert job["result"]["agent"]["stderr_tail"].strip() == "[redacted]"
        serialized = str(job)
        assert combined not in serialized
        assert "sk-fixture1234567890" not in serialized
        assert "fixture-private-4935" not in serialized


def test_web_expansion_real_failures_and_exclusive_slot(tmp_path: Path) -> None:
    root = tmp_path / "W8 中文 失败"
    prepare(root)
    before, baseline = draft_bytes(root), baseline_bytes(root)
    with TestClient(create_app(root), base_url="http://127.0.0.1:8765") as client:
        for mode, code, exit_code, validation in (
            ("sleep", "ERR_AGENT_TIMEOUT", None, "not_run"),
            ("fail", "ERR_AGENT_EXIT", 7, "not_run"),
            ("tamper", "ERR_PROTECTED_BASELINE_MISMATCH", 0, "failed"),
        ):
            command = [*body_command(mode), "--echo-env", "PF_TEST_VALUE"]
            write_runtime(
                root, command, timeout_seconds=1 if mode == "sleep" else 10,
                delivery_mode="candidate_draft" if mode == "tamper" else "slot_body",
                env={"PF_TEST_VALUE": SENTINEL},
            )
            job_id = _start(client, dry_run=False)
            if mode == "sleep":
                conflict = client.post(EXPAND, json={})
                assert conflict.status_code == 409
                assert conflict.json()["details"]["job_id"] == job_id
            done = _wait(client, job_id)
            assert done["status"] == "failed"
            error = done["error"]
            assert error["error_code"] == code
            report = error["details"]
            assert report["published"] is False
            assert report["validation"]["status"] == validation
            agent = report["agent"]
            assert agent["exit_code"] == exit_code
            assert agent["timed_out"] == (mode == "sleep")
            assert isinstance(agent["stdout_tail"], str)
            assert "[redacted]" in agent["stderr_tail"]
            assert (root / agent["run_dir"]).is_dir()
            assert draft_bytes(root) == before and baseline_bytes(root) == baseline

        write_runtime(root, body_command(), timeout_seconds=SENTINEL)
        runtime = client.get(RUNTIME)
        assert runtime.status_code == 422 and SENTINEL not in runtime.text
        invalid = _wait(client, _start(client))
        assert invalid["error"]["error_code"] == "ERR_AGENT_CONFIG_INVALID"
