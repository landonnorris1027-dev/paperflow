"""Safe Web views of E2 Agent runs in the bound workspace."""

from __future__ import annotations

import json
import os
import re
from collections.abc import Callable
from pathlib import Path

from fastapi import APIRouter, Request
from pydantic import BaseModel, ConfigDict, StrictBool

from paperflow.api.binding import WorkspaceBinding
from paperflow.api.errors import ApiError
from paperflow.api.jobs import JobConflict, JobManager
from paperflow.core.agent_runner import AgentRunError, AgentRunResult, load_runtime_config
from paperflow.core.models import AgentRuntimeConfig
from paperflow.engines.expand import ExpansionError, expand_slot
from paperflow.engines.outline import DEFAULT_OUTLINE_PATH, OutlineError, load_outline

_CREDENTIAL_LINE = re.compile(
    r"(?im)^.*(?:authorization\s*[:=]|bearer\s+|"
    r"(?:api[-_ ]?key|access[-_ ]?token|password|credential|secret)\s*[\x22']?\s*[:=]).*$"
)
_TOKEN = re.compile(r"\b(?:sk-[A-Za-z0-9_-]{12,}|gh[pousr]_[A-Za-z0-9]{20,})\b")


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
    return {
        "run_dir": path,
        "exit_code": exit_code,
        "duration_seconds": duration,
        "timed_out": timed_out,
        "stdout_tail": redact(run.stdout)[-4000:],
        "stderr_tail": redact(run.stderr)[-4000:],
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
    root: Path, slot_id: str, body: ExpandRequest,
) -> dict[str, object]:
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
    try:
        redact = _output_filter(config[1])
        result = expand_slot(root, slot_id, dry_run=body.dry_run, runtime_config=config)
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
    return {
        "slot_id": slot_id, "dry_run": result.dry_run, "published": result.published,
        "candidate_path": _local_run_dir(root, result.candidate_path),
        "candidate_body": redact(result.after.body),
        "before_content_hash": result.before_content_hash,
        "after_content_hash": result.after_content_hash,
        "validation": {
            "status": "passed", "count": result.after.count, "unit": result.after.unit,
            "budget": result.after.budget,
            "citations": [redact(key) for key in result.after.citations],
        },
        "agent": _agent_report(root, redact, result.run),
    }


def agent_router(binding: WorkspaceBinding, jobs: JobManager) -> APIRouter:
    router = APIRouter(prefix="/api", tags=["agent"])
    root = binding.workspace

    @router.get("/agent/runtime")
    def runtime() -> dict[str, object]:
        _, config = _read_runtime(root)
        return {
            "ok": True, "version": config.version, "timeout_seconds": config.timeout_seconds,
            "prompt_mode": config.prompt_mode.value, "output_mode": config.output_mode.value,
            "delivery_mode": config.delivery_mode.value,
            "output_format": config.output_format.value,
        }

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
            job = jobs.submit(
                "slot_expand", lambda _: _run_expansion(root, slot_id, body),
                exclusive_key=f"expand:{slot_id}",
            )
        except JobConflict as exc:
            raise ApiError(
                "ERR_SLOT_EXPANSION_ACTIVE", "This slot already has an active expansion job.",
                status_code=409, details={"job_id": exc.job_id},
            ) from None
        return {"ok": True, "job": job}

    return router
