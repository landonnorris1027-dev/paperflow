"""Regression tests for the Agent diagnostic output filter."""

from __future__ import annotations

import os

import pytest

from paperflow.api import agent
from paperflow.core.models import AgentRuntimeConfig


def _config(**overrides: object) -> AgentRuntimeConfig:
    payload: dict[str, object] = {"command": ["fixture-tool", "--profile", "fixture-profile"]}
    payload.update(overrides)
    return AgentRuntimeConfig.model_validate(payload)


@pytest.fixture(autouse=True)
def _isolated_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    # Drop host variables that _output_filter could collect so assertions are deterministic.
    for name, value in list(os.environ.items()):
        if agent._SENSITIVE_ENV_NAME.search(name) or agent._TOKEN.search(value):
            monkeypatch.delenv(name, raising=False)


def test_output_filter_keeps_prose_with_ordinary_environment_metadata(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    for name, value in (
        ("GITHUB_BASE_REF", "main"),
        ("GITHUB_REF_NAME", "main"),
        ("GITHUB_HEAD_REF", "main"),
        ("LANG", "C.UTF-8"),
        ("USER", "runner"),
        ("TERM", "xterm"),
        ("XDG_SESSION_TYPE", "tty"),
        ("XDG_SESSION_CLASS", "user"),
        ("SESSIONNAME", "Console"),
        ("PATH", "/usr/local/bin"),
        ("PATHEXT", ".COM;.EXE"),
        ("GIT_AUTHOR_NAME", "Li"),
        ("GIT_AUTHOR_EMAIL", "li@example.invalid"),
        ("KEYBOARD", "main"),
    ):
        monkeypatch.setenv(name, value)
    sample = "A pretty Linear user remained [@alpha2020]."
    assert agent._output_filter(_config())(sample) == sample


@pytest.mark.parametrize(
    "name",
    [
        "AUTHORIZATION",
        "HTTP_AUTHORIZATION",
        "PROXY_AUTHORIZATION",
        "OPENAIAPIKEY",
        "XDG_SESSION_TOKEN",
        "AWS_SECRET_ACCESS_KEY",
        "DB_PASSWORD",
        "AUTH_TOKEN",
        "MYCREDENTIAL",
    ],
)
def test_output_filter_redacts_sensitive_environment_names(
    monkeypatch: pytest.MonkeyPatch, name: str,
) -> None:
    secret = "fixture-secret-9f8a7b6c"
    monkeypatch.setenv(name, secret)
    assert agent._output_filter(_config())(f"leaked={secret} done") == "leaked=[redacted] done"


@pytest.mark.parametrize(
    ("token", "expected"),
    [
        ("sk-fixture1234567890", "prefix-[redacted]"),
        ("ghp_" + "a1" * 15, "prefix-[redacted]-suffix"),
    ],
)
def test_output_filter_redacts_tokens_in_ordinary_environment_values(
    monkeypatch: pytest.MonkeyPatch, token: str, expected: str,
) -> None:
    for name in ("ORDINARY_VAR", "GITHUB_PAT", "DBPASS", "PROXYPASS",
                 "GPG_PASSPHRASE", "PASSPHRASE"):
        monkeypatch.setenv(name, token)
    redact = agent._output_filter(_config())
    assert redact(f"prefix-{token}-suffix") == expected
    assert redact(f"leaked={token} done") == "leaked=[redacted] done"


def test_output_filter_preserves_credential_lines_and_known_token_rules() -> None:
    redact = agent._output_filter(_config())
    for line in (
        "Authorization: Bearer fixture-bearer-token-12345",
        "X-API-Key: fixture-api-key-12345",
        "Proxy-Authorization: Basic fixture-proxy-credential",
        "tool --password=fixture-pass",
        "clientSecret=fixture-client-secret",
    ):
        assert redact(line) == "[redacted]"
    assert redact("connected with sk-fixture1234567890 done") == "connected with [redacted] done"


def test_output_filter_preserves_explicit_config_env_and_command_redaction() -> None:
    config = _config(
        command=["fixture-tool", "--credential-flag=command-equals-secret-9f2a",
                 "literal-arg-secret-4b1c"],
        env={"CUSTOM_ENV": "configured-env-secret-7d3e"},
    )
    redact = agent._output_filter(config)
    text = ("env=configured-env-secret-7d3e "
            "full=--credential-flag=command-equals-secret-9f2a "
            "equals=command-equals-secret-9f2a arg=literal-arg-secret-4b1c")
    assert redact(text) == "env=[redacted] full=[redacted] equals=[redacted] arg=[redacted]"


def test_output_filter_redacts_lines_and_json_escaped_variants() -> None:
    config = _config(env={"MULTI": "line-secret-one\nline-secret-two", "QUOTED": 'quote"secret'})
    redact = agent._output_filter(config)
    rendered = redact(
        'one=line-secret-one two=line-secret-two raw=quote"secret json=quote\\"secret'
    )
    assert rendered == "one=[redacted] two=[redacted] raw=[redacted] json=[redacted]"
