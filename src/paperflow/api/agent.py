"""Safe Web views of E2 Agent runs in the bound workspace."""

from __future__ import annotations

import json
import os
import re
import tempfile
from collections.abc import Callable
from pathlib import Path
from threading import Lock

import yaml  # type: ignore[import-untyped]
from fastapi import APIRouter, Request
from pydantic import BaseModel, ConfigDict, StrictBool

from paperflow.api.binding import WorkspaceBinding
from paperflow.api.errors import ApiError
from paperflow.api.jobs import Job, JobConflict, JobManager
from paperflow.core.agent_protocol import probe_protocol
from paperflow.core.agent_runner import AgentRunError, AgentRunResult, load_runtime_config
from paperflow.core.models import (
    AgentPermissionChoice,
    AgentPermissionPrompt,
    AgentPermissionReply,
    AgentRuntimeConfig,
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


def agent_router(
    binding: WorkspaceBinding, jobs: JobManager, *, desktop_mode: bool = False,
) -> APIRouter:
    router = APIRouter(prefix="/api", tags=["agent"])
    root = binding.workspace
    approval_lock = Lock()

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

    if desktop_mode:
        runtime_path = root / ".paperflow" / "runtime.yaml"

        @router.get("/agent/options")
        def options() -> dict[str, object]:
            protocol = _read_runtime(root)[1].protocol if runtime_path.is_file() else None
            return {
                "ok": True, "agents": [agent.value for agent in ProtocolAgent],
                "selection": protocol.model_dump(mode="json") if protocol else None,
            }

        @router.post("/agent/probe")
        def probe(config: ProtocolAgentConfig) -> dict[str, object]:
            try:
                return {"ok": True, **probe_protocol(config)}
            except AgentRunError as exc:
                raise ApiError(exc.code, str(exc), exc.hint, status_code=422) from None

        @router.put("/agent/options")
        def select(config: ProtocolAgentConfig) -> dict[str, object]:
            if runtime_path.resolve() != runtime_path:
                raise ApiError("ERR_AGENT_CONFIG_INVALID", "The runtime path is redirected.")
            try:
                available = probe_protocol(config)
            except AgentRunError as exc:
                raise ApiError(exc.code, str(exc), exc.hint, status_code=422) from None
            models = available["models"]
            if config.model and isinstance(models, list) and config.model not in models:
                raise ApiError(
                    "ERR_AGENT_MODEL", "Model unavailable in this Agent.", status_code=422,
                )
            existing = _read_runtime(root)[1] if runtime_path.is_file() else None
            values = existing.model_dump(mode="json") if existing else {}
            values["protocol"] = config.model_dump(mode="json")
            updated = AgentRuntimeConfig.model_validate(values)
            document = yaml.safe_dump(updated.model_dump(mode="json"), allow_unicode=True)
            temp_path: Path | None = None
            try:
                with tempfile.NamedTemporaryFile(
                    mode="w", encoding="utf-8", dir=runtime_path.parent, delete=False,
                ) as handle:
                    temp_path = Path(handle.name)
                    handle.write(document)
                temp_path.replace(runtime_path)
            finally:
                if temp_path is not None:
                    temp_path.unlink(missing_ok=True)
            return {"ok": True, "selection": config.model_dump(mode="json")}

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
