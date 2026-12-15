"""M2 tests for SSE handoff, persistent AgentTask CLI lifecycle, cleanup, and read-only MCP."""

from __future__ import annotations

import asyncio
import json
import os
import shutil
import sys
import time
from contextlib import closing
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from paperflow.api.app import create_app
from paperflow.core.db import init_workspace
from paperflow.core.events import (
    DEFAULT_BUFFER_MAX_EVENTS,
    WorkspaceEventBus,
    compute_workspace_id,
)
from paperflow.mcp_server.server import create_server
from paperflow.worktree import ensure_git_workspace

FIXTURE_DIR = Path(__file__).resolve().parent / "fixtures" / "m2"
FAKE_CLI = FIXTURE_DIR / "m2_fake_cli.py"


def _write_m2_runtime(
    root: Path,
    *,
    mode: str,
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
        "working_directory: \".\"\n"
        "command:\n"
        f"  - {json.dumps(sys.executable)}\n"
        f"  - {json.dumps(str(FAKE_CLI))}\n"
        f"  - {json.dumps(mode)}\n"
        "env:\n"
        f"{env_lines}\n"
    )
    (root / ".paperflow" / "runtime.yaml").write_text(content, encoding="utf-8", newline="\n")


def _setup_v2_workspace(root: Path) -> None:
    init_workspace(root)
    ms = root / "manuscript"
    ms.mkdir(parents=True, exist_ok=True)
    shutil.copy2(FIXTURE_DIR / "v2_single_paper.md", ms / "paper.md")
    ensure_git_workspace(root)


def _pid_alive(pid: int) -> bool:
    if sys.platform == "win32":
        import ctypes

        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        handle = kernel32.OpenProcess(0x00100000, False, pid)  # SYNCHRONIZE
        if not handle:
            return False
        try:
            wait_res = kernel32.WaitForSingleObject(handle, 0)
            return wait_res == 0x00000102  # WAIT_TIMEOUT -> still running
        finally:
            kernel32.CloseHandle(handle)
    try:
        os.kill(pid, 0)
    except OSError:
        return False
    return True


def _wait_for_terminal(client: TestClient, task_id: str, timeout: float = 10.0) -> dict:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        resp = client.get(f"/api/tasks/{task_id}")
        assert resp.status_code == 200
        task = resp.json()["task"]
        if task["status"] in {"succeeded", "failed", "aborted"}:
            return task
        time.sleep(0.05)
    raise AssertionError(f"Task {task_id} did not reach terminal state within {timeout}s")


def test_sse_composite_cursor_replay_reset_handoff_and_workspace_switch(tmp_path: Path) -> None:
    ws_a = tmp_path / "ws_a"
    ws_b = tmp_path / "ws_b"
    ws_a.mkdir()
    ws_b.mkdir()

    bus_a = WorkspaceEventBus(ws_a, max_events=DEFAULT_BUFFER_MAX_EVENTS)

    async def _exercise_bus() -> None:
        loop = asyncio.get_running_loop()

        # 1. Initial connection emits stream.connected with latest_event_id = 0
        sub1 = bus_a.subscribe(loop)
        first_frame = sub1.queue.get_nowait()
        assert "event: stream.connected" in first_frame
        assert "id:" not in first_frame
        conn_payload = json.loads(first_frame.split("data: ", 1)[1])
        assert conn_payload["workspace_id"] == compute_workspace_id(ws_a)
        assert conn_payload["latest_event_id"] == 0
        bus_a.unsubscribe(sub1)

        # Publish 3 events (1=document, 2=task, 3=worktree)
        e1 = bus_a.publish("resource.invalidated", payload={"paths": ["/api/document"]})
        e2 = bus_a.publish("task.started", task_id="t1", payload={"task_id": "t1"})
        e3 = bus_a.publish(
            "worktree.diff_ready",
            task_id="t1",
            payload={"task_id": "t1", "worktree_task_id": "t1"},
        )
        assert e1.event_id == 1 and e2.event_id == 2 and e3.event_id == 3

        # 2. Reconnect with Last-Event-ID at seq=1 + topic filter -> replays task only
        sub2 = bus_a.subscribe(loop, topics={"task"}, last_event_id=e1.cursor_id)
        replayed = sub2.queue.get_nowait()
        assert f"id: {e2.cursor_id}" in replayed
        assert "event: task.started" in replayed
        connected = sub2.queue.get_nowait()
        assert "event: stream.connected" in connected
        assert sub2.queue.empty()
        bus_a.unsubscribe(sub2)

        # 3. Reset reasons: invalid_cursor, server_restarted, workspace_changed
        for bad_cursor, expected_reason in [
            ("malformed", "invalid_cursor"),
            (f"{bus_a.workspace_id}:{bus_a.server_epoch}:999", "invalid_cursor"),
            (f"{bus_a.workspace_id}:different-epoch:1", "server_restarted"),
            (f"{compute_workspace_id(ws_b)}:{bus_a.server_epoch}:1", "workspace_changed"),
        ]:
            sub_reset = bus_a.subscribe(loop, last_event_id=bad_cursor)
            frame = sub_reset.queue.get_nowait()
            assert "event: stream.reset" in frame
            payload = json.loads(frame.split("data: ", 1)[1])
            assert payload["reason"] == expected_reason
            bus_a.unsubscribe(sub_reset)

        # 4. Ring buffer overflow triggers stream.reset(reason="buffer_overflow")
        small_bus = WorkspaceEventBus(ws_a, max_events=3)
        first = small_bus.publish("task.queued", task_id="t1", payload={})
        for _ in range(4):
            small_bus.publish("task.log", task_id="t1", payload={})
        sub_over = small_bus.subscribe(loop, last_event_id=first.cursor_id)
        over_frame = sub_over.queue.get_nowait()
        assert "event: stream.reset" in over_frame
        assert json.loads(over_frame.split("data: ", 1)[1])["reason"] == "buffer_overflow"
        small_bus.unsubscribe(sub_over)

        # 5. Atomic snapshot_with_cursor watermark excludes concurrent event seq > watermark
        snap_val, cursor = bus_a.snapshot_with_cursor(lambda: "snapshot-body")
        assert snap_val == "snapshot-body"
        assert cursor.event_id == 3

    asyncio.run(_exercise_bus())

    # HTTP GET /api/events headers verification
    _setup_v2_workspace(ws_a)
    with (
        TestClient(create_app(ws_a), base_url="http://127.0.0.1") as client,
        client.stream("GET", "/api/events") as stream_resp,
    ):
        assert stream_resp.status_code == 200
        assert stream_resp.headers["cache-control"] == "no-cache, no-store"
        assert stream_resp.headers["x-accel-buffering"] == "no"
        line = next(stream_resp.iter_lines())
        assert line.startswith("event: stream.connected")


def test_task_draft_section_and_full_custom_preserve_context_via_fake_cli(tmp_path: Path) -> None:
    _setup_v2_workspace(tmp_path)
    prompt_dump = tmp_path / ".paperflow" / "captured_prompt.txt"
    old_line = "Boundary forcing terms are regularized through conservation constraints."
    new_line = "Conservation-constrained spectral operators stabilize multi-step rollouts."
    _write_m2_runtime(
        tmp_path,
        mode="worktree_edit",
        extra_env={
            "M2_TARGET_FILE": "manuscript/paper.md",
            "M2_REPLACE_OLD": old_line,
            "M2_REPLACE_NEW": new_line,
            "M2_RECORD_PROMPT_PATH": str(prompt_dump),
        },
    )

    with TestClient(create_app(tmp_path), base_url="http://127.0.0.1") as client:
        # Whole-chapter draft-section task in Method section
        create_resp = client.post(
            "/api/tasks",
            json={
                "skill": "draft-section",
                "instruction": "Strengthen operator formulation cleanly",
                "scope": {"file_path": "manuscript/paper.md", "section_id": "sec-method"},
                "ref_keys": ["Hulse2009"],
            },
        )
        assert create_resp.status_code == 202
        task_id = create_resp.json()["task"]["task_id"]

        done = _wait_for_terminal(client, task_id)
        assert done["status"] == "succeeded"
        assert done["worktree_task_id"] == task_id

        # Prompt assembled outline + context + target section + ref keys
        recorded_prompt = prompt_dump.read_text(encoding="utf-8")
        assert "1. Introduction" in recorded_prompt
        assert "2. Method" in recorded_prompt
        assert "3. Results" in recorded_prompt
        assert "Hulse2009" in recorded_prompt
        assert "Strengthen operator formulation cleanly" in recorded_prompt

        # BlockDiffDocument exposes hunk cleanly without touching main manuscript on disk
        diff = client.get(f"/api/worktrees/{task_id}/diff").json()
        assert len(diff["hunks"]) == 1
        assert "stabilize multi-step rollouts" in diff["hunks"][0]["after_markdown"]
        assert "stabilize multi-step rollouts" not in (
            tmp_path / "manuscript" / "paper.md"
        ).read_text(encoding="utf-8")


def test_task_snapshots_uncommitted_manuscript(tmp_path: Path) -> None:
    init_workspace(tmp_path)
    manuscript = tmp_path / "manuscript/paper.md"
    manuscript.parent.mkdir()
    deleted = manuscript.parent / "retired.md"
    deleted.write_text("# Retired chapter\n", encoding="utf-8")
    original_head = ensure_git_workspace(tmp_path)
    deleted.unlink()
    shutil.copy2(FIXTURE_DIR / "v2_single_paper.md", manuscript)
    original = manuscript.read_text(encoding="utf-8")
    _write_m2_runtime(tmp_path, mode="stdout_candidate")
    with TestClient(create_app(tmp_path), base_url="http://127.0.0.1") as client:
        response = client.post("/api/tasks", json={
            "skill": "draft-section",
            "scope": {"section_id": "sec-intro"},
        })
        assert response.status_code == 202
        task_id = response.json()["task"]["task_id"]
        assert _wait_for_terminal(client, task_id)["status"] == "succeeded"
        diff = client.get(f"/api/worktrees/{task_id}/diff").json()
        assert diff["current_head_commit"] == original_head
        assert diff["base_commit"] != original_head
        assert not (tmp_path / ".paperflow/worktrees" / task_id / "manuscript/retired.md").exists()
        assert len(diff["hunks"]) == 1
        assert diff["hunks"][0]["section_id"] == "sec-intro"
        assert "Drafted from stdout candidate" in diff["hunks"][0]["after_markdown"]
        assert "<!-- pf:sec=sec-method -->" in diff["hunks"][0]["unified_patch"]
        assert manuscript.read_text(encoding="utf-8") == original


def test_unmarked_diagnostic_does_not_create_a_manuscript_diff(tmp_path: Path) -> None:
    _setup_v2_workspace(tmp_path)
    _write_m2_runtime(tmp_path, mode="stdout_diagnostic")
    manuscript = tmp_path / "manuscript/paper.md"
    original = manuscript.read_bytes()
    with TestClient(create_app(tmp_path), base_url="http://127.0.0.1") as client:
        response = client.post("/api/tasks", json={
            "skill": "draft-section",
            "scope": {"section_id": "sec-method"},
        })
        assert response.status_code == 202
        task_id = response.json()["task"]["task_id"]
        task = _wait_for_terminal(client, task_id)
        assert task["status"] == "failed"
        assert task["error"]["error_code"] == "ERR_AGENT_OUTPUT_INVALID"
        assert not (tmp_path / ".paperflow/worktrees" / task_id).exists()
        assert manuscript.read_bytes() == original


@pytest.mark.parametrize(("mode", "fragment", "offset", "expected_prefix"), [
    ("selection_candidate", "a`b", 0, "Choose "),
    ("worktree_edit", "a`b", 0, "Choose "),
    ("worktree_edit", "a`b", 2, "Choose `` a` ``"),
    ("selection_candidate", "Important", 3, "Choose ``a`b`` and **Imp**"),
    ("selection_candidate", "REWRITE_CODE", 0, "~~~python\nKEEP_CODE = 1\n~~~\n\n"),
    ("worktree_edit", "REWRITE_CODE", 0, "~~~python\nKEEP_CODE = 1\n~~~\n\n"),
])
def test_cross_paragraph_selection_preserves_unselected_formatting(
    tmp_path: Path, fragment: str, offset: int, mode: str, expected_prefix: str,
) -> None:
    _setup_v2_workspace(tmp_path)
    rel = "manuscript/paper.md"
    manuscript = tmp_path / rel
    first = (
        "~~~python\nKEEP_CODE = 1\nREWRITE_CODE = 2\n~~~"
        if fragment == "REWRITE_CODE" else "Choose ``a`b`` and **Important** context."
    )
    untouched = "\n\nKeep this paragraph.\n"
    original = f"# Method\n\n{first}\n\nInspect next.{untouched}"
    manuscript.write_text(original, encoding="utf-8")
    start = original.index(fragment) + offset
    end = original.index("Inspect next.") + len("Inspect next.")
    _write_m2_runtime(tmp_path, mode=mode, extra_env={
        "M2_REPLACE_OLD": original[start:end], "M2_REPLACE_NEW": "Rewritten text.",
    })
    with TestClient(create_app(tmp_path), base_url="http://127.0.0.1") as client:
        response = client.post("/api/tasks", json={
            "skill": "custom",
            "instruction": "Rewrite the selected text",
            "scope": {"file_path": rel, "selection": {"start": start, "end": end}},
        })
        assert response.status_code == 202
        task_id = response.json()["task"]["task_id"]
        assert _wait_for_terminal(client, task_id)["status"] == "succeeded"
        diff = client.get(f"/api/worktrees/{task_id}/diff").json()
        accepted = client.post(f"/api/worktrees/{task_id}/accept", json={
            "scope": "task",
            "expected_base_commit": diff["base_commit"],
            "expected_head_commit": diff["current_head_commit"],
            "expected_doc_sha256": diff["current_doc_sha256"],
        })
        assert accepted.status_code == 200, accepted.text
        assert manuscript.read_text(encoding="utf-8") == (
            "# Method\n\n" + expected_prefix + "Rewritten text." + untouched
        )


def test_task_failure_redacts_secrets_and_cleans_worktree(tmp_path: Path) -> None:
    _setup_v2_workspace(tmp_path)
    # argv selects fail. Keep the protected environment value distinct from "failure".
    _write_m2_runtime(tmp_path, mode="fail", extra_env={"M2_FAKE_CLI_MODE": "fixtureErrorMode"})

    with TestClient(create_app(tmp_path), base_url="http://127.0.0.1") as client:
        resp = client.post("/api/tasks", json={"skill": "custom", "instruction": "rewrite full"})
        assert resp.status_code == 202
        task_id = resp.json()["task"]["task_id"]

        done = _wait_for_terminal(client, task_id)
        assert done["status"] == "failed"
        assert done["error"]["error_code"] == "ERR_AGENT_EXIT"
        # Credentials redacted before error serialization
        assert "super-secret-should-be-redacted" not in json.dumps(done)
        assert "sk-1234567890abcdef1234567890" not in json.dumps(done)
        with closing(client.app.state.task_manager._open_db()) as conn:
            stored = conn.execute(
                "SELECT logs_json, error_json FROM agent_tasks WHERE task_id=?", (task_id,)
            ).fetchone()
            assert "onlyFake" not in stored[0] + stored[1]
            assert "fatal: simulated CLI runner failure" in stored[0]
            assert stored[0].count("[redacted]") >= 4
        # Worktree directory reclaimed cleanly on failure
        assert not (tmp_path / ".paperflow" / "worktrees" / task_id).exists()


def test_task_abort_and_timeout_reclaim_process_tree_and_worktree(tmp_path: Path) -> None:
    _setup_v2_workspace(tmp_path)
    pid_file = tmp_path / ".paperflow" / "pids.txt"
    _write_m2_runtime(
        tmp_path,
        mode="hang_tree",
        timeout_seconds=20,
        extra_env={"M2_CHILD_PID_FILE": str(pid_file)},
    )

    with TestClient(create_app(tmp_path), base_url="http://127.0.0.1") as client:
        resp = client.post("/api/tasks", json={"skill": "custom", "instruction": "hang for abort"})
        assert resp.status_code == 202
        task_id = resp.json()["task"]["task_id"]

        # Wait until grandchild process wrote its PID
        deadline = time.monotonic() + 5.0
        while not pid_file.is_file() and time.monotonic() < deadline:
            time.sleep(0.05)
        assert pid_file.is_file()
        parent_pid, child_pid = [
            int(x) for x in pid_file.read_text(encoding="utf-8").strip().split(",")
        ]

        # Same-scope concurrent task is rejected with 409 ERR_TASK_BUSY while running
        busy = client.post("/api/tasks", json={"skill": "custom", "instruction": "overlap"})
        assert busy.status_code == 409
        assert busy.json()["error_code"] == "ERR_TASK_BUSY"

        # Abort terminates the whole process tree and cleans up temporary worktree
        aborted = client.post(f"/api/tasks/{task_id}/abort", json={})
        assert aborted.status_code == 200
        assert aborted.json()["task"]["status"] == "aborted"
        assert not (tmp_path / ".paperflow" / "worktrees" / task_id).exists()

        # Aborting an already-terminal task returns 409 ERR_TASK_NOT_ABORTABLE
        second = client.post(f"/api/tasks/{task_id}/abort", json={})
        assert second.status_code == 409
        assert second.json()["error_code"] == "ERR_TASK_NOT_ABORTABLE"

        time.sleep(0.2)
        assert not _pid_alive(parent_pid)
        assert not _pid_alive(child_pid)

        # Now test timeout reclamation with 1-second runtime timeout
        pid_file.unlink(missing_ok=True)
        _write_m2_runtime(
            tmp_path,
            mode="hang_tree",
            timeout_seconds=1,
            extra_env={"M2_CHILD_PID_FILE": str(pid_file)},
        )
        t2_resp = client.post("/api/tasks", json={"skill": "custom", "instruction": "timeout test"})
        t2_id = t2_resp.json()["task"]["task_id"]
        t2_done = _wait_for_terminal(client, t2_id, timeout=10.0)
        assert t2_done["status"] == "failed"
        assert t2_done["error"]["error_code"] == "ERR_AGENT_TIMEOUT"
        assert not (tmp_path / ".paperflow" / "worktrees" / t2_id).exists()


@pytest.mark.skipif(sys.platform != "win32", reason="checks Windows Job Object ownership")
def test_failing_cli_cannot_leave_child_running(tmp_path: Path) -> None:
    _setup_v2_workspace(tmp_path)
    pid_file = tmp_path / ".paperflow/pids.txt"
    _write_m2_runtime(tmp_path, mode="fail_tree", extra_env={"M2_CHILD_PID_FILE": str(pid_file)})
    with TestClient(create_app(tmp_path), base_url="http://127.0.0.1") as client:
        response = client.post(
            "/api/tasks", json={"skill": "custom", "instruction": "exit on failure"},
        )
        assert response.status_code == 202
        task_id = response.json()["task"]["task_id"]
        state = _wait_for_terminal(client, task_id)
        assert state["status"] == "failed"
        assert state["error"]["error_code"] == "ERR_AGENT_EXIT"
        parent, child = map(int, pid_file.read_text(encoding="utf-8").strip().split(","))
        assert not _pid_alive(parent)
        assert not _pid_alive(child)
        assert not (tmp_path / ".paperflow/worktrees" / task_id).exists()


def test_workspace_read_only_mcp_exposes_only_readonly_tools(tmp_path: Path) -> None:
    _setup_v2_workspace(tmp_path)
    mcp = create_server(workspace=tmp_path, slot=None, read_only=True)
    tools = asyncio.run(mcp.list_tools())
    # FastMCP may return Tool objects or strings depending on version
    names = {t.name if hasattr(t, "name") else str(t) for t in tools}
    expected = {"search_library", "read_ref_page", "get_asset_fact"}
    assert expected.issubset(names)
    assert "emit_evidence_card" not in names
    assert "sync_bibtex" not in names
    assert "finalize_slot_audit" not in names
