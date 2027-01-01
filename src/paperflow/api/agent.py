"""Safe Web views of E2 Agent runs in the bound workspace."""

from __future__ import annotations

import json
import os
import re
import string
from collections.abc import Callable
from pathlib import Path
from threading import Lock
from typing import Literal
from urllib.parse import urlsplit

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

_NON_SENSITIVE_ENV = frozenset(
    {
        "PATH", "PATHEXT", "SESSIONNAME", "KEYBOARD", "LANG", "LC_ALL", "USER", "USERNAME",
        "LOGNAME", "TERM", "HOME", "USERPROFILE", "TEMP", "TMP", "TMPDIR", "GITHUB_BASE_REF",
        "GITHUB_REF_NAME", "GITHUB_HEAD_REF", "GIT_AUTHOR_NAME", "GIT_AUTHOR_EMAIL",
        "GIT_COMMITTER_NAME", "GIT_COMMITTER_EMAIL", "XDG_SESSION_TYPE", "XDG_SESSION_CLASS",
        "XDG_SESSION_DESKTOP", "XDG_SESSION_PATH",
    }
)
_HIGH_CONFIDENCE_ENV = re.compile(
    r"PASSWORD|PASSWD|SECRET|TOKEN|CREDENTIAL|SESSION_?ID|COOKIE|AUTHORIZATION|"
    r"API_?KEY|ACCESS_?KEY|PRIVATE_?KEY|(?:^|_)PASS(?:$|_)|(?:^|_)CRED(?:$|_)"
)
_SENSITIVE_ENV = re.compile(
    r"TOKEN|SECRET|KEY|PASSWORD|PASSWD|CREDENTIAL|AUTH|PRIVATE|BEARER|COOKIE|"
    r"SESSION|USERCOOKIE|AUTHORIZATION|(?:^|_)PASS(?:$|_)|(?:^|_)PAT(?:$|_)|"
    r"(?:^|_)CRED(?:$|_)|CONNECTION_STRING|CONN_STR|CONNSTRING"
)
_TRIVIAL_SWITCH = frozenset({"0", "1", "true", "false", "yes", "no", "on", "off", "null", "none"})
_CONNECTION_KEYS = frozenset({"accountkey", "sharedaccesssignature", "password", "pwd"})
_CREDENTIAL_LINE = re.compile(
    r"(?i)(?<![A-Za-z0-9-])(?:authorization[ \t]*[:=]|bearer[ \t]+|"
    r"(?:api[-_ ]?key|access[-_ ]?token|auth[-_ ]?token|aws_secret_access_key|"
    r"account[-_ ]?key|shared[-_ ]?access[-_ ]?signature|connection[-_ ]?string|"
    r"session[-_]?id|usercookie|pass(?:word|wd)?|pwd|cred(?:ential)?s?|"
    r"cookie|secret)[ \t]*[\x22']?[ \t]*[:=])"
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
_SHORT_VALUE_MAX_LEN = 6
_WORD_CHARS = frozenset(string.ascii_letters + string.digits + "_")
_TOKEN_CHARS = _WORD_CHARS | {"-"}
_JOB_CONTROL = re.compile(r"/api/agent/jobs/[0-9a-f]{32}/(?:permission|cancel)\Z")


def is_agent_job_control(request: Request) -> bool:
    return request.method == "POST" and _JOB_CONTROL.fullmatch(request.url.path) is not None


class ExpansionJobError(ExpansionError):
    """Sanitized error that can be persisted in the in-process job registry."""


def _env_kind(name: str) -> str | None:
    folded = name.strip().upper()
    if not folded or folded in _NON_SENSITIVE_ENV:
        return None
    if _HIGH_CONFIDENCE_ENV.search(folded):
        return "high"
    return "switch" if _SENSITIVE_ENV.search(folded) else None


def _url_password(value: str) -> str | None:
    if "@" not in value or "://" not in value:
        return None
    try:
        return urlsplit(value).password or None
    except ValueError:
        return None


def _connection_secrets(value: str) -> list[str]:
    if "=" not in value:
        return []
    if ";" not in value and not any(f"{key}=" in value.lower() for key in _CONNECTION_KEYS):
        return []
    parts: list[str] = []
    start, quote = 0, ""
    for index, char in enumerate(value):
        if quote:
            quote = "" if char == quote else quote
        elif char in "\"'":
            quote = char
        elif char == ";":
            parts.append(value[start:index])
            start = index + 1
    parts.append(value[start:])
    secrets: list[str] = []
    for part in parts:
        key, sep, raw = part.partition("=")
        if sep and key.strip().lower() in _CONNECTION_KEYS:
            secret = raw.strip().strip("\"'")
            if secret:
                secrets.append(secret)
    return secrets


def _expand(values: set[str]) -> set[str]:
    base = values | {part for value in values for part in value.splitlines() if part}
    return {
        item
        for value in base
        if value
        for item in (value, json.dumps(value, ensure_ascii=False)[1:-1])
    }


def _boundary_ok(text: str, start: int, end: int, mode: str | None) -> bool:
    if mode == "numeric":
        return not (
            (start > 0 and text[start - 1] in _WORD_CHARS)
            or (start > 1 and text[start - 2].isdigit() and text[start - 1] == ".")
            or (end < len(text) and (text[end] in _WORD_CHARS or text[end] == "%"))
            or (end + 1 < len(text) and text[end] == "." and text[end + 1].isdigit())
        )
    if mode == "token":
        return not (
            (start > 0 and text[start - 1] in _TOKEN_CHARS)
            or (end < len(text) and text[end] in _TOKEN_CHARS)
        )
    return True


def _output_filter(config: AgentRuntimeConfig) -> Callable[[str], str]:
    # Redact complete captured streams before taking tails. A secret may cross the tail boundary.
    sensitive_env: set[str] = set()
    for name, value in os.environ.items():
        if not value.strip():
            continue
        kind = _env_kind(name)
        stripped = value.strip().casefold()
        if kind == "switch" and (len(stripped) <= 1 or stripped in _TRIVIAL_SWITCH):
            continue
        password = _url_password(value)
        connection = _connection_secrets(value)
        if kind or password or connection or _TOKEN.search(value):
            sensitive_env.update((value, *connection))
            if password:
                sensitive_env.add(password)
    explicit: set[str] = {value for value in config.env.values() if value}
    for argument in config.command[1:]:
        if argument:
            explicit.add(argument)
            if "=" in argument:
                explicit.add(argument.split("=", 1)[1])
    literals: dict[str, str | None] = {}
    for value in _expand(sensitive_env):
        mode: str | None = None
        if len(value) <= _SHORT_VALUE_MAX_LEN:
            mode = "numeric" if value.isdigit() else "token"
        literals[value] = mode
    for value in _expand(explicit):
        digits_short = value.isdigit() and len(value) <= _SHORT_VALUE_MAX_LEN
        literals[value] = "numeric" if digits_short else None
    needles = sorted(literals, key=len, reverse=True)

    def redact(text: str) -> str:
        spans: list[tuple[int, int]] = []
        offset = 0
        for line in text.splitlines(keepends=True):
            body = line.rstrip("\r\n")
            if _CREDENTIAL_LINE.search(body):
                spans.append((offset, offset + len(body)))
            offset += len(line)
        spans.extend(match.span() for match in _TOKEN.finditer(text))
        for needle in needles:
            start = text.find(needle)
            while start != -1:
                end = start + len(needle)
                if _boundary_ok(text, start, end, literals[needle]):
                    spans.append((start, end))
                start = text.find(needle, start + 1)
        merged: list[tuple[int, int]] = []
        for start, end in sorted(span for span in spans if span[1] > span[0]):
            if merged and start <= merged[-1][1]:
                merged[-1] = (merged[-1][0], max(end, merged[-1][1]))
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
