"""Safe Web views of E2 Agent runs in the bound workspace."""

from __future__ import annotations

import json
import os
import re
from collections.abc import Callable
from pathlib import Path
from threading import Lock

from fastapi import APIRouter, Request
from pydantic import BaseModel, ConfigDict, StrictBool

from paperflow.api.binding import WorkspaceBinding
from paperflow.api.errors import ApiError
from paperflow.api.jobs import Job, JobConflict, JobManager
from paperflow.core.agent_protocol import probe_protocol
from paperflow.core.agent_runner import (
    AgentRunError,
    AgentRunResult,
    infer_command_runner,
    load_runtime_config,
    probe_all_runners,
    probe_runner,
)
from paperflow.core.credentials import publish_runtime
from paperflow.core.models import (
    AgentOptionsResponse,
    AgentOptionsSelection,
    AgentOptionsUpdateRequest,
    AgentPermissionChoice,
    AgentPermissionPrompt,
    AgentPermissionReply,
    AgentProbeRequest,
    AgentProbeResponse,
    AgentRunnerKind,
    AgentRunnerOption,
    AgentRuntimeConfig,
    OpenAICompatibleConfig,
    ProtocolAgent,
    ProtocolAgentConfig,
)
from paperflow.engines.expand import ExpansionError, confirm_expansion, expand_slot
from paperflow.engines.outline import DEFAULT_OUTLINE_PATH, OutlineError, load_outline

_CREDENTIAL_LINE = re.compile(
    r"(?im)^.*(?:authorization\s*[:=]|bearer\s+|"
    r"(?:api[-_ ]?key|access[-_ ]?token|password|credential|secret)\s*[\x22']?\s*[:=]).*$"
)
_TOKEN = re.compile(r"\b(?:sk-[A-Za-z0-9_-]{12,}|gh[pousr]_[A-Za-z0-9]{20,})\b")
_JOB_CONTROL = re.compile(r"/api/agent/jobs/[0-9a-f]{32}/(?:permission|cancel)\Z")


def is_agent_job_control(request: Request) -> bool:
    return request.method == "POST" and _JOB_CONTROL.fullmatch(request.url.path) is not None


class ExpandRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    dry_run: StrictBool = True


class ExpansionJobError(ExpansionError):
    """Sanitized error that can be persisted in the in-process job registry."""


def _output_filter(config: AgentRuntimeConfig) -> Callable[[str], str]:
    # Redact complete captured streams before taking tails. A secret may cross the tail boundary.
    values = {
        value for key, value in os.environ.items()
        if len(value) >= 4 or re.search(r"(?i)token|secret|key|password|credential|auth", key)
    }
    values.update(value for value in config.env.values() if value)
    for argument in config.command[1:]:
        if argument:
            values.add(argument)
            if "=" in argument:
                values.add(argument.split("=", 1)[1])
    values.update(part for value in list(values) for part in value.splitlines() if part)
    values.update(json.dumps(value, ensure_ascii=False)[1:-1] for value in list(values) if value)
    pattern = re.compile("|".join(
        re.escape(value) for value in sorted(values - {""}, key=len, reverse=True)
    )) if values - {""} else None

    def redact(text: str) -> str:
        text = _CREDENTIAL_LINE.sub("[redacted]", text)
        text = _TOKEN.sub("[redacted]", text)
        return pattern.sub("[redacted]", text) if pattern is not None else text

    return redact


def _local_run_dir(root: Path, path: object) -> str | None:
    if isinstance(path, (Path, str)):
        try:
            return Path(path).relative_to(root).as_posix()
        except ValueError:
            pass
    return None


def _agent_report(
    root: Path, redact: Callable[[str], str], run: AgentRunResult | AgentRunError | None,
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
            exc.code, "The workspace Agent runtime is missing or invalid.",
            "Check .paperflow/runtime.yaml locally and reload the summary.", status_code=422,
        ) from None


def _run_expansion(
    root: Path, slot_id: str, body: ExpandRequest, job: Job,
    config: tuple[Path, AgentRuntimeConfig] | None,
) -> dict[str, object]:
    if config is None:
        try:
            config = _read_runtime(root)
        except ApiError as exc:
            raise ExpansionJobError(
                exc.code, exc.message, exc.hint,
                details={
                    "slot_id": slot_id, "dry_run": body.dry_run, "published": False,
                    "validation": {"status": "not_run"}, "agent": None,
                },
            ) from None
    protocol = config[1].protocol is not None
    dry_run = body.dry_run or protocol
    redact = _output_filter(config[1])

    def permission(prompt: AgentPermissionPrompt, deadline: float) -> AgentPermissionChoice | None:
        paths = prompt.read_paths if all(redact(path) == path for path in prompt.read_paths) else []
        visible = prompt.model_copy(update={
            "title": redact(prompt.title)[:200], "read_paths": paths,
        })
        return job.wait_for_permission(visible, deadline)

    try:
        if job.cancellation.is_set():
            raise AgentRunError("ERR_AGENT_CANCELLED", "The Agent task was cancelled.")
        result = expand_slot(
            root, slot_id, dry_run=dry_run, runtime_config=config,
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
            exc.code, redact(str(exc))[:1200], redact(exc.hint)[:600],
            details={
                "slot_id": slot_id, "dry_run": body.dry_run, "published": False,
                "validation": {"status": validation, "error_code": exc.code},
                "agent": _agent_report(root, redact, run),
                "candidate_path": _local_run_dir(root, exc.details.get("candidate_path")),
            },
        ) from None
    except Exception:
        raise ExpansionJobError(
            "ERR_INTERNAL", "The local expansion could not complete.",
            "Inspect the local Agent run artifacts.",
        ) from None
    if protocol:
        job.confirmation = lambda: confirm_expansion(result)
    return {
        "slot_id": slot_id, "dry_run": result.dry_run, "published": result.published,
        "candidate_path": _local_run_dir(root, result.candidate_path),
        "candidate_body": candidate_body,
        "before_content_hash": result.before_content_hash,
        "after_content_hash": result.after_content_hash,
        "validation": {
            "status": "passed", "count": result.after.count, "unit": result.after.unit,
            "budget": result.after.budget,
            "citations": [redact(key) for key in result.after.citations],
        },
        "agent": _agent_report(root, redact, result.run),
        "can_confirm": protocol,
    }


def _mask_openai_compat(config: OpenAICompatibleConfig | None) -> OpenAICompatibleConfig | None:
    if config is None:
        return None
    return config.model_copy(update={
        "api_key": "***" if config.api_key or config.credential_ref else "",
        "credential_ref": None,
    })


def _resolve_openai_compat_input(
    incoming: OpenAICompatibleConfig | None,
    existing: OpenAICompatibleConfig | None,
) -> OpenAICompatibleConfig | None:
    if incoming is None:
        return existing
    if incoming.credential_ref:
        raise ApiError("ERR_AGENT_CREDENTIAL", "Private credential reference.", status_code=422)
    if incoming.api_key == "***":
        if not existing or not existing.credential_ref or existing.base_url != incoming.base_url:
            raise ApiError(
                "ERR_AGENT_CREDENTIAL_MISMATCH", "服务地址已更改或无已保存的凭据。",
                "请重新输入凭据或明确选择不使用密钥。", status_code=422,
            )
        return incoming.model_copy(
            update={"api_key": "", "credential_ref": existing.credential_ref}
        )
    return incoming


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
    binding: WorkspaceBinding, jobs: JobManager, *, desktop_mode: bool = False,
) -> APIRouter:
    del desktop_mode
    router = APIRouter(prefix="/api", tags=["agent"])
    root = binding.workspace
    approval_lock = Lock()
    runtime_path = root / ".paperflow" / "runtime.yaml"

    @router.get("/agent/runtime")
    def runtime() -> dict[str, object]:
        _, config = _read_runtime(root)
        result: dict[str, object] = {
            "ok": True, "version": config.version, "timeout_seconds": config.timeout_seconds,
            "prompt_mode": config.prompt_mode.value, "output_mode": config.output_mode.value,
            "delivery_mode": config.delivery_mode.value,
            "output_format": config.output_format.value,
        }
        if config.protocol is not None:
            result["protocol"] = config.protocol.agent.value
            result["prompt_mode"] = "stdio"
            result["output_mode"] = "stdio"
        return result

    @router.get("/agent/options")
    def options() -> dict[str, object]:
        config = _read_runtime(root)[1] if runtime_path.is_file() else None
        probes = probe_all_runners(root, config)
        runner_options = [
            AgentRunnerOption(
                runner=info.runner,
                label=info.label,
                kind=info.kind,
                available=info.available,
                executable=info.executable,
                models=list(info.models),
                detail=info.detail,
            )
            for info in probes
        ]
        selection = _build_selection(config)
        default_runner = (
            AgentRunnerKind(str(selection["runner"]))
            if selection is not None
            else None
        )
        default_model = (
            str(selection["model"])
            if selection is not None and isinstance(selection.get("model"), str)
            else None
        )
        response = AgentOptionsResponse(
            runners=runner_options,
            agents=[agent.value for agent in ProtocolAgent],
            default_runner=default_runner,
            default_model=default_model,
            runner_models=dict(config.runner_models) if config is not None else {},
            selection=selection,
            openai_compat=_mask_openai_compat(config.openai_compat) if config else None,
        )
        return response.model_dump(mode="json")

    @router.post("/agent/probe")
    def probe(body: AgentProbeRequest) -> dict[str, object]:
        existing = _read_runtime(root)[1] if runtime_path.is_file() else None
        chosen_runner: AgentRunnerKind
        if body.runner is not None:
            chosen_runner = body.runner
        elif body.agent is not None:
            chosen_runner = AgentRunnerKind(body.agent.value)
        elif existing is not None and existing.default_runner is not None:
            chosen_runner = existing.default_runner
        else:
            chosen_runner = AgentRunnerKind.CODEX

        if body.agent is not None and body.runner is None:
            proto_cfg = ProtocolAgentConfig(
                agent=body.agent,
                model=body.model,
                executable=body.executable,
            )
            try:
                proto_info = probe_protocol(proto_cfg)
            except AgentRunError as exc:
                raise ApiError(exc.code, str(exc), exc.hint, status_code=422) from None
            return {"ok": True, "runner": chosen_runner.value, "available": True, **proto_info}

        compat = _resolve_openai_compat_input(
            body.openai_compat,
            existing.openai_compat if existing is not None else None,
        )
        info = probe_runner(
            root,
            chosen_runner,
            existing,
            model=body.model,
            executable=body.executable,
            openai_compat=compat,
            live_protocol=bool(
                existing is not None
                and existing.protocol is not None
                and existing.protocol.agent.value == chosen_runner.value
            ),
        )
        probe_resp = AgentProbeResponse(
            runner=info.runner,
            available=info.available,
            executable=info.executable,
            models=list(info.models),
            detail=info.detail,
        )
        payload = probe_resp.model_dump(mode="json")
        payload["default_model"] = info.default_model
        return payload

    @router.put("/agent/options")
    def select(body: AgentOptionsUpdateRequest) -> dict[str, object]:
        if runtime_path.is_symlink() or runtime_path.resolve() != runtime_path.absolute():
            raise ApiError("ERR_AGENT_CONFIG_INVALID", "The runtime path is redirected.")

        existing = _read_runtime(root)[1] if runtime_path.is_file() else None
        expected = runtime_path.read_bytes() if existing else None
        if expected is not None and _read_runtime(root)[1] != existing:
            raise ApiError("ERR_AGENT_CONFIG_INVALID", "Reload settings.", status_code=422)
        values = existing.model_dump(mode="json") if existing else {}

        if body.runner is not None:
            chosen_runner = body.runner
        elif body.agent is not None:
            chosen_runner = AgentRunnerKind(body.agent.value)
        elif existing is not None and existing.default_runner is not None:
            chosen_runner = existing.default_runner
        else:
            chosen_runner = AgentRunnerKind.CODEX

        if body.agent is not None and body.runner is None:
            proto_cfg = ProtocolAgentConfig(
                agent=body.agent,
                model=body.model,
                executable=body.executable,
            )
            try:
                available = probe_protocol(proto_cfg)
            except AgentRunError as exc:
                raise ApiError(exc.code, str(exc), exc.hint, status_code=422) from None
            models = available["models"]
            if proto_cfg.model and isinstance(models, list) and proto_cfg.model not in models:
                raise ApiError(
                    "ERR_AGENT_MODEL", "Model unavailable in this Agent.", status_code=422,
                )
            values["protocol"] = proto_cfg.model_dump(mode="json")
            values["default_runner"] = chosen_runner.value
            values["default_model"] = proto_cfg.model
            if proto_cfg.model:
                runner_models = dict(values.get("runner_models") or {})
                runner_models[chosen_runner.value] = proto_cfg.model
                values["runner_models"] = runner_models
        else:
            if chosen_runner is AgentRunnerKind.CURSOR:
                checked = probe_runner(root, chosen_runner, existing, executable=body.executable)
                if not checked.available:
                    raise ApiError("ERR_TASK_RUNNER_UNAVAILABLE", checked.detail, status_code=422)
                values["cursor_executable"] = checked.executable
            elif body.executable is not None:
                exe_path = Path(body.executable).expanduser()
                if not exe_path.is_file():
                    raise ApiError(
                        "ERR_AGENT_MISSING",
                        f"Configured executable was not found: {body.executable}",
                        status_code=422,
                    )
            resolved_compat = _resolve_openai_compat_input(
                body.openai_compat,
                existing.openai_compat if existing is not None else None,
            )
            if resolved_compat is not None:
                values["openai_compat"] = resolved_compat.model_dump(mode="json")
            if chosen_runner is AgentRunnerKind.OPENAI_COMPAT and resolved_compat is None:
                raise ApiError(
                    "ERR_TASK_RUNNER_UNAVAILABLE",
                    "OpenAI-compatible runner requires base_url and model.",
                    "Provide openai_compat settings with base_url and model.",
                    status_code=422,
                )

            values["default_runner"] = chosen_runner.value
            runner_models = dict(values.get("runner_models") or {})
            chosen_model: str | None
            if "model" in body.model_fields_set:
                chosen_model = body.model.strip() if body.model and body.model.strip() else None
            elif chosen_runner is AgentRunnerKind.OPENAI_COMPAT and resolved_compat is not None:
                chosen_model = resolved_compat.model
            else:
                chosen_model = runner_models.get(chosen_runner.value) or values.get("default_model")

            values["default_model"] = chosen_model
            if chosen_model:
                runner_models[chosen_runner.value] = chosen_model
            elif "model" in body.model_fields_set:
                runner_models.pop(chosen_runner.value, None)
            values["runner_models"] = runner_models

            proto_agents = {item.value for item in ProtocolAgent}
            if chosen_runner.value in proto_agents:
                if body.executable is not None or values.get("protocol") is not None:
                    proto_raw = values.get("protocol")
                    if (
                        isinstance(proto_raw, dict)
                        and proto_raw.get("agent") == chosen_runner.value
                    ):
                        proto_raw["model"] = chosen_model
                        if body.executable is not None:
                            proto_raw["executable"] = body.executable
                    elif body.executable is not None:
                        values["protocol"] = ProtocolAgentConfig(
                            agent=ProtocolAgent(chosen_runner.value),
                            model=chosen_model,
                            executable=body.executable,
                        ).model_dump(mode="json")
                    else:
                        values["protocol"] = None
            else:
                values["protocol"] = None

        updated = AgentRuntimeConfig.model_validate(values)
        updated = publish_runtime(root, runtime_path, updated, expected)
        selection = _build_selection(updated)
        return {
            "ok": True,
            "selection": selection,
            "default_runner": updated.default_runner.value if updated.default_runner else None,
            "default_model": updated.default_model,
            "runner_models": dict(updated.runner_models),
            "openai_compat": (
                compat.model_dump(mode="json")
                if (compat := _mask_openai_compat(updated.openai_compat)) is not None
                else None
            ),
        }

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
            "ok": True, "job": jobs.latest("protocol_expand", exclusive_key=f"expand:{slot_id}"),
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
            code = "ERR_OUTLINE_INVALID" if (root / DEFAULT_OUTLINE_PATH).exists() else (
                "ERR_OUTLINE_MISSING"
            )
            status = 422 if code.endswith("INVALID") else 404
            raise ApiError(code, str(exc), status_code=status) from None
        if slot_id not in outline.slots:
            raise ApiError("ERR_SLOT_NOT_FOUND", "Slot not found in outline.", status_code=404)
        try:
            config = _read_runtime(root)
        except ApiError:
            config = None
        protocol = config is not None and config[1].protocol is not None
        try:
            job = jobs.submit(
                "protocol_expand" if protocol else "slot_expand",
                lambda running: _run_expansion(root, slot_id, body, running, config),
                exclusive_key=f"expand:{slot_id}",
            )
        except JobConflict as exc:
            raise ApiError(
                "ERR_SLOT_EXPANSION_ACTIVE", "This slot already has an active expansion job.",
                status_code=409, details={"job_id": exc.job_id},
            ) from None
        return {"ok": True, "job": job}

    return router
