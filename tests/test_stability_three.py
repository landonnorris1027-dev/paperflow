"""Batch 3 (12, 13, 14, 25) comprehensive regression, concurrency, and joint workflow tests."""

# ruff: noqa: RUF001

from __future__ import annotations

import hashlib
import json
import os
import socket
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
from contextlib import closing
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

from fastapi.testclient import TestClient

from paperflow.agents.tasks import TaskManager
from paperflow.api.app import create_app
from paperflow.core.db import connect_database, database_path, init_workspace
from paperflow.core.events import WorkspaceEventBus
from paperflow.core.models import (
    AgentTaskStatus,
)
from paperflow.worktree import (
    ensure_git_workspace,
)


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


class _LoopbackOpenAIServer:
    """Controlled loopback OpenAI HTTP receiver capturing requests."""

    def __init__(self, handler: Any) -> None:
        self._handler = handler
        self.requests: list[dict[str, Any]] = []
        self.raw_headers: list[dict[str, str]] = []
        parent = self

        class _ReqHandler(BaseHTTPRequestHandler):
            def log_message(self, format: str, *args: object) -> None:
                return

            def do_POST(self) -> None:
                length = int(self.headers.get("Content-Length", "0"))
                body = json.loads(self.rfile.read(length).decode("utf-8"))
                idx = len(parent.requests)
                parent.requests.append(body)
                parent.raw_headers.append({k.lower(): v for k, v in self.headers.items()})
                status, payload = parent._handler(idx, body)
                encoded = json.dumps(payload, ensure_ascii=False).encode("utf-8")
                self.send_response(status)
                self.send_header("Content-Type", "application/json; charset=utf-8")
                self.send_header("Content-Length", str(len(encoded)))
                self.end_headers()
                self.wfile.write(encoded)

        self._server = ThreadingHTTPServer(("127.0.0.1", 0), _ReqHandler)
        self.base_url = f"http://127.0.0.1:{self._server.server_port}/v1"
        self._thread = threading.Thread(target=self._server.serve_forever, daemon=True)

    def __enter__(self) -> _LoopbackOpenAIServer:
        self._thread.start()
        return self

    def __exit__(self, *args: object) -> None:
        self._server.shutdown()
        self._server.server_close()


def _wait_terminal(
    client: TestClient,
    task_id: str,
    *,
    timeout: float = 20.0,
) -> dict[str, Any]:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        res = client.get(f"/api/tasks/{task_id}")
        assert res.status_code == 200, res.text
        task = res.json()["task"]
        if task["status"] in {"succeeded", "failed", "aborted"}:
            return dict(task)
        time.sleep(0.04)
    raise AssertionError(f"Task {task_id} did not finish within {timeout}s")


def _preview_and_dispatch_create(
    client: TestClient,
    body: dict[str, Any],
) -> tuple[dict[str, Any], dict[str, Any]]:
    prev = client.post("/api/tasks/preview", json=body)
    assert prev.status_code == 200, prev.text
    preview = prev.json()
    res = client.post(
        "/api/tasks",
        json={**body, "preview_sha256": preview["preview_sha256"]},
        headers={"Sec-Fetch-Mode": "cors"},
    )
    assert res.status_code == 202, res.text
    return preview, res.json()["task"]


def _write_openai_runtime(
    root: Path, base_url: str, *, api_key: str = "sk-test-loopback-9999"
) -> None:
    runtime = root / ".paperflow" / "runtime.yaml"
    runtime.write_text(
        f"version: 1\n"
        f"default_runner: openai_compat\n"
        f"openai_compat:\n"
        f"  base_url: {json.dumps(base_url)}\n"
        f"  model: test-model\n"
        f"  api_key: {json.dumps(api_key)}\n",
        encoding="utf-8",
        newline="\n",
    )


def _make_long_single_doc() -> str:
    filler = (
        "Detailed empirical analysis and structured prose sentence for manuscript continuity. " * 20
    )
    return (
        "<!-- pf:sec=sec-intro -->\n"
        "# 1. Introduction\n\n"
        "START_MARKER_ALPHA establishes the opening thesis clearly.\n\n"
        f"{filler}\n\n"
        "<!-- pf:sec=sec-method -->\n"
        "# 2. Method\n\n"
        "MID_MARKER_BETA formulates the algorithmic operator cleanly.\n\n"
        f"{filler}\n\n"
        "<!-- pf:sec=sec-results -->\n"
        "# 3. Results\n\n"
        "END_MARKER_GAMMA summarizes quantitative findings accurately.\n"
    )


def test_task12_full_doc_pure_text_complete_context_segmentation_and_guards(
    tmp_path: Path, monkeypatch: Any
) -> None:
    init_workspace(tmp_path)
    ms = tmp_path / "manuscript"
    ms.mkdir(parents=True, exist_ok=True)
    paper = ms / "paper.md"
    long_doc = _make_long_single_doc()
    paper_crlf = long_doc.replace("\n", "\r\n")
    paper.write_bytes(paper_crlf.encode("utf-8"))
    ensure_git_workspace(tmp_path)
    orig_bytes = paper.read_bytes()

    req_start = -10

    def _handler(idx: int, body: dict[str, Any]) -> tuple[int, dict[str, Any]]:
        prompt_text = body["messages"][-1]["content"]
        # Force deterministic behavior based on instruction/segment keywords
        if (idx == req_start + 1 and "FAIL_ONCE_SEG2" in prompt_text
                and "Segment: 2 of" in prompt_text):
            return 500, {"error": "transient segment 2 failure"}
        if "FAIL_TWICE_SEG2" in prompt_text and "Segment: 2 of" in prompt_text:
            return 500, {"error": "persistent segment 2 failure"}
        if "RETURN_TAIL_ONLY" in prompt_text:
            return 200, {
                "choices": [
                    {
                        "message": {
                            "content": "<<<PAPERFLOW_BODY>>>\n"
                            "END_MARKER_GAMMA only fragment.\n"
                            "<<<END_PAPERFLOW_BODY>>>"
                        }
                    }
                ]
            }
        if "MISSING_MIDDLE_CHAPTER" in prompt_text:
            return 200, {
                "choices": [
                    {
                        "message": {
                            "content": (
                                "<<<PAPERFLOW_BODY>>>\n"
                                "<!-- pf:sec=sec-intro -->\n# 1. Introduction\n\n"
                                "START_MARKER_ALPHA polished.\n\n"
                                "<!-- pf:sec=sec-results -->\n# 3. Results\n\n"
                                "END_MARKER_GAMMA polished.\n"
                                "<<<END_PAPERFLOW_BODY>>>"
                            )
                        }
                    }
                ]
            }
        if "RETURN_EMPTY" in prompt_text:
            return 200, {
                "choices": [
                    {"message": {"content": "<<<PAPERFLOW_BODY>>>\n   \n<<<END_PAPERFLOW_BODY>>>"}}
                ]
            }
        if "LARGE_UNREQUESTED_DELETION" in prompt_text:
            kept_half = (
                "Detailed empirical analysis and structured prose sentence for continuity. " * 12
            )
            return 200, {
                "choices": [
                    {
                        "message": {
                            "content": (
                                "<<<PAPERFLOW_BODY>>>\n"
                                "<!-- pf:sec=sec-intro -->\n# 1. Introduction\n"
                                f"START_MARKER_ALPHA.\n\n{kept_half}\n\n"
                                "<!-- pf:sec=sec-method -->\n# 2. Method\n"
                                f"MID_MARKER_BETA.\n\n{kept_half}\n\n"
                                "<!-- pf:sec=sec-results -->\n# 3. Results\nEND_MARKER_GAMMA.\n"
                                "<<<END_PAPERFLOW_BODY>>>"
                            )
                        }
                    }
                ]
            }
        if "删除 sec-method" in prompt_text:
            return 200, {
                "choices": [
                    {
                        "message": {
                            "content": (
                                "<<<PAPERFLOW_BODY>>>\n"
                                "<!-- pf:sec=sec-intro -->\n# 1. Introduction\n"
                                "START_MARKER_ALPHA kept.\n\n"
                                "<!-- pf:sec=sec-results -->\n# 3. Results\n"
                                "END_MARKER_GAMMA kept.\n"
                                "<<<END_PAPERFLOW_BODY>>>"
                            )
                        }
                    }
                ]
            }
        # Default segmented/single-pass: extract target section/doc content from prompt and polish
        if "## Target Segment Content" in prompt_text:
            seg_part = prompt_text.split("````markdown\n", 1)[1].split("\n````", 1)[0]
            polished_seg = (
                seg_part.replace("START_MARKER_ALPHA", "START_MARKER_ALPHA [polished]")
                .replace("MID_MARKER_BETA", "MID_MARKER_BETA [polished]")
                .replace("END_MARKER_GAMMA", "END_MARKER_GAMMA [polished]")
            )
            return 200, {
                "choices": [
                    {
                        "message": {
                            "content": (
                                f"<<<PAPERFLOW_BODY>>>\n{polished_seg}\n<<<END_PAPERFLOW_BODY>>>"
                            )
                        }
                    }
                ]
            }
        polished_full = long_doc.replace(
            "START_MARKER_ALPHA", "START_MARKER_ALPHA [polished]"
        ).replace("END_MARKER_GAMMA", "END_MARKER_GAMMA [polished]")
        return 200, {
            "choices": [
                {
                    "message": {
                        "content": f"<<<PAPERFLOW_BODY>>>\n{polished_full}<<<END_PAPERFLOW_BODY>>>"
                    }
                }
            ]
        }

    with _LoopbackOpenAIServer(_handler) as srv:
        _write_openai_runtime(tmp_path, srv.base_url)

        with TestClient(create_app(tmp_path), base_url="http://127.0.0.1") as client:
            # 1) Single-pass pure-text full document sees START + MID + END
            preview1, t1 = _preview_and_dispatch_create(
                client,
                {
                    "skill": "polish",
                    "instruction": "Polish the full manuscript coherently.",
                    "scope": {},
                    "runner": "openai_compat",
                },
            )
            assert preview1["full_doc_strategy"] == "single_pass"
            assert "START_MARKER_ALPHA" in preview1["prompt"]
            assert "MID_MARKER_BETA" in preview1["prompt"]
            assert "END_MARKER_GAMMA" in preview1["prompt"]
            d1 = _wait_terminal(client, t1["task_id"])
            assert d1["status"] == "succeeded", d1
            sent1 = srv.requests[0]["messages"][-1]["content"]
            assert "START_MARKER_ALPHA" in sent1
            assert "MID_MARKER_BETA" in sent1
            assert "END_MARKER_GAMMA" in sent1
            # Partial review remains accessible until all hunks are handled.
            url = f"/api/worktrees/{t1['task_id']}"
            hunks = client.get(url + "/diff").json()["hunks"]
            assert len(hunks) >= 2
            partial = client.post(url + "/reject", json={
                "scope": "hunk", "hunk_ids": [hunks[0]["hunk_id"]],
            })
            assert partial.status_code == 200
            detail = client.get(f"/api/tasks/{t1['task_id']}").json()
            assert detail["diff_available"] and detail["task"]["worktree_status"] == "partial"
            assert client.get("/api/tasks").json()["tasks"][0]["worktree_status"] == "partial"
            # Reject preserves original manuscript bytes
            rej = client.post(
                f"/api/worktrees/{t1['task_id']}/reject",
                json={"scope": "task"},
            )
            assert rej.status_code == 200
            assert client.get("/api/tasks").json()["tasks"][0]["worktree_status"] == "rejected"
            detail = client.get(f"/api/tasks/{t1['task_id']}").json()
            assert not detail["diff_available"] and detail["result_preview"]
            assert paper.read_bytes() == orig_bytes

            # 2) Tail-only fragment -> rejected with ERR_CANDIDATE_INCOMPLETE, main doc untouched
            _, t_tail = _preview_and_dispatch_create(
                client,
                {
                    "skill": "polish",
                    "instruction": "RETURN_TAIL_ONLY",
                    "scope": {},
                    "runner": "openai_compat",
                },
            )
            d_tail = _wait_terminal(client, t_tail["task_id"])
            assert d_tail["status"] == "failed"
            assert d_tail["error"]["error_code"] == "ERR_AGENT_OUTPUT_INVALID"
            assert d_tail["error"]["details"]["reason"] == "missing_sections"
            assert paper.read_bytes() == orig_bytes

            # 3) Missing middle chapter -> rejected with ERR_AGENT_OUTPUT_INVALID
            _, t_mid = _preview_and_dispatch_create(
                client,
                {
                    "skill": "polish",
                    "instruction": "MISSING_MIDDLE_CHAPTER",
                    "scope": {},
                    "runner": "openai_compat",
                },
            )
            d_mid = _wait_terminal(client, t_mid["task_id"])
            assert d_mid["status"] == "failed"
            assert d_mid["error"]["error_code"] == "ERR_AGENT_OUTPUT_INVALID"
            assert "sec-method" in d_mid["error"]["details"]["missing_sections"]
            assert paper.read_bytes() == orig_bytes

            # 4) Empty candidate -> rejected
            _, t_empty = _preview_and_dispatch_create(
                client,
                {
                    "skill": "polish",
                    "instruction": "RETURN_EMPTY",
                    "scope": {},
                    "runner": "openai_compat",
                },
            )
            d_empty = _wait_terminal(client, t_empty["task_id"])
            assert d_empty["status"] == "failed"
            assert d_empty["error"]["error_code"] == "ERR_AGENT_OUTPUT_INVALID"
            assert paper.read_bytes() == orig_bytes

            # 5) Abnormal large deletion -> generates warnings on task & diff
            _, t_warn = _preview_and_dispatch_create(
                client,
                {
                    "skill": "polish",
                    "instruction": "LARGE_UNREQUESTED_DELETION",
                    "scope": {},
                    "runner": "openai_compat",
                },
            )
            d_warn = _wait_terminal(client, t_warn["task_id"])
            assert d_warn["status"] == "succeeded", d_warn
            assert d_warn["warnings"], d_warn
            diff_warn = client.get(f"/api/worktrees/{t_warn['task_id']}/diff").json()
            assert diff_warn["warnings"]
            client.post(f"/api/worktrees/{t_warn['task_id']}/reject", json={"scope": "task"})

            # 6) Explicit author-requested deletion is permitted with warning
            _, t_del = _preview_and_dispatch_create(
                client,
                {
                    "skill": "polish",
                    "instruction": "请删除 sec-method 章节，保留引言和结论。",
                    "scope": {},
                    "runner": "openai_compat",
                },
            )
            d_del = _wait_terminal(client, t_del["task_id"])
            assert d_del["status"] == "succeeded", d_del
            assert d_del["warnings"]
            client.post(f"/api/worktrees/{t_del['task_id']}/reject", json={"scope": "task"})

            # 7) Segmented mode: preview drift, retry, Accept/Undo, CRLF
            monkeypatch.setenv("PAPERFLOW_FULL_DOC_SEGMENT_CHARS", "1900")
            prev_seg = client.post(
                "/api/tasks/preview",
                json={
                    "skill": "polish",
                    "instruction": "FAIL_ONCE_SEG2",
                    "scope": {},
                    "runner": "openai_compat",
                },
            ).json()
            assert prev_seg["full_doc_strategy"] == "segmented"
            assert prev_seg["preview_sha256"] != preview1["preview_sha256"]
            # Stale preview from single_pass must be rejected with 409
            stale_res = client.post(
                "/api/tasks",
                json={
                    "skill": "polish",
                    "instruction": "FAIL_ONCE_SEG2",
                    "scope": {},
                    "runner": "openai_compat",
                    "preview_sha256": preview1["preview_sha256"],
                },
                headers={"Sec-Fetch-Mode": "cors"},
            )
            assert stale_res.status_code == 409
            assert stale_res.json()["error_code"] == "ERR_TASK_PREVIEW_CHANGED"

            # Run segmented with one transient failure -> retries segment once cleanly -> succeeds
            req_start = len(srv.requests)
            seg_ok_res = client.post(
                "/api/tasks",
                json={
                    "skill": "polish",
                    "instruction": "FAIL_ONCE_SEG2",
                    "scope": {},
                    "runner": "openai_compat",
                    "preview_sha256": prev_seg["preview_sha256"],
                },
                headers={"Sec-Fetch-Mode": "cors"},
            )
            assert seg_ok_res.status_code == 202
            t_seg = seg_ok_res.json()["task"]
            d_seg = _wait_terminal(client, t_seg["task_id"])
            assert d_seg["status"] == "succeeded", d_seg
            seg_prompts = "\n".join(r["messages"][-1]["content"] for r in srv.requests[req_start:])
            digests = prev_seg["segment_digests"]
            assert len(digests) >= 3
            assert all(
                r["messages"][-1]["content"] in prev_seg["prompt"]
                for r in srv.requests[req_start:]
            )
            received = [
                hashlib.sha256(r["messages"][-1]["content"].encode()).hexdigest()
                for r in srv.requests[req_start:]
            ]
            assert received == [digests[0], digests[1], *digests[1:]]
            assert "START_MARKER_ALPHA" in seg_prompts
            assert "MID_MARKER_BETA" in seg_prompts
            assert "END_MARKER_GAMMA" in seg_prompts

            # Concurrent human edit on an unedited line after candidate generation
            cur_text = paper.read_bytes().decode("utf-8")
            human_edit = cur_text.replace(
                "<!-- pf:sec=sec-method -->\r\n# 2. Method",
                "<!-- pf:sec=sec-method -->\r\n# 2. Method (HUMAN_EDIT_KEEP)",
                1,
            )
            save_res = client.put(
                "/api/document",
                json={
                    "file_path": "manuscript/paper.md",
                    "content": human_edit,
                    "expected_doc_sha256": client.get("/api/document").json()["doc_sha256"],
                },
            )
            assert save_res.status_code == 200
            diff_seg = client.get(f"/api/worktrees/{t_seg['task_id']}/diff").json()
            acc = client.post(
                f"/api/worktrees/{t_seg['task_id']}/accept",
                json={
                    "scope": "task",
                    "expected_base_commit": diff_seg["base_commit"],
                    "expected_head_commit": diff_seg["current_head_commit"],
                    "expected_doc_sha256": diff_seg["current_doc_sha256"],
                },
            )
            assert acc.status_code == 200, acc.text
            merged_bytes = paper.read_bytes()
            assert b"\r\n" in merged_bytes
            assert b"\n" not in merged_bytes.replace(b"\r\n", b"")
            assert b"START_MARKER_ALPHA [polished]" in merged_bytes
            assert b"HUMAN_EDIT_KEEP" in merged_bytes

            merged_commit = acc.json()["merged_commit"]
            doc_now = client.get("/api/document").json()
            undo = client.post(
                "/api/worktrees/undo",
                json={
                    "commit_sha": merged_commit,
                    "expected_head_commit": doc_now["head_commit"],
                    "expected_doc_sha256": doc_now["doc_sha256"],
                },
            )
            assert undo.status_code == 200
            assert b"START_MARKER_ALPHA [polished]" not in paper.read_bytes()
            assert b"HUMAN_EDIT_KEEP" in paper.read_bytes()
            history = client.get(f"/api/tasks/{t_seg['task_id']}").json()
            assert not history["diff_available"]
            assert "[polished]" in history["result_preview"]

            # 8) Persistent segment failure -> whole task fails with zero partial overwrite
            before_fail_bytes = paper.read_bytes()
            _, t_seg_fail = _preview_and_dispatch_create(
                client,
                {
                    "skill": "polish",
                    "instruction": "FAIL_TWICE_SEG2",
                    "scope": {},
                    "runner": "openai_compat",
                },
            )
            d_seg_fail = _wait_terminal(client, t_seg_fail["task_id"])
            assert d_seg_fail["status"] == "failed"
            assert d_seg_fail["error"]["details"]["completed_segments"] == [0]
            assert d_seg_fail["error"]["details"]["segment_index"] == 1
            assert paper.read_bytes() == before_fail_bytes


def test_task12_multifile_and_direct_worktree_cli_coverage(tmp_path: Path) -> None:
    init_workspace(tmp_path)
    ms = tmp_path / "manuscript"
    ms.mkdir(parents=True, exist_ok=True)
    f1 = ms / "01_intro.md"
    f2 = ms / "02_method.md"
    f1.write_bytes(b"<!-- pf:sec=sec-1 -->\r\n# 1. Intro\r\n\r\nINTRO_FULL_TOKEN.\r\n")
    f2.write_bytes(b"<!-- pf:sec=sec-2 -->\n# 2. Method\n\nMETHOD_FULL_TOKEN.\n")
    ensure_git_workspace(tmp_path)

    cli_script = tmp_path / "direct_cli.py"
    cli_script.write_text(
        "import os, sys\n"
        "from pathlib import Path\n"
        "_ = sys.stdin.read()\n"
        "mode = os.environ.get('CLI_MODE', 'good')\n"
        "cwd = Path.cwd()\n"
        "if mode == 'drop_sec2':\n"
        "    (cwd / 'manuscript/02_method.md').write_text("
        "'# Only heading left\\n', encoding='utf-8')\n"
        "else:\n"
        "    p1 = cwd / 'manuscript/01_intro.md'\n"
        "    p2 = cwd / 'manuscript/02_method.md'\n"
        "    p1.write_bytes(p1.read_bytes().replace("
        "b'INTRO_FULL_TOKEN', b'INTRO_DIRECT_EDITED'))\n"
        "    p2.write_bytes(p2.read_bytes().replace("
        "b'METHOD_FULL_TOKEN', b'METHOD_DIRECT_EDITED'))\n"
        "print('direct worktree updated', flush=True)\n",
        encoding="utf-8",
    )
    (tmp_path / ".paperflow" / "runtime.yaml").write_text(
        f"version: 1\n"
        f"default_runner: codex\n"
        f"command:\n"
        f"  - {json.dumps(sys.executable)}\n"
        f"  - {json.dumps(str(cli_script))}\n",
        encoding="utf-8",
    )

    with TestClient(create_app(tmp_path), base_url="http://127.0.0.1") as client:
        _, t_good = _preview_and_dispatch_create(
            client,
            {"skill": "polish", "instruction": "Polish all files", "scope": {}, "runner": "codex"},
        )
        d_good = _wait_terminal(client, t_good["task_id"])
        assert d_good["status"] == "succeeded", d_good
        diff = client.get(f"/api/worktrees/{t_good['task_id']}/diff").json()
        assert {h["file_path"] for h in diff["hunks"]} == {
            "manuscript/01_intro.md",
            "manuscript/02_method.md",
        }
        client.post(
            f"/api/worktrees/{t_good['task_id']}/accept",
            json={
                "scope": "task",
                "expected_base_commit": diff["base_commit"],
                "expected_head_commit": diff["current_head_commit"],
                "expected_doc_sha256": diff["current_doc_sha256"],
            },
        )
        assert b"\r\n" in f1.read_bytes()
        assert b"\r\n" not in f2.read_bytes()
        assert b"INTRO_DIRECT_EDITED" in f1.read_bytes()
        assert b"METHOD_DIRECT_EDITED" in f2.read_bytes()

        # Direct worktree edit that drops anchor of file 2 must be intercepted!
        os.environ["CLI_MODE"] = "drop_sec2"
        try:
            _, t_bad = _preview_and_dispatch_create(
                client,
                {"skill": "polish", "instruction": "Polish all", "scope": {}, "runner": "codex"},
            )
            d_bad = _wait_terminal(client, t_bad["task_id"])
            assert d_bad["status"] == "failed"
            assert d_bad["error"]["error_code"] == "ERR_AGENT_OUTPUT_INVALID"
            assert "sec-2" in d_bad["error"]["details"]["missing_sections"]
            assert b"sec-2" in f2.read_bytes()
        finally:
            os.environ.pop("CLI_MODE", None)


def test_task13_selection_versioning_reanchoring_ambiguity_and_restart(tmp_path: Path) -> None:
    init_workspace(tmp_path)
    ms = tmp_path / "manuscript"
    ms.mkdir(parents=True, exist_ok=True)
    paper = ms / "paper.md"
    ch2 = ms / "02_notes.md"
    initial_lf = (
        "<!-- pf:sec=sec-1 -->\n"
        "# 1. Experiment\n\n"
        "Paragraph one leads carefully. We test Alpha now in this study.\n"
        "Mixed 中文句子测试 Alpha 后接上下文内容。\n"
    )
    paper.write_bytes(initial_lf.replace("\n", "\r\n").encode("utf-8"))
    ch2.write_bytes(b"<!-- pf:sec=sec-2 -->\n# 2. Notes\n\nWe test Alpha now in chapter two.\n")
    ensure_git_workspace(tmp_path)

    sent_prompts: list[str] = []

    def _handler(_idx: int, body: dict[str, Any]) -> tuple[int, dict[str, Any]]:
        prompt_text = body["messages"][-1]["content"]
        sent_prompts.append(prompt_text)
        return 200, {
            "choices": [
                {"message": {"content": "<<<PAPERFLOW_BODY>>>\nOmega\n<<<END_PAPERFLOW_BODY>>>"}}
            ]
        }

    with _LoopbackOpenAIServer(_handler) as srv:
        _write_openai_runtime(tmp_path, srv.base_url)

        alpha_start = initial_lf.index("Alpha")
        alpha_end = alpha_start + len("Alpha")

        with TestClient(create_app(tmp_path), base_url="http://127.0.0.1") as client:
            _, t1 = _preview_and_dispatch_create(
                client,
                {
                    "skill": "custom",
                    "instruction": "Replace target token cleanly.",
                    "scope": {
                        "file_path": "manuscript/paper.md",
                        "section_id": "sec-1",
                        "selection": {"start": alpha_start, "end": alpha_end},
                    },
                    "runner": "openai_compat",
                },
            )
            d1 = _wait_terminal(client, t1["task_id"])
            assert d1["status"] == "succeeded", d1
            assert d1["scope"]["selection"]["selected_text"] == "Alpha"
            assert d1["scope"]["selection"]["doc_sha256"]

            # Cleanly reject t1 so manuscript stays clean for edit scenarios
            client.post(f"/api/worktrees/{t1['task_id']}/reject", json={"scope": "task"})

            # Case A: Insert "Bravo and " before "Alpha" (classic offset shift bug!)
            shifted_lf = initial_lf.replace("We test Alpha now", "We test Bravo and Alpha now", 1)
            paper.write_bytes(shifted_lf.replace("\n", "\r\n").encode("utf-8"))

            prev_shift = client.post(
                "/api/tasks/preview",
                json={
                    "skill": t1["skill"],
                    "instruction": t1["instruction"],
                    "scope": d1["scope"],
                    "runner": "openai_compat",
                },
            )
            assert prev_shift.status_code == 200, prev_shift.text
            pj = prev_shift.json()
            assert pj["reanchored"] is True
            assert pj["relocation_status"] == "reanchored"
            new_start, new_end = pj["selection"]
            assert shifted_lf[new_start:new_end] == "Alpha"
            assert "## Selected Text Span" in pj["prompt"]
            assert "````markdown\nAlpha\n````" in pj["prompt"]
            assert "````markdown\nBravo" not in pj["prompt"]

            # Model override after preview invalidates preview digest (Flow F)
            stale_model_retry = client.post(
                f"/api/tasks/{t1['task_id']}/retry",
                json={
                    "runner": "openai_compat",
                    "model": "other-model",
                    "preview_sha256": pj["preview_sha256"],
                },
                headers={"Sec-Fetch-Mode": "cors"},
            )
            assert stale_model_retry.status_code == 409
            assert stale_model_retry.json()["error_code"] == "ERR_TASK_PREVIEW_CHANGED"

            # Direct retry on shifted doc confirms exact target & preserves parent_task_id
            r_shift = client.post(
                f"/api/tasks/{t1['task_id']}/retry",
                json={"runner": "openai_compat", "preview_sha256": pj["preview_sha256"]},
                headers={"Sec-Fetch-Mode": "cors"},
            )
            assert r_shift.status_code == 202, r_shift.text
            t2 = _wait_terminal(client, r_shift.json()["task"]["task_id"])
            assert "Bravo" not in sent_prompts[-1]
            assert t2["parent_task_id"] == t1["task_id"]
            for scope in (
                {**d1["scope"], "file_path": None},
                {**d1["scope"], "file_path": "manuscript/missing.md"},
            ):
                ambiguous = client.post("/api/tasks/preview", json={
                    "skill": "polish", "runner": "openai_compat", "scope": scope,
                })
                assert ambiguous.status_code == 409
                assert ambiguous.json()["error_code"] == "ERR_SELECTION_RELOCATE_REQUIRED"
            det_parent = client.get(f"/api/tasks/{t1['task_id']}").json()
            assert any(c["task_id"] == t2["task_id"] for c in det_parent["child_tasks"])
            diff2 = client.get(f"/api/worktrees/{t2['task_id']}/diff").json()
            after2 = diff2["hunks"][0]["after_markdown"]
            assert "Bravo and Omega now" in after2
            client.post(f"/api/worktrees/{t2['task_id']}/reject", json={"scope": "task"})

            # Case B: Delete preceding text -> still uniquely locates Alpha
            del_before_lf = (
                "<!-- pf:sec=sec-1 -->\n"
                "# 1. Experiment\n\n"
                "We test Alpha now in this study.\n"
                "Mixed 中文句子测试 Alpha 后接上下文内容。\n"
            )
            paper.write_bytes(del_before_lf.replace("\n", "\r\n").encode("utf-8"))
            prev_del = client.post(
                "/api/tasks/preview",
                json={"skill": t1["skill"], "instruction": t1["instruction"], "scope": d1["scope"]},
            )
            assert prev_del.status_code == 200
            assert prev_del.json()["reanchored"] is True
            s_d, e_d = prev_del.json()["selection"]
            assert del_before_lf[s_d:e_d] == "Alpha"

            # Case C: Duplicate identical sentence with identical context -> PAUSE with 409
            dup_lf = (
                "<!-- pf:sec=sec-1 -->\n"
                "# 1. Experiment\n\n"
                "We test Alpha now in this study.\n"
                "We test Alpha now in this study.\n"
            )
            paper.write_bytes(dup_lf.replace("\n", "\r\n").encode("utf-8"))
            r_amb = client.post(
                f"/api/tasks/{t1['task_id']}/retry",
                json={"runner": "openai_compat"},
            )
            assert r_amb.status_code == 409
            assert r_amb.json()["error_code"] == "ERR_SELECTION_RELOCATE_REQUIRED"

            # Case D: Author manually re-selects on the 2nd occurrence -> succeeds and links lineage
            second_start = dup_lf.rindex("Alpha")
            second_end = second_start + len("Alpha")
            new_selection = {
                "start": second_start, "end": second_end, "selected_text": "Alpha",
                "doc_sha256": client.get("/api/document").json()["doc_sha256"],
            }
            reselect_scope = {
                **d1["scope"],
                "file_path": "manuscript/paper.md",
                "selection": new_selection,
            }
            prev_reselect = client.post(
                "/api/tasks/preview",
                json={
                    "skill": t1["skill"],
                    "instruction": t1["instruction"],
                    "scope": reselect_scope,
                },
            ).json()
            r_res = client.post(
                f"/api/tasks/{t1['task_id']}/retry",
                json={
                    "runner": "openai_compat",
                    "file_path": "manuscript/paper.md",
                    "selection": new_selection,
                    "preview_sha256": prev_reselect["preview_sha256"],
                },
                headers={"Sec-Fetch-Mode": "cors"},
            )
            assert r_res.status_code == 202, r_res.text
            t3 = _wait_terminal(client, r_res.json()["task"]["task_id"])
            diff3 = client.get(f"/api/worktrees/{t3['task_id']}/diff").json()
            assert diff3["hunks"][0]["before_start_line"] == 5
            assert diff3["hunks"][0]["after_markdown"] == "We test Omega now in this study."
            client.post(f"/api/worktrees/{t3['task_id']}/reject", json={"scope": "task"})

            # Case E: Target completely deleted -> PAUSE with 409
            missing_lf = "<!-- pf:sec=sec-1 -->\n# 1. Experiment\n\nNothing matches here.\n"
            paper.write_bytes(missing_lf.replace("\n", "\r\n").encode("utf-8"))
            r_missing = client.post(
                f"/api/tasks/{t1['task_id']}/retry",
                json={"runner": "openai_compat"},
            )
            assert r_missing.status_code == 409
            assert r_missing.json()["error_code"] == "ERR_SELECTION_RELOCATE_REQUIRED"

            same_offset = "x" * alpha_start + "Alpha" + "y" * 120
            paper.write_bytes(same_offset.encode())
            resp = client.post(
                f"/api/tasks/{t1['task_id']}/retry", json={"runner": "openai_compat"}
            )
            assert resp.status_code == 409
            assert resp.json()["error_code"] == "ERR_SELECTION_RELOCATE_REQUIRED"

            # Case F: Edit after preview invalidates preview -> 409 ERR_TASK_PREVIEW_CHANGED
            paper.write_bytes(shifted_lf.replace("\n", "\r\n").encode("utf-8"))
            prev_drift = client.post(
                "/api/tasks/preview",
                json={"skill": t1["skill"], "instruction": t1["instruction"], "scope": d1["scope"]},
            ).json()
            paper.write_bytes(
                shifted_lf.replace("study", "CHANGED study").replace("\n", "\r\n").encode("utf-8")
            )
            r_drift = client.post(
                f"/api/tasks/{t1['task_id']}/retry",
                json={"runner": "openai_compat", "preview_sha256": prev_drift["preview_sha256"]},
                headers={"Sec-Fetch-Mode": "cors"},
            )
            assert r_drift.status_code == 409
            assert r_drift.json()["error_code"] == "ERR_TASK_PREVIEW_CHANGED"

        # Case G: Service restart -> restore shifted text + CRLF -> retry from fresh app instance!
        paper.write_bytes(shifted_lf.replace("\n", "\r\n").encode("utf-8"))
        with TestClient(create_app(tmp_path), base_url="http://127.0.0.1") as client_restarted:
            detail_t1 = client_restarted.get(f"/api/tasks/{t1['task_id']}").json()
            assert detail_t1["task"]["scope"]["selection"]["selected_text"] == "Alpha"
            prev_after_restart = client_restarted.post(
                "/api/tasks/preview",
                json={
                    "skill": detail_t1["task"]["skill"],
                    "instruction": detail_t1["task"]["instruction"],
                    "scope": detail_t1["task"]["scope"],
                    "runner": "openai_compat",
                },
            ).json()
            assert prev_after_restart["reanchored"] is True
            r_after_restart = client_restarted.post(
                f"/api/tasks/{t1['task_id']}/retry",
                json={
                    "runner": "openai_compat",
                    "preview_sha256": prev_after_restart["preview_sha256"],
                },
                headers={"Sec-Fetch-Mode": "cors"},
            )
            assert r_after_restart.status_code == 202
            t_restarted = _wait_terminal(
                client_restarted, r_after_restart.json()["task"]["task_id"]
            )
            assert t_restarted["status"] == "succeeded"


def _http_json(
    url: str, *, method: str = "GET", body: dict[str, Any] | None = None
) -> tuple[int, dict[str, Any]]:
    data = json.dumps(body).encode("utf-8") if body is not None else None
    headers = {"Content-Type": "application/json"} if body is not None else {}
    req = urllib.request.Request(url, data=data, headers=headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=10.0) as resp:
            return resp.status, json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as err:
        return err.code, json.loads(err.read().decode("utf-8"))


def _wait_server_health(base_url: str, timeout: float = 15.0) -> None:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        try:
            code, payload = _http_json(f"{base_url}/api/health")
            if code == 200 and payload.get("ok"):
                return
        except Exception:
            time.sleep(0.1)
    raise AssertionError(f"Server at {base_url} did not become healthy within {timeout}s")


def _spawn_uvicorn_server(
    workspace: Path, port: int, *, desktop_mode: bool = False
) -> subprocess.Popen[str]:
    env = dict(os.environ)
    env["PAPERFLOW_TASK_LEASE_TTL"] = "2.5"
    env["PAPERFLOW_TASK_HEARTBEAT_INTERVAL"] = "0.25"
    script = (
        f"import uvicorn; "
        f"from pathlib import Path; "
        f"from paperflow.api.app import create_app; "
        f"app = create_app(Path({str(workspace)!r}), port={port}, desktop_mode={desktop_mode}); "
        f"server = uvicorn.Server(uvicorn.Config(app, host='127.0.0.1', port={port}, "
        f"log_level='warning')); "
        f"import threading, sys\n"
        f"def stop():\n"
        f"    if sys.stdin.readline().strip() == 'stop': server.should_exit = True\n"
        f"threading.Thread(target=stop, daemon=True).start()\nserver.run()"
    )
    return subprocess.Popen(
        [sys.executable, "-c", script],
        cwd=str(Path(__file__).resolve().parent.parent),
        env=env,
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )


def test_task14_real_concurrent_instances_crash_recovery_cas_and_isolation(
    tmp_path: Path, monkeypatch: Any
) -> None:
    ws_a = tmp_path / "ws_a"
    ws_b = tmp_path / "ws_b"
    for ws in (ws_a, ws_b):
        init_workspace(ws)
        ms = ws / "manuscript"
        ms.mkdir(parents=True, exist_ok=True)
        (ms / "paper.md").write_text(
            "<!-- pf:sec=sec-1 -->\n# 1. Intro\n\nConcurrent test paragraph.\n",
            encoding="utf-8",
            newline="\n",
        )
        ensure_git_workspace(ws)

    # Controlled CLI script that waits on a gate file so two real uvicorn servers overlap!
    gate_file = tmp_path / "release_gate.txt"
    started_flag = tmp_path / "cli_started.txt"
    cli_script = tmp_path / "controlled_cli.py"
    cli_script.write_text(
        "import os, sys, time\n"
        "from pathlib import Path\n"
        "_ = sys.stdin.read()\n"
        "Path(os.environ['STARTED_FLAG']).write_text('started', encoding='utf-8')\n"
        "gate = Path(os.environ['GATE_FILE'])\n"
        "deadline = time.monotonic() + 20.0\n"
        "while time.monotonic() < deadline and not gate.is_file():\n"
        "    time.sleep(0.05)\n"
        "print('<<<PAPERFLOW_BODY>>>\\n<!-- pf:sec=sec-1 -->\\n# 1. Intro\\n\\n"
        "Concurrent updated prose.\\n<<<END_PAPERFLOW_BODY>>>', flush=True)\n",
        encoding="utf-8",
    )
    (ws_a / ".paperflow" / "runtime.yaml").write_text(
        f"version: 1\n"
        f"default_runner: codex\n"
        f"timeout_seconds: 30\n"
        f"command:\n"
        f"  - {json.dumps(sys.executable)}\n"
        f"  - {json.dumps(str(cli_script))}\n"
        f"env:\n"
        f"  STARTED_FLAG: {json.dumps(str(started_flag))}\n"
        f"  GATE_FILE: {json.dumps(str(gate_file))}\n",
        encoding="utf-8",
    )

    p1 = _free_port()
    p2 = _free_port()
    srv1 = _spawn_uvicorn_server(ws_a, p1, desktop_mode=False)
    srv2: subprocess.Popen[str] | None = None
    srv3: subprocess.Popen[str] | None = None
    try:
        u1 = f"http://127.0.0.1:{p1}"
        _wait_server_health(u1)

        # Start slow task on real Server 1
        code, prev1 = _http_json(
            f"{u1}/api/tasks/preview",
            method="POST",
            body={
                "skill": "draft-section",
                "instruction": "Run slow",
                "scope": {"section_id": "sec-1"},
                "runner": "codex",
            },
        )
        assert code == 200
        code, created = _http_json(
            f"{u1}/api/tasks",
            method="POST",
            body={
                "skill": "draft-section",
                "instruction": "Run slow",
                "scope": {"section_id": "sec-1"},
                "runner": "codex",
                "preview_sha256": prev1["preview_sha256"],
            },
        )
        assert code == 202
        tid = created["task"]["task_id"]
        owner1 = created["task"]["owner_instance_id"]
        assert owner1

        # Wait until worker is genuinely running subprocess
        deadline = time.monotonic() + 10.0
        while time.monotonic() < deadline and not started_flag.is_file():
            time.sleep(0.05)
        assert started_flag.is_file()

        # Start REAL Server 2 (Desktop mode) on the SAME workspace while Server 1's task is active!
        srv2 = _spawn_uvicorn_server(ws_a, p2, desktop_mode=True)
        u2 = f"http://127.0.0.1:{p2}"
        _wait_server_health(u2)

        # Verify Server 2 startup did NOT abort Server 1's active task!
        code, t_from_2 = _http_json(f"{u2}/api/tasks/{tid}")
        assert code == 200
        assert t_from_2["task"]["status"] == "running", t_from_2
        assert t_from_2["task"]["owner_instance_id"] == owner1

        code, list_from_2 = _http_json(f"{u2}/api/tasks")
        assert len(list_from_2["active_instances"]) >= 2

        # Shut down Server 2 gracefully -> Server 1 keeps running!
        srv2.communicate(input="stop\n", timeout=15.0)
        assert srv2.returncode == 0
        srv2 = None

        # Release gate so Server 1 finishes task normally -> succeeds!
        gate_file.write_text("go", encoding="utf-8")
        deadline = time.monotonic() + 10.0
        final_status = "running"
        while time.monotonic() < deadline:
            _, td = _http_json(f"{u1}/api/tasks/{tid}")
            final_status = td["task"]["status"]
            if final_status in {"succeeded", "failed", "aborted"}:
                break
            time.sleep(0.05)
        assert final_status == "succeeded"

        # Now test real CRASH (SIGKILL / TerminateProcess) while a second task is running!
        started_flag.unlink(missing_ok=True)
        gate_file.unlink(missing_ok=True)
        # Reject diff so sec-1 is clean again
        _http_json(f"{u1}/api/worktrees/{tid}/reject", method="POST", body={"scope": "task"})

        _, prev2 = _http_json(
            f"{u1}/api/tasks/preview",
            method="POST",
            body={
                "skill": "draft-section",
                "instruction": "Crash test",
                "scope": {"section_id": "sec-1"},
                "runner": "codex",
            },
        )
        _, c2 = _http_json(
            f"{u1}/api/tasks",
            method="POST",
            body={
                "skill": "draft-section",
                "instruction": "Crash test",
                "scope": {"section_id": "sec-1"},
                "runner": "codex",
                "preview_sha256": prev2["preview_sha256"],
            },
        )
        tid2 = c2["task"]["task_id"]
        deadline = time.monotonic() + 10.0
        while time.monotonic() < deadline and not started_flag.is_file():
            time.sleep(0.05)
        assert started_flag.is_file()

        # Kill Server 1 ungracefully!
        srv1.kill()
        srv1.wait(timeout=10.0)

        # Start Server 3 -> detects dead PID / crash -> recovers tid2 atomically ONCE!
        p3 = _free_port()
        srv3 = _spawn_uvicorn_server(ws_a, p3, desktop_mode=False)
        u3 = f"http://127.0.0.1:{p3}"
        _wait_server_health(u3)

        _, t2_rec = _http_json(f"{u3}/api/tasks/{tid2}")
        assert t2_rec["task"]["status"] == "aborted"
        assert t2_rec["task"]["recovery_state"] == "recovered"
        recovery_logs = [e for e in t2_rec["logs"] if "原子恢复" in str(e.get("line", ""))]
        assert len(recovery_logs) == 1
        srv3.terminate()
        srv3.wait(timeout=10.0)
        srv3 = None
    finally:
        for proc in (srv1, srv2, srv3):
            if proc is not None and proc.poll() is None:
                proc.kill()
                proc.wait(timeout=5.0)

    # Verify CAS terminal immutability + concurrent recovery race + ws_b isolation in-process
    monkeypatch.setenv("PAPERFLOW_TASK_LEASE_TTL", "1.0")
    bus_a = WorkspaceEventBus(ws_a)
    bus_b = WorkspaceEventBus(ws_b)
    mgr_b = TaskManager(ws_b, bus_b)
    mgr_a1 = TaskManager(ws_a, bus_a)
    mgr_a2 = TaskManager(ws_a, bus_a)
    try:
        # Late terminal write CANNOT overwrite 'aborted' back to 'succeeded'!
        won_late = mgr_a1._update_task_row(
            tid2,
            status=AgentTaskStatus.SUCCEEDED,
            summary="stale late result",
            expected_attempt_token="wrong-or-stale-token",
            require_active=True,
        )
        assert won_late is False
        assert mgr_a1.get_task(tid2).status is AgentTaskStatus.ABORTED
        with closing(mgr_a1._open_db()) as conn:
            old = conn.execute(
                "SELECT attempt_token, owner_instance_id FROM agent_tasks WHERE task_id=?", (tid2,)
            ).fetchone()
        assert not mgr_a1._update_task_row(
            tid2, status=AgentTaskStatus.SUCCEEDED,
            expected_attempt_token=old[0], expected_owner=old[1],
        )

        # Concurrent multi-instance recovery race on one orphan task -> recovered == 1!
        with closing(
            connect_database(database_path(ws_a), load_vector=False, must_exist=True)
        ) as conn:
            conn.execute("BEGIN IMMEDIATE")
            conn.execute(
                "INSERT INTO task_instances (instance_id, pid, mode, started_at, "
                "heartbeat_at, lease_expires_at, status) VALUES ("
                "'dead_inst', 999999, 'web', '2026-01-01T00:00:00Z', "
                "'2026-01-01T00:00:00Z', '2026-01-01T00:00:01Z', 'active')"
            )
            conn.execute(
                "INSERT INTO agent_tasks (task_id, skill, instruction, runner, model, "
                "status, scope_json, ref_keys_json, metric_table_ids_json, logs_json, "
                "summary, created_at, owner_instance_id, attempt_token, recovery_state) "
                "VALUES ('race_task_1', 'polish', 'test', 'codex', NULL, 'running', "
                "'{}', '[]', '[]', '[]', '', '2026-01-01T00:00:00Z', "
                "'dead_inst', 'tok_race', 'none')"
            )
            conn.execute("COMMIT")

        results: list[dict[str, int]] = []
        r_lock = threading.Lock()
        barrier = threading.Barrier(2)

        def _race(m: TaskManager) -> None:
            barrier.wait()
            res = m.recover_stale_tasks()
            with r_lock:
                results.append(res)

        t_r1 = threading.Thread(target=_race, args=(mgr_a1,))
        t_r2 = threading.Thread(target=_race, args=(mgr_a2,))
        t_r1.start()
        t_r2.start()
        t_r1.join(timeout=5.0)
        t_r2.join(timeout=5.0)
        assert sum(r["recovered_count"] for r in results) == 1
        assert mgr_b.recover_stale_tasks()["recovered_count"] == 0
    finally:
        mgr_a1.shutdown()
        mgr_a2.shutdown()
        mgr_b.shutdown()


def test_task25_history_pagination_six_runners_search_redaction_and_restart(tmp_path: Path) -> None:
    init_workspace(tmp_path)
    ms = tmp_path / "manuscript"
    ms.mkdir(parents=True, exist_ok=True)
    (ms / "paper.md").write_text(
        "<!-- pf:sec=sec-1 -->\n# 1. Intro\n\nTask history test.\n",
        encoding="utf-8",
    )
    ensure_git_workspace(tmp_path)

    all_runners = [
        "codex", "claude_code", "cursor", "opencode", "antigravity", "openai_compat", "grok"
    ]
    statuses = ["succeeded", "failed", "aborted"]

    # Seed 55 historical tasks directly via TaskManager DB initializer
    bus = WorkspaceEventBus(tmp_path)
    mgr = TaskManager(tmp_path, bus)
    try:
        with closing(mgr._open_db()) as conn:
            conn.execute("BEGIN IMMEDIATE")
            for i in range(55):
                tid = f"hist{i:04d}" + "a" * 24
                runner = all_runners[i % len(all_runners)]
                status = statuses[i % len(statuses)]
                created_at = f"2026-01-{(i // 24) + 1:02d}T{(i % 24):02d}:00:00Z"
                instruction = (
                    "NeedleEarliest001 earliest special instruction token=onlySyntheticSecret"
                    if i == 0
                    else f"Batch task instruction #{i}"
                )
                logs = json.dumps(
                    [
                        {
                            "stream": "stdout",
                            "line": (
                                "Connected with sk-1234567890abcdef1234567890 "
                                "and Bearer topsecretvalue"
                            ),
                            "truncated": False,
                            "timestamp": created_at,
                        },
                        {
                            "stream": "stderr",
                            "line": '{"Authorization":"Basic onlyFakeQuotedAuth"}',
                            "truncated": False,
                            "timestamp": created_at,
                        },
                        {
                            "stream": "stdout",
                            "line": "ordinary progress",
                            "truncated": False,
                            "timestamp": created_at,
                        },
                    ],
                    ensure_ascii=False,
                )
                conn.execute(
                    "INSERT INTO agent_tasks (task_id, skill, instruction, runner, model, status, "
                    "scope_json, ref_keys_json, metric_table_ids_json, logs_json, summary, "
                    "result_preview, created_at, finished_at) "
                    "VALUES (?, 'polish', ?, ?, 'm-1', ?, '{}', '[]', '[]', ?, ?, ?, ?, ?)",
                    (
                        tid,
                        instruction,
                        runner,
                        status,
                        logs,
                        f"Summary for {runner} #{i} token=onlySyntheticSecret",
                        f"Result preview body sk-1234567890abcdef1234567890 for task #{i}\n"
                        '{"refreshToken":"onlyFakeRefresh"}\n'
                        '{"authToken":"onlyFakeAuth"}',
                        created_at,
                        created_at,
                    ),
                )
            conn.execute("COMMIT")
    finally:
        mgr.shutdown()

    with TestClient(create_app(tmp_path), base_url="http://127.0.0.1") as client:
        # 1) Default page = 50, has_more = True, next_cursor present, earliest NOT in page 1
        r_p1 = client.get("/api/tasks").json()
        assert r_p1["total"] == 55
        assert len(r_p1["tasks"]) == 50
        assert r_p1["has_more"] is True
        p1_ids = [t["task_id"] for t in r_p1["tasks"]]
        earliest_id = "hist0000" + "a" * 24
        assert earliest_id not in p1_ids

        # Insert a brand-new task AFTER loading page 1 -> keyset cursor page 2 still gets exact 5!
        with closing(client.app.state.task_manager._open_db()) as conn:
            conn.execute("BEGIN IMMEDIATE")
            conn.execute(
                "INSERT INTO agent_tasks (task_id, skill, instruction, runner, model, status, "
                "scope_json, ref_keys_json, metric_table_ids_json, logs_json, summary, "
                "created_at) VALUES ('newest999', 'polish', 'newest insert', 'codex', NULL, "
                "'succeeded', '{}', '[]', '[]', '[]', 'new', '2026-12-31T23:59:59Z')"
            )
            conn.execute("COMMIT")

        cur = r_p1["next_cursor"]
        r_p2 = client.get(
            "/api/tasks",
            params={
                "before_created_at": cur["before_created_at"],
                "before_task_id": cur["before_task_id"],
            },
        ).json()
        p2_ids = [t["task_id"] for t in r_p2["tasks"]]
        assert len(p2_ids) == 5
        assert set(p1_ids).isdisjoint(set(p2_ids))
        assert earliest_id in p2_ids
        assert r_p2["has_more"] is False

        # 2) Every registered runner, including Grok, has the exact seeded count.
        for runner in all_runners:
            res = client.get("/api/tasks", params={"runner": runner}).json()
            seeded = len(range(all_runners.index(runner), 55, len(all_runners)))
            # newest999 was inserted after the first page, before filtering.
            assert res["total"] == seeded + int(runner == "codex")
            assert all(t["runner"] == runner for t in res["tasks"])

        # 3) Search across all pages finds earliest task + combined status & runner filter
        res_search = client.get(
            "/api/tasks",
            params={"q": "NeedleEarliest001", "runner": "codex", "status": "succeeded"},
        ).json()
        assert res_search["total"] == 1
        assert "onlySyntheticSecret" not in json.dumps(res_search)
        assert res_search["tasks"][0]["task_id"] == earliest_id

        # 4) Empty search result
        res_none = client.get("/api/tasks", params={"q": "NoSuchTaskKeywordXYZ"}).json()
        assert res_none["total"] == 0
        assert res_none["tasks"] == []

        # 5) Detail endpoint returns redacted logs & result_preview & survives restart
        det = client.get(f"/api/tasks/{earliest_id}").json()
        assert "onlySyntheticSecret" not in json.dumps(det)
        assert "NeedleEarliest001" in det["task"]["instruction"]
        assert "Result preview body" in det["result_preview"]
        assert "sk-1234567890abcdef" not in det["result_preview"]
        assert "[redacted]" in det["result_preview"]
        log_text = json.dumps(det["logs"], ensure_ascii=False)
        assert "sk-1234567890abcdef" not in log_text
        assert "topsecretvalue" not in log_text
        assert "[redacted]" in log_text

    # Re-open in fresh server instance -> still inspectable!
    with TestClient(create_app(tmp_path), base_url="http://127.0.0.1") as client2:
        det2 = client2.get(f"/api/tasks/{earliest_id}").json()
        for detail in (det, det2):
            assert "onlyFake" not in json.dumps(detail)
            assert "ordinary progress" in json.dumps(detail["logs"])
        for hidden in ("onlySyntheticSecret", "onlyFakeRefresh", "onlyFakeAuth"):
            assert client2.get("/api/tasks", params={"q": hidden}).json()["total"] == 0
        assert det2["task"]["task_id"] == earliest_id
        assert "Result preview body" in det2["result_preview"]
        assert "sk-1234567890abcdef" not in det2["result_preview"]


def test_batch3_fresh_manuscript_and_live_pid(tmp_path: Path) -> None:
    ms = tmp_path / "manuscript"
    ms.mkdir()
    (ms / "paper.md").write_bytes(b"# Title\n\nAlpha\n")
    ports = [_free_port(), _free_port()]
    servers = [_spawn_uvicorn_server(tmp_path, p, desktop_mode=i == 1)
               for i, p in enumerate(ports)]
    try:
        urls = [f"http://127.0.0.1:{p}" for p in ports]
        for url in urls:
            _wait_server_health(url, timeout=30)
        deadline = time.monotonic() + 8
        while time.monotonic() < deadline:
            if all(len(_http_json(f"{u}/api/tasks")[1]["active_instances"]) == 2 for u in urls):
                break
            time.sleep(0.2)
        else:
            raise AssertionError("Both fresh processes must discover each other")
        for server in servers:
            server.communicate(input="stop\n", timeout=15)
            assert server.returncode == 0
    finally:
        for server in servers:
            if server.poll() is None:
                server.kill()
                server.wait(timeout=10)
    manager = TaskManager(tmp_path, WorkspaceEventBus(tmp_path))
    try:
        with closing(manager._open_db()) as db:
            db.execute(
                "INSERT INTO task_instances VALUES('paused',?,'web','2000','2000','2000','active')",
                (os.getpid(),),
            )
            db.execute(
                "INSERT INTO agent_tasks (task_id,skill,instruction,runner,status,scope_json,"
                "ref_keys_json,metric_table_ids_json,logs_json,summary,created_at,owner_instance_id,"
                "attempt_token,recovery_state) VALUES ('paused_task','polish','x','codex',"
                "'running','{}','[]','[]','[]','','2000','paused','t','none')"
            )
            db.commit()
        assert manager.recover_stale_tasks()["skipped_live_count"] == 1
        assert manager.get_task("paused_task").status is AgentTaskStatus.RUNNING
    finally:
        manager.shutdown()
    broken = tmp_path / "broken"
    database_path(broken).parent.mkdir(parents=True)
    database_path(broken).write_bytes(b"bad sqlite")
    with TestClient(create_app(broken), base_url="http://127.0.0.1") as client:
        assert client.get("/api/health").status_code == 200


def test_batch3_multifile_loopback_and_negation(tmp_path: Path) -> None:
    init_workspace(tmp_path)
    ms = tmp_path / "manuscript"
    ms.mkdir(exist_ok=True)
    files = {
        f"manuscript/{i}.md": f"<!-- pf:sec=sec-{i} -->\n# Part {i}\n\n{text}\n"
        for i, text in enumerate(("StartAlpha", "MiddleBeta", "EndGamma"))
    }
    for name, content in files.items():
        (tmp_path / name).write_bytes(content.encode())
    ensure_git_workspace(tmp_path)

    def handler(index: int, body: dict[str, Any]) -> tuple[int, dict[str, Any]]:
        result = ""
        if index < 2:
            result = "\n".join(
                f"<<<PAPERFLOW_FILE: {name}>>>\n{content}Edited\n<<<PAPERFLOW_END_FILE>>>"
                for name, content in files.items() if index == 0 or "1.md" not in name
            )
        return 200, {"choices": [{"message": {"content": result}}]}

    with _LoopbackOpenAIServer(handler) as srv:
        _write_openai_runtime(tmp_path, srv.base_url)
        with TestClient(create_app(tmp_path), base_url="http://127.0.0.1") as client:
            for index in range(3):
                _, task = _preview_and_dispatch_create(client, {
                    "skill": "polish", "runner": "openai_compat", "instruction": "不要删除章节",
                })
                final = _wait_terminal(client, task["task_id"])
                prompt = srv.requests[index]["messages"][-1]["content"]
                assert all(content.strip() in prompt for content in files.values())
                if index == 0:
                    assert final["status"] == "succeeded", final
                    assert client.post(
                        f"/api/worktrees/{task['task_id']}/reject", json={"scope": "task"}
                    ).status_code == 200
                else:
                    assert final["error"]["error_code"] == "ERR_AGENT_OUTPUT_INVALID", final
                assert all((tmp_path / k).read_bytes() == v.encode() for k, v in files.items())

    import pytest

    from paperflow.drafting import CandidateCoverageError, validate_candidate_coverage

    for instruction in ("不要删除 sec-1 章节", "Do not delete section sec-1", "删除 sec-2 章节"):
        with pytest.raises(CandidateCoverageError):
            validate_candidate_coverage(
                baseline_files={"x": "".join(files.values())},
                candidate_files={"x": files["manuscript/0.md"]},
                instruction=instruction,
            )


def test_batch3_paragraph_boundaries_and_tail_only() -> None:
    import pytest

    from paperflow.drafting import (
        CandidateCoverageError,
        _partition_file_segments,
        validate_candidate_coverage,
    )

    source = "Heading\n\n" + "X" * 900 + "\n\n" + "Y" * 800 + "\n"
    chunks = _partition_file_segments("manuscript/paper.md", source, 300)
    assert all(chunk.strip() for _, _, _, chunk, _ in chunks)
    assert "\n".join(chunk for _, _, _, chunk, _ in chunks) == source
    with pytest.raises(CandidateCoverageError, match="末尾段落"):
        validate_candidate_coverage(
            baseline_files={"paper.md": "Alpha\n\nBeta\n\nTail text here"},
            candidate_files={"paper.md": "Tail text here"},
            instruction="Polish",
        )


def test_batch3_mixed_anchor_coverage(tmp_path: Path) -> None:
    init_workspace(tmp_path)
    paper = tmp_path / "manuscript" / "paper.md"
    paper.parent.mkdir(exist_ok=True)
    middle = "# Methods\n\nThe only description of the study method.\n\n"
    source = (
        "<!-- pf:sec=intro -->\n# Introduction\n\n" + "Long research paragraph. " * 35
        + "\n\n" + middle + "<!-- pf:sec=results -->\n# Results\n\n"
        + "Significant findings. " * 35 + "\n"
    )
    paper.write_bytes(source.encode())
    ensure_git_workspace(tmp_path)

    def handler(index: int, body: dict[str, Any]) -> tuple[int, dict[str, Any]]:
        text = source.replace(middle, "")
        return 200, {"choices": [{"message": {
            "content": f"<<<PAPERFLOW_BODY>>>\n{text}<<<END_PAPERFLOW_BODY>>>",
        }}]}

    with _LoopbackOpenAIServer(handler) as srv:
        _write_openai_runtime(tmp_path, srv.base_url)
        with TestClient(create_app(tmp_path), base_url="http://127.0.0.1") as client:
            for instruction, expected in (
                ("Preserve all sections", "failed"),
                ("Shorten Methods by 10% and preserve every chapter", "failed"),
                ("Remove duplicate sentences in Methods", "failed"),
                ("Remove Methods duplicates", "failed"),
                ("精简 Methods 章节，保留全部章节", "failed"),
                ("删除 Methods 章节中的重复句子", "failed"),
                ("请不要删除 Methods 章节", "failed"),
                ("Delete Methods", "succeeded"),
                ("Remove the entire Methods section.", "succeeded"),
                ("请将 Methods 章节删除。", "succeeded"),
            ):
                _, task = _preview_and_dispatch_create(client, {
                    "skill": "polish", "runner": "openai_compat", "instruction": instruction,
                })
                final = _wait_terminal(client, task["task_id"])
                assert final["status"] == expected, final
                if expected == "failed":
                    assert final["error"]["error_code"] == "ERR_AGENT_OUTPUT_INVALID"
                    assert final["error"]["details"]["missing_headings"] == ["methods"]
                else:
                    assert final["warnings"]
                assert paper.read_bytes() == source.encode()


def test_batch3_legacy_retry_and_history_error_redaction(tmp_path: Path) -> None:
    init_workspace(tmp_path)
    paper = tmp_path / "manuscript" / "paper.md"
    paper.parent.mkdir(exist_ok=True)
    text = "# Research\nBravo and Alpha is effective.\n"
    paper.write_bytes(text.encode())
    ensure_git_workspace(tmp_path)
    old = {"file_path": "manuscript/paper.md", "selection": {"start": 11, "end": 16}}
    error = {
        "error_code": "ERR_AGENT_EXIT", "message": "token=fakeHistorySecret",
        "hint": "Bearer fakeHistorySecret",
        "details": {"reason": "Bearer fakeHistorySecret", "info": [
            {"token": "fakeHistorySecret", "api_key": "fakeHistorySecret", "retry": True},
        ]},
    }

    def handler(index: int, body: dict[str, Any]) -> tuple[int, dict[str, Any]]:
        return 200, {"choices": [{"message": {
            "content": "<<<PAPERFLOW_BODY>>>\nOmega\n<<<END_PAPERFLOW_BODY>>>",
        }}]}

    with _LoopbackOpenAIServer(handler) as srv:
        _write_openai_runtime(tmp_path, srv.base_url)
        with TestClient(create_app(tmp_path), base_url="http://127.0.0.1") as client:
            with closing(client.app.state.task_manager._open_db()) as db:
                for tid, parent in (("oldtask", None), ("other", "oldtask")):
                    db.execute(
                        "INSERT INTO agent_tasks (task_id,skill,instruction,runner,status,"
                        "scope_json,ref_keys_json,metric_table_ids_json,logs_json,summary,"
                        "created_at,error_json,parent_task_id) VALUES (?, 'polish','Polish',"
                        "'openai_compat','failed',?,'[]','[]','[]','','2026-01-01T00:00:00Z',?,?)",
                        (tid, json.dumps(old), json.dumps(error), parent),
                    )
                db.commit()
            for path in ("/api/tasks", "/api/tasks/oldtask", "/api/tasks/other"):
                response = client.get(path)
                assert response.status_code == 200
                assert "fakeHistorySecret" not in response.text
                assert "[redacted]" in response.text
            assert client.get("/api/tasks/other").json()["parent_task"]["error"][
                "details"
            ]["info"][0]["retry"]
            version = client.get("/api/document").json()["doc_sha256"]
            url = "/api/tasks/oldtask/retry"
            body = {"skill": "polish", "instruction": "Polish", "runner": "openai_compat"}
            initial = client.post("/api/tasks/preview", json={**body, "scope": old}).json()
            for selection in (
                None, old["selection"], {"start": 11, "end": 16, "selected_text": "Bravo"},
                {"start": 11, "end": 16, "selected_text": "Alpha", "doc_sha256": version},
            ):
                rejected = client.post(url, json={
                    **old, "selection": selection, "preview_sha256": initial["preview_sha256"],
                }, headers={"Sec-Fetch-Mode": "cors"})
                assert rejected.status_code == 409, rejected.text
                assert rejected.json()["error_code"] == "ERR_SELECTION_RELOCATE_REQUIRED"
                assert not srv.requests
            start = text.index("Alpha")
            updated = {**old, "selection": {
                "start": start, "end": start + 5, "selected_text": "Alpha", "doc_sha256": version,
            }}
            preview = client.post("/api/tasks/preview", json={**body, "scope": updated}).json()
            accepted = client.post(url, json={
                **updated, "preview_sha256": preview["preview_sha256"],
            }, headers={"Sec-Fetch-Mode": "cors"})
            assert accepted.status_code == 202, accepted.text
            final = _wait_terminal(client, accepted.json()["task"]["task_id"])
            assert final["status"] == "succeeded" and final["parent_task_id"] == "oldtask"
            assert len(srv.requests) == 1
            sent = srv.requests[0]["messages"][-1]["content"]
            assert "Alpha" in sent and "Bravo" not in sent
            assert paper.read_bytes() == text.encode()


def test_batch3_reject_emptied_chapters_before_diff(tmp_path: Path) -> None:
    init_workspace(tmp_path)
    paper = tmp_path / "manuscript" / "paper.md"
    paper.parent.mkdir(exist_ok=True)
    anchor = "<!-- pf:sec=methods -->\n"
    heading = "# Methods\n\n"
    middle = anchor + heading + "Method content. " * 12 + "\n\n"
    source = (
        "<!-- pf:sec=intro -->\n# Introduction\n\n" + "Intro material. " * 32
        + "\n\n" + middle + "<!-- pf:sec=results -->\n# Results\n\n"
        + "Result material. " * 32 + "\n\n<!-- pf:sec=future -->\n# Future\n"
    )
    paper.write_bytes(source.replace("\n", "\r\n").encode())
    original = paper.read_bytes()
    ensure_git_workspace(tmp_path)
    replacements = (anchor, anchor + heading, heading, anchor + heading + "<!-- TODO -->\n")

    def handler(index: int, body: dict[str, Any]) -> tuple[int, dict[str, Any]]:
        text = source.replace(middle, replacements[index] if index < 4 else anchor + heading)
        return 200, {"choices": [{"message": {
            "content": f"<<<PAPERFLOW_BODY>>>\n{text}<<<END_PAPERFLOW_BODY>>>",
        }}]}

    with _LoopbackOpenAIServer(handler) as srv:
        _write_openai_runtime(tmp_path, srv.base_url)
        with TestClient(create_app(tmp_path), base_url="http://127.0.0.1") as client:
            for index in range(5):
                _, task = _preview_and_dispatch_create(client, {
                    "skill": "polish", "runner": "openai_compat",
                    "instruction": "Preserve all sections" if index < 4 else "Delete Methods",
                })
                final = _wait_terminal(client, task["task_id"])
                if index < 4:
                    assert final["status"] == "failed", final
                    assert final["error"]["error_code"] == "ERR_AGENT_OUTPUT_INVALID"
                    details = final["error"]["details"]
                    assert "methods" in details["missing_sections"] + details["empty_sections"]
                    assert not client.get(f"/api/tasks/{task['task_id']}").json()["diff_available"]
                else:
                    assert final["status"] == "succeeded", final
                    assert any("methods" in warning for warning in final["warnings"])
                    assert all("future" not in warning for warning in final["warnings"])
                assert paper.read_bytes() == original


def test_batch3_unanchored_and_duplicate_section_bodies() -> None:
    import pytest

    from paperflow.drafting import CandidateCoverageError, validate_candidate_coverage

    original = "# Methods\n\nA.\n\n# Methods\n\nB.\n\n# Empty\n"
    assert not validate_candidate_coverage(
        baseline_files={"x": original}, candidate_files={"x": original}, instruction="Polish"
    )
    for instruction in ("Preserve all sections", "Delete Empty, preserve Methods"):
        with pytest.raises(CandidateCoverageError) as exc:
            validate_candidate_coverage(
                baseline_files={"x": original},
                candidate_files={"x": original.replace("B.", "")},
                instruction=instruction,
            )
        assert exc.value.details["empty_sections"] == ["methods"]


def test_batch3_selection_surviving_duplicate_is_not_the_target(tmp_path: Path) -> None:
    init_workspace(tmp_path)
    paper = tmp_path / "manuscript" / "paper.md"
    paper.parent.mkdir(exist_ok=True)
    target = "The effect was significant."
    alpha = f"Group Alpha with a strict review. {target} Secondary analysis for Alpha."
    beta = f"Independent cohort Beta replication. {target} Summary for Beta only."
    text = f"# Methods\n\n{alpha}\n\n# Results\n\n{beta}\n"
    paper.write_bytes(text.encode())
    ensure_git_workspace(tmp_path)
    sent = []

    def handler(_idx: int, body: dict[str, Any]) -> tuple[int, dict[str, Any]]:
        sent.append(body)
        result = "<<<PAPERFLOW_BODY>>>\nReplacement.\n<<<END_PAPERFLOW_BODY>>>"
        return 200, {"choices": [{"message": {"content": result}}]}

    with _LoopbackOpenAIServer(handler) as srv:
        _write_openai_runtime(tmp_path, srv.base_url)
        with TestClient(create_app(tmp_path), base_url="http://127.0.0.1") as client:
            base = {"skill": "custom", "runner": "openai_compat", "instruction": "Polish this."}
            start = text.index(target)
            scope = {
                "file_path": "manuscript/paper.md",
                "selection": {"start": start, "end": start + len(target)},
            }
            preview, parent = _preview_and_dispatch_create(client, {**base, "scope": scope})
            tid = parent["task_id"]
            task = _wait_terminal(client, tid)
            assert task["status"] == "succeeded"
            assert task["scope"]["selection"]["occurrence_count"] == 2
            assert client.post(
                f"/api/worktrees/{tid}/reject", json={"scope": "task"}
            ).status_code == 200
            changed = text.replace(target, "No effect was found in Alpha.", 1).encode()
            paper.write_bytes(changed)
            legacy = dict(task["scope"]["selection"])
            legacy.pop("occurrence_count")
            for snapshot in (task["scope"], {**task["scope"], "selection": legacy}):
                resp = client.post("/api/tasks/preview", json={**base, "scope": snapshot})
                assert resp.status_code == 409, resp.text
                assert resp.json()["error_code"] == "ERR_SELECTION_RELOCATE_REQUIRED"
            retry = client.post(
                f"/api/tasks/{tid}/retry", json={"preview_sha256": preview["preview_sha256"]}
            )
            assert retry.status_code == 409, retry.text
            assert retry.json()["error_code"] == "ERR_SELECTION_RELOCATE_REQUIRED"
            assert len(sent) == 1
            assert paper.read_bytes() == changed

            # Moving an intact paragraph preserves its context and both occurrences.
            moved = f"# Methods\n\n{beta}\n\n# Results\n\n{alpha}\n"
            paper.write_bytes(moved.encode())
            resp = client.post("/api/tasks/preview", json={**base, "scope": task["scope"]})
            assert resp.status_code == 200, resp.text
            idx = moved.rindex(target)
            assert resp.json()["selection"] == [idx, idx + len(target)]
