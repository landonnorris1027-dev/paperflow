"""Stability batch 2. No external inference or changes to a real account."""

from __future__ import annotations

import json
import os
import queue
import subprocess
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any
from urllib.request import ProxyHandler, build_opener

import pytest
from fastapi.testclient import TestClient

from paperflow.api.app import create_app
from paperflow.core import agent_login, agent_settings, agent_status
from paperflow.core.agent_programs import Program
from paperflow.core.agent_runner import AgentRunError, load_runtime_config, run_agent
from paperflow.core.models import AgentRunnerKind as Kind
from test_m4_runners_tasks import (
    _MockOpenAIServer,
    _setup_v2_workspace,
    _wait_for_terminal,
    _write_fake_cli_bin,
)


@pytest.fixture(autouse=True)
def isolate(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(agent_settings, "machine_root", lambda: tmp_path / "profile")
    agent_status.invalidate()


def test_desktop_capabilities_with_open_control_pipe(tmp_path: Path) -> None:
    _setup_v2_workspace(tmp_path)
    dist = tmp_path / "dist"
    dist.mkdir()
    (dist / "index.html").write_text("<title>Desktop</title>", encoding="utf-8")
    env = {**os.environ, "PYTHONIOENCODING": "utf-8", "PAPERFLOW_OFFLINE": "1",
           "FASTEMBED_CACHE_PATH": str(tmp_path / "empty-cache")}
    with subprocess.Popen(
        [sys.executable, "-m", "paperflow", "web", "serve", "--workspace", str(tmp_path),
         "--desktop-session", "capabilities-test", "--dist-dir", str(dist)],
        stdin=subprocess.PIPE, stdout=subprocess.PIPE, encoding="utf-8", env=env, shell=False,
    ) as child:
        try:
            assert child.stdout and child.stdin
            frames: queue.Queue[str] = queue.Queue()

            def read_frames() -> None:
                assert child.stdout
                for line in child.stdout:
                    frames.put(line)

            threading.Thread(target=read_frames, daemon=True).start()
            ready = json.loads(frames.get(timeout=30))
            assert ready["event"] == "ready"
            url = f"http://127.0.0.1:{ready['port']}/api/agent/capabilities"
            # Keep the control pipe open and idle throughout the request.
            with build_opener(ProxyHandler({})).open(
                url + "?runner=openai_compat", timeout=10
            ) as response:
                assert response.status == 200
                checks = {item["key"]: item["status"] for item in json.load(response)["checks"]}
                assert checks["worktree"] == "ready"
            child.stdin.write("pause after-diagnostics\n")
            child.stdin.flush()
            assert json.loads(frames.get(timeout=5))["event"] == "paused"
            child.stdin.write("stop\n")
            child.stdin.flush()
            assert child.wait(timeout=10) == 0
        finally:
            if child.poll() is None:
                child.kill()


def test_switch_pin_clear_and_inherit(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _setup_v2_workspace(tmp_path)
    out = tmp_path / "prompt"
    first = _write_fake_cli_bin(
        tmp_path / "one", "codex", version_text="codex 1.0", prompt_dump=out
    )
    second = _write_fake_cli_bin(
        tmp_path / "two", "codex", version_text="codex 2.0", prompt_dump=tmp_path / "other"
    )
    claude = _write_fake_cli_bin(tmp_path / "two", "claude", version_text="claude 1.0")
    manual = tmp_path / "中文 路径" / first.name
    manual.parent.mkdir()
    manual.write_bytes(first.read_bytes())
    monkeypatch.setenv(
        "PATH", os.pathsep.join([str(first.parent), str(second.parent), os.environ["PATH"]])
    )
    api = "/api/agent/options"
    with TestClient(create_app(tmp_path), base_url="http://127.0.0.1") as client:

        def save(**payload: Any) -> dict:
            res = client.put(api, json=payload)
            assert res.status_code == 200, res.text
            return res.json()["selection"]

        save(runner="codex", scope="machine", executable="codex", model="machine-a")
        assert load_runtime_config(tmp_path)[1].default_model == "machine-a"
        assert (
            Path(save(runner="codex", executable=str(manual), model="paper-a")["executable"])
            == manual
        )
        assert save(runner="claude_code", executable=str(claude))["model"] is None
        save(runner="claude_code", model="paper-b")
        assert save(runner="codex")["model"] == "paper-a"
        monkeypatch.setenv("PATH", os.pathsep.join([str(second.parent), os.environ["PATH"]]))
        assert not load_runtime_config(tmp_path)[1].protocol
        result = run_agent(tmp_path, "actual prompt")
        assert Path(result.identity["executable"]) == manual
        assert out.read_text(encoding="utf-8") == "actual prompt"
        assert not (tmp_path / "other").exists()
        with pytest.raises(AgentRunError):
            run_agent(tmp_path, "never", read_only=True)
        manual.write_bytes(claude.read_bytes())
        with pytest.raises(AgentRunError):
            run_agent(tmp_path, "never")
        assert (
            client.put(api, json={"runner": "codex", "executable": str(claude)}).status_code == 422
        )
        assert save(runner="codex", executable=None)["executable"] is None
        run_agent(tmp_path, "auto")
        assert (tmp_path / "other").read_text(encoding="utf-8") == "auto"
        assert save(runner="codex", inherit=True)["model"] == "machine-a"
        first.unlink()
        with pytest.raises(AgentRunError):
            run_agent(tmp_path, "deleted")


def test_invalid_repair_dpapi(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _setup_v2_workspace(tmp_path)
    cfg = tmp_path / ".paperflow" / "runtime.yaml"
    secret = b"private-test-secret"
    original = b"api_key: " + secret + b"\ncommand: ["
    cfg.write_bytes(original)
    with TestClient(create_app(tmp_path), base_url="http://127.0.0.1") as client:
        check = client.get("/api/agent/options?runner=cursor")
        assert check.status_code == 200 and secret not in check.content
        assert "yaml" in check.json()["config"]["issues"]
        assert (
            client.post("/api/agent/probe", json={"runner": "cursor", "online": False}).status_code
            == 200
        )
        assert client.put("/api/agent/options", json={"runner": "codex"}).status_code == 422
        path = "/api/agent/config"
        data = {"revision": check.json()["config"]["revision"], "action": "reset"}
        assert client.post(path, json=data).status_code == 409
        assert cfg.read_bytes() == original
        data["confirmed"] = True
        with monkeypatch.context() as m:

            def failed(*args: object) -> None:
                raise OSError

            m.setattr(Path, "replace", failed)
            assert client.post(path, json=data).status_code == 422
            assert cfg.read_bytes() == original
        reset = client.post(path, json=data)
        assert reset.status_code == 200, reset.text
        assert secret not in reset.content and secret not in cfg.read_bytes()
        assert secret not in (cfg.parent / reset.json()["backup"]).read_bytes()
        assert client.post(path, json=data).status_code == 409
        assert load_runtime_config(tmp_path)[1].default_runner == Kind.CODEX


@pytest.mark.parametrize(
    ("message", "status"),
    [
        ("expired session", "expired"),
        ("network unreachable", "network"),
        ("timed out", "timeout"),
        ("HTTP 403", "forbidden"),
        ("401 unauthorized", "unauthorized"),
        ("unexpected", "failed"),
    ],
)
def test_rpc_status(message: str, status: str) -> None:
    class RPC:
        def request(self, method: str, **kwargs: Any) -> dict:
            if method == "account/read":
                assert kwargs == {"refreshToken": False}
                return {"account": {"type": "chatgpt", "email": "private"}}
            raise AgentRunError("ERR_AGENT_RPC", message)

    report = agent_status.codex_report(RPC())
    assert report["model_status"] == status and "private" not in str(report)
    assert report["login"] == ("expired" if status == "expired" else "logged_in")


@pytest.mark.parametrize(
    "flow", ["browser", "device", "cancel", "timeout", "existing", "shutdown", "failure"]
)
def test_login_process_lifecycle(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, flow: str
) -> None:
    marker = tmp_path / "events"
    script = tmp_path / "rpc.py"
    script.write_text(
        """
import json,sys
from pathlib import Path
events=Path(sys.argv[1])
flow=sys.argv[2]
logged=flow=="existing"
def send(**kw):print(json.dumps(kw),flush=True)
for line in sys.stdin:
    req=json.loads(line)
    method=req["method"]
    with events.open("a",encoding="utf-8") as f:f.write(method+"\\n")
    if "id" not in req:continue
    result={}
    if method=="account/read":
        result={"requiresOpenaiAuth":True,"account":{"type":"chatgpt"} if logged else None}
    if method=="model/list":result={"data":[{"id":"sample"}]}
    if method=="account/login/start":
        result={"loginId":"id","authUrl":"https://auth.openai.com/oauth/authorize?state=x&redirect_uri=http%3A%2F%2Flocalhost%3A1455%2Fauth%2Fcallback",
        "verificationUrl":"https://auth.openai.com/codex/device","userCode":"ABCD-EFGH"}
    send(id=req["id"],result=result)
    if method=="account/login/start" and flow in ("browser","device","failure"):
        logged=flow!="failure"
        send(method="account/updated",params={})
        send(method="account/login/completed",params={"loginId":"id","success":logged})
""",
        encoding="utf-8",
    )
    real = agent_login._connect
    opened: list[str] = []

    def start(argv, *args, **kwargs):
        return real([sys.executable, str(script), str(marker), flow], *args, **kwargs)

    monkeypatch.setattr(agent_login, "_connect", start)
    monkeypatch.setattr(
        agent_login, "identify", lambda *_: Program(path="controlled", verified_readonly=True)
    )
    monkeypatch.setattr(os, "startfile", opened.append, raising=False)
    login = agent_login.Login(tmp_path)
    attempt = login.start(flow == "device", 2 if flow == "timeout" else 15)["attempt"]
    assert login.start(False, 15)["attempt"] == attempt
    deadline = time.monotonic() + 15
    while time.monotonic() < deadline and login.status()["state"] == "starting":
        time.sleep(0.02)
    if flow == "cancel":
        login.status(attempt, True)
    if flow == "shutdown":
        login.shutdown()
    assert login.worker
    login.worker.join(15)
    assert not login.worker.is_alive()
    state = login.status()
    expected = {
        "timeout": "timeout",
        "cancel": "cancelled",
        "shutdown": "cancelled",
        "failure": "failed",
    }
    assert state["state"] == expected.get(flow, "completed"), state
    history = marker.read_text(encoding="utf-8")
    assert "logout" not in history and "user_code" not in state
    if flow in ("shutdown", "cancel", "timeout"):
        assert "account/login/cancel" in history
    if flow == "existing":
        assert not opened and "account/login/start" not in history
    if state["state"] == "completed":
        assert state["account"]["models"] == ["sample"]


def test_auth_destination() -> None:
    for url in (
        "https://auth.openai.com.evil.invalid/codex/device",
        "https://user@auth.openai.com/codex/device",
        "http://auth.openai.com/codex/device",
        "https://chatgpt.com/redirect?state=x",
    ):
        assert not agent_login.trusted_url(url, True)
        assert not agent_login.trusted_url(url, False)


def test_bounded_cache_timeout(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    releases = threading.Event()
    started = threading.Event()
    hits = []

    def fake(k, cfg):
        hits.append(k)
        if k == Kind.CODEX:
            started.set()
            releases.wait(5)
        return Program(path="test", status="verified")

    monkeypatch.setattr(agent_status, "identify", fake)

    def query():
        return agent_status.discover(tmp_path, [Kind.CODEX], None)

    with ThreadPoolExecutor(max_workers=2) as pool:
        first = pool.submit(query)
        assert started.wait(3)
        second = pool.submit(query)
        mixed = agent_status.discover(tmp_path, [Kind.CODEX, Kind.CURSOR], None, timeout=0.3)
        assert mixed[0]["identity"] == "timeout" and mixed[1]["available"]
        releases.set()
        assert first.result() == second.result()
    assert query()[0]["cached"] and hits.count(Kind.CODEX) == 1
    agent_status.discover(tmp_path, [Kind.CODEX], None, refresh=True)
    monkeypatch.setenv("CODEX_HOME", str(tmp_path))
    query()
    assert hits.count(Kind.CODEX) == 3


def test_preview_loopback_exclusion_retry_and_drift(tmp_path: Path) -> None:
    _setup_v2_workspace(tmp_path)
    with (
        _MockOpenAIServer(stream=False) as http,
        TestClient(create_app(tmp_path), base_url="http://127.0.0.1") as c,
    ):
        service = {
            "runner": "openai_compat",
            "openai_compat": {"model": "mock-model-alpha", "base_url": http.base_url},
        }
        assert c.put("/api/agent/options", json=service).status_code == 200
        payload = ("method,f1\n" + "".join(f"secret{i},{i + 100}\n" for i in range(1, 24))).encode()
        t = c.post(
            "/api/metrics/import", files={"file": ("bench.csv", payload, "text/csv")}
        ).json()["table"]
        row = t["rows"][20]["row_id"]
        body = {
            "skill": "polish",
            "instruction": "revise",
            "runner": "openai_compat",
            "metric_table_ids": ["bench", "hidden"],
            "ref_keys": ["private_ref"],
            "scope": {
                "section_id": "sec-method",
                "figure_keys": ["fig:avoid"],
                "materials": {
                    "excluded_tables": ["hidden"],
                    "excluded_refs": ["private_ref"],
                    "excluded_figures": ["fig:avoid"],
                    "rows": {"bench": [row]},
                    "columns": {"bench": ["f1"]},
                    "include_context": False,
                },
            },
        }
        pre = c.post("/api/tasks/preview", json=body).json()
        assert pre["tables"][0]["rows"] == [row] and "f1=121" in pre["prompt"]
        assert not any(
            s in pre["prompt"] for s in ("secret", "hidden", "private_ref", "fig:avoid", "f1=120")
        )
        browser = {"Sec-Fetch-Mode": "cors"}
        assert c.post("/api/tasks", json=body, headers=browser).status_code == 409
        body["preview_sha256"] = pre["preview_sha256"]
        stale = c.post("/api/tasks", json={**body, "instruction": "changed"})
        assert stale.status_code == 409 and not http.requests
        paper = tmp_path / "manuscript" / "paper.md"
        original = paper.read_bytes()
        paper.write_bytes(original + b"\nchanged\n")
        assert c.post("/api/tasks", json=body).status_code == 409
        paper.write_bytes(original)
        created = c.post("/api/tasks", json=body)
        assert created.status_code == 202, created.text
        tid = created.json()["task"]["task_id"]
        task = _wait_for_terminal(c, tid)
        assert task["status"] == "succeeded", task
        assert pre["prompt"] == http.requests[-1]["messages"][0]["content"]
        assert c.post(f"/api/tasks/{tid}/retry", json={}, headers=browser).status_code == 409
        retry = c.post(f"/api/tasks/{tid}/retry", json={"preview_sha256": pre["preview_sha256"]})
        assert retry.status_code == 202, retry.text
        _wait_for_terminal(c, retry.json()["task"]["task_id"])
        assert len(http.requests) == 2
        assert pre["prompt"] == http.requests[-1]["messages"][0]["content"]


def test_optional_missing_preserves_editor_and_no_auto_login(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from paperflow.core import agent_capabilities

    _setup_v2_workspace(tmp_path)
    monkeypatch.setenv("FASTEMBED_CACHE_PATH", str(tmp_path / "no-model"))
    runtime = tmp_path / ".paperflow" / "runtime.yaml"
    runtime.write_text("command: [", encoding="utf-8")
    with TestClient(create_app(tmp_path), base_url="http://127.0.0.1") as c:
        orig = agent_capabilities.shutil.which
        with monkeypatch.context() as m:
            m.setattr(
                agent_capabilities.shutil,
                "which",
                lambda name, *a, **kw: None if name == "pandoc" else orig(name, *a, **kw),
            )
            info = c.get("/api/agent/capabilities?runner=openai_compat").json()
        statuses = {i["key"]: i["status"] for i in info["checks"]}
        assert statuses["embedding"] == "cache_missing"
        assert statuses["word"] == statuses["latex"] == "missing"
        assert statuses["editing"] == "ready"
        assert (
            c.post(
                "/api/agent/login",
                json={"runner": "codex", "method": "browser", "confirmed": False},
            ).status_code
            == 422
        )
        assert (
            c.post(
                "/api/agent/login",
                json={"runner": "cursor", "method": "browser", "confirmed": True},
            ).status_code
            == 422
        )
        doc = c.get("/api/document").json()
        saved = c.put(
            "/api/document",
            json={
                "file_path": "manuscript/paper.md",
                "content": doc["content"] + "\nLOCAL",
                "expected_doc_sha256": doc["doc_sha256"],
            },
        )
        assert saved.status_code == 200
        assert b"LOCAL" in (tmp_path / "manuscript" / "paper.md").read_bytes()
        assert runtime.read_bytes() == b"command: ["


def test_no_unrestricted_workspace_tools_for_scoped_requests(tmp_path: Path) -> None:
    from paperflow.core.agent_protocol import _prepare
    from paperflow.core.models import ProtocolAgent, ProtocolAgentConfig

    for product in ProtocolAgent:
        argv = [product.value]
        assert (
            _prepare(
                argv, ProtocolAgentConfig(agent=product), tmp_path, tmp_path, None, restricted=True
            )
            == []
        )
        assert not any("mcp_servers" in value for value in argv)
    assert "paperflow_candidate" not in (tmp_path / ".agents" / "mcp_config.json").read_text(
        encoding="utf-8"
    )


@pytest.mark.parametrize("entry", ["annotations", "metrics", "worktrees", "word"])
def test_dispatch_real_receiver_and_drift(tmp_path: Path, entry: str) -> None:
    from paperflow.drafting import load_document
    from paperflow.engines.word_review import import_word_proposals
    from paperflow.worktree import create_worktree_task, finalize_worktree_diff
    from test_m4_metrics import _setup_workspace_with_paper
    from test_m5_word_v2 import _replace_text_with_track_change, _rewrite_docx_xml

    text = "Proposed achieves accuracy = 0.85 in preliminary tests."
    _setup_workspace_with_paper(tmp_path, f"<!-- pf:sec=results -->\n# Results\n\n{text}\n")
    with (
        _MockOpenAIServer(stream=False) as http,
        TestClient(create_app(tmp_path), base_url="http://127.0.0.1",
                   headers={"Origin": "http://127.0.0.1"}) as c,
    ):
        service = {"runner": "openai_compat", "openai_compat": {
            "model": "mock-model-alpha", "base_url": http.base_url,
        }}
        assert c.put("/api/agent/options", json=service).status_code == 200
        body: dict[str, Any] = {"comment": "Refine wording", "action": "revise_now"}
        if entry == "annotations":
            doc = load_document(tmp_path)
            start = doc.content.index(text)
            added = c.post("/api/annotations", json={
                "file_path": "manuscript/paper.md", "doc_sha256": doc.doc_sha256,
                "color": "green", "char_start": start, "char_end": start + len(text),
                "comment": "Refine wording",
            })
            assert added.is_success, added.text
            url, body = "/api/annotations/dispatch", {"color": "green"}
        elif entry == "metrics":
            result = c.post("/api/metrics/import", files={
                "file": ("perf.csv", b"model,accuracy\nProposed,0.94\n", "text/csv")
            }, data={"primary_key_column": "model"})
            assert result.json()["affected_references"]
            url, body = "/api/metrics/sync-diff", {"table_id": "perf"}
        elif entry == "worktrees":
            create_worktree_task(tmp_path, task_id="candidate",
                                 target_files=["manuscript/paper.md"])
            file = tmp_path / ".paperflow/worktrees/candidate/manuscript/paper.md"
            file.write_text(file.read_text(encoding="utf-8").replace(text, "Candidate text."),
                            encoding="utf-8")
            finalize_worktree_diff(tmp_path, "candidate")
            diff = c.get("/api/worktrees/candidate/diff").json()
            body["hunk_id"] = diff["hunks"][0]["hunk_id"]
            url = "/api/worktrees/candidate/comment"
        else:
            docx = c.post("/api/word/export", json={}).json()
            reviewed = tmp_path / "reviewed.docx"

            def revise(tree: Any) -> None:
                assert _replace_text_with_track_change(tree, "preliminary", "initial")

            _rewrite_docx_xml(tmp_path / docx["docx_path"], reviewed, revise)
            proposal, = import_word_proposals(tmp_path, reviewed).proposals
            url = f"/api/word/proposals/{proposal.proposal_id}/comment"
        if entry in {"worktrees", "word"}:
            saved = c.post(url, json={**body, "action": "save_only", "comment": "Local"})
            assert saved.is_success, saved.text
        pre = c.post(url, json={**body, "preview_only": True}).json()
        assert pre["receiver"] == http.base_url + "/chat/completions", pre.keys()
        assert pre["boundary"] == "http_body" and pre["model"] == "mock-model-alpha"
        assert not http.requests and not c.get("/api/tasks").json()["tasks"]
        assert c.post(url, json=body).status_code == 409
        body["preview_sha256"] = pre["preview_sha256"]
        for change in [{"model": "mock-model-beta"}, {"materials": {"include_context": False}}]:
            stale = c.post(url, json={**body, **change})
            assert stale.status_code == 409, stale.text
            assert stale.json()["error_code"] == "ERR_TASK_PREVIEW_CHANGED"
        assert not http.requests and not c.get("/api/tasks").json()["tasks"]
        sent = c.post(url, json=body)
        assert sent.is_success, sent.text
        task = sent.json().get("task") or sent.json()["followup_task"]
        _wait_for_terminal(c, task["task_id"], timeout=30)
        assert len(http.requests) == 1
        assert http.requests[0]["model"] == pre["model"]
        assert http.requests[0]["messages"][0]["content"] == pre["prompt"]


@pytest.mark.parametrize("manual", [False, True])
def test_bound_cli_call_status_and_invalidation(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, manual: bool,
) -> None:
    _setup_v2_workspace(tmp_path)
    dump = tmp_path / "input"
    cli = _write_fake_cli_bin(tmp_path / "bin", "codex", version_text="codex 1.0",
                              prompt_dump=dump)
    monkeypatch.setenv("PATH", str(cli.parent) + os.pathsep + os.environ["PATH"])
    monkeypatch.setenv("CODEX_HOME", str(tmp_path / "isolated"))
    with TestClient(create_app(tmp_path), base_url="http://127.0.0.1") as c:
        url = "/api/agent/options"
        cfg = {"runner": "codex", "model": "synthetic", "executable": str(cli) if manual else None}
        assert c.put(url, json=cfg).is_success
        body = {"runner": "codex", "skill": "polish", "scope": {"section_id": "sec-method"}}
        pre = c.post("/api/tasks/preview", json=body).json()
        assert Path(pre["receiver"]) == cli
        result = c.post("/api/tasks", json={**body, "preview_sha256": pre["preview_sha256"]})
        task = _wait_for_terminal(c, result.json()["task"]["task_id"], timeout=30)
        assert task["status"] == "succeeded"
        assert dump.read_text(encoding="utf-8") == pre["prompt"]
        query = url + "?runner=codex&refresh=true"
        opt = c.get(query).json()["runners"][0]
        assert opt["last_call"]["status"] == "succeeded"
        assert opt["capabilities"]["text"] == "confirmed"
        monkeypatch.setenv("CODEX_HOME", str(tmp_path / "new-session"))
        assert c.get(query).json()["runners"][0]["last_call"] is None


@pytest.mark.parametrize("failures", [2, 100])
def test_publish_log_transient_or_persistent_lock(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, failures: int,
) -> None:
    from paperflow.worktree import _write_json_atomic

    dest = tmp_path / "publish_log.json"
    _write_json_atomic(dest, {"phase": "before"})
    replace = os.replace
    attempts = []

    def locked(src: Path, dst: Path) -> None:
        assert dst == dest
        assert json.loads(dest.read_text(encoding="utf-8"))["phase"] == "before"
        attempts.append(src)
        if len(attempts) <= failures:
            exc = PermissionError("busy")
            exc.winerror = 5
            raise exc
        replace(src, dst)

    monkeypatch.setattr(os, "replace", locked)
    if failures == 2:
        _write_json_atomic(dest, {"phase": "after"})
        assert json.loads(dest.read_text(encoding="utf-8"))["phase"] == "after"
        assert len(attempts) == 3
    else:
        with pytest.raises(PermissionError):
            _write_json_atomic(dest, {"phase": "after"})
        assert len(attempts) == 7
        assert json.loads(dest.read_text(encoding="utf-8"))["phase"] == "before"
    assert len(set(attempts)) == 1 and not list(tmp_path.glob("*.tmp"))


def test_template_model_matches_actual_argv(tmp_path: Path) -> None:
    _setup_v2_workspace(tmp_path)
    script = tmp_path / "controlled.py"
    dump = tmp_path / "received.json"
    script.write_text(
        "import json, sys\nfrom pathlib import Path\n"
        "Path(sys.argv[1]).write_text(json.dumps([sys.argv[2:], sys.stdin.read()]),"
        " encoding='utf-8')\n"
        "print('<<<PAPERFLOW_BODY>>>\\n<!-- pf:sec=sec-method -->\\n## 2. Method"
        "\\n\\nControlled.\\n<<<END_PAPERFLOW_BODY>>>')\n",
        encoding="utf-8",
    )
    runtime = tmp_path / ".paperflow" / "runtime.yaml"
    command = [sys.executable, str(script), str(dump), "--model", "fixed-a"]
    runtime.write_text(json.dumps({"command": command}), encoding="utf-8")
    with TestClient(create_app(tmp_path), base_url="http://127.0.0.1") as c:
        body = {"skill": "polish", "scope": {"section_id": "sec-method"}}
        endpoint = "/api/tasks/preview"
        refused = c.post(endpoint, json={**body, "model": "other-b"})
        assert refused.status_code == 422 and refused.json()["error_code"] == "ERR_AGENT_MODEL"
        assert not dump.exists()
        preview = c.post(endpoint, json=body).json()
        assert preview["model"] == "fixed-a"
        confirmed = {**body, "preview_sha256": preview["preview_sha256"]}
        drift = c.post("/api/tasks", json={**confirmed, "model": "other-b"})
        assert drift.status_code == 409 and not dump.exists()
        sent = c.post("/api/tasks", json=confirmed)
        task = _wait_for_terminal(c, sent.json()["task"]["task_id"], timeout=30)
        assert task["status"] == "succeeded", task
        assert json.loads(dump.read_text(encoding="utf-8")) == [
            ["--model", preview["model"]], preview["prompt"],
        ]
        option = c.get("/api/agent/options?runner=codex&refresh=true").json()["runners"][0]
        assert option["last_call"]["model"] == "fixed-a"
