"""Safe Web views of E2 Agent runs in the bound workspace."""

from __future__ import annotations

import json
import os
import re
from collections.abc import Callable
from pathlib import Path
from threading import Lock
from typing import Literal

from fastapi import APIRouter, Request
from pydantic import BaseModel, Field, StrictBool

from paperflow.api.binding import WorkspaceBinding
from paperflow.api.errors import ApiError
from paperflow.api.jobs import Job, JobConflict, JobManager
from paperflow.core import agent_settings as settings
from paperflow.core.agent_login import Login
from paperflow.core.agent_programs import configured
from paperflow.core.agent_runner import (
    AgentRunError,
    AgentRunResult,
    infer_command_runner,
    load_runtime_config,
)
from paperflow.core.agent_status import discover, invalidate
from paperflow.core.models import (
    AgentOptionsSelection,
    AgentOptionsUpdateRequest,
    AgentPermissionChoice,
    AgentPermissionPrompt,
    AgentPermissionReply,
    AgentProbeRequest,
    AgentRunnerKind,
    AgentRuntimeConfig,
    OpenAICompatibleConfig,
    ProtocolAgent,
)
from paperflow.core.models import (
    ExpansionRequest as ExpandRequest,
)
from paperflow.engines.expand import (
    ExpansionError,
    confirm_expansion,
    expand_slot,
    preview_expansion,
)
from paperflow.engines.outline import DEFAULT_OUTLINE_PATH, OutlineError, load_outline

_CREDENTIAL_FIELD = (
    r"(?:api[-_ ]?key|access[-_ ]?token|auth[-_ ]?token|api[-_ ]?token|"
    r"refresh[-_ ]?token|id[-_ ]?token|session[-_ ]?token|"
    r"private[-_ ]?key|secret[-_ ]?key|client[-_ ]?secret|"
    r"account[-_ ]?key|shared[-_ ]?access[-_ ]?signature|"
    r"connection[-_ ]?string|aws[-_ ]?secret[-_ ]?access[-_ ]?key|"
    r"password|passwd|passphrase|credential|credentials|secret|cookie|sessionid)"
)
_PREFIXED_CREDENTIAL_FIELD = (
    r"[A-Za-z0-9][A-Za-z0-9_-]*[-_]"
    r"(?:token|key|secret|pass(?:word|wd|phrase)?|cred(?:ential)?s?|cookie|session[-_]?id)"
)
_COMPOUND_CREDENTIAL_FIELD = r"[A-Za-z0-9]+(?:token|secret|password|passwd|credential)"
_CREDENTIAL_LINE = re.compile(
    rf"(?im)^.*(?:authorization\s*[:=]|bearer\s+|"
    rf"(?<![A-Za-z0-9]){_CREDENTIAL_FIELD}\s*[\x22']?\s*[:=]|"
    rf"(?<![A-Za-z0-9]){_PREFIXED_CREDENTIAL_FIELD}\s*[\x22']?\s*[:=]|"
    rf"(?<![A-Za-z0-9])(?:apikey|usercookie|sessionid|{_COMPOUND_CREDENTIAL_FIELD})"
    rf"\s*[\x22']?\s*[:=]).*$"
)
_TOKEN = re.compile(
    "|".join(
        (
            r"(?<![A-Za-z0-9_])sk-[A-Za-z0-9_-]{12,}(?![A-Za-z0-9_])",
            r"(?<![A-Za-z0-9_])gh[pousr]_[A-Za-z0-9]{20,}(?![A-Za-z0-9_])",
            r"(?<![A-Za-z0-9_])github_pat_[A-Za-z0-9_]{20,}(?![A-Za-z0-9_])",
            r"(?<![A-Za-z0-9_])(?:AKIA|ASIA)[0-9A-Z]{16}(?![A-Za-z0-9_])",
            r"(?<![A-Za-z0-9_])xox[baprs]-[A-Za-z0-9-]{10,}(?![A-Za-z0-9_])",
            r"(?<![A-Za-z0-9_])AIza[0-9A-Za-z_-]{20,}(?![A-Za-z0-9_])",
            r"(?<![A-Za-z0-9_])eyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}"
            r"\.[A-Za-z0-9_-]{8,}(?![A-Za-z0-9_])",
        )
    )
)
_NON_SENSITIVE_ENV_NAMES = frozenset(
    {
        "GIT_AUTHOR_NAME",
        "GIT_AUTHOR_EMAIL",
        "GIT_AUTHOR_DATE",
        "GIT_COMMITTER_NAME",
        "GIT_COMMITTER_EMAIL",
        "GIT_COMMITTER_DATE",
        "SESSIONNAME",
        "KEYBOARD",
        "KEYBOARD_LAYOUT",
        "KEYMAP",
        "XDG_SESSION_TYPE",
        "XDG_SESSION_CLASS",
        "XDG_SESSION_DESKTOP",
        "XDG_SESSION_PATH",
        "XDG_SESSION_ID",
        "PASSWORD_POLICY",
        "PASSWORD_MIN_LENGTH",
        "PASSWORD_MAX_LENGTH",
        "NO_PROXY",
    }
)
_ENV_METADATA_SUFFIXES = (
    "_POLICY",
    "_MODE",
    "_TYPE",
    "_METHOD",
    "_SCHEME",
    "_ENABLED",
    "_REQUIRED",
    "_MIN_LENGTH",
    "_MAX_LENGTH",
    "_EXPIRY",
    "_EXPIRES",
    "_HINT",
    "_PROMPT",
    "_TIMEOUT",
    "_TTL",
    "_COUNT",
    "_LIMIT",
    "_LENGTH",
    "_SIZE",
)
_STRONG_ENV_SEGMENTS = frozenset(
    {
        "TOKEN",
        "SECRET",
        "SECRETS",
        "KEY",
        "PASSWORD",
        "PASSWD",
        "PASSPHRASE",
        "PASS",
        "CRED",
        "CREDENTIAL",
        "CREDENTIALS",
        "COOKIE",
        "SESSIONID",
        "SESSION",
        "BEARER",
        "PRIVATE",
        "PAT",
    }
)
_CONCATENATED_CREDENTIAL_SUFFIXES = (
    "TOKEN",
    "SECRET",
    "SECRETS",
    "PASSWORD",
    "PASSWD",
    "PASSPHRASE",
    "COOKIE",
    "SESSIONID",
    "CREDENTIAL",
    "CREDENTIALS",
    "CRED",
    "PRIVATE",
    "PRIVATEKEY",
    "BEARER",
)
_KEY_COMPOUND_ENV = re.compile(
    r"^(?:API|ACCESS|PRIVATE|SECRET|SIGNING|ENCRYPTION|STORAGE|MASTER|AUTH|"
    r"SESSION|CLIENT|APP|ACCOUNT|SERVICE|REFRESH|RECOVERY)KEY(?:ID)?$"
)
_PASS_COMPOUND_ENV = re.compile(
    r"^(?:DB|DATABASE|PROXY|HTTP|HTTPS|SOCKS|SMTP|IMAP|POP3|REDIS|MYSQL|"
    r"MARIADB|POSTGRES|POSTGRESQL|MONGO|MONGODB|FTP|SFTP|SSH|USER|ADMIN|"
    r"ROOT|LOGIN|AUTH|CLIENT|APP|API|MAIL|EMAIL|WIFI|VPN|LDAP|SMB|SERVICE|"
    r"ACCOUNT|ACCESS|PRIVATE|SECRET|MY)PASS(?:WORD|WD)?$"
)
_ENV_SPLIT = re.compile(r"[^A-Z0-9]+")
_URL_USERINFO = re.compile(r"(?i)[a-z][a-z0-9+.-]*://[^/\s@]+@")
_URL_PASSWORD = re.compile(r"(?i)[a-z][a-z0-9+.-]*://[^/\s:@]*:([^/\s@]+)@")
_CONNECTION_CREDENTIAL = re.compile(
    r"(?i)\b(?:accountkey|sharedaccesssignature|password|pwd)\s*=\s*([^;\s\"']+)"
)
_TRIVIAL_SWITCH_VALUES = frozenset(
    {"0", "1", "true", "false", "yes", "no", "on", "off", "null", "none"}
)
_SHORT_ENV_VALUE_MAX_LEN = 6
_JOB_CONTROL = re.compile(r"/api/agent/jobs/[0-9a-f]{32}/(?:permission|cancel)\Z")


def is_agent_job_control(request: Request) -> bool:
    return request.method == "POST" and _JOB_CONTROL.fullmatch(request.url.path) is not None


class ExpansionJobError(ExpansionError):
    """Sanitized error that can be persisted in the in-process job registry."""


def _env_name_kind(name: str) -> Literal["credential", "auth"] | None:
    folded = name.strip().upper()
    if not folded:
        return None
    if folded in _NON_SENSITIVE_ENV_NAMES or folded.startswith("XDG_SESSION_"):
        return None
    if folded.endswith(_ENV_METADATA_SUFFIXES):
        return None
    segments = [segment for segment in _ENV_SPLIT.split(folded) if segment]
    if not segments:
        return None
    compact = "".join(segments)
    if compact.endswith(("CONNECTIONSTRING", "CONNSTR")):
        return "credential"
    if any(segment in _STRONG_ENV_SEGMENTS for segment in segments):
        return "credential"
    if any(segment.endswith(_CONCATENATED_CREDENTIAL_SUFFIXES) for segment in segments):
        return "credential"
    if any(_KEY_COMPOUND_ENV.match(segment) for segment in segments):
        return "credential"
    if any(_PASS_COMPOUND_ENV.match(segment) for segment in segments):
        return "credential"
    if "AUTH" in segments:
        return "auth"
    return None


def _is_trivial_switch_value(value: str) -> bool:
    # Ordinary switches such as AUTH=true and ENABLE_AUTH=1 are metadata, not secrets.
    return value.strip().casefold() in _TRIVIAL_SWITCH_VALUES


def _embedded_credentials(value: str) -> tuple[bool, set[str]]:
    found = False
    secrets: set[str] = set()
    if _URL_USERINFO.search(value):
        found = True
        for match in _URL_PASSWORD.finditer(value):
            secret = match.group(1)
            if secret:
                secrets.add(secret)
    for match in _CONNECTION_CREDENTIAL.finditer(value):
        found = True
        secret = match.group(1).strip()
        if secret:
            secrets.add(secret)
    return found, secrets


def _replace_spans(text: str, spans: list[tuple[int, int]]) -> str:
    # Merge every rule's spans on the original text so a literal secret that contains a
    # token-shaped prefix is replaced as one indivisible [redacted] marker.
    ordered = sorted(span for span in spans if span[1] > span[0])
    if not ordered:
        return text
    merged: list[tuple[int, int]] = []
    for start, end in ordered:
        if merged and start <= merged[-1][1]:
            prev_start, prev_end = merged[-1]
            if end > prev_end:
                merged[-1] = (prev_start, end)
        else:
            merged.append((start, end))
    parts: list[str] = []
    cursor = 0
    for start, end in merged:
        parts.append(text[cursor:start])
        parts.append("[redacted]")
        cursor = end
    parts.append(text[cursor:])
    return "".join(parts)


def _output_filter(config: AgentRuntimeConfig) -> Callable[[str], str]:
    # Redact complete captured streams before taking tails. A secret may cross the tail boundary.
    env_values: set[str] = set()
    for key, value in os.environ.items():
        if not value.strip():
            continue
        kind = _env_name_kind(key)
        embedded, extracted = _embedded_credentials(value)
        if (
            kind == "credential"
            or (kind == "auth" and not _is_trivial_switch_value(value))
            or embedded
            or _TOKEN.search(value) is not None
        ):
            env_values.add(value)
            env_values.update(extracted)
    env_values.update(part for value in list(env_values) for part in value.splitlines() if part)
    env_values.update(
        json.dumps(value, ensure_ascii=False)[1:-1] for value in list(env_values) if value
    )
    env_values.discard("")
    # Short env values are matched only as complete tokens so ordinary words such as
    # "pretty" or "remained" are not rewritten, while high-confidence short credentials
    # (DB_PASSWORD=x, AUTH_TOKEN=123, AWS_SECRET_ACCESS_KEY=no) are still redacted.
    short_env_values = {
        value for value in env_values if len(value) <= _SHORT_ENV_VALUE_MAX_LEN
    }
    exact_values = env_values - short_env_values
    explicit_values = {value for value in config.env.values() if value}
    for argument in config.command[1:]:
        if argument:
            explicit_values.add(argument)
            if "=" in argument:
                explicit_values.add(argument.split("=", 1)[1])
    explicit_values.update(
        part for value in list(explicit_values) for part in value.splitlines() if part
    )
    explicit_values.update(
        json.dumps(value, ensure_ascii=False)[1:-1] for value in list(explicit_values) if value
    )
    explicit_values.discard("")
    exact_values.update(explicit_values)
    literal_pattern = (
        re.compile(
            "|".join(
                re.escape(value) for value in sorted(exact_values, key=len, reverse=True)
            )
        )
        if exact_values
        else None
    )
    short_pattern = (
        re.compile(
            "|".join(
                rf"(?<![A-Za-z0-9_-]){re.escape(value)}(?![A-Za-z0-9_-])"
                for value in sorted(short_env_values, key=len, reverse=True)
            )
        )
        if short_env_values
        else None
    )

    def redact(text: str) -> str:
        spans: list[tuple[int, int]] = [
            match.span() for match in _CREDENTIAL_LINE.finditer(text)
        ]
        spans.extend(match.span() for match in _TOKEN.finditer(text))
        if literal_pattern is not None:
            spans.extend(match.span() for match in literal_pattern.finditer(text))
        if short_pattern is not None:
            spans.extend(match.span() for match in short_pattern.finditer(text))
        return _replace_spans(text, spans)

    return redact


def _local_run_dir(root: Path, path: object) -> str | None:
    if isinstance(path, (Path, str)):
        try:
            return Path(path).relative_to(root).as_posix()
        except ValueError:
            pass
    return None


def _agent_report(
    root: Path,
    redact: Callable[[str], str],
    run: AgentRunResult | AgentRunError | None,
) -> dict[str, object] | None:
    if run is None:
        return None
    if isinstance(run, AgentRunError):
        path = _local_run_dir(root, run.details.get("run_dir"))
        if path is None:
            return None
        exit_code = run.details.get("exit_code")
        duration = run.details.get("duration_seconds")
        timed_out = run.code == "ERR_AGENT_TIMEOUT"
    else:
        path = _local_run_dir(root, run.run_dir)
        exit_code = run.exit_code
        duration = round(run.duration_seconds, 3)
        timed_out = False
    identity = run.details if isinstance(run, AgentRunError) else run.identity
    return {
        "run_dir": path,
        "exit_code": exit_code,
        "duration_seconds": duration,
        "timed_out": timed_out,
        "stdout_tail": redact(run.stdout)[-4000:],
        "stderr_tail": redact(run.stderr)[-4000:],
        # These identifiers come from the selected protocol and its structured
        # session response, not from model output or subprocess diagnostics.
        **{
            key: value
            for key in ("agent", "model", "run_id", "session_id", "turn_id")
            if key in identity and (value := identity[key]) is not None
        },
    }


def _read_runtime(root: Path) -> tuple[Path, AgentRuntimeConfig]:
    try:
        return load_runtime_config(root)
    except AgentRunError as exc:
        raise ApiError(
            exc.code,
            "The workspace Agent runtime is missing or invalid.",
            "Check .paperflow/runtime.yaml locally and reload the summary.",
            status_code=422,
        ) from None


def _run_expansion(
    root: Path,
    slot_id: str,
    body: ExpandRequest,
    job: Job,
    config: tuple[Path, AgentRuntimeConfig] | None,
) -> dict[str, object]:
    if config is None:
        try:
            config = _read_runtime(root)
        except ApiError as exc:
            raise ExpansionJobError(
                exc.code,
                exc.message,
                exc.hint,
                details={
                    "slot_id": slot_id,
                    "dry_run": body.dry_run,
                    "published": False,
                    "validation": {"status": "not_run"},
                    "agent": None,
                },
            ) from None
    protocol = config[1].protocol is not None
    dry_run = body.dry_run or protocol
    redact = _output_filter(config[1])

    def permission(prompt: AgentPermissionPrompt, deadline: float) -> AgentPermissionChoice | None:
        paths = prompt.read_paths if all(redact(path) == path for path in prompt.read_paths) else []
        visible = prompt.model_copy(
            update={
                "title": redact(prompt.title)[:200],
                "read_paths": paths,
            }
        )
        return job.wait_for_permission(visible, deadline)

    try:
        if job.cancellation.is_set():
            raise AgentRunError("ERR_AGENT_CANCELLED", "The Agent task was cancelled.")
        result = expand_slot(
            root,
            slot_id,
            dry_run=dry_run,
            preview_sha256=body.preview_sha256,
            runtime_config=config,
            cancellation=job.cancellation if protocol else None,
            progress=lambda message: job.log(redact(message)),
            permission=permission if protocol else None,
        )
        candidate_body = redact(result.after.body)
        if protocol and candidate_body != result.after.body:
            error = ExpansionError(
                "ERR_AGENT_CANDIDATE_REDACTED",
                "The candidate contains content hidden by the diagnostic filter.",
                "Review the local candidate and remove sensitive material before retrying.",
                details={"candidate_path": str(result.candidate_path)},
            )
            error.run = result.run
            raise error
    except (AgentRunError, ExpansionError) as exc:
        validation = "failed" if isinstance(exc, ExpansionError) else "not_run"
        run = exc.run if isinstance(exc, ExpansionError) else exc
        raise ExpansionJobError(
            exc.code,
            redact(str(exc))[:1200],
            redact(exc.hint)[:600],
            details={
                "slot_id": slot_id,
                "dry_run": body.dry_run,
                "published": False,
                "validation": {"status": validation, "error_code": exc.code},
                "agent": _agent_report(root, redact, run),
                "candidate_path": _local_run_dir(root, exc.details.get("candidate_path")),
            },
        ) from None
    except Exception:
        raise ExpansionJobError(
            "ERR_INTERNAL",
            "The local expansion could not complete.",
            "Inspect the local Agent run artifacts.",
        ) from None
    if protocol:
        job.confirmation = lambda: confirm_expansion(result)
    return {
        "slot_id": slot_id,
        "dry_run": result.dry_run,
        "published": result.published,
        "candidate_path": _local_run_dir(root, result.candidate_path),
        "candidate_body": candidate_body,
        "before_content_hash": result.before_content_hash,
        "after_content_hash": result.after_content_hash,
        "validation": {
            "status": "passed",
            "count": result.after.count,
            "unit": result.after.unit,
            "budget": result.after.budget,
            "citations": [redact(key) for key in result.after.citations],
        },
        "agent": _agent_report(root, redact, result.run),
        "can_confirm": protocol,
    }


def _mask_openai_compat(config: OpenAICompatibleConfig | None) -> OpenAICompatibleConfig | None:
    if config is None:
        return None
    return config.model_copy(
        update={
            "api_key": "***" if config.api_key or config.credential_ref else "",
            "credential_ref": None,
        }
    )


class LoginBody(BaseModel):
    runner: Literal["codex"]
    method: Literal["browser", "device"]
    confirmed: StrictBool
    timeout_seconds: int = Field(default=300, ge=30, le=900)


class RepairBody(BaseModel):
    action: Literal["validate", "backup", "reset"]
    scope: Literal["workspace", "machine"] = "workspace"
    confirmed: StrictBool = False
    revision: str | None = None


def _build_selection(config: AgentRuntimeConfig | None) -> dict[str, object] | None:
    if config is None:
        return None
    chosen: AgentRunnerKind
    model: str | None = config.default_model
    executable: str | None = None
    if config.default_runner is not None:
        chosen = config.default_runner
    elif config.protocol is not None:
        chosen = AgentRunnerKind(config.protocol.agent.value)
        model = model or config.protocol.model
        executable = config.protocol.executable
    elif config.openai_compat is not None:
        chosen = AgentRunnerKind.OPENAI_COMPAT
        model = model or config.openai_compat.model
    elif config.command:
        chosen = infer_command_runner(config.command)
    else:
        return None

    if chosen is AgentRunnerKind.OPENAI_COMPAT and config.openai_compat is not None:
        model = model or config.openai_compat.model
    elif chosen.value in config.runner_models:
        model = model or config.runner_models[chosen.value]
    if config.protocol is not None and config.protocol.agent.value == chosen.value:
        executable = config.protocol.executable
        model = model or config.protocol.model

    if chosen is AgentRunnerKind.CURSOR:
        executable = config.cursor_executable
    executable = configured(chosen, config) if chosen != AgentRunnerKind.OPENAI_COMPAT else None
    masked_compat = _mask_openai_compat(config.openai_compat)
    sel = AgentOptionsSelection(
        runner=chosen,
        model=model,
        executable=executable,
        openai_compat=masked_compat,
    )
    payload: dict[str, object] = sel.model_dump(mode="json")
    if chosen.value in {agent.value for agent in ProtocolAgent}:
        payload["agent"] = chosen.value
    return payload


def agent_router(
    binding: WorkspaceBinding,
    jobs: JobManager,
    *,
    login: Login,
    desktop_mode: bool = False,
) -> APIRouter:
    del desktop_mode
    router = APIRouter(prefix="/api", tags=["agent"])
    root = binding.workspace
    approval_lock = Lock()

    @router.get("/agent/model-catalog")
    def model_catalog(refresh: bool = False) -> dict[str, object]:
        from paperflow.core.model_catalog import catalog
        from paperflow.core.models import ModelCatalog

        result = catalog(root, settings.optional(root), refresh)
        return ModelCatalog.model_validate(result).model_dump()

    @router.get("/agent/runtime")
    def runtime() -> dict[str, object]:
        _, config = _read_runtime(root)
        result: dict[str, object] = {
            "ok": True,
            "version": config.version,
            "timeout_seconds": config.timeout_seconds,
            "prompt_mode": config.prompt_mode.value,
            "output_mode": config.output_mode.value,
            "delivery_mode": config.delivery_mode.value,
            "output_format": config.output_format.value,
        }
        if config.protocol is not None:
            result["protocol"] = config.protocol.agent.value
            result["prompt_mode"] = "stdio"
            result["output_mode"] = "stdio"
        return result

    @router.get("/agent/options")
    def options(
        runner: AgentRunnerKind | None = None,
        refresh: bool = False,
        capability: Literal["readonly", "tools", "text", "image"] | None = None,
    ) -> dict[str, object]:
        cfg = settings.optional(root)
        runners = discover(
            root, [runner] if runner else list(AgentRunnerKind), cfg, refresh=refresh
        )
        if capability:
            runners = [
                r
                for r in runners
                if r["available"]
                and r["capabilities"][capability]
                in {
                    "supported",
                    "supported_input",
                    "supported_readonly_tool",
                    "confirmed",
                    "permission_required",
                    "unverified",
                }
            ]
        config_report = settings.inspect_config(root, paths=False)
        try:
            custom = settings.overrides(settings.raw_config(root))
        except AgentRunError:
            custom = set()
        for r in runners:
            r["config_source"] = (
                "workspace"
                if r["runner"] in custom
                else ("machine" if cfg and r["runner"] in cfg.runner_paths else "auto")
            )
        selection = _build_selection(cfg)
        return {
            "ok": True,
            "agents": [a.value for a in ProtocolAgent],
            "runners": runners,
            "config": config_report,
            "selection": selection,
            "default_runner": selection and selection["runner"],
            "default_model": selection and selection["model"],
            "runner_models": cfg.runner_models if cfg else {},
            "openai_compat": _mask_openai_compat(cfg.openai_compat) if cfg else None,
        }

    @router.post("/agent/probe")
    def probe(body: AgentProbeRequest) -> dict[str, object]:
        cfg = settings.optional(root)
        chosen = (
            body.runner
            or (AgentRunnerKind(body.agent.value) if body.agent else None)
            or (cfg.default_runner if cfg else None)
            or AgentRunnerKind.CODEX
        )
        if body.model or "executable" in body.model_fields_set or body.openai_compat:
            cfg = cfg.model_copy(deep=True) if cfg else AgentRuntimeConfig(default_runner=chosen)
            if "executable" in body.model_fields_set:
                cfg.runner_paths[chosen] = body.executable or None
            if body.openai_compat:
                cfg.openai_compat = settings.service_input(body.openai_compat, cfg.openai_compat)
            if body.model:
                settings.validate_model(body.model)
                cfg.runner_models[chosen.value] = body.model
        return {
            "ok": True,
            **discover(root, [chosen], cfg, online=body.online, refresh=body.refresh)[0],
        }

    @router.put("/agent/options")
    def select(body: AgentOptionsUpdateRequest) -> dict[str, object]:
        saved = settings.save(root, body)
        invalidate()
        cfg = (settings.optional(root) or saved) if body.scope == "workspace" else saved
        return {
            "ok": True,
            "selection": _build_selection(cfg),
            "default_runner": cfg.default_runner,
            "default_model": cfg.default_model,
            "runner_models": cfg.runner_models,
            "openai_compat": _mask_openai_compat(cfg.openai_compat),
        }

    @router.post("/agent/config")
    def repair(body: RepairBody) -> dict[str, object]:
        result = settings.recovery(
            root if body.scope == "workspace" else settings.machine_root(),
            body.action,
            body.confirmed,
            body.revision,
        )
        if body.action == "reset":
            invalidate()
        return {"ok": True, **result}

    @router.post("/agent/login", status_code=202)
    def start_login(body: LoginBody) -> dict[str, object]:
        if not body.confirmed:
            raise ApiError("ERR_AGENT_CONFIRM", "请主动确认登录。", status_code=422)
        return {"ok": True, **login.start(body.method == "device", body.timeout_seconds)}

    @router.get("/agent/login/{attempt}")
    def get_login(attempt: str) -> dict[str, object]:
        return {"ok": True, **login.status(attempt)}

    @router.post("/agent/login/{attempt}/cancel")
    def cancel_login(attempt: str) -> dict[str, object]:
        return {"ok": True, **login.status(attempt, True)}

    @router.get("/agent/capabilities")
    def capabilities(
        runner: AgentRunnerKind | None = None, online: bool = False, refresh: bool = False
    ) -> dict[str, object]:
        from paperflow.core.agent_capabilities import diagnose

        return {"ok": True, **diagnose(root, runner, online, refresh)}

    @router.post("/agent/jobs/{job_id}/cancel")
    def cancel(job_id: str) -> dict[str, object]:
        job = jobs.find(job_id, "protocol_expand")
        if job is None or not job.cancel():
            raise ApiError("ERR_AGENT_JOB", "No running protocol task.", status_code=409)
        return {"ok": True, "job": job.snapshot()}

    @router.post("/agent/jobs/{job_id}/permission")
    def answer_permission(job_id: str, body: AgentPermissionReply) -> dict[str, object]:
        job = jobs.find(job_id, "protocol_expand")
        if job is None or not job.answer_permission(body):
            raise ApiError(
                "ERR_AGENT_PERMISSION_REPLY",
                "This permission is unavailable or cannot be granted.",
                status_code=409,
            )
        return {"ok": True, "job": job.snapshot()}

    @router.get("/slots/{slot_id}/expand/latest")
    def latest_expansion(slot_id: str) -> dict[str, object]:
        return {
            "ok": True,
            "job": jobs.latest("protocol_expand", exclusive_key=f"expand:{slot_id}"),
        }

    @router.post("/agent/jobs/{job_id}/confirm")
    def confirm(job_id: str) -> dict[str, object]:
        job = jobs.find(job_id, "protocol_expand")
        with approval_lock:
            if job is None or not job.confirm():
                raise ApiError("ERR_AGENT_CANDIDATE", "Candidate unavailable.", status_code=409)
        return {"ok": True, "job": job.snapshot()}

    @router.post("/slots/{slot_id}/expand", status_code=202)
    def expand(request: Request, slot_id: str, body: ExpandRequest) -> dict[str, object]:
        media_type = request.headers.get("content-type", "").split(";", 1)[0].strip().lower()
        if media_type != "application/json":
            raise ApiError("ERR_AGENT_CONTENT_TYPE", "Use application/json.", status_code=415)
        try:
            outline = load_outline(root)
        except OutlineError as exc:
            code = (
                "ERR_OUTLINE_INVALID"
                if (root / DEFAULT_OUTLINE_PATH).exists()
                else ("ERR_OUTLINE_MISSING")
            )
            status = 422 if code.endswith("INVALID") else 404
            raise ApiError(code, str(exc), status_code=status) from None
        if slot_id not in outline.slots:
            raise ApiError("ERR_SLOT_NOT_FOUND", "Slot not found in outline.", status_code=404)
        try:
            config = _read_runtime(root)
        except ApiError:
            config = None
        if "sec-fetch-mode" in request.headers and not (body.preview_only or body.preview_sha256):
            raise ApiError("ERR_TASK_PREVIEW_CHANGED", "请先确认旧稿外发预览。", status_code=409)
        if body.preview_only or body.preview_sha256:
            config = _read_runtime(root)
            report = preview_expansion(root, slot_id, config[1], body.dry_run)
            if body.preview_only:
                return report
            if body.preview_sha256 != report["preview_sha256"]:
                raise ApiError("ERR_TASK_PREVIEW_CHANGED", "旧稿或接收方已变化。", status_code=409)
        protocol = config is not None and config[1].protocol is not None
        try:
            job = jobs.submit(
                "protocol_expand" if protocol else "slot_expand",
                lambda running: _run_expansion(root, slot_id, body, running, config),
                exclusive_key=f"expand:{slot_id}",
            )
        except JobConflict as exc:
            raise ApiError(
                "ERR_SLOT_EXPANSION_ACTIVE",
                "This slot already has an active expansion job.",
                status_code=409,
                details={"job_id": exc.job_id},
            ) from None
        return {"ok": True, "job": job}

    return router
