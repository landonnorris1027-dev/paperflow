"""Regression tests for the Agent diagnostic output filter."""

from __future__ import annotations

import os
import time

import pytest

from paperflow.api.agent import _output_filter
from paperflow.core.models import AgentRuntimeConfig


def _config(**overrides: object) -> AgentRuntimeConfig:
    payload: dict[str, object] = {
        "command": ["fixture-tool", "--profile", "fixture-profile"],
    }
    payload.update(overrides)
    return AgentRuntimeConfig.model_validate(payload)


@pytest.fixture(autouse=True)
def _isolated_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    # Host credentials or credential-shaped values must not influence these
    # assertions; each test installs only the environment variables it needs.
    for name in list(os.environ):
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
    combined = f"{credential}:fixture-env-tail"
    monkeypatch.setenv("ORDINARY_VAR", combined)
    redact = _output_filter(_config())
    assert redact(f"leaked={combined} done") == "leaked=[redacted] done"


@pytest.mark.parametrize("credential", KNOWN_CREDENTIAL_VALUES)
def test_output_filter_redacts_known_tokens_in_output(credential: str) -> None:
    redact = _output_filter(_config())
    assert redact(f"connected with {credential} done") == "connected with [redacted] done"


@pytest.mark.parametrize(
    ("credential", "expected"),
    [
        ("sk-fixture1234567890", "prefix-[redacted]"),
        ("ghp_" + "a1" * 15, "prefix-[redacted]-suffix"),
        ("github_pat_" + "b2" * 12, "prefix-[redacted]-suffix"),
        ("AKIAIOSFODNN7EXAMPLE", "prefix-[redacted]-suffix"),
        ("ASIAIOSFODNN7EXAMPLE", "prefix-[redacted]-suffix"),
        ("xoxb-1234567890-abcdefghij", "prefix-[redacted]"),
        ("AIzaSyA1234567890abcdefghijklmnopqrstuv", "prefix-[redacted]"),
        (
            "eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiIxMjM0NTY3ODkwIn0."
            "dBjftJeZ4CVP-mB92K27uhbUJU1p1r_wW1gFWFOEjXk",
            "prefix-[redacted]",
        ),
    ],
)
def test_output_filter_redacts_tokens_next_to_hyphen_delimiters(
    credential: str, expected: str,
) -> None:
    redact = _output_filter(_config())
    assert redact(f"prefix-{credential}-suffix") == expected


def test_output_filter_redacts_tokens_next_to_cjk_text() -> None:
    redact = _output_filter(_config())
    assert redact("连接AKIAIOSFODNN7EXAMPLE结束") == "连接[redacted]结束"


def test_output_filter_ignores_ordinary_switch_metadata(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    for name, value in (
        ("AUTH", "true"),
        ("ENABLE_AUTH", "1"),
        ("AUTH_MODE", "none"),
        ("USE_AUTH", "0"),
        ("XDG_SESSION_CLASS", "user"),
    ):
        monkeypatch.setenv(name, value)
    sample = (
        "AUTH=true ENABLE_AUTH=1 AUTH_MODE=none USE_AUTH=0 remained stable for user."
    )
    assert _output_filter(_config())(sample) == sample


@pytest.mark.parametrize(
    ("name", "value"),
    [
        ("DB_PASSWORD", "123"),
        ("DB_PASSWORD", "x"),
        ("DB_PASSWORD", "true"),
        ("AUTH_TOKEN", "123"),
        ("AWS_SECRET_ACCESS_KEY", "no"),
        ("DB_PASSWD", "0"),
        ("PROXY_PASS", "pw"),
        ("MY_SECRET", "yes"),
    ],
)
def test_output_filter_redacts_short_high_confidence_credentials(
    monkeypatch: pytest.MonkeyPatch, name: str, value: str,
) -> None:
    monkeypatch.setenv(name, value)
    redact = _output_filter(_config())
    assert redact(f"leaked={value} done") == "leaked=[redacted] done"


@pytest.mark.parametrize(
    "line",
    [
        "DB_PASSWORD=123",
        "DB_PASSWORD=x",
        "DB_PASSWORD=true",
        "AUTH_TOKEN=123",
        "AWS_SECRET_ACCESS_KEY=no",
        "DB_PASSWD=x",
        "PROXY_PASS=short",
        "MY_CRED=short",
        "USERCOOKIE=short",
        "AZURE_STORAGE_CONNECTION_STRING=short",
    ],
)
def test_output_filter_redacts_expanded_credential_assignment_lines(line: str) -> None:
    redact = _output_filter(_config())
    assert redact(line) == "[redacted]"


@pytest.mark.parametrize(
    "sentence",
    [
        "The key: value mapping remained stable.",
        "A token: fixture marker in prose.",
        "key: value",
        "token: ...",
    ],
)
def test_credential_line_does_not_swallow_ordinary_prose(sentence: str) -> None:
    redact = _output_filter(_config())
    assert redact(sentence) == sentence


def test_output_filter_keeps_prose_with_session_keyboard_and_author_metadata(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    for name, value in (
        ("XDG_SESSION_TYPE", "tty"),
        ("XDG_SESSION_CLASS", "user"),
        ("XDG_SESSION_DESKTOP", "gnome"),
        ("XDG_SESSION_PATH", "/run/user/1000/session"),
        ("GIT_AUTHOR_NAME", "Li"),
        ("GIT_AUTHOR_EMAIL", "li@example.invalid"),
        ("GIT_COMMITTER_NAME", "Li"),
        ("GIT_COMMITTER_EMAIL", "li@example.invalid"),
        ("KEYBOARD", "main"),
        ("SESSIONNAME", "Console"),
    ):
        monkeypatch.setenv(name, value)
    sample = (
        "A pretty Linear user remained in Console with gnome session metadata "
        "under main."
    )
    assert _output_filter(_config())(sample) == sample


def test_output_filter_keeps_prose_with_non_credential_similar_names(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    for name, value in (
        ("PATH", "/usr/local/bin"),
        ("PATHEXT", ".COM;.EXE"),
        ("PATTERN", "fixture-pattern"),
        ("COMPASS", "fixture-compass"),
        ("BYPASS", "fixture-bypass"),
    ):
        monkeypatch.setenv(name, value)
    sample = (
        "The pattern stayed in /usr/local/bin: fixture-compass and "
        "fixture-bypass survived."
    )
    assert _output_filter(_config())(sample) == sample


@pytest.mark.parametrize(
    "name",
    [
        "SESSIONID",
        "USERCOOKIE",
        "PROXY_PASS",
        "DB_PASS",
        "AZURE_STORAGE_CONNECTION_STRING",
    ],
)
def test_output_filter_redacts_common_opaque_credentials(
    monkeypatch: pytest.MonkeyPatch, name: str,
) -> None:
    secret = "fixture-opaque-credential-8c4d"
    monkeypatch.setenv(name, secret)
    redact = _output_filter(_config())
    assert redact(f"leaked={secret} tail") == "leaked=[redacted] tail"


@pytest.mark.parametrize(
    ("name", "value"),
    [
        ("HTTPS_PROXY", "http://fixture-user:fixture-proxy-pass@proxy.example:8080"),
        ("HTTP_PROXY", "http://fixture-user:fixture-proxy-pass@proxy.example:8080"),
        ("ALL_PROXY", "socks5://fixture-user:fixture-socks-pass@proxy.example:1080"),
        ("DATABASE_URL", "postgresql://fixture-user:fixture-db-pass@db.example:5432/app"),
        ("MY_DSN", "postgresql://fixture-user:fixture-db-pass@db.example:5432/app"),
    ],
)
def test_output_filter_redacts_authenticated_url_environment(
    monkeypatch: pytest.MonkeyPatch, name: str, value: str,
) -> None:
    monkeypatch.setenv(name, value)
    redact = _output_filter(_config())
    assert redact(f"before {value} after") == "before [redacted] after"


def test_output_filter_redacts_credentials_inside_authenticated_url(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv(
        "HTTPS_PROXY", "http://fixture-user:fixture-proxy-pass@proxy.example:8080",
    )
    redact = _output_filter(_config())
    assert redact("leaked=fixture-proxy-pass done") == "leaked=[redacted] done"


@pytest.mark.parametrize(
    "value",
    [
        'Server=demo;Pwd="fixture-pass";Db=fixture',
        'Server=demo;Password="fixture-pass";Db=fixture',
        "Server=demo;Password=fixture pass;Db=fixture",
        "AccountKey=fixture-pass",
        "SharedAccessSignature=fixture-pass",
    ],
)
def test_output_filter_redacts_quoted_and_spaced_connection_credentials(
    monkeypatch: pytest.MonkeyPatch, value: str,
) -> None:
    monkeypatch.setenv("ORDINARY_VAR", value)
    redact = _output_filter(_config())
    assert redact(f"before\n{value}\nafter") == "before\n[redacted]\nafter"
    secret = "fixture-pass" if "fixture-pass" in value else "fixture pass"
    assert redact(f"leaked={secret} done") == "leaked=[redacted] done"


@pytest.mark.parametrize(
    "name",
    [
        "AUTHORIZATION",
        "HTTP_AUTHORIZATION",
        "PROXY_AUTHORIZATION",
        "OPENAIAPIKEY",
        "XDG_SESSION_TOKEN",
        "GITHUB_PAT",
        "MY_AUTH_CRED",
        "MYCREDENTIAL",
        "SESSION_ID",
        "XDG_SESSION_ID",
    ],
)
def test_output_filter_redacts_authorization_and_concatenated_env_names(
    monkeypatch: pytest.MonkeyPatch, name: str,
) -> None:
    secret = "fixture-opaque-credential-8c4d"
    monkeypatch.setenv(name, secret)
    redact = _output_filter(_config())
    assert redact(f"leaked={secret} tail") == "leaked=[redacted] tail"


def test_output_filter_numeric_short_credentials_respect_number_boundaries(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("DB_PASSWORD", "123")
    redact = _output_filter(_config())
    prose = "Values 0.123, 12.123, 123.45, 123%, 1234, a123, 123b and 123_x stayed."
    assert redact(prose) == prose
    assert redact("pass=123 done") == "[redacted]"
    assert redact("value 123 done") == "value [redacted] done"
    assert redact("token is 123.") == "token is [redacted]."
    assert redact("(123)") == "([redacted])"


@pytest.mark.parametrize(
    "sentence",
    [
        "Filter type was low-pass: cutoff 10 Hz.",
        "high-pass: 20 Hz",
        "Tokenization used sub-token: A.",
        "The primary_key: id remained stable.",
    ],
)
def test_credential_line_keeps_hyphenated_and_prefixed_prose(sentence: str) -> None:
    redact = _output_filter(_config())
    assert redact(sentence) == sentence


def test_credential_line_redacts_supported_assignments_without_swallowing_prose() -> None:
    redact = _output_filter(_config())
    text = (
        "Filter type was low-pass: cutoff 10 Hz.\n"
        "DB_PASSWD=123\n"
        "AUTH_TOKEN=123\n"
        "AWS_SECRET_ACCESS_KEY=no\n"
        'Server=demo;Pwd="fixture-pass";Db=fixture'
    )
    assert redact(text) == (
        "Filter type was low-pass: cutoff 10 Hz.\n"
        "[redacted]\n"
        "[redacted]\n"
        "[redacted]\n"
        "[redacted]"
    )


def test_output_filter_merges_overlapping_explicit_credentials_atomically() -> None:
    tenant = "tenant:sk-fixture1234567890"
    scoped = "sk-fixture1234567890:fixture-private-4935"
    combined = "tenant:sk-fixture1234567890:fixture-private-4935"
    redact = _output_filter(_config(env={"TENANT": tenant, "SCOPED": scoped}))
    assert redact(combined) == "[redacted]"
    assert redact(f"before {combined} after") == "before [redacted] after"


def test_output_filter_handles_long_inputs_without_quadratic_slowdown(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    long_url = "https://example.com/" + "a" * 6000
    auth_url = "https://fixture-user:" + "p" * 6000 + "@example.com/path"
    monkeypatch.setenv("DATABASE_URL", long_url)
    monkeypatch.setenv("HTTPS_PROXY", auth_url)
    redact = _output_filter(_config())
    cases = [
        ("_" * 8000, "_" * 8000),
        (" " * 8000, " " * 8000),
        ("_" * 4000 + " password: fixture-secret", "[redacted]"),
        (f"prefix {auth_url} suffix", "prefix [redacted] suffix"),
        (f"prefix {long_url} suffix", f"prefix {long_url} suffix"),
    ]
    for text, expected in cases:
        started = time.perf_counter()
        output = redact(text)
        elapsed = time.perf_counter() - started
        assert output == expected
        assert elapsed < 0.05, f"{elapsed:.4f}s for {len(text)} chars"


def test_output_filter_redacts_azure_connection_string_and_account_key(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    connection = (
        "DefaultEndpointsProtocol=https;AccountName=fixtureacct;"
        "AccountKey=fixture-account-key-9f3a==;EndpointSuffix=core.windows.net"
    )
    monkeypatch.setenv("AZURE_STORAGE_CONNECTION_STRING", connection)
    redact = _output_filter(_config())
    assert redact(f"connection={connection} done") == "[redacted]"
    assert redact("leaked=fixture-account-key-9f3a== done") == "leaked=[redacted] done"
    assert redact("AccountKey=fixture-account-key-9f3a==") == "[redacted]"


def test_output_filter_keeps_plain_url_environment_values(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    for name, value in (
        ("HTTPS_PROXY", "http://proxy.example:8080"),
        ("HTTP_PROXY", "http://proxy.example:8080"),
        ("ALL_PROXY", "socks5://proxy.example:1080"),
        ("DATABASE_URL", "https://example.com/main"),
        ("MY_DSN", "https://example.com/main"),
    ):
        monkeypatch.setenv(name, value)
    sample = (
        "Connect to https://example.com/main through http://proxy.example:8080 "
        "or socks5://proxy.example:1080; remained stable."
    )
    assert _output_filter(_config())(sample) == sample


def test_output_filter_redacts_combined_explicit_credentials_atomically() -> None:
    combined = "sk-fixture1234567890:fixture-private-4935"
    config = _config(
        command=["fixture-tool", f"--token={combined}"],
        env={"COMBINED": combined, "MULTI": f"{combined}\n{combined}-tail"},
    )
    redact = _output_filter(config)
    assert redact(f"before {combined} after") == "before [redacted] after"
    assert redact(f"env={combined} done") == "env=[redacted] done"
    assert redact(f"arg=--token={combined} done") == "arg=[redacted] done"
    assert redact(f"multi={combined}\n{combined}-tail end") == "multi=[redacted] end"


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
    assert redact(text) == (
        "env=[redacted] full=[redacted] equals=[redacted] arg=[redacted]"
    )


def test_output_filter_redacts_lines_and_json_escaped_variants() -> None:
    config = _config(env={"MULTI": "line-secret-one\nline-secret-two", "QUOTED": 'quote"secret'})
    redact = _output_filter(config)
    rendered = redact(
        'one=line-secret-one two=line-secret-two raw=quote"secret json=quote\\"secret'
    )
    assert rendered == "one=[redacted] two=[redacted] raw=[redacted] json=[redacted]"


def test_output_filter_keeps_credential_line_and_token_rules() -> None:
    redact = _output_filter(_config())
    assert redact("Authorization: Bearer fixture-bearer-token-12345") == "[redacted]"
    assert redact("connected with sk-fixture1234567890 done") == (
        "connected with [redacted] done"
    )
