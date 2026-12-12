"""P0 counterexamples, using temporary manuscripts and synthetic credentials only."""

from pathlib import Path

import pytest
import yaml
from fastapi.testclient import TestClient

from paperflow import drafting
from paperflow.api.app import create_app
from paperflow.audit_async import AuditManager, list_audit_annotations
from paperflow.core.agent_runner import AgentRunError, CursorCliRunner
from paperflow.core.db import init_workspace
from paperflow.core.events import WorkspaceEventBus
from paperflow.core.models import AgentRuntimeConfig
from paperflow.metrics import import_metrics_file


def paper(root: Path, content: str) -> Path:
    init_workspace(root)
    path = root / "manuscript" / "01.md"
    path.parent.mkdir(exist_ok=True)
    path.write_text(content, encoding="utf-8", newline="\r\n")
    return path


def test_chapters_and_external_race(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    first = paper(tmp_path, "one\n")
    other = first.with_name("02.md")
    other.write_bytes(b"two\n")
    with TestClient(create_app(tmp_path), base_url="http://127.0.0.1") as c:
        doc = c.get("/api/document").json()
        assert doc["file_path"] is None
        body = {"content": doc["content"], "expected_doc_sha256": doc["doc_sha256"]}
        assert c.put("/api/document", json=body).status_code == 422
        body.update(file_path="manuscript/01.md", content="edited\n")
        assert (
            c.put(
                "/api/document", json=body, headers={"X-PaperFlow-Workspace": "other"}
            ).status_code
            == 409
        )
        ok = c.put("/api/document", json=body).json()
        assert first.read_bytes() == b"edited\r\n" and other.read_bytes() == b"two\n"
        assert c.put("/api/document", json=body).status_code == 409
        write = drafting.atomic_write_bytes

        def raced(*args, **kwargs):
            write(*args, **kwargs)
            first.write_bytes(b"external\r\n")

        monkeypatch.setattr(drafting, "atomic_write_bytes", raced)
        body.update(expected_doc_sha256=ok["doc_sha256"], content="new\n")
        conflict = c.put("/api/document", json=body)
        assert first.read_bytes() == b"external\r\n"
        assert conflict.status_code == 409, conflict.text


def test_alias_collision(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from test_m4_runners_tasks import _write_fake_cli_bin

    marker = tmp_path / "prompt"
    exe = _write_fake_cli_bin(tmp_path, "agent", version_text="grok 1.0.106", prompt_dump=marker)
    helper = tmp_path / "_agent_impl.py"
    helper.write_text(
        'import sys\nif "--help" in sys.argv:\n'
        '    print("Grok Build TUI - Cursor private worker")\n'
        "    sys.exit(0)\n"
        + helper.read_text(encoding="utf-8").replace("from __future__ import annotations", ""),
        encoding="utf-8",
    )
    monkeypatch.setenv("PATH", str(tmp_path))
    runner = CursorCliRunner()
    probe = runner.probe(tmp_path)
    assert not probe.available and "grok" in probe.detail.lower(), probe
    assert not runner.probe(tmp_path, executable=str(exe)).available
    with pytest.raises(AgentRunError):
        runner.run(
            tmp_path,
            "hidden",
            runtime_path=tmp_path / "runtime.yaml",
            config=AgentRuntimeConfig(command=[str(exe), "-p"]),
        )
    assert not marker.exists()

    import os

    good = tmp_path / "legacy"
    valid = _write_fake_cli_bin(
        good, "agent", version_text="Cursor Agent 1.0.0", prompt_dump=good / "prompt"
    )
    _write_fake_cli_bin(tmp_path, "cursor-agent", version_text="grok 1.0.106")
    _write_fake_cli_bin(tmp_path, "cursor", version_text="Cursor Editor 2.1")
    monkeypatch.setenv("PATH", os.pathsep.join([str(tmp_path), str(good)]))
    info = runner.probe(tmp_path)
    assert info.available and Path(info.executable) == valid
    runner.run(
        tmp_path,
        "only here",
        runtime_path=tmp_path / "runtime.yaml",
        config=AgentRuntimeConfig(default_runner="cursor"),
    )
    assert (good / "prompt").read_text(encoding="utf-8") == "only here"
    assert not marker.exists()


def options(url: str, key: str) -> dict:
    return {
        "runner": "openai_compat",
        "openai_compat": {"base_url": url, "model": "example", "api_key": key},
    }


def test_changed_service_cannot_reuse(tmp_path: Path) -> None:
    paper(tmp_path, "one")
    path = tmp_path / ".paperflow" / "runtime.yaml"
    key = "pf-fictional-12345"
    with TestClient(create_app(tmp_path), base_url="http://127.0.0.1") as c:
        first = c.put("/api/agent/options", json=options("https://one.invalid/v1", key))
        assert first.status_code == 200 and key not in first.text
        cleartext = key in path.read_text(encoding="utf-8")
        second = c.put("/api/agent/options", json=options("https://two.invalid/v1", "***"))
        cfg = yaml.safe_load(path.read_text(encoding="utf-8"))["openai_compat"]
        assert (cleartext, second.status_code, cfg.get("api_key") == key) == (False, 422, False)
        from paperflow.core.credentials import forget
        from paperflow.core.models import OpenAICompatibleConfig

        service = OpenAICompatibleConfig.model_validate(cfg)
        try:
            probe = c.post("/api/agent/probe", json=options("https://two.invalid/v1", "***"))
            assert probe.status_code == 422
            assert probe.json()["error_code"] == "ERR_AGENT_CREDENTIAL_MISMATCH"
            invalid = c.post("/api/agent/probe", json=options("https://bad@one.invalid", key))
            assert invalid.status_code == 422 and key not in invalid.text
            same = c.put("/api/agent/options", json=options("HTTPS://ONE.invalid:443/v1/", "***"))
            assert same.status_code == 200 and key not in same.text
            current = yaml.safe_load(path.read_text(encoding="utf-8"))["openai_compat"]
            assert current["credential_ref"] == service.credential_ref
            assert "api_key" not in current
        finally:
            forget(tmp_path, service)


def test_redact_actual_bearer_in_probe_stream_and_logs(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    import json
    from secrets import token_hex

    import httpx

    from paperflow.core.agent_runner import OpenAICompatibleApiRunner

    paper(tmp_path, "test")
    secret = token_hex(16)
    config = AgentRuntimeConfig.model_validate({
        "default_runner": "openai_compat",
        "openai_compat": options("https://one.invalid/v1", f" {secret} ")["openai_compat"],
    })

    def echo(request: httpx.Request) -> httpx.Response:
        bearer = request.headers["authorization"].removeprefix("Bearer ")
        assert bearer == secret
        if request.method == "GET":
            return httpx.Response(200, json={"data": [{"id": bearer}]})
        stream = "".join(
            "data: " + json.dumps({"choices": [{"delta": {"content": chunk}}]}) + "\n\n"
            for chunk in (bearer[:9], bearer[9:])
        )
        return httpx.Response(200, headers={"content-type": "text/event-stream"}, text=stream)

    client = httpx.Client
    monkeypatch.setattr(
        httpx, "Client", lambda **kw: client(transport=httpx.MockTransport(echo), **kw)
    )
    runner = OpenAICompatibleApiRunner()
    probe = runner.probe(tmp_path, config)
    assert probe.available and "[redacted]" in probe.models
    tokens: list[str] = []
    runner.run(
        tmp_path, "test", config=config, runtime_path=tmp_path / "runtime.yaml",
        token_callback=tokens.append,
    )
    assert "".join(tokens) == "[redacted]"
    logs = list((tmp_path / ".paperflow" / "cache" / "agent").rglob("stdout.txt"))
    assert logs and all(secret.encode() not in path.read_bytes() for path in logs)


@pytest.mark.parametrize("rows", ["Alpha,92\nBeta,71", "Beta,71\nAlpha,92"])
def test_experiment_binding(tmp_path: Path, rows: str) -> None:
    target = paper(tmp_path, "Beta mean Accuracy = 92%.")
    # An incidental statistics word in a note must not identify an experiment.
    rows = rows.replace("Alpha,", "Alpha,mean,").replace("Beta,", "Beta,test,")
    csv = ("Model,Note,Accuracy\n" + rows + "\n").encode()
    metadata = {"Accuracy": {"unit": "%", "stat_method": "mean"}}
    result = import_metrics_file(
        tmp_path, filename="trial.csv", content=csv, column_metadata=metadata
    )
    ids = {row.values["Model"]: row.row_id for row in result.table.rows}
    manager = AuditManager(tmp_path, WorkspaceEventBus(tmp_path))

    def check(text: str) -> list:
        target.write_text(text, encoding="utf-8")
        manager._execute_audit(file_path=None, section_id=None, mode="fact_check")
        items, _, _ = list_audit_annotations(tmp_path)
        return [
            (item.status.value, item.metric_ref.row_id, item.metric_ref.table_value)
            for item in items
            if item.metric_ref
        ]

    try:
        assert check("Beta mean Accuracy = 92%.") == [("mismatch", ids["Beta"], 71)]
        assert check("Alpha mean Accuracy = 92%.") == [("verified", ids["Alpha"], 92)]
        for phrase in (
            "mean Accuracy = 92%",
            "Alpha and Beta mean Accuracy = 92%",
            "Gamma mean Accuracy = 92%",
            "Alpha-X mean Accuracy = 92%",
            "Alpha\u2011X mean Accuracy = 92%",
            "Alpha and Gamma mean Accuracy = 92%",
            "Alpha mean Accuracy = 92% per day",
            "Alpha mean Accuracy = 92%/day",
            "Alpha.2 mean Accuracy = 92%",
            "Alpha vs Gamma mean Accuracy = 92%",
            "Alpha median Accuracy = 92%",
            "Alpha mean Accuracy = 92 mg",
            "Alpha mean Accuracy = 92% or 91%",
        ):
            assert [row[0] for row in check(phrase)] == ["warning"], phrase
        import_metrics_file(tmp_path, filename="second.csv", content=csv, column_metadata=metadata)
        assert [row[0] for row in check("Alpha mean Accuracy = 92%.")] == ["warning"]
        assert check("trial: Alpha mean Accuracy = 92%.") == [("verified", ids["Alpha"], 92)]
        same = import_metrics_file(
            tmp_path, filename="Alpha.csv", content=csv, column_metadata=metadata,
        )
        other = {row.values["Model"]: row.row_id for row in same.table.rows}
        assert check("Alpha mean Accuracy = 92%.") == [("warning", "?", None)]
        assert check("trial: Alpha mean Accuracy = 92%.") == [("verified", ids["Alpha"], 92)]
        assert check("Alpha: Beta mean Accuracy = 71%.") == [("verified", other["Beta"], 71)]
        assert check("Alpha: Alpha mean Accuracy = 92%.") == [("verified", other["Alpha"], 92)]
        import_metrics_file(tmp_path, filename="mean.csv", content=csv, column_metadata=metadata)
        assert [row[0] for row in check("mean: Alpha Accuracy = 92%.")] == ["warning"]
    finally:
        manager.shutdown()


def test_late_first_read_records_version_and_event_order(tmp_path: Path) -> None:
    import time

    from test_m3_audit import _seed_library, _setup_v2_with_paper

    text = "Continuous neural operators achieve 94.2% accuracy"
    initial = text + " [@Hulse2009].\n"
    _setup_v2_with_paper(tmp_path, initial)
    _seed_library(tmp_path, pdf_text=text + ".")
    with TestClient(create_app(tmp_path), base_url="http://127.0.0.1") as c:
        manager = c.app.state.audit_manager
        manager.debounce_seconds = 0.05
        bus = c.app.state.event_bus
        manager._execute_audit(file_path=None, section_id=None, mode="fact_check")
        before = c.get("/api/audit/annotations").json()["annotations"][0]
        assert before["status"] == "verified"
        saved = c.put(
            "/api/document",
            json={
                "content": initial.replace("94.2", "12.0"),
                "expected_doc_sha256": before["doc_sha256"],
            },
        ).json()
        deadline = time.monotonic() + 3
        while time.monotonic() < deadline:
            with bus.barrier():
                events = [
                    e
                    for e in bus._buffer
                    if e.event == "audit.updated" and e.payload["doc_sha256"] == saved["doc_sha256"]
                ]
            if events:
                break
            time.sleep(0.01)
        late = c.get("/api/audit/annotations").json()
        assert len(late["annotations"]) == 1
        item = late["annotations"][0]
        assert item["status"] == "mismatch"
        assert before["doc_sha256"] != saved["doc_sha256"] == item["doc_sha256"]
        assert (
            saved["event_cursor"]["event_id"]
            < events[0].event_id
            <= late["event_cursor"]["event_id"]
        )
        print(
            "old",
            before["doc_sha256"],
            "new",
            item["doc_sha256"],
            "status",
            item["status"],
            "PUT",
            saved["event_cursor"]["event_id"],
            "updated",
            events[0].event_id,
            "GET",
            late["event_cursor"]["event_id"],
        )


def test_credential_migration_and_rollback(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from paperflow.core import credentials
    from paperflow.core.agent_runner import load_runtime_config

    paper(tmp_path, "old")
    raw = options("HTTPS://ONE.invalid:443/v1/", "pf-only-test")
    raw["default_runner"] = raw.pop("runner")
    path = tmp_path / ".paperflow" / "runtime.yaml"
    path.write_text(yaml.safe_dump(raw), encoding="utf-8")
    before = path.read_bytes()
    with monkeypatch.context() as mp:

        def fail(*args):
            raise OSError("synthetic failure")

        mp.setattr(Path, "replace", fail)
        with pytest.raises(AgentRunError, match="credential"):
            load_runtime_config(tmp_path)
        assert path.read_bytes() == before
    _, config = load_runtime_config(tmp_path)
    service = config.openai_compat
    assert service and service.credential_ref and service.base_url == "https://one.invalid/v1"
    try:
        assert credentials.resolve_key(tmp_path, service) == "pf-only-test"
        assert not any(
            b"pf-only-test" in f.read_bytes() for f in path.parent.iterdir() if f.is_file()
        )
        for other in ("https://one.invalid/v2", "https://two.invalid/v1", "http://one.invalid/v1"):
            with pytest.raises(credentials.CredentialError):
                credentials.resolve_key(tmp_path, service.model_copy(update={"base_url": other}))
        with pytest.raises(credentials.CredentialError):
            credentials.resolve_key(tmp_path / "other", service)
    finally:
        credentials.forget(tmp_path, service)
