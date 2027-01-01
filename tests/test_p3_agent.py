"""The workspace-bound protocol entry keeps candidate publication author-controlled."""

from __future__ import annotations

import sys
import threading
import time
from pathlib import Path
from unittest.mock import Mock
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient
from typer.testing import CliRunner

from paperflow.api.app import create_app
from paperflow.api.jobs import Job
from paperflow.cli import app
from paperflow.core.agent_protocol import _connect, _turn
from paperflow.core.agent_runner import AgentRunError, AgentRunResult
from paperflow.core.models import ProtocolAgent, ProtocolAgentConfig
from paperflow.core.papilot_session import PapilotSession, PapilotSessionError
from test_expand import BODY, body_command, draft_bytes, prepare, write_runtime
from test_web_expand import _clear_host_credentials, _start, _wait


@pytest.fixture(autouse=True)
def _isolated_host_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    _clear_host_credentials(monkeypatch)


@pytest.fixture
def protocol_candidate(monkeypatch):
    def candidate(workspace, slot, prompt, path, runtime, **kwargs):
        assert slot == "english_slot"
        folder = workspace / ".paperflow" / "fake-run"
        folder.mkdir(exist_ok=True)
        output = f"<<<PAPERFLOW_BODY>>>\n{BODY}\n<<<END_PAPERFLOW_BODY>>>"
        return AgentRunResult(
            (), 0, output, "", output, 0.1, folder, None, None,
            identity={"agent": "codex", "model": "fixture-model", "run_id": "fixture-run"},
        )

    monkeypatch.setattr("paperflow.core.agent_protocol.run_protocol", candidate)


@pytest.mark.parametrize("desktop_mode", [False, True])
def test_protocol_candidate_is_confirmed_only_once(
    tmp_path: Path, protocol_candidate, desktop_mode: bool,
) -> None:
    root = tmp_path / "P3 候选"
    prepare(root)
    write_runtime(root, body_command(), protocol={"agent": "codex"})
    before = draft_bytes(root)

    with TestClient(
        create_app(root, desktop_mode=desktop_mode), base_url="http://127.0.0.1",
    ) as client:
        job_id = _start(client, dry_run=False)
        report = _wait(client, job_id)["result"]
        assert report["can_confirm"] and not report["published"]
        assert report["agent"]["model"] == "fixture-model"
        assert draft_bytes(root) == before
        confirm = f"/api/agent/jobs/{job_id}/confirm"
        assert client.post(confirm, json={}).json()["job"]["result"]["published"]
        assert BODY.encode() in draft_bytes(root)
        assert client.post(confirm, json={}).status_code == 409


def test_protocol_candidate_survives_github_metadata_environment(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, protocol_candidate,
) -> None:
    for name in ("GITHUB_BASE_REF", "GITHUB_REF_NAME", "GITHUB_HEAD_REF"):
        monkeypatch.setenv(name, "main")
    prepare(tmp_path)
    write_runtime(tmp_path, body_command(), protocol={"agent": "codex"})
    with TestClient(
        create_app(tmp_path, desktop_mode=True), base_url="http://127.0.0.1",
    ) as client:
        job = _wait(client, _start(client, dry_run=False))
        assert job["status"] == "succeeded", job
        assert job["result"]["candidate_body"].strip() == BODY
        assert job["result"]["can_confirm"]


def test_protocol_candidate_survives_session_keyboard_and_author_metadata(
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

    def candidate(workspace, slot, prompt, path, runtime, **kwargs):
        assert slot == "english_slot"
        folder = workspace / ".paperflow" / "fake-run"
        folder.mkdir(exist_ok=True)
        output = f"<<<PAPERFLOW_BODY>>>\n{body}\n<<<END_PAPERFLOW_BODY>>>"
        return AgentRunResult(
            (), 0, output, "", output, 0.1, folder, None, None,
            identity={"agent": "codex", "model": "fixture-model", "run_id": "fixture-run"},
        )

    monkeypatch.setattr("paperflow.core.agent_protocol.run_protocol", candidate)
    prepare(tmp_path)
    write_runtime(tmp_path, body_command(), protocol={"agent": "codex"})
    with TestClient(
        create_app(tmp_path, desktop_mode=True), base_url="http://127.0.0.1",
    ) as client:
        job = _wait(client, _start(client, dry_run=False))
        assert job["status"] == "succeeded", job
        assert job["result"]["candidate_body"].strip() == body
        assert job["result"]["can_confirm"]


def test_protocol_candidate_rejects_sessionid_environment_value(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, protocol_candidate,
) -> None:
    monkeypatch.setenv("SESSIONID", "both basins")
    prepare(tmp_path)
    write_runtime(tmp_path, body_command(), protocol={"agent": "codex"})
    before = draft_bytes(tmp_path)
    with TestClient(
        create_app(tmp_path, desktop_mode=True), base_url="http://127.0.0.1",
    ) as client:
        job = _wait(client, _start(client, dry_run=False))
        assert job["status"] == "failed", job
        assert job["error"]["error_code"] == "ERR_AGENT_CANDIDATE_REDACTED"
        assert "both basins" not in str(job)
        assert draft_bytes(tmp_path) == before


def test_protocol_candidate_redacts_combined_credential_without_partial_leak(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    combined = "sk-fixture1234567890:fixture-private-4935"
    body = f"Token {combined} leaked [@alpha2020]."
    diagnostic = f"diagnostic {combined} tail"

    def candidate(workspace, slot, prompt, path, runtime, **kwargs):
        assert slot == "english_slot"
        folder = workspace / ".paperflow" / "fake-run"
        folder.mkdir(exist_ok=True)
        output = f"<<<PAPERFLOW_BODY>>>\n{body}\n<<<END_PAPERFLOW_BODY>>>"
        return AgentRunResult(
            (), 0, output, diagnostic, output, 0.1, folder, None, None,
            identity={"agent": "codex", "model": "fixture-model", "run_id": "fixture-run"},
        )

    monkeypatch.setattr("paperflow.core.agent_protocol.run_protocol", candidate)
    prepare(tmp_path)
    write_runtime(
        tmp_path,
        body_command(),
        protocol={"agent": "codex"},
        env={"FIXTURE_COMBINED": combined},
    )
    before = draft_bytes(tmp_path)
    with TestClient(
        create_app(tmp_path, desktop_mode=True), base_url="http://127.0.0.1",
    ) as client:
        job = _wait(client, _start(client, dry_run=False))
        assert job["status"] == "failed", job
        assert job["error"]["error_code"] == "ERR_AGENT_CANDIDATE_REDACTED"
        serialized = str(job)
        assert combined not in serialized
        assert "sk-fixture1234567890" not in serialized
        assert "fixture-private-4935" not in serialized
        agent = job["error"]["details"]["agent"]
        assert agent["stdout_tail"] == (
            "<<<PAPERFLOW_BODY>>>\nToken [redacted] leaked [@alpha2020].\n"
            "<<<END_PAPERFLOW_BODY>>>"
        )
        assert agent["stderr_tail"] == "diagnostic [redacted] tail"
        assert draft_bytes(tmp_path) == before


def test_protocol_candidate_redacts_overlapping_credentials_in_both_tails(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    tenant = "tenant:sk-fixture1234567890"
    scoped = "sk-fixture1234567890:fixture-private-4935"
    combined = "tenant:sk-fixture1234567890:fixture-private-4935"
    body = f"Token {combined} leaked [@alpha2020]."
    diagnostic = f"diagnostic {combined} tail"

    def candidate(workspace, slot, prompt, path, runtime, **kwargs):
        assert slot == "english_slot"
        folder = workspace / ".paperflow" / "fake-run"
        folder.mkdir(exist_ok=True)
        output = f"<<<PAPERFLOW_BODY>>>\n{body}\n<<<END_PAPERFLOW_BODY>>>"
        return AgentRunResult(
            (), 0, output, diagnostic, output, 0.1, folder, None, None,
            identity={"agent": "codex", "model": "fixture-model", "run_id": "fixture-run"},
        )

    monkeypatch.setattr("paperflow.core.agent_protocol.run_protocol", candidate)
    prepare(tmp_path)
    write_runtime(
        tmp_path,
        body_command(),
        protocol={"agent": "codex"},
        env={"FIXTURE_TENANT": tenant, "FIXTURE_SCOPED": scoped},
    )
    before = draft_bytes(tmp_path)
    with TestClient(
        create_app(tmp_path, desktop_mode=True), base_url="http://127.0.0.1",
    ) as client:
        job = _wait(client, _start(client, dry_run=False))
        assert job["status"] == "failed", job
        assert job["error"]["error_code"] == "ERR_AGENT_CANDIDATE_REDACTED"
        serialized = str(job)
        for fragment in (
            combined,
            "tenant:sk-fixture1234567890",
            "sk-fixture1234567890",
            "fixture-private-4935",
        ):
            assert fragment not in serialized
        agent = job["error"]["details"]["agent"]
        assert agent["stdout_tail"] == (
            "<<<PAPERFLOW_BODY>>>\nToken [redacted] leaked [@alpha2020].\n"
            "<<<END_PAPERFLOW_BODY>>>"
        )
        assert agent["stderr_tail"] == "diagnostic [redacted] tail"
        assert draft_bytes(tmp_path) == before


def test_protocol_cli_cannot_bypass_confirmation(tmp_path: Path, protocol_candidate) -> None:
    prepare(tmp_path)
    write_runtime(tmp_path, [], protocol={"agent": "codex"})
    before = draft_bytes(tmp_path)
    result = CliRunner().invoke(
        app, ["agent", "expand", "english_slot", "-w", str(tmp_path), "--json"],
    )
    assert result.exit_code == 0, result.output
    assert (tmp_path / ".paperflow" / "fake-run" / "candidate.md").is_file()
    assert draft_bytes(tmp_path) == before


def test_filtered_preview_cannot_be_published(tmp_path: Path, protocol_candidate) -> None:
    prepare(tmp_path)
    write_runtime(tmp_path, [], protocol={"agent": "codex"}, env={"FIXTURE": "both basins"})
    before = draft_bytes(tmp_path)
    with TestClient(create_app(tmp_path, desktop_mode=True), base_url="http://127.0.0.1") as client:
        job_id = _start(client, dry_run=False)
        result = _wait(client, job_id)
        assert result["error"]["error_code"] == "ERR_AGENT_CANDIDATE_REDACTED"
        assert "both basins" not in str(result)
        assert client.post(f"/api/agent/jobs/{job_id}/confirm", json={}).status_code == 409
        assert draft_bytes(tmp_path) == before


def test_agent_process_cannot_leave_a_child_holding_the_protocol_pipes(tmp_path: Path) -> None:
    started = time.monotonic()
    command = [sys.executable, "-c", (
        "import subprocess, sys; "
        "subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(10)']); "
        "sys.exit(17)"
    )]
    with pytest.raises(AgentRunError) as error, _connect(
        command, tmp_path, threading.Event(), lambda _: None, started + 2,
    ) as client:
        client.receive()
    assert time.monotonic() - started < 6
    if sys.platform == "win32":
        assert error.value.code == "ERR_AGENT_EXIT"
        assert client.exit_code == 17


def test_papilot_reopen_requires_new_session_after_agent_path_change(tmp_path, monkeypatch):
    workspace = tmp_path / "paper"
    workspace.mkdir()
    session = PapilotSession(workspace, tmp_path / "data", None)
    process = Mock()
    process.poll.return_value = None
    session.process = process
    session.main = "main.tex"
    session.agent_paths = ("old-codex", "", "")
    module = "paperflow.core.papilot_session"
    monkeypatch.setattr(f"{module}._validate", lambda *_: ("main.tex", "commit", "submission/test"))
    monkeypatch.setattr(f"{module}._snapshot", lambda *_: ("commit", "index", "draft"))
    monkeypatch.setattr(f"{module}._environment", lambda *_: {"PAPILOT_CODEX_BIN": "new-codex"})
    with pytest.raises(PapilotSessionError, match="关闭当前 Papilot 窗口"):
        session.open(uuid4())
    assert session.process is process
    process.terminate.assert_not_called()


def test_late_cancellation_keeps_candidate_unpublishable() -> None:
    job = Job(job_id="test", kind="protocol_expand", confirmation=lambda: None)
    job.start()
    assert job.cancel()
    job.succeed({"published": False})
    assert job.status == "failed" and not job.confirm()
    assert job.error and job.error["error_code"] == "ERR_AGENT_CANCELLED"


def test_codex_commentary_does_not_enter_candidate(tmp_path: Path) -> None:
    class Client:
        session_id = None
        model = None
        turn_id = None
        stage = ""

        def request(self, method, **params):
            return {
                "initialize": {},
                "thread/start": {"thread": {"id": "thread"}, "model": "fixture"},
                "turn/start": {"turn": {"id": "turn"}},
            }[method]

        def progress(self, message):
            pass

        def send(self, **message):
            pass

        def receive(self):
            for phase, text in (("commentary", "Looking up evidence"), ("final_answer", BODY)):
                self.event("item/completed", {
                    "threadId": "thread",
                    "item": {"type": "agentMessage", "phase": phase, "text": text},
                })
            self.event("turn/completed", {"threadId": "thread", "turn": {"status": "completed"}})

    config = ProtocolAgentConfig(agent=ProtocolAgent.CODEX)
    answer = _turn(Client(), config, tmp_path, [], "test", 100)
    assert answer == BODY

@pytest.mark.parametrize(("agent", "scenario", "decision"), [
    ("codex", "command", "deny"),
    ("codex", "inside", "allow_once"),
    ("opencode", "inside", "allow_once"),
    ("antigravity", "outside", "deny"),
    ("opencode", "mismatch", "deny"),
    ("opencode", "duplicate", "deny"),
    ("opencode", "inside", "cancel"),
])
def test_author_answers_native_permission_request(
    tmp_path: Path, monkeypatch, agent: str, scenario: str, decision: str,
) -> None:
    prepare(tmp_path)
    write_runtime(tmp_path, [], protocol={"agent": agent}, timeout_seconds=12)
    fixture = Path(__file__).parent / "fixtures" / "e2" / "permission_agent.py"
    monkeypatch.setattr(
        "paperflow.core.agent_protocol._argv",
        lambda _: [sys.executable, str(fixture), agent, scenario],
    )
    before = draft_bytes(tmp_path)
    app = create_app(tmp_path, desktop_mode=True)
    with TestClient(app, base_url="http://127.0.0.1") as client:
        job_id = _start(client)
        job_url = f"/api/jobs/{job_id}"
        action = f"/api/agent/jobs/{job_id}"
        for _ in range(60):
            view = client.get(job_url).json()["job"]
            permission = view.get("permission")
            if permission or view["status"] == "failed":
                break
            time.sleep(0.1)
        assert permission, view
        assert permission["agent"] == agent
        assert permission["read_paths"] == (["note.txt"] if scenario == "inside" else [])
        assert draft_bytes(tmp_path) == before
        assert client.get("/api/slots/english_slot/expand/latest").json()["job"]["job_id"] == job_id
        response = {"request_id": permission["request_id"], "decision": decision}
        assert client.post(action + "/permission", json={
            **response, "request_id": str(uuid4()), "decision": "deny",
        }).status_code == 409
        assert client.post(action + "/permission", json={
            **response, "decision": "deny",
        }, headers={"Origin": "https://example.invalid"}).status_code == 403
        if scenario != "inside":
            assert client.post(action + "/permission", json={
                **response, "decision": "allow_once",
            }).status_code == 409
        assert app.state.jobs.pause() == 1
        if decision == "cancel":
            assert client.post(action + "/cancel", json={}).status_code == 200
        else:
            assert client.post(action + "/permission", json=response).status_code == 200
            assert client.post(action + "/permission", json=response).status_code == 409
        outcome = _wait(client, job_id)
        assert not outcome.get("permission")
        if decision == "allow_once":
            assert outcome["status"] == "succeeded" and outcome["result"]["can_confirm"]
        else:
            code = "ERR_AGENT_CANCELLED" if decision == "cancel" else "ERR_AGENT_PERMISSION_DENIED"
            assert outcome["error"]["error_code"] == code
        assert draft_bytes(tmp_path) == before
