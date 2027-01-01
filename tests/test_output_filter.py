"""Regression tests for the Agent diagnostic output filter."""

from __future__ import annotations

import pytest

from paperflow.api.agent import _output_filter
from paperflow.core.models import AgentRuntimeConfig


def _config(**overrides: object) -> AgentRuntimeConfig:
    payload: dict[str, object] = {
        "command": ["fixture-tool", "--profile", "fixture-profile"],
    }
    payload.update(overrides)
    return AgentRuntimeConfig.model_validate(payload)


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
    ):
        monkeypatch.setenv(name, value)
    sample = (
        "The measured effect remained stable across both basins for the runner "
        "in C.UTF-8 using xterm under main."
    )
    assert _output_filter(_config())(sample) == sample


@pytest.mark.parametrize(
    "name",
    [
        "OPENAI_API_KEY",
        "MY_SECRET",
        "AUTH_TOKEN",
        "DB_PASSWORD",
        "DB_PASSWD",
        "CLOUD_CREDENTIAL",
        "BASIC_AUTH",
        "ACCESS_KEY",
        "APIKEY",
        "HTTP_COOKIE",
        "MY_SESSION",
        "MY_BEARER",
        "MY_PRIVATE",
        "GH_PAT",
        "MY_CRED",
        "PASSWD",
        "COOKIE",
        "PRIVATE",
        "BEARER",
        "PAT",
        "AUTH",
    ],
)
def test_output_filter_redacts_sensitive_environment_names(
    monkeypatch: pytest.MonkeyPatch, name: str,
) -> None:
    secret = "fixture-secret-9f8a7b6c"
    monkeypatch.setenv(name, secret)
    redact = _output_filter(_config())
    assert redact(f"leaked={secret}") == "leaked=[redacted]"


KNOWN_CREDENTIAL_VALUES = (
    "sk-fixture1234567890",
    "ghp_" + "a1" * 15,
    "github_pat_" + "b2" * 12,
    "AKIAIOSFODNN7EXAMPLE",
    "ASIAIOSFODNN7EXAMPLE",
    "xoxb-1234567890-abcdefghij",
    "AIzaSyA1234567890abcdefghijklmnopqrstuv",
    "eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiIxMjM0NTY3ODkwIn0."
    "dBjftJeZ4CVP-mB92K27uhbUJU1p1r_wW1gFWFOEjXk",
)


@pytest.mark.parametrize("credential", KNOWN_CREDENTIAL_VALUES)
def test_output_filter_redacts_known_credential_values_in_ordinary_env(
    monkeypatch: pytest.MonkeyPatch, credential: str,
) -> None:
    monkeypatch.setenv("ORDINARY_VAR", credential)
    redact = _output_filter(_config())
    rendered = redact(f"leaked={credential}")
    assert credential not in rendered
    assert "[redacted]" in rendered


@pytest.mark.parametrize("credential", KNOWN_CREDENTIAL_VALUES)
def test_output_filter_redacts_known_tokens_in_output(credential: str) -> None:
    redact = _output_filter(_config())
    rendered = redact(f"connected with {credential} done")
    assert credential not in rendered
    assert "[redacted]" in rendered


def test_output_filter_ignores_trivial_boolean_values_for_sensitive_names(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    for name, value in (
        ("TEST_TOKEN", "1"),
        ("TEST_SECRET", "0"),
        ("TEST_AUTH", "true"),
        ("TEST_KEY", "false"),
    ):
        monkeypatch.setenv(name, value)
    sample = "Values 1, 0, true and false remained stable."
    assert _output_filter(_config())(sample) == sample


def test_output_filter_preserves_explicit_config_env_and_command_redaction() -> None:
    config = _config(
        command=[
            "fixture-tool",
            "--credential-flag=command-equals-secret-9f2a",
            "literal-arg-secret-4b1c",
        ],
        env={"CUSTOM_ENV": "configured-env-secret-7d3e"},
    )
    redact = _output_filter(config)
    text = (
        "env=configured-env-secret-7d3e "
        "full=--credential-flag=command-equals-secret-9f2a "
        "equals=command-equals-secret-9f2a arg=literal-arg-secret-4b1c"
    )
    rendered = redact(text)
    assert "configured-env-secret-7d3e" not in rendered
    assert "--credential-flag=command-equals-secret-9f2a" not in rendered
    assert "command-equals-secret-9f2a" not in rendered
    assert "literal-arg-secret-4b1c" not in rendered


def test_output_filter_redacts_lines_and_json_escaped_variants() -> None:
    config = _config(env={"MULTI": "line-secret-one\nline-secret-two", "QUOTED": 'quote"secret'})
    redact = _output_filter(config)
    rendered = redact(
        'one=line-secret-one two=line-secret-two raw=quote"secret json=quote\\"secret'
    )
    for secret in ("line-secret-one", "line-secret-two", 'quote"secret', 'quote\\"secret'):
        assert secret not in rendered


def test_output_filter_keeps_credential_line_and_token_rules() -> None:
    redact = _output_filter(_config())
    assert redact("Authorization: Bearer fixture-bearer-token-12345") == "[redacted]"
    rendered = redact("connected with sk-fixture1234567890 done")
    assert "sk-fixture1234567890" not in rendered
    assert "[redacted]" in rendered
