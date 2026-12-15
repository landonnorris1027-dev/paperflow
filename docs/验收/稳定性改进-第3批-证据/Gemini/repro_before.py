"""Pre-fix baseline reproduction for Batch 3 items 12, 13, 14, and 25."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

from contextlib import closing
from fastapi.testclient import TestClient

from paperflow.api.app import create_app
from paperflow.core.db import connect_database, database_path, init_workspace
from paperflow.core.db_migrate import ensure_v2_m2_schema
from paperflow.worktree import ensure_git_workspace


def _git_init_commit(root: Path) -> None:
    ensure_git_workspace(root)


class _LoopbackOpenAIServer:
    def __init__(self, reply_text: str) -> None:
        self.reply_text = reply_text
        self.requests: list[dict[str, Any]] = []
        self._server: ThreadingHTTPServer | None = None
        self._thread: threading.Thread | None = None

    @property
    def base_url(self) -> str:
        assert self._server is not None
        host, port = self._server.server_address[:2]
        return f"http://{host!s}:{port}/v1"

    def __enter__(self) -> _LoopbackOpenAIServer:
        parent = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, format: str, *args: Any) -> None:
                del format, args

            def do_GET(self) -> None:
                if self.path.endswith("/models"):
                    body = json.dumps({"data": [{"id": "mock-gpt"}]}).encode("utf-8")
                    self.send_response(200)
                    self.send_header("Content-Type", "application/json")
                    self.send_header("Content-Length", str(len(body)))
                    self.end_headers()
                    self.wfile.write(body)
                    return
                self.send_response(404)
                self.end_headers()

            def do_POST(self) -> None:
                length = int(self.headers.get("Content-Length", "0"))
                req = json.loads(self.rfile.read(length).decode("utf-8"))
                parent.requests.append(req)
                body = json.dumps(
                    {"choices": [{"message": {"content": parent.reply_text}}]}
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


def _wait_terminal(client: TestClient, task_id: str, timeout: float = 10.0) -> dict[str, Any]:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        resp = client.get(f"/api/tasks/{task_id}")
        task = resp.json()["task"]
        if task["status"] in {"succeeded", "failed", "aborted"}:
            return task
        time.sleep(0.05)
    raise AssertionError("timeout")


def repro_12(tmp_root: Path) -> dict[str, Any]:
    ws = tmp_root / "repro_12"
    ws.mkdir()
    init_workspace(ws)
    ms = ws / "manuscript"
    ms.mkdir()
    # Long single-file manuscript (>350 words) with traceable markers in start, mid, end
    filler = " ".join(f"fillerword{i}" for i in range(180))
    content = (
        "<!-- pf:sec=sec-intro -->\n# 1. Introduction\n\n"
        f"START_SENTENCE_ALPHA_12. {filler}\n\n"
        "<!-- pf:sec=sec-method -->\n# 2. Method\n\n"
        f"MIDDLE_SENTENCE_BETA_12. {filler}\n\n"
        "<!-- pf:sec=sec-results -->\n# 3. Results\n\n"
        "END_SENTENCE_GAMMA_12. Short concluding line.\n"
    )
    paper = ms / "paper.md"
    paper.write_text(content, encoding="utf-8", newline="\n")
    _git_init_commit(ws)
    before_bytes = paper.read_bytes()

    tail_only_candidate = (
        "<<<PAPERFLOW_BODY>>>\n"
        "<!-- pf:sec=sec-results -->\n# 3. Results\n\n"
        "Polished END_SENTENCE_GAMMA_12 only.\n"
        "<<<END_PAPERFLOW_BODY>>>"
    )
    with _LoopbackOpenAIServer(tail_only_candidate) as srv:
        (ws / ".paperflow" / "runtime.yaml").write_text(
            f"default_runner: openai_compat\nopenai_compat:\n  base_url: {srv.base_url}\n  model: mock-gpt\n",
            encoding="utf-8",
        )
        with TestClient(create_app(ws), base_url="http://127.0.0.1") as client:
            resp = client.post(
                "/api/tasks",
                json={"skill": "polish", "instruction": "Polish full paper"},
            )
            tid = resp.json()["task"]["task_id"]
            done = _wait_terminal(client, tid)
            diff = client.get(f"/api/worktrees/{tid}/diff").json()
    sent_prompt = srv.requests[0]["messages"][0]["content"]
    return {
        "has_start_marker_in_prompt": "START_SENTENCE_ALPHA_12" in sent_prompt,
        "has_mid_marker_in_prompt": "MIDDLE_SENTENCE_BETA_12" in sent_prompt,
        "has_end_marker_in_prompt": "END_SENTENCE_GAMMA_12" in sent_prompt,
        "task_status": done["status"],
        "hunk_count": len(diff.get("hunks", [])),
        "first_hunk_before_lines": (
            [diff["hunks"][0]["before_start_line"], diff["hunks"][0]["before_end_line"]]
            if diff.get("hunks")
            else None
        ),
        "main_manuscript_unchanged_before_accept": paper.read_bytes() == before_bytes,
    }


def repro_13(tmp_root: Path) -> dict[str, Any]:
    ws = tmp_root / "repro_13"
    ws.mkdir()
    init_workspace(ws)
    ms = ws / "manuscript"
    ms.mkdir()
    initial = "<!-- pf:sec=sec-intro -->\n# Intro\n\nWe test Alpha now.\n"
    # "Alpha" starts at index of "Alpha"
    paper = ms / "paper.md"
    paper.write_text(initial, encoding="utf-8", newline="\n")
    _git_init_commit(ws)
    alpha_start = initial.index("Alpha")
    alpha_end = alpha_start + len("Alpha")

    with _LoopbackOpenAIServer("<<<PAPERFLOW_BODY>>>\nOmega\n<<<END_PAPERFLOW_BODY>>>") as srv:
        (ws / ".paperflow" / "runtime.yaml").write_text(
            f"default_runner: openai_compat\nopenai_compat:\n  base_url: {srv.base_url}\n  model: mock-gpt\n",
            encoding="utf-8",
        )
        with TestClient(create_app(ws), base_url="http://127.0.0.1") as client:
            t1_resp = client.post(
                "/api/tasks",
                json={
                    "skill": "custom",
                    "instruction": "Replace selected word",
                    "scope": {
                        "file_path": "manuscript/paper.md",
                        "selection": {"start": alpha_start, "end": alpha_end},
                    },
                },
            )
            t1 = t1_resp.json()["task"]
            t1_done = _wait_terminal(client, t1["task_id"])

            # Now insert "Bravo and " before Alpha so old offset points inside "Bravo"
            doc = client.get("/api/document").json()
            modified = initial.replace("Alpha", "Bravo and Alpha")
            put = client.put(
                "/api/document",
                json={
                    "file_path": "manuscript/paper.md",
                    "content": modified,
                    "expected_doc_sha256": doc["doc_sha256"],
                },
            )
            assert put.status_code == 200
            r_resp = client.post(f"/api/tasks/{t1['task_id']}/retry", json={})
            t2 = r_resp.json()["task"]
            t2_done = _wait_terminal(client, t2["task_id"])
            diff2 = client.get(f"/api/worktrees/{t2['task_id']}/diff").json()

    prompt_1 = srv.requests[0]["messages"][0]["content"]
    prompt_2 = srv.requests[1]["messages"][0]["content"]
    return {
        "old_offset": [alpha_start, alpha_end],
        "prompt1_slice_has_Alpha": "Alpha" in prompt_1.split("Selected Text Span")[-1],
        "prompt2_slice_has_Bravo": "Bravo" in prompt_2.split("Selected Text Span")[-1],
        "prompt2_slice_has_Alpha": "Alpha" in prompt_2.split("Selected Text Span")[-1],
        "t1_status": t1_done["status"],
        "t2_status": t2_done["status"],
        "t2_diff_after": diff2["hunks"][0]["after_markdown"] if diff2.get("hunks") else None,
    }


def repro_14(tmp_root: Path) -> dict[str, Any]:
    ws = tmp_root / "repro_14"
    ws.mkdir()
    init_workspace(ws)
    ms = ws / "manuscript"
    ms.mkdir()
    (ms / "paper.md").write_text("<!-- pf:sec=sec-1 -->\n# Sec 1\n\nOriginal text.\n", encoding="utf-8")
    _git_init_commit(ws)

    marker = ws / "slow_running.txt"
    slow_script = ws / "slow_runner.py"
    slow_script.write_text(
        f"import sys, time\nfrom pathlib import Path\n"
        f"_ = sys.stdin.read()\n"
        f"Path({str(marker)!r}).write_text('started', encoding='utf-8')\n"
        f"time.sleep(2.5)\n"
        f"print('<<<PAPERFLOW_BODY>>>\\n<!-- pf:sec=sec-1 -->\\n# Sec 1\\n\\nSlow done.\\n<<<END_PAPERFLOW_BODY>>>')\n",
        encoding="utf-8",
    )
    (ws / ".paperflow" / "runtime.yaml").write_text(
        f"default_runner: codex\ncommand:\n  - {json.dumps(sys.executable)}\n  - {json.dumps(str(slow_script))}\n",
        encoding="utf-8",
    )

    with TestClient(create_app(ws), base_url="http://127.0.0.1") as client1:
        r = client1.post("/api/tasks", json={"skill": "custom", "instruction": "slow update"})
        tid = r.json()["task"]["task_id"]
        deadline = time.monotonic() + 5.0
        while not marker.is_file() and time.monotonic() < deadline:
            time.sleep(0.05)
        assert marker.is_file()
        status_before_app2 = client1.get(f"/api/tasks/{tid}").json()["task"]["status"]

        # Start second TestClient(create_app(ws)) while task is running in instance 1!
        with TestClient(create_app(ws), base_url="http://127.0.0.1") as client2:
            status_after_app2 = client2.get(f"/api/tasks/{tid}").json()["task"]["status"]
            # Wait for slow runner in instance 1 to finish
            done = _wait_terminal(client1, tid, timeout=10.0)
            status_final_app2 = client2.get(f"/api/tasks/{tid}").json()["task"]["status"]

    return {
        "task_id": tid,
        "timeline": [status_before_app2, status_after_app2, done["status"], status_final_app2],
    }


def repro_25(tmp_root: Path) -> dict[str, Any]:
    ws = tmp_root / "repro_25"
    ws.mkdir()
    init_workspace(ws)
    ms = ws / "manuscript"
    ms.mkdir()
    (ms / "paper.md").write_text("<!-- pf:sec=sec-1 -->\n# Sec 1\n\nText.\n", encoding="utf-8")
    _git_init_commit(ws)

    ensure_v2_m2_schema(ws)
    with closing(connect_database(database_path(ws), load_vector=False, must_exist=True)) as conn:
        for idx in range(51):
            tid = f"t{idx:04d}" + "0" * 28
            runner = "opencode" if idx == 0 else ("antigravity" if idx == 1 else "codex")
            instr = "UNIQUE_EARLIEST_NEEDLE_25" if idx == 0 else f"Batch task {idx}"
            ts = f"2026-12-01T00:{idx:02d}:00Z"
            conn.execute(
                """
                INSERT INTO agent_tasks(
                    task_id, skill, instruction, runner, model, status,
                    permission_prompt_json, scope_json, ref_keys_json,
                    metric_table_ids_json, worktree_task_id, parent_task_id,
                    error_json, logs_json, summary, created_at, finished_at
                ) VALUES (?, 'custom', ?, ?, NULL, 'succeeded', NULL, '{}', '[]', '[]', NULL, NULL, NULL, '[]', ?, ?, ?)
                """,
                (tid, instr, runner, f"Summary for {idx}", ts, ts),
            )
        conn.commit()

    with TestClient(create_app(ws), base_url="http://127.0.0.1") as client:
        default_page = client.get("/api/tasks").json()
        search_try = client.get("/api/tasks", params={"q": "UNIQUE_EARLIEST_NEEDLE_25"}).json()
        opencode_try = client.get("/api/tasks", params={"runner": "opencode"}).json()

    # Check if default page contains earliest task or if API supports q/status
    ids_default = [t["task_id"] for t in default_page["tasks"]]
    earliest_id = "t0000" + "0" * 28
    return {
        "total": default_page["total"],
        "default_page_len": len(default_page["tasks"]),
        "earliest_in_default_50": earliest_id in ids_default,
        "search_q_ignored_count": len(search_try["tasks"]),
        "opencode_filter_count": len(opencode_try["tasks"]),
        "has_summary_field_in_task": "summary" in default_page["tasks"][0],
    }


def main() -> None:
    with tempfile.TemporaryDirectory(prefix="pf-b3-before-", ignore_cleanup_errors=True) as td:
        tmp = Path(td)
        out = {
            "12": repro_12(tmp),
            "13": repro_13(tmp),
            "14": repro_14(tmp),
            "25": repro_25(tmp),
        }
    print(json.dumps(out, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
