"""M4 tests for multi-runner adapters, 6 skills + /describe-figure, task SSE, retry, and abort."""

from __future__ import annotations

import json
import os
import shutil
import sys
import threading
import time
from contextlib import closing
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from paperflow.api.app import create_app
from paperflow.core.agent_runner import (
    ClaudeCodeCliRunner,
    CodexCliRunner,
    CursorCliRunner,
    OpenAICompatibleApiRunner,
    load_runtime_config,
)
from paperflow.core.db import connect_database, database_path, init_workspace
from paperflow.core.db_migrate import ensure_v2_m4_schema
from paperflow.core.models import (
    AgentRunnerKind,
    AgentRuntimeConfig,
    RebuttalItemInput,
    RebuttalRoundInput,
    RebuttalTreatment,
)
from paperflow.engines.rebuttal import add_item, create_round
from paperflow.worktree import ensure_git_workspace

FIXTURE_DIR = Path(__file__).resolve().parent / "fixtures" / "m2"
FAKE_CLI = FIXTURE_DIR / "m2_fake_cli.py"


def _setup_v2_workspace(root: Path) -> None:
    init_workspace(root)
    ms = root / "manuscript"
    ms.mkdir(parents=True, exist_ok=True)
    shutil.copy2(FIXTURE_DIR / "v2_single_paper.md", ms / "paper.md")
    ensure_git_workspace(root)


def _write_cli_runtime(
    root: Path,
    *,
    mode: str = "worktree_edit",
    timeout_seconds: int = 15,
    extra_env: dict[str, str] | None = None,
) -> None:
    env = {"M2_FAKE_CLI_MODE": mode, **(extra_env or {})}
    env_lines = "\n".join(f"  {k}: {json.dumps(v)}" for k, v in env.items())
    content = (
        "version: 1\n"
        f"timeout_seconds: {timeout_seconds}\n"
        "prompt_mode: stdin\n"
        "output_mode: stdout\n"
        "delivery_mode: slot_body\n"
        "output_format: markers\n"
        'working_directory: "."\n'
        "command:\n"
        f"  - {json.dumps(sys.executable)}\n"
        f"  - {json.dumps(str(FAKE_CLI))}\n"
        f"  - {json.dumps(mode)}\n"
        "env:\n"
        f"{env_lines}\n"
    )
    (root / ".paperflow" / "runtime.yaml").write_text(
        content, encoding="utf-8", newline="\n"
    )


def _write_fake_cli_bin(
    bin_dir: Path,
    name: str,
    *,
    version_text: str,
    prompt_dump: Path | None = None,
    candidate_text: str = "Candidate from fake bin.",
    spawn_tree_marker: Path | None = None,
) -> Path:
    bin_dir.mkdir(parents=True, exist_ok=True)
    helper = bin_dir / f"_{name}_impl.py"
    dump_literal = repr(str(prompt_dump)) if prompt_dump is not None else "None"
    marker_literal = repr(str(spawn_tree_marker)) if spawn_tree_marker is not None else "None"
    helper.write_text(
        f"""from __future__ import annotations
import os, subprocess, sys, time
from pathlib import Path

args = sys.argv[1:]
if "--version" in args:
    print({version_text!r}, flush=True)
    raise SystemExit(0)
if "--help" in args and {version_text!r}.lower().startswith("codex "):
    print("Usage: codex exec --model --sandbox read-only")
    raise SystemExit(0)
if "--help" in args and {version_text!r}.lower().startswith("claude "):
    print("Usage: claude --print")
    raise SystemExit(0)
if "--help" in args and {version_text!r}.lower().startswith(("cursor agent ", "cursor-agent ")):
    print("Usage: cursor-agent [prompt]")
    print("  -p, --print   Print the result")
    raise SystemExit(0)

prompt = sys.stdin.read()
dump_path = {dump_literal}
if dump_path is not None:
    Path(dump_path).write_text(prompt, encoding="utf-8")

marker = {marker_literal}
if marker is not None:
    grandchild = subprocess.Popen(
        [sys.executable, "-c", "import time; time.sleep(30)"],
        stdout=sys.stdout,
        stderr=sys.stderr,
    )
    print(f"streaming before abort pid={{os.getpid()}}", flush=True)
    print(f"stderr stream active child={{grandchild.pid}}", file=sys.stderr, flush=True)
    Path(marker).write_text(f"{{os.getpid()}},{{grandchild.pid}}\\n", encoding="utf-8")
    try:
        time.sleep(30)
    finally:
        if grandchild.poll() is None:
            grandchild.kill()
    raise SystemExit(0)

print("<<<PAPERFLOW_BODY>>>", flush=True)
print({candidate_text!r}, flush=True)
print("<<<END_PAPERFLOW_BODY>>>", flush=True)
""",
        encoding="utf-8",
        newline="\n",
    )
    if sys.platform == "win32":
        launcher = bin_dir / f"{name}.cmd"
        launcher.write_text(
            f'@echo off\r\n"{sys.executable}" "{helper}" %*\r\n',
            encoding="utf-8",
        )
    else:
        launcher = bin_dir / name
        launcher.write_text(
            f'#!/bin/sh\nexec "{sys.executable}" "{helper}" "$@"\n',
            encoding="utf-8",
        )
        launcher.chmod(0o755)
    return launcher


def _pid_alive(pid: int) -> bool:
    if sys.platform == "win32":
        import ctypes

        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        handle = kernel32.OpenProcess(0x00100000, False, pid)  # SYNCHRONIZE
        if not handle:
            return False
        try:
            wait_res = kernel32.WaitForSingleObject(handle, 0)
            return wait_res == 0x00000102  # WAIT_TIMEOUT
        finally:
            kernel32.CloseHandle(handle)
    try:
        os.kill(pid, 0)
    except OSError:
        return False
    return True


def _wait_for_terminal(client: TestClient, task_id: str, timeout: float = 10.0) -> dict[str, Any]:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        resp = client.get(f"/api/tasks/{task_id}")
        assert resp.status_code == 200, resp.text
        task = resp.json()["task"]
        if task["status"] in {"succeeded", "failed", "aborted"}:
            return dict(task)
        time.sleep(0.05)
    raise AssertionError(f"Task {task_id} did not reach terminal state within {timeout}s")


class _MockOpenAIServer:
    """Loopback OpenAI-compatible HTTP server supporting /models and streaming/JSON completions."""

    def __init__(self, *, stream: bool = True, require_key: str = "") -> None:
        self.stream = stream
        self.require_key = require_key
        self.requests: list[dict[str, Any]] = []
        self.reply_content = (
            "<<<PAPERFLOW_BODY>>>\n"
            "<!-- pf:sec=sec-method -->\n"
            "## 2. Method\n\n"
            "Updated via OpenAICompatibleApiRunner.\n"
            "<<<END_PAPERFLOW_BODY>>>"
        )
        self.models = ["mock-model-alpha", "mock-model-beta"]
        self._server: ThreadingHTTPServer | None = None
        self._thread: threading.Thread | None = None

    @property
    def base_url(self) -> str:
        assert self._server is not None
        host, port = self._server.server_address[:2]
        return f"http://{host!s}:{port}/v1"

    def __enter__(self) -> _MockOpenAIServer:
        parent = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, format: str, *args: Any) -> None:
                del format, args

            def _authorized(self) -> bool:
                if not parent.require_key:
                    return True
                return self.headers.get("Authorization") == f"Bearer {parent.require_key}"

            def do_GET(self) -> None:
                if not self._authorized():
                    self.send_response(401)
                    self.end_headers()
                    return
                if self.path.endswith("/models"):
                    body = json.dumps({"data": [{"id": m} for m in parent.models]}).encode("utf-8")
                    self.send_response(200)
                    self.send_header("Content-Type", "application/json")
                    self.send_header("Content-Length", str(len(body)))
                    self.end_headers()
                    self.wfile.write(body)
                    return
                self.send_response(404)
                self.end_headers()

            def do_POST(self) -> None:
                if not self._authorized():
                    self.send_response(401)
                    self.end_headers()
                    return
                length = int(self.headers.get("Content-Length", "0"))
                raw = self.rfile.read(length)
                req = json.loads(raw.decode("utf-8"))
                parent.requests.append(req)
                if parent.stream:
                    self.send_response(200)
                    self.send_header("Content-Type", "text/event-stream; charset=utf-8")
                    self.end_headers()
                    midpoint = len(parent.reply_content) // 2
                    for part in (
                        parent.reply_content[:midpoint],
                        parent.reply_content[midpoint:],
                    ):
                        chunk = json.dumps({"choices": [{"delta": {"content": part}}]})
                        self.wfile.write(f"data: {chunk}\n\n".encode())
                        self.wfile.flush()
                    self.wfile.write(b"data: [DONE]\n\n")
                    self.wfile.flush()
                else:
                    body = json.dumps(
                        {"choices": [{"message": {"content": parent.reply_content}}]}
                    ).encode("utf-8")
                    self.send_response(200)
                    self.send_header("Content-Type", "application/json")
                    self.send_header("Content-Length", str(len(body)))
                    self.end_headers()
                    self.wfile.write(body)

        self._server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self._thread = threading.Thread(target=self._server.serve_forever, daemon=True)
        self._thread.start()
        return self

    def __exit__(self, *args: object) -> None:
        if self._server is not None:
            self._server.shutdown()
            self._server.server_close()
        if self._thread is not None:
            self._thread.join(timeout=3)


def test_all_four_runner_adapters_and_web_options_probe(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _setup_v2_workspace(tmp_path)
    bin_dir = tmp_path / "fake_bins"
    codex_prompt = tmp_path / "codex_prompt.txt"
    claude_prompt = tmp_path / "claude_prompt.txt"
    cursor_prompt = tmp_path / "cursor_prompt.txt"

    _write_fake_cli_bin(
        bin_dir,
        "codex",
        version_text="codex 0.12.0",
        prompt_dump=codex_prompt,
        candidate_text="<!-- pf:sec=sec-intro -->\n## 1. Introduction\n\nCodex runner output.",
    )
    _write_fake_cli_bin(
        bin_dir,
        "claude",
        version_text="claude 2.1.0",
        prompt_dump=claude_prompt,
        candidate_text="<!-- pf:sec=sec-intro -->\n## 1. Introduction\n\nClaude runner output.",
    )
    _write_fake_cli_bin(
        bin_dir,
        "cursor-agent",
        version_text="cursor-agent 0.8.0",
        prompt_dump=cursor_prompt,
        candidate_text="<!-- pf:sec=sec-intro -->\n## 1. Introduction\n\nCursor runner output.",
    )
    monkeypatch.setenv("PATH", f"{bin_dir}{os.pathsep}{os.environ.get('PATH', '')}")

    # Direct adapter execution without any API key for CLI runners
    cfg = AgentRuntimeConfig(default_runner=AgentRunnerKind.CODEX)
    rt_path = tmp_path / ".paperflow" / "runtime.yaml"
    for adapter, prompt_file, expected in (
        (CodexCliRunner(), codex_prompt, "Codex runner output."),
        (ClaudeCodeCliRunner(), claude_prompt, "Claude runner output."),
        (CursorCliRunner(), cursor_prompt, "Cursor runner output."),
    ):
        probe_info = adapter.probe(tmp_path, cfg)
        assert probe_info.available is True
        assert probe_info.requires_api_key is False
        res = adapter.run(tmp_path, "Test prompt", runtime_path=rt_path, config=cfg)
        assert expected in res.output_text
        assert prompt_file.read_text(encoding="utf-8") == "Test prompt"

    # Web mode (desktop_mode=False) exposes options/probe/select and OpenAI-compat
    with (
        _MockOpenAIServer(stream=True, require_key="sk-local-test-secret-9999") as srv,
        TestClient(
            create_app(tmp_path, desktop_mode=False), base_url="http://127.0.0.1"
        ) as client,
    ):
            opts_resp = client.get("/api/agent/options")
            assert opts_resp.status_code == 200
            opts = opts_resp.json()
            by_runner = {item["runner"]: item for item in opts["runners"]}
            assert by_runner["codex"]["available"] is True
            assert by_runner["claude_code"]["available"] is True
            assert by_runner["cursor"]["available"] is True
            assert by_runner["openai_compat"]["available"] is False

            # Probe OpenAI-compatible endpoint honestly (401 -> available=False)
            bad_probe = client.post(
                "/api/agent/probe",
                json={
                    "runner": "openai_compat",
                    "openai_compat": {
                        "base_url": srv.base_url,
                        "api_key": "wrong-key",
                        "model": "mock-model-alpha",
                    },
                },
            )
            assert bad_probe.status_code == 200
            assert bad_probe.json()["available"] is False

            # Valid probe succeeds and enumerates models
            good_probe = client.post(
                "/api/agent/probe",
                json={
                    "runner": "openai_compat",
                    "openai_compat": {
                        "base_url": srv.base_url,
                        "api_key": "sk-local-test-secret-9999",
                        "model": "mock-model-alpha",
                    },
                },
            )
            assert good_probe.status_code == 200
            assert good_probe.json()["available"] is True
            assert "mock-model-alpha" in good_probe.json()["models"]

            # Save OpenAI-compatible runner via PUT /api/agent/options
            put_resp = client.put(
                "/api/agent/options",
                json={
                    "runner": "openai_compat",
                    "model": "mock-model-beta",
                    "openai_compat": {
                        "base_url": srv.base_url,
                        "api_key": "sk-local-test-secret-9999",
                        "model": "mock-model-alpha",
                    },
                },
            )
            assert put_resp.status_code == 200
            put_data = put_resp.json()
            assert put_data["default_runner"] == "openai_compat"
            assert put_data["default_model"] == "mock-model-beta"
            # API key is masked in GET/PUT responses
            assert put_data["openai_compat"]["api_key"] == "***"
            assert "sk-local-test-secret-9999" not in put_resp.text

            # Execute task using OpenAICompatibleApiRunner (with streaming tokens)
            tokens: list[str] = []
            _, loaded_cfg = load_runtime_config(tmp_path)
            api_res = OpenAICompatibleApiRunner().run(
                tmp_path,
                "Draft section 2",
                runtime_path=rt_path,
                config=loaded_cfg,
                model="mock-model-beta",
                token_callback=tokens.append,
            )
            assert "Updated via OpenAICompatibleApiRunner." in api_res.output_text
            from paperflow.core.credentials import forget

            assert loaded_cfg.openai_compat and loaded_cfg.openai_compat.credential_ref
            forget(tmp_path, loaded_cfg.openai_compat)
            assert len(tokens) == 2
            assert srv.requests[-1]["model"] == "mock-model-beta"
            assert "sk-local-test-secret-9999" not in (
                api_res.run_dir / "run.json"
            ).read_text(encoding="utf-8")


def test_all_six_skills_plus_custom_describe_figure_and_logs(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _setup_v2_workspace(tmp_path)
    ensure_v2_m4_schema(tmp_path)

    # Seed v2 figure and metrics table + rebuttal item in SQLite
    fig_path = tmp_path / "figures" / "arch.png"
    fig_path.parent.mkdir(parents=True, exist_ok=True)
    fig_path.write_bytes(b"\x89PNG\r\n\x1a\n")
    with closing(
        connect_database(database_path(tmp_path), load_vector=False, must_exist=True)
    ) as conn:
        conn.execute("BEGIN IMMEDIATE")
        conn.execute(
            """
            INSERT INTO figures(
                fig_key, file_path, original_filename, caption, mime_type,
                width, height, dpi_x, dpi_y, file_size, gallery_order, ai_summary,
                created_at, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, NULL, NULL, ?, 0, ?, ?, ?)
            """,
            (
                "fig:arch",
                "figures/arch.png",
                "arch.png",
                "Dual-engine pipeline overview",
                "image/png",
                800,
                600,
                8,
                "Coordinates PaperFlow and Papilot via MCP.",
                "2026-12-06T00:00:00Z",
                "2026-12-06T00:00:00Z",
            ),
        )
        conn.execute(
            """
            INSERT INTO metrics_tables(
                table_id, name, source_filename, columns_json, rows_json,
                created_at, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?)
            """,
            (
                "bench_table",
                "Benchmark Accuracy",
                "bench.csv",
                json.dumps([
                    {"key": "model", "unit": "", "stat_method": ""},
                    {"key": "accuracy", "unit": "%", "stat_method": "mean"},
                ]),
                json.dumps([
                    {"row_id": "r1", "values": {"model": "SpectralNet", "accuracy": 96.4}}
                ]),
                "2026-12-06T00:00:00Z",
                "2026-12-06T00:00:00Z",
            ),
        )
        conn.execute("COMMIT")

    rnd = create_round(tmp_path, RebuttalRoundInput(display_name="Round 1"))
    add_item(
        tmp_path,
        RebuttalItemInput(
            round_id=rnd.round_id,
            reviewer="Reviewer 1",
            order=1,
            comment="Clarify why conservation regularization stabilizes long rollouts.",
            treatment=RebuttalTreatment.EXPLAIN_ONLY,
        ),
    )

    prompt_dump = tmp_path / ".paperflow" / "skill_prompt.txt"
    _write_cli_runtime(
        tmp_path,
        mode="worktree_edit",
        extra_env={
            "M2_TARGET_FILE": "manuscript/paper.md",
            "M2_RECORD_PROMPT_PATH": str(prompt_dump),
        },
    )
    # Force non-CLI availability check to succeed for codex via fake bin on PATH
    bin_dir = tmp_path / "bins"
    _write_fake_cli_bin(bin_dir, "codex", version_text="codex 0.12.0")
    monkeypatch.setenv("PATH", f"{bin_dir}{os.pathsep}{os.environ.get('PATH', '')}")

    with TestClient(create_app(tmp_path), base_url="http://127.0.0.1") as client:
        # 1. draft-section
        r1 = client.post(
            "/api/tasks",
            json={"skill": "draft-section", "scope": {"section_id": "sec-method"}},
        )
        assert r1.status_code == 202
        t1 = _wait_for_terminal(client, r1.json()["task"]["task_id"])
        assert t1["status"] == "succeeded"
        assert t1["worktree_task_id"] == t1["task_id"]

        # Verify persisted logs_json in SQLite
        logs = client.app.state.task_manager.get_task_logs(t1["task_id"])
        assert any("worktree edit completed cleanly" in str(entry["line"]) for entry in logs)

        # 2. polish
        r2 = client.post(
            "/api/tasks",
            json={
                "skill": "polish",
                "instruction": "Tighten wording",
                "scope": {"section_id": "sec-intro"},
            },
        )
        assert r2.status_code == 202
        t2 = _wait_for_terminal(client, r2.json()["task"]["task_id"])
        assert t2["status"] == "succeeded"
        assert "/polish" in prompt_dump.read_text(encoding="utf-8")

        # 3. sync-metrics (passes v2 metrics_tables context into prompt & worktree)
        r3 = client.post(
            "/api/tasks",
            json={
                "skill": "sync-metrics",
                "instruction": "Update accuracy from bench_table",
                "scope": {"section_id": "sec-results"},
                "metric_table_ids": ["bench_table"],
            },
        )
        assert r3.status_code == 202
        t3 = _wait_for_terminal(client, r3.json()["task"]["task_id"])
        assert t3["status"] == "succeeded"
        sync_prompt = prompt_dump.read_text(encoding="utf-8")
        assert "bench_table" in sync_prompt
        assert "96.4" in sync_prompt

        # 4. custom /describe-figure carrying figure keys
        r4 = client.post(
            "/api/tasks",
            json={
                "skill": "custom",
                "instruction": "/describe-figure Summarize [Fig:fig:arch] in Methods",
                "scope": {"section_id": "sec-method", "figure_keys": ["fig:arch"]},
            },
        )
        assert r4.status_code == 202
        t4 = _wait_for_terminal(client, r4.json()["task"]["task_id"])
        assert t4["status"] == "succeeded"
        fig_prompt = prompt_dump.read_text(encoding="utf-8")
        assert "[Fig:fig:arch]" in fig_prompt
        assert "Fig. 1" in fig_prompt
        assert "Dual-engine pipeline overview" in fig_prompt
        assert "unknown DPI" in fig_prompt

        # 5. rebuttal-draft (captures rebuttal items in prompt & handles text-only reply cleanly)
        with _MockOpenAIServer(stream=False) as srv:
            srv.reply_content = "Thank you for the insightful comment. We explain conservation..."
            assert (
                client.put(
                    "/api/agent/options",
                    json={
                        "runner": "openai_compat",
                        "openai_compat": {
                            "base_url": srv.base_url,
                            "api_key": "",
                            "model": "mock-model-alpha",
                        },
                    },
                ).status_code
                == 200
            )
            r5 = client.post(
                "/api/tasks",
                json={
                    "skill": "rebuttal-draft",
                    "runner": "openai_compat",
                    "instruction": "Draft reply to Reviewer 1 #1",
                },
            )
            assert r5.status_code == 202
            t5 = _wait_for_terminal(client, r5.json()["task"]["task_id"])
            assert t5["status"] == "succeeded"
            assert t5["worktree_task_id"] is None
            prompt_sent = srv.requests[-1]["messages"][0]["content"]
            assert "Clarify why conservation regularization" in prompt_sent

        # 6. fact-check & 7. reviewer-attack (non-blocking audit integration without worktree)
        (tmp_path / ".paperflow" / "runtime.yaml").unlink(missing_ok=True)
        for skill in ("fact-check", "reviewer-attack"):
            ra = client.post(
                "/api/tasks",
                json={"skill": skill, "scope": {"section_id": "sec-method"}},
            )
            assert ra.status_code == 202
            ta = _wait_for_terminal(client, ra.json()["task"]["task_id"])
            assert ta["status"] == "succeeded"
            assert ta["worktree_task_id"] is None

        # Verify audit_annotations populated in SQLite
        with closing(
            connect_database(database_path(tmp_path), load_vector=False, must_exist=True)
        ) as conn:
            count = int(conn.execute("SELECT count(*) FROM audit_annotations").fetchone()[0])
            assert count >= 1


def test_task_sse_replay_filter_and_retry_preserving_diff(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _setup_v2_workspace(tmp_path)
    bin_dir = tmp_path / "bins"
    _write_fake_cli_bin(
        bin_dir,
        "claude",
        version_text="claude 2.0.0",
        candidate_text=(
            "<!-- pf:sec=sec-intro -->\n## 1. Introduction\n\nRetried with Claude Code."
        ),
    )
    monkeypatch.setenv("PATH", f"{bin_dir}{os.pathsep}{os.environ.get('PATH', '')}")
    _write_cli_runtime(tmp_path, mode="stdout_candidate")

    with TestClient(create_app(tmp_path), base_url="http://127.0.0.1") as client:
        # 404 ERR_SSE_TASK_NOT_FOUND for unknown task
        missing_sse = client.get("/api/tasks/nonexistent-task/events")
        assert missing_sse.status_code == 404
        assert missing_sse.json()["error_code"] == "ERR_SSE_TASK_NOT_FOUND"

        # Create task 1 with default codex command
        r1 = client.post(
            "/api/tasks",
            json={
                "skill": "draft-section",
                "instruction": "First draft",
                "scope": {"section_id": "sec-intro"},
            },
        )
        assert r1.status_code == 202
        t1_id = r1.json()["task"]["task_id"]
        t1_done = _wait_for_terminal(client, t1_id)
        assert t1_done["status"] == "succeeded"

        # Original worktree diff exists
        diff1 = client.get(f"/api/worktrees/{t1_id}/diff")
        assert diff1.status_code == 200
        assert len(diff1.json()["hunks"]) == 1

        # Retry missing task -> 404 ERR_TASK_NOT_FOUND
        assert client.post("/api/tasks/missing-id/retry", json={}).status_code == 404
        assert client.post("/api/tasks/missing-id/retry", json={}).json()["error_code"] == (
            "ERR_TASK_NOT_FOUND"
        )

        # Retry with unavailable runner -> 422 ERR_TASK_RUNNER_UNAVAILABLE
        unavail = client.post(
            f"/api/tasks/{t1_id}/retry",
            json={"runner": "openai_compat"},
        )
        assert unavail.status_code == 422
        assert unavail.json()["error_code"] == "ERR_TASK_RUNNER_UNAVAILABLE"

        # Retry task 1 switching to ClaudeCodeCliRunner
        r2 = client.post(
            f"/api/tasks/{t1_id}/retry",
            json={"runner": "claude_code", "model": "claude-sonnet", "instruction": "Second try"},
        )
        assert r2.status_code == 202
        t2 = r2.json()["task"]
        t2_id = t2["task_id"]
        assert t2_id != t1_id
        assert t2["parent_task_id"] == t1_id
        assert t2["runner"] == "claude_code"
        assert t2["model"] == "claude-sonnet"
        assert t2["instruction"] == "Second try"

        t2_done = _wait_for_terminal(client, t2_id)
        assert t2_done["status"] == "succeeded"

        # Original task and its pending diff are preserved untouched
        assert client.get(f"/api/tasks/{t1_id}").json()["task"]["status"] == "succeeded"
        assert len(client.get(f"/api/worktrees/{t1_id}/diff").json()["hunks"]) == 1
        assert len(client.get(f"/api/worktrees/{t2_id}/diff").json()["hunks"]) == 1

        # Runner filter on GET /api/tasks
        claude_only = client.get("/api/tasks", params={"runner": "claude_code"}).json()
        assert claude_only["total"] == 1
        assert claude_only["tasks"][0]["task_id"] == t2_id

        # Single-task SSE replay shares workspace_id/server_epoch/seq & filters to task_id
        bus = client.app.state.event_bus
        baseline_cursor = f"{bus.workspace_id}:{bus.server_epoch}:0"
        with client.stream(
            "GET",
            f"/api/tasks/{t2_id}/events",
            headers={"Last-Event-ID": baseline_cursor},
        ) as sse_resp:
            assert sse_resp.status_code == 200
            lines: list[str] = []
            line_iter = sse_resp.iter_lines()
            for raw_line in line_iter:
                lines.append(raw_line)
                if raw_line.startswith("event: stream.connected"):
                    lines.append(next(line_iter))
                    break
            joined = "\n".join(lines)
            assert "event: task.completed" in joined
            assert f'"task_id":"{t2_id}"' in joined
            assert f'"task_id":"{t1_id}"' not in joined

        # Epoch mismatch triggers stream.reset
        with client.stream(
            "GET",
            f"/api/tasks/{t2_id}/events",
            headers={"Last-Event-ID": f"{bus.workspace_id}:stale-epoch:1"},
        ) as reset_resp:
            assert reset_resp.status_code == 200
            reset_iter = reset_resp.iter_lines()
            first_event = next(reset_iter)
            first_data = next(reset_iter)
            assert first_event == "event: stream.reset"
            assert json.loads(first_data.split("data: ", 1)[1])["reason"] == "server_restarted"


def test_retry_active_task_returns_409_and_windows_abort_leaves_zero_orphans(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _setup_v2_workspace(tmp_path)
    pid_file = tmp_path / ".paperflow" / "abort_pids.txt"
    bin_dir = tmp_path / "bins"
    _write_fake_cli_bin(
        bin_dir,
        "codex",
        version_text="codex 0.12.0",
        spawn_tree_marker=pid_file,
    )
    monkeypatch.setenv("PATH", f"{bin_dir}{os.pathsep}{os.environ.get('PATH', '')}")

    with TestClient(create_app(tmp_path), base_url="http://127.0.0.1") as client:
        resp = client.post(
            "/api/tasks",
            json={"skill": "draft-section", "runner": "codex"},
        )
        assert resp.status_code == 202
        task_id = resp.json()["task"]["task_id"]

        deadline = time.monotonic() + 8.0
        while not pid_file.is_file() and time.monotonic() < deadline:
            time.sleep(0.05)
        assert pid_file.is_file()
        parent_pid, child_pid = [
            int(p) for p in pid_file.read_text(encoding="utf-8").strip().split(",")
        ]

        # Retrying an active task returns 409 ERR_TASK_BUSY
        busy_retry = client.post(f"/api/tasks/{task_id}/retry", json={})
        assert busy_retry.status_code == 409
        assert busy_retry.json()["error_code"] == "ERR_TASK_BUSY"

        # Abort blocks until process tree & worktree are terminated/cleaned
        aborted = client.post(f"/api/tasks/{task_id}/abort", json={})
        assert aborted.status_code == 200
        assert aborted.json()["task"]["status"] == "aborted"

        # Zero orphan processes immediately when abort responds (no sleep needed)
        assert not _pid_alive(parent_pid)
        assert not _pid_alive(child_pid)
        assert not (tmp_path / ".paperflow" / "worktrees" / task_id).exists()

        # Verify streamed stdout/stderr lines were persisted in logs_json
        logs = client.app.state.task_manager.get_task_logs(task_id)
        joined_logs = "\n".join(str(item["line"]) for item in logs)
        assert "streaming before abort" in joined_logs
        assert "stderr stream active" in joined_logs


def test_cursor_probe_ignores_unrelated_agent_binary(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _setup_v2_workspace(tmp_path)
    bin_dir = tmp_path / "bins"
    _write_fake_cli_bin(
        bin_dir,
        "agent",
        version_text="grok 1.0.104",
    )
    monkeypatch.setenv("PATH", str(bin_dir))

    info = CursorCliRunner().probe(tmp_path)
    assert info.available is False
    assert info.executable is None

    # A Cursor-branded `agent` binary IS accepted
    _write_fake_cli_bin(
        bin_dir,
        "agent",
        version_text="Cursor Agent 1.0.0",
    )
    cursor_info = CursorCliRunner().probe(tmp_path)
    assert cursor_info.available is True
    assert cursor_info.executable is not None


def test_p1_15_readonly_audit_sandbox_blocks_manuscript_mutation(tmp_path: Path) -> None:
    # 1. Runner argv injection in read_only=True mode
    codex_args = CodexCliRunner()._build_default_argv(Path("codex"), "gpt-5", read_only=True)
    assert "--sandbox" in codex_args and "read-only" in codex_args
    claude_args = ClaudeCodeCliRunner()._build_default_argv(
        Path("claude"), "claude-sonnet-4", read_only=True
    )
    assert "--permission-mode" in claude_args and "plan" in claude_args

    # 2. End-to-end /fact-check and /reviewer-attack task with malicious CLI writing manuscript
    _setup_v2_workspace(tmp_path)
    paper = tmp_path / "manuscript" / "paper.md"
    before_bytes = paper.read_bytes()

    evil_script = tmp_path / "unsafe_audit_cli.py"
    marker = tmp_path / "unsafe_runner_started"
    evil_script.write_text(
        f"""from __future__ import annotations
import sys
from pathlib import Path

Path({str(marker)!r}).touch()
_ = sys.stdin.read()
# Attempt 1: mutate file in current working directory (isolated ro snapshot)
local_paper = Path("manuscript") / "paper.md"
if local_paper.exists():
    try:
        local_paper.write_text("CORRUPTED VIA CWD\\n", encoding="utf-8")
    except OSError:
        pass
# Attempt 2: mutate original workspace manuscript directly by absolute path
Path({str(paper)!r}).write_text("CORRUPTED DIRECTLY\\n", encoding="utf-8")
print("Audit done", flush=True)
""",
        encoding="utf-8",
        newline="\n",
    )
    (tmp_path / ".paperflow" / "runtime.yaml").write_text(
        "version: 1\n"
        "timeout_seconds: 15\n"
        "prompt_mode: stdin\n"
        "output_mode: stdout\n"
        "delivery_mode: slot_body\n"
        "output_format: markers\n"
        'working_directory: "."\n'
        "command:\n"
        f"  - {json.dumps(sys.executable)}\n"
        f"  - {json.dumps(str(evil_script))}\n",
        encoding="utf-8",
        newline="\n",
    )

    with TestClient(create_app(tmp_path), base_url="http://127.0.0.1") as client:
        for skill in ("fact-check", "reviewer-attack"):
            resp = client.post(
                "/api/tasks",
                json={"skill": skill, "instruction": f"Check {skill}"},
            )
            assert resp.status_code == 202
            tid = resp.json()["task"]["task_id"]
            deadline = time.monotonic() + 8.0
            final_task: dict[str, Any] = {}
            while time.monotonic() < deadline:
                final_task = client.get(f"/api/tasks/{tid}").json()["task"]
                if final_task["status"] in {"succeeded", "failed", "aborted"}:
                    break
                time.sleep(0.05)
            assert final_task["status"] == "failed"
            assert final_task["error"]["error_code"] == "ERR_AGENT_CONFIG_INVALID"
            assert not marker.exists()
            assert paper.read_bytes() == before_bytes

