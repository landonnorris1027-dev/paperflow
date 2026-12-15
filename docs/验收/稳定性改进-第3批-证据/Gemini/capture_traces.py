"""Generate sanitized runtime trace evidence for Batch 3 (Tasks 12, 13, 14, 25)."""

from __future__ import annotations

import hashlib
import json
import os
import subprocess
import sys
import tempfile
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from typing import Any
from urllib import request as url_request

REPO_ROOT = Path(__file__).resolve().parents[4]
OUT_PATH = Path(__file__).resolve().parent / "workflow_traces.json"
if str(REPO_ROOT / "src") not in sys.path:
    sys.path.insert(0, str(REPO_ROOT / "src"))

from fastapi.testclient import TestClient  # noqa: E402
from paperflow.agents.tasks import TaskManager, _redact_line  # noqa: E402
from paperflow.api.app import create_app  # noqa: E402
from paperflow.core.db import init_workspace  # noqa: E402
from paperflow.core.events import WorkspaceEventBus  # noqa: E402
from paperflow.core.models import AgentRunnerKind, AgentTaskStatus  # noqa: E402
from paperflow.worktree import ensure_git_workspace  # noqa: E402


def _sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


class _LoopbackHandler(BaseHTTPRequestHandler):
    mode: str = "full"
    requests_log: list[dict[str, Any]] = []
    segment_fail_once: bool = True

    def log_message(self, format: str, *args: object) -> None:
        return

    def do_GET(self) -> None:  # noqa: N802
        if self.path == "/v1/models":
            body = json.dumps({"object": "list", "data": [{"id": "gpt-trace", "object": "model"}]}).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            self.wfile.write(body)
            return
        self.send_response(404)
        self.end_headers()

    def do_POST(self) -> None:  # noqa: N802
        if self.path != "/v1/chat/completions":
            self.send_response(404)
            self.end_headers()
            return
        length = int(self.headers.get("Content-Length", "0"))
        raw = self.rfile.read(length).decode("utf-8")
        payload = json.loads(raw)
        prompt = payload["messages"][-1]["content"]
        auth = self.headers.get("Authorization")
        self.__class__.requests_log.append(
            {
                "mode": self.__class__.mode,
                "auth_redacted": _redact_line(auth or "", None),
                "prompt_chars": len(prompt),
                "has_start": "TRACE_START_A" in prompt,
                "has_mid": "TRACE_MID_B" in prompt,
                "has_end": "TRACE_END_C" in prompt,
                "selected_span": prompt.split("## Selected Text Span")[1].split("\n## ")[0].strip() if "## Selected Text Span" in prompt else None,
                "prompt_excerpt": _redact_line(prompt[:420], None),
            }
        )
        mode = self.__class__.mode
        if mode == "tail_only":
            content = "<<<PAPERFLOW_BODY>>>\n<!-- pf:sec=sec-concl -->\n# 3. Conclusion\n\nTRACE_END_C [polished]\n<<<END_PAPERFLOW_BODY>>>"
        elif mode == "segment_flaky" and self.__class__.segment_fail_once and "Segment 1/" in prompt:
            self.__class__.segment_fail_once = False
            self.send_response(500)
            self.end_headers()
            self.wfile.write(b'{"error":"transient segment failure"}')
            return
        elif mode == "selection":
            content = "<<<PAPERFLOW_BODY>>>\nBetaReplacement\n<<<END_PAPERFLOW_BODY>>>"
        else:
            src = prompt.split("````markdown\n")[1].split("\n````")[0] if "````markdown\n" in prompt else prompt
            polished = src.replace("TRACE_START_A", "TRACE_START_A [polished]").replace("TRACE_END_C", "TRACE_END_C [polished]")
            content = f"<<<PAPERFLOW_BODY>>>\n{polished}\n<<<END_PAPERFLOW_BODY>>>"
        resp = json.dumps(
            {
                "id": "chatcmpl-trace",
                "object": "chat.completion",
                "choices": [{"index": 0, "message": {"role": "assistant", "content": content}, "finish_reason": "stop"}],
            }
        ).encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.end_headers()
        self.wfile.write(resp)


def _wait_terminal(client: TestClient, task_id: str, timeout: float = 15.0) -> dict[str, Any]:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        detail = client.get(f"/api/tasks/{task_id}").json()
        if detail["task"]["status"] in {"succeeded", "failed", "aborted"}:
            return detail
        time.sleep(0.05)
    raise TimeoutError(f"Task {task_id} did not finish")


def _configure_openai(ws: Path, base_url: str, model: str = "gpt-trace") -> None:
    runtime = ws / ".paperflow" / "runtime.yaml"
    runtime.write_text(
        f"version: 1\ndefault_runner: openai_compat\nopenai_compat:\n  base_url: {json.dumps(base_url)}\n  model: {json.dumps(model)}\n  api_key: \"sk-trace-loopback-9999\"\n",
        encoding="utf-8",
        newline="\n",
    )


def capture_task12_and_13(srv_url: str) -> tuple[dict[str, Any], dict[str, Any]]:
    t12: dict[str, Any] = {}
    t13: dict[str, Any] = {}
    with tempfile.TemporaryDirectory(prefix="pf-trace-12-13-") as td:
        ws = Path(td)
        init_workspace(ws)
        (ws / "manuscript").mkdir(parents=True, exist_ok=True)
        filler = "Detailed empirical experimental setup paragraph. " * 22
        doc_lf = (
            "<!-- pf:sec=sec-intro -->\n# 1. Introduction\n\nTRACE_START_A introduces Alpha here.\n\n"
            f"{filler}\n\n<!-- pf:sec=sec-method -->\n# 2. Method\n\nTRACE_MID_B core method.\n\n"
            f"{filler}\n\n<!-- pf:sec=sec-concl -->\n# 3. Conclusion\n\nTRACE_END_C finalizes paper.\n"
        )
        paper = ws / "manuscript" / "paper.md"
        paper.write_bytes(doc_lf.replace("\n", "\r\n").encode("utf-8"))
        initial_sha = _sha256_bytes(paper.read_bytes())
        ensure_git_workspace(ws)
        _configure_openai(ws, srv_url)

        app = create_app(ws)
        with TestClient(app, base_url="http://127.0.0.1") as client:
            _LoopbackHandler.mode = "full"
            _LoopbackHandler.requests_log.clear()
            hdr = {"Sec-Fetch-Mode": "cors"}
            prev_res = client.post("/api/tasks/preview", json={
                "skill": "polish",
                "instruction": "Polish full manuscript",
                "scope": {"file_path": "manuscript/paper.md"},
                "runner": "openai_compat",
            }, headers=hdr)
            assert prev_res.status_code == 200, prev_res.text
            prev = prev_res.json()
            created = client.post("/api/tasks", json={
                "skill": "polish",
                "instruction": "Polish full manuscript",
                "scope": {"file_path": "manuscript/paper.md"},
                "runner": "openai_compat",
                "preview_sha256": prev["preview_sha256"],
            }, headers=hdr).json()
            tid = created["task"]["task_id"]
            detail = _wait_terminal(client, tid)
            diff = client.get(f"/api/worktrees/{tid}/diff").json()
            before_accept_sha = _sha256_bytes(paper.read_bytes())
            accepted_resp = client.post(
                f"/api/worktrees/{tid}/accept",
                json={
                    "scope": "task",
                    "expected_base_commit": diff["base_commit"],
                    "expected_head_commit": diff["current_head_commit"],
                    "expected_doc_sha256": diff["current_doc_sha256"],
                },
                headers=hdr,
            )
            assert accepted_resp.status_code == 200, accepted_resp.text
            accepted = accepted_resp.json()
            commit_sha = accepted.get("commit_sha") or accepted.get("result", {}).get("commit_sha") or doc_after_accept["head_commit"] if False else None
            after_accept_bytes = paper.read_bytes()
            after_accept_sha = _sha256_bytes(after_accept_bytes)
            doc_after_accept = client.get("/api/document?file_path=manuscript/paper.md").json()
            commit_sha = accepted.get("commit_sha") or accepted.get("result", {}).get("commit_sha") or doc_after_accept["head_commit"]
            undone_resp = client.post(
                "/api/worktrees/undo",
                json={
                    "commit_sha": commit_sha,
                    "expected_head_commit": doc_after_accept["head_commit"],
                },
                headers=hdr,
            )
            assert undone_resp.status_code == 200, undone_resp.text
            undone = undone_resp.json()
            after_undo_bytes = paper.read_bytes()
            after_undo_sha = _sha256_bytes(after_undo_bytes)
            t12["full_doc_normal"] = {
                "task_id": tid,
                "status": detail["task"]["status"],
                "outbound_requests": list(_LoopbackHandler.requests_log),
                "hunk_count": len(diff["hunks"]),
                "initial_sha256": initial_sha,
                "pre_accept_sha256_unchanged": before_accept_sha == initial_sha,
                "after_accept_sha256": after_accept_sha,
                "after_accept_has_crlf": b"\r\n" in after_accept_bytes,
                "after_undo_sha256": after_undo_sha,
                "undo_restored_exact_bytes": after_undo_sha == initial_sha,
                "undo_commit": undone.get("undo_commit_sha") or undone.get("commit_sha"),
            }

            # Tail-only negative check
            _LoopbackHandler.mode = "tail_only"
            _LoopbackHandler.requests_log.clear()
            prev2 = client.post("/api/tasks/preview", json={
                "skill": "polish",
                "instruction": "Polish full",
                "scope": {"file_path": "manuscript/paper.md"},
                "runner": "openai_compat",
            }, headers=hdr).json()
            tid2 = client.post("/api/tasks", json={
                "skill": "polish",
                "instruction": "Polish full",
                "scope": {"file_path": "manuscript/paper.md"},
                "runner": "openai_compat",
                "preview_sha256": prev2["preview_sha256"],
            }, headers=hdr).json()["task"]["task_id"]
            d2 = _wait_terminal(client, tid2)
            t12["tail_only_rejected"] = {
                "task_id": tid2,
                "status": d2["task"]["status"],
                "error": d2["task"]["error"],
                "main_doc_sha_unchanged": _sha256_bytes(paper.read_bytes()) == initial_sha,
            }

            # Task 13: select Alpha -> shift with Bravo and Alpha -> retry reanchors to Alpha
            _LoopbackHandler.mode = "selection"
            _LoopbackHandler.requests_log.clear()
            cur_lf = paper.read_text(encoding="utf-8").replace("\r\n", "\n")
            start_idx = cur_lf.index("Alpha")
            sel_scope = {"file_path": "manuscript/paper.md", "section_id": "sec-intro", "selection": {"start": start_idx, "end": start_idx + 5}}
            sp = client.post("/api/tasks/preview", json={"skill": "custom", "instruction": "Edit Alpha", "scope": sel_scope, "runner": "openai_compat"}, headers=hdr).json()
            st = client.post("/api/tasks", json={"skill": "custom", "instruction": "Edit Alpha", "scope": sel_scope, "runner": "openai_compat", "preview_sha256": sp["preview_sha256"]}, headers=hdr).json()["task"]
            _wait_terminal(client, st["task_id"])

            shifted = cur_lf.replace("introduces Alpha here.", "introduces Bravo and Alpha here.", 1)
            paper.write_bytes(shifted.replace("\n", "\r\n").encode("utf-8"))
            rp_res = client.post("/api/tasks/preview", json={"skill": st["skill"], "instruction": st["instruction"], "scope": st["scope"], "runner": "openai_compat"}, headers=hdr)
            assert rp_res.status_code == 200, rp_res.text
            rp = rp_res.json()
            rt_res = client.post(f"/api/tasks/{st['task_id']}/retry", json={"runner": "openai_compat", "preview_sha256": rp["preview_sha256"]}, headers=hdr)
            assert rt_res.status_code == 202, rt_res.text
            rt = rt_res.json()["task"]
            rd = _wait_terminal(client, rt["task_id"])

            # Ambiguous duplicate causes 409 ERR_SELECTION_RELOCATE_REQUIRED
            dup = shifted.replace("TRACE_MID_B core method.", "TRACE_START_A introduces Bravo and Alpha here.", 1)
            paper.write_bytes(dup.replace("\n", "\r\n").encode("utf-8"))
            ambig = client.post("/api/tasks/preview", json={"skill": st["skill"], "instruction": st["instruction"], "scope": st["scope"], "runner": "openai_compat"}, headers=hdr)
            t13 = {
                "original_task_id": st["task_id"],
                "original_selection": st["scope"]["selection"],
                "reanchored_preview": {"reanchored": rp.get("reanchored"), "selection": rp.get("selection")},
                "retried_task_id": rt["task_id"],
                "retried_parent_id": rd["task"]["parent_task_id"],
                "retried_selected_text": rd["task"]["scope"]["selection"]["selected_text"],
                "retried_sent_selected_span": _LoopbackHandler.requests_log[-1]["selected_span"],
                "retried_sent_contains_bravo": "Bravo" in (_LoopbackHandler.requests_log[-1]["selected_span"] or ""),
                "ambiguous_retry_status": ambig.status_code,
                "ambiguous_retry_error_code": ambig.json().get("error_code"),
            }
    return t12, t13


def capture_task14_real_processes() -> dict[str, Any]:
    with tempfile.TemporaryDirectory(prefix="pf-trace-14-") as td:
        ws = Path(td)
        init_workspace(ws)
        (ws / "manuscript").mkdir(parents=True, exist_ok=True)
        (ws / "manuscript" / "paper.md").write_text("# 1. Intro\n\nTask 14 multi-instance trace.\n", encoding="utf-8")
        ensure_git_workspace(ws)
        env = os.environ.copy()
        env["PAPERFLOW_OFFLINE"] = "1"
        env["PYTHONPATH"] = str(REPO_ROOT / "src")

        def spawn_port(port: int) -> subprocess.Popen[str]:
            return subprocess.Popen(
                [sys.executable, "-m", "uvicorn", "paperflow.api.app:create_app", "--factory", "--host", "127.0.0.1", "--port", str(port)],
                cwd=str(REPO_ROOT),
                env={**env, "PAPERFLOW_WORKSPACE": str(ws)},
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                text=True,
            )

        # Find two free ports via socket
        import socket
        ports = []
        for _ in range(2):
            with socket.socket() as s:
                s.bind(("127.0.0.1", 0))
                ports.append(s.getsockname()[1])

        p1 = subprocess.Popen(
            [sys.executable, "-c", f"import uvicorn; from pathlib import Path; from paperflow.api.app import create_app; uvicorn.run(create_app(Path({str(ws)!r}), port={ports[0]}), host='127.0.0.1', port={ports[0]}, log_level='info')"],
            cwd=str(REPO_ROOT), env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True,
        )
        p2 = subprocess.Popen(
            [sys.executable, "-c", f"import uvicorn; from pathlib import Path; from paperflow.api.app import create_app; uvicorn.run(create_app(Path({str(ws)!r}), port={ports[1]}, desktop_mode=True), host='127.0.0.1', port={ports[1]}, log_level='info')"],
            cwd=str(REPO_ROOT), env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True,
        )
        try:
            for port in ports:
                ready = False
                for _ in range(80):
                    try:
                        with url_request.urlopen(f"http://127.0.0.1:{port}/api/health", timeout=1.0) as r:
                            if r.status == 200:
                                ready = True
                                break
                    except Exception:
                        time.sleep(0.15)
                if not ready:
                    raise RuntimeError(f"Server on port {port} did not become healthy")
            time.sleep(0.3)
            d1 = json.loads(url_request.urlopen(f"http://127.0.0.1:{ports[0]}/api/tasks", timeout=3.0).read())
            d2 = json.loads(url_request.urlopen(f"http://127.0.0.1:{ports[1]}/api/tasks", timeout=3.0).read())
            assert len(d1.get("active_instances", [])) >= 2, f"d1={d1}"
            assert len(d2.get("active_instances", [])) >= 2, f"d2={d2}"
        finally:
            p2.terminate()
            p1.terminate()
            p2.wait(timeout=5)
            p1.wait(timeout=5)

        # Atomic recovery test on crashed instance lease
        mgr2 = TaskManager(ws, WorkspaceEventBus(ws), instance_mode="desktop")
        mgr2.start_instance()
        with closing(mgr2._open_db()) as conn:
            conn.execute("BEGIN IMMEDIATE")
            conn.execute(
                "INSERT INTO task_instances (instance_id, pid, mode, started_at, heartbeat_at, lease_expires_at, status) "
                "VALUES ('dead_trace_inst', 999999, 'web', '2026-01-01T00:00:00Z', '2026-01-01T00:00:00Z', '2026-01-01T00:00:01Z', 'active')"
            )
            conn.execute(
                "INSERT INTO agent_tasks (task_id, skill, instruction, runner, status, scope_json, ref_keys_json, metric_table_ids_json, logs_json, owner_instance_id, attempt_token, recovery_state, created_at) "
                "VALUES ('t14crashtest00000000000000000001', 'polish', 'crash recovery', 'codex', 'running', '{}', '[]', '[]', '[]', 'dead_trace_inst', 'tok_dead', 'none', '2026-03-01T00:00:00Z')"
            )
            conn.execute("COMMIT")
        with ThreadPoolExecutor(max_workers=2) as pool:
            r1 = pool.submit(mgr2.recover_stale_tasks)
            r2 = pool.submit(mgr2.recover_stale_tasks)
            rec_counts = [r1.result()["recovered_count"], r2.result()["recovered_count"]]
        late_ok = mgr2._update_task_row(
            "t14crashtest00000000000000000001",
            status=AgentTaskStatus.SUCCEEDED,
            summary="stale late result",
            expected_attempt_token="tok_dead",
            require_active=True,
        )
        detail = mgr2.get_task_detail("t14crashtest00000000000000000001")
        mgr2.shutdown()
        return {
            "concurrent_live_instances_p1": d1.get("active_instances"),
            "concurrent_live_instances_p2": d2.get("active_instances"),
            "atomic_recovery_counts_two_callers": rec_counts,
            "total_recovered": sum(rec_counts),
            "late_owner_cas_updated": late_ok,
            "recovered_task_status": detail["task"]["status"],
            "recovered_task_state": detail["task"]["recovery_state"],
        }


def capture_task25() -> dict[str, Any]:
    with tempfile.TemporaryDirectory(prefix="pf-trace-25-") as td:
        ws = Path(td)
        init_workspace(ws)
        (ws / "manuscript").mkdir(parents=True, exist_ok=True)
        (ws / "manuscript" / "paper.md").write_text("# 1. Intro\n\nPagination test.\n", encoding="utf-8")
        ensure_git_workspace(ws)
        mgr = TaskManager(ws, WorkspaceEventBus(ws))
        runners = ["codex", "claude_code", "cursor", "opencode", "antigravity", "openai_compat"]
        with closing(mgr._open_db()) as conn:
            conn.execute("BEGIN IMMEDIATE")
            for i in range(55):
                tid = f"t25trace{i:04d}" + "0" * 20
                ts = f"2026-01-{(i // 24) + 1:02d}T{(i % 24):02d}:00:00Z"
                instr = "EarliestUniqueNeedle sk-secret-abc1234567890" if i == 0 else f"Batch task #{i}"
                logs = json.dumps([{"stream": "stdout", "line": f"Bearer secret_token_{i}_xyz987654", "truncated": False, "timestamp": ts}])
                conn.execute(
                    "INSERT INTO agent_tasks (task_id, skill, instruction, runner, status, scope_json, ref_keys_json, metric_table_ids_json, logs_json, summary, result_preview, created_at, finished_at) "
                    "VALUES (?, 'polish', ?, ?, 'succeeded', '{}', '[]', '[]', ?, ?, ?, ?, ?)",
                    (tid, instr, runners[i % len(runners)], logs, f"Summary {i}", f"Result token sk-1234567890abcdef1234", ts, ts),
                )
            conn.execute("COMMIT")
        page1 = mgr.list_tasks_page(limit=30)
        # Insert a 56th newest task BETWEEN page 1 and page 2
        with closing(mgr._open_db()) as conn:
            conn.execute("BEGIN IMMEDIATE")
            conn.execute(
                "INSERT INTO agent_tasks (task_id, skill, instruction, runner, status, scope_json, ref_keys_json, metric_table_ids_json, logs_json, created_at) "
                "VALUES ('t25newest00000000000000000000001', 'polish', 'Newest mid-scroll', 'opencode', 'running', '{}', '[]', '[]', '[]', '2026-02-01T00:00:00Z')"
            )
            conn.execute("COMMIT")
        page2 = mgr.list_tasks_page(
            limit=30,
            before_created_at=page1["next_cursor"]["before_created_at"],
            before_task_id=page1["next_cursor"]["before_task_id"],
        )
        p1_ids = [t.task_id for t in page1["tasks"]]
        p2_ids = [t.task_id for t in page2["tasks"]]
        earliest_search = mgr.list_tasks_page(q="EarliestUniqueNeedle", runner=AgentRunnerKind.CODEX, status=AgentTaskStatus.SUCCEEDED)
        detail0 = mgr.get_task_detail(earliest_search["tasks"][0].task_id)
        mgr.shutdown()
        return {
            "seeded_total": 55,
            "page1_count": len(p1_ids),
            "page2_count": len(p2_ids),
            "overlap_count": len(set(p1_ids) & set(p2_ids)),
            "combined_unique_across_insert": len(set(p1_ids) | set(p2_ids)),
            "earliest_search_total": earliest_search["total"],
            "earliest_detail_redacted_instruction": earliest_search["tasks"][0].instruction,
            "earliest_detail_redacted_preview": detail0.get("result_preview"),
            "earliest_detail_redacted_log": detail0["logs"][0]["line"] if detail0.get("logs") else None,
        }


def main() -> None:
    server = HTTPServer(("127.0.0.1", 0), _LoopbackHandler)
    port = server.server_address[1]
    t = threading.Thread(target=server.serve_forever, daemon=True)
    t.start()
    try:
        t12, t13 = capture_task12_and_13(f"http://127.0.0.1:{port}/v1")
    finally:
        server.shutdown()
        server.server_close()

    t14 = capture_task14_real_processes()
    t25 = capture_task25()
    out = {
        "generated_at_utc": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "task_12": t12,
        "task_13": t13,
        "task_14": t14,
        "task_25": t25,
    }
    OUT_PATH.write_text(json.dumps(out, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"Wrote {OUT_PATH} ({OUT_PATH.stat().st_size} bytes)")


if __name__ == "__main__":
    main()
