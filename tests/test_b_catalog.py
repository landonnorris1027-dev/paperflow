from pathlib import Path

import pytest

from paperflow.core import model_catalog as catalog
from paperflow.core.agent_protocol import _open_acp
from paperflow.core.agent_runner import AgentRunError, CodexCliRunner, GrokCliRunner
from paperflow.core.models import ProtocolAgent


def test_grok_projects_only_model_efforts(tmp_path: Path) -> None:
    config = tmp_path / "config.toml"
    config.write_text(
        '[model."magpie/auto/example"]\napi_key = "not-a-real-key"\n'
        'reasoning_efforts = ["none", "high"]\n[other]\nreasoning_efforts = ["max"]',
        encoding="utf-8",
    )
    assert catalog._grok_efforts(config) == {"magpie/auto/example": ["none", "high"]}


def test_group_exact_variants() -> None:
    rows = catalog._agy("a-high\tAlpha (High)\na-low\tAlpha (Low)\nb-high\tB")
    assert rows[0]["efforts"] == ["low", "high"]
    assert rows[0]["variants"]["low"] == "a-low"
    assert rows[1]["id"] == "b-high"
    assert not rows[1]["efforts"]


def test_effort_argv() -> None:
    token = catalog.requested_effort.set("high")
    try:
        assert 'model_reasoning_effort="high"' in CodexCliRunner()._build_default_argv(
            Path("codex"), "model"
        )
        args = GrokCliRunner()._build_default_argv(Path("grok"), "route/model")
        assert args[args.index("--reasoning-effort") + 1] == "high"
        assert args[args.index("--permission-mode") + 1] == "plan"
        with pytest.raises(AgentRunError):
            GrokCliRunner()._build_default_argv(Path("grok"), None, read_only=True)
    finally:
        catalog.requested_effort.reset(token)


@pytest.mark.parametrize("confirmed", [True, False])
def test_acp_requires_effort_readback(tmp_path: Path, confirmed: bool) -> None:
    class Client:
        agent = ProtocolAgent.OPENCODE

        def request(self, method, **kwargs):
            if method == "initialize":
                return {"protocolVersion": 1}
            return {
                "sessionId": "s",
                "configOptions": [
                    {
                        "category": "model",
                        "id": "model",
                        "currentValue": "m",
                        "options": [{"value": "m"}],
                    },
                    {
                        "category": "thought_level",
                        "id": "effort",
                        "currentValue": "high"
                        if confirmed and kwargs.get("configId") == "effort"
                        else "default",
                        "options": [{"value": "high"}],
                    },
                ],
            }

    token = catalog.requested_effort.set("high")
    try:
        if confirmed:
            assert _open_acp(Client(), tmp_path, [], "m")[0] == "m"
        else:
            with pytest.raises(AgentRunError):
                _open_acp(Client(), tmp_path, [], "m")
    finally:
        catalog.requested_effort.reset(token)


def test_opencode_private_catalog_requires_matching_readback(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import time
    from contextlib import nullcontext

    class Client:
        def request(self, method, **kwargs):
            option = {
                "id": "m",
                "category": "model",
                "currentValue": "a/x",
                "options": [{"value": "a/x"}, {"value": "b/x"}],
            }
            if method == "initialize":
                return {"protocolVersion": 1}
            if method == "session/new":
                assert kwargs["mcpServers"] == []
                return {"sessionId": "private", "configOptions": [option]}
            assert method == "session/set_config_option" and kwargs["sessionId"] == "private"
            return {"configOptions": [option, {"id": "effort", "options": [{"value": "high"}]}]}

    monkeypatch.setattr(catalog, "_connect", lambda *a, **kw: nullcontext(Client()))
    rows = catalog._opencode_session("fake", {}, time.monotonic() + 10)
    assert [(m["id"], m["efforts"]) for m in rows] == [("a/x", ["high"]), ("b/x", [])]
