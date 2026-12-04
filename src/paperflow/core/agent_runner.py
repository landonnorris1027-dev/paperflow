"""Run a configured local Agent CLI for PaperFlow slot expansion.

E2 never talks to a hosted model API.  It executes one argv template from
``.paperflow/runtime.yaml`` with ``shell=False``, optionally feeds the prompt on
stdin or through a temporary file, captures stdout/stderr and the exit code, and
enforces a wall-clock timeout.  The caller validates any candidate text before
publishing it to the draft.
"""

from __future__ import annotations

import json
import os
import shutil
import signal
import subprocess
import sys
import tempfile
import threading
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager, suppress
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from uuid import uuid4

import yaml  # type: ignore[import-untyped]
from pydantic import ValidationError

from paperflow.core.db import PaperFlowError, resolve_workspace
from paperflow.core.models import (
    AgentOutputMode,
    AgentPermissionChoice,
    AgentPermissionPrompt,
    AgentPromptMode,
    AgentRuntimeConfig,
)

DEFAULT_RUNTIME_PATH = Path(".paperflow") / "runtime.yaml"
AgentPermissionHandler = Callable[[AgentPermissionPrompt, float], AgentPermissionChoice | None]
_KNOWN_PLACEHOLDERS = (
    "{workspace}",
    "{prompt_file}",
    "{output_file}",
    "{run_dir}",
    "{slot_id}",
)
_OUTPUT_TAIL = 4000


class AgentRunError(PaperFlowError):
    """A local Agent CLI invocation failed with a stable error code."""

    def __init__(
        self,
        code: str,
        message: str,
        hint: str = "",
        *,
        details: dict[str, object] | None = None,
        stdout: str = "",
        stderr: str = "",
    ) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.hint = hint
        self.details = details or {}
        self.stdout = stdout
        self.stderr = stderr

    def to_dict(self) -> dict[str, object]:
        payload: dict[str, object] = {
            "ok": False,
            "error_code": self.code,
            "message": self.message,
            "hint": self.hint,
        }
        if self.details:
            payload["details"] = self.details
        return payload


@dataclass(frozen=True)
class AgentRunResult:
    """Captured result of one local Agent CLI process."""

    command: tuple[str, ...]
    exit_code: int
    stdout: str
    stderr: str
    output_text: str
    duration_seconds: float
    run_dir: Path
    prompt_path: Path | None
    output_path: Path | None
    identity: dict[str, object] = field(default_factory=dict)

    def to_dict(self) -> dict[str, object]:
        return {
            "command": list(self.command),
            "exit_code": self.exit_code,
            "duration_seconds": round(self.duration_seconds, 3),
            "run_dir": str(self.run_dir),
            "prompt_path": str(self.prompt_path) if self.prompt_path else None,
            "output_path": str(self.output_path) if self.output_path else None,
            "stdout_tail": _tail(self.stdout),
            "stderr_tail": _tail(self.stderr),
            "output_chars": len(self.output_text),
            "output_preview": _tail(self.output_text),
            **self.identity,
        }


def load_runtime_config(
    workspace: str | Path | None,
    *,
    runtime_path: str | Path | None = None,
) -> tuple[Path, AgentRuntimeConfig]:
    """Load and validate ``.paperflow/runtime.yaml`` without executing anything."""

    root = resolve_workspace(workspace)
    try:
        path = _workspace_path(root, runtime_path or DEFAULT_RUNTIME_PATH)
    except AgentRunError:
        raise
    if not path.is_file():
        raise AgentRunError(
            "ERR_AGENT_CONFIG_MISSING",
            f"Agent runtime configuration not found: {path}",
            "Create .paperflow/runtime.yaml with a local command argv, prompt_mode, "
            "output_mode and timeout_seconds. See README for a Codex example.",
            details={"runtime_path": str(path)},
        )
    try:
        document = yaml.safe_load(path.read_text(encoding="utf-8"))
        config = AgentRuntimeConfig.model_validate(document)
    except (OSError, UnicodeDecodeError, yaml.YAMLError, ValidationError) as exc:
        raise AgentRunError(
            "ERR_AGENT_CONFIG_INVALID",
            f"Could not read Agent runtime configuration {path}: {exc}",
            "Fix .paperflow/runtime.yaml and retry.",
            details={"runtime_path": str(path)},
        ) from exc
    _validate_templates(config, path)
    return path, config


def run_agent(
    workspace: str | Path | None,
    prompt: str,
    *,
    runtime_path: str | Path | None = None,
    slot_id: str | None = None,
    template_values: dict[str, str] | None = None,
    runtime_config: tuple[Path, AgentRuntimeConfig] | None = None,
    cancellation: threading.Event | None = None,
    progress: Callable[[str], None] | None = None,
    permission: AgentPermissionHandler | None = None,
    working_dir_override: Path | None = None,
    stream_callback: Callable[[str, str], None] | None = None,
) -> AgentRunResult:
    """Execute the configured local CLI once and capture its complete result."""

    root = resolve_workspace(workspace)
    runtime_path_resolved, config = runtime_config or load_runtime_config(
        root, runtime_path=runtime_path
    )
    if config.protocol is not None:
        from paperflow.core.agent_protocol import run_protocol

        return run_protocol(
            root, slot_id, prompt, runtime_path_resolved, config,
            cancellation=cancellation, progress=progress, permission=permission,
            working_dir_override=working_dir_override,
        )
    run_dir = _new_run_dir(root)
    prompt_path = (
        run_dir / "prompt.md" if config.prompt_mode is AgentPromptMode.FILE else None
    )
    output_path = (
        run_dir / "last_message.txt" if config.output_mode is AgentOutputMode.FILE else None
    )
    if prompt_path is not None:
        _write_text(prompt_path, prompt)
    effective_ws = working_dir_override.resolve() if working_dir_override is not None else root
    values = {
        "workspace": str(effective_ws),
        "prompt_file": str(prompt_path) if prompt_path is not None else "",
        "output_file": str(output_path) if output_path is not None else "",
        "run_dir": str(run_dir),
        "slot_id": slot_id or "",
    }
    if template_values:
        values.update(template_values)
    command = tuple(
        token.replace("{workspace}", values["workspace"])
        .replace("{prompt_file}", values["prompt_file"])
        .replace("{output_file}", values["output_file"])
        .replace("{run_dir}", values["run_dir"])
        .replace("{slot_id}", values["slot_id"])
        for token in config.command
    )
    working_directory = (
        _working_directory(root, str(working_dir_override.relative_to(root)))
        if working_dir_override is not None
        else _working_directory(root, config.working_directory)
    )
    executable = _resolve_executable(command[0], root)
    argv = [str(executable), *command[1:]]
    environment = os.environ.copy()
    environment.update(config.env)
    environment.setdefault("PYTHONUTF8", "1")
    environment.setdefault("PYTHONIOENCODING", "utf-8")

    started = time.monotonic()
    try:
        completed = _execute_cli(
            argv,
            working_directory,
            environment,
            prompt if config.prompt_mode is AgentPromptMode.STDIN else None,
            timeout=config.timeout_seconds,
            cancellation=cancellation,
            stream_callback=stream_callback,
            manage_completed_tree=working_dir_override is not None,
        )
    except AgentRunError as exc:
        duration = time.monotonic() - started
        _record_run(
            run_dir,
            runtime_path=runtime_path_resolved,
            argv=argv,
            exit_code=None,
            duration=duration,
            timed_out=False,
            stdout=exc.stdout,
            stderr=exc.stderr,
            output_path=output_path,
            error_code=exc.code,
        )
        exc.details.setdefault("run_dir", str(run_dir))
        exc.details.setdefault("duration_seconds", round(duration, 3))
        raise
    except subprocess.TimeoutExpired as exc:
        duration = time.monotonic() - started
        stdout = _coerce_text(exc.stdout)
        stderr = _coerce_text(exc.stderr)
        _record_run(
            run_dir,
            runtime_path=runtime_path_resolved,
            argv=argv,
            exit_code=None,
            duration=duration,
            timed_out=True,
            stdout=stdout,
            stderr=stderr,
            output_path=output_path,
        )
        raise AgentRunError(
            "ERR_AGENT_TIMEOUT",
            f"Agent CLI timed out after {config.timeout_seconds} seconds.",
            "Increase timeout_seconds or retry with a faster local Agent command.",
            details={
                "exit_code": None,
                "duration_seconds": round(duration, 3),
                "timed_out": True,
                "timeout_seconds": config.timeout_seconds,
                "run_dir": str(run_dir),
                "stdout_tail": _tail(stdout),
                "stderr_tail": _tail(stderr),
            },
            stdout=stdout,
            stderr=stderr,
        ) from exc
    except OSError as exc:
        duration = time.monotonic() - started
        _record_run(
            run_dir,
            runtime_path=runtime_path_resolved,
            argv=argv,
            exit_code=None,
            duration=duration,
            timed_out=False,
            stdout="",
            stderr=str(exc),
            output_path=output_path,
        )
        raise AgentRunError(
            "ERR_AGENT_START",
            f"Could not start the Agent CLI: {exc}",
            "Check the command, working_directory and executable permissions.",
            details={"run_dir": str(run_dir), "duration_seconds": round(duration, 3)},
        ) from exc

    duration = time.monotonic() - started
    stdout = _coerce_text(completed.stdout)
    stderr = _coerce_text(completed.stderr)
    _record_run(
        run_dir,
        runtime_path=runtime_path_resolved,
        argv=argv,
        exit_code=completed.returncode,
        duration=duration,
        timed_out=False,
        stdout=stdout,
        stderr=stderr,
        output_path=output_path,
    )
    if completed.returncode != 0:
        raise AgentRunError(
            "ERR_AGENT_EXIT",
            f"Agent CLI exited with code {completed.returncode}.",
            "Inspect the captured stderr/stdout and fix the local CLI command.",
            details={
                "duration_seconds": round(duration, 3),
                "exit_code": completed.returncode,
                "run_dir": str(run_dir),
                "stdout_tail": _tail(stdout),
                "stderr_tail": _tail(stderr),
            },
            stdout=stdout,
            stderr=stderr,
        )

    if output_path is not None:
        if not output_path.is_file() or output_path.stat().st_size == 0:
            raise AgentRunError(
                "ERR_AGENT_OUTPUT_MISSING",
                f"Agent CLI exited 0 but did not write {output_path}.",
                "Check the output_mode setting and the CLI's output-file option.",
                details={
                    "duration_seconds": round(duration, 3),
                    "exit_code": completed.returncode,
                    "run_dir": str(run_dir),
                    "output_path": str(output_path),
                    "stdout_tail": _tail(stdout),
                    "stderr_tail": _tail(stderr),
                },
                stdout=stdout,
                stderr=stderr,
            )
        try:
            output_text = output_path.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError) as exc:
            raise AgentRunError(
                "ERR_AGENT_OUTPUT_INVALID",
                f"Could not read Agent output {output_path}: {exc}",
                "Write the final answer as UTF-8 text.",
                details={
                    "run_dir": str(run_dir), "exit_code": completed.returncode,
                    "duration_seconds": round(duration, 3), "output_path": str(output_path),
                },
                stdout=stdout,
                stderr=stderr,
            ) from exc
    else:
        output_text = stdout

    if len(output_text) > config.max_output_chars:
        raise AgentRunError(
            "ERR_AGENT_OUTPUT_TOO_LARGE",
            f"Agent output has {len(output_text)} characters; limit is "
            f"{config.max_output_chars}.",
            "Ask the Agent for a shorter slot body or raise max_output_chars.",
            details={
                "exit_code": completed.returncode,
                "duration_seconds": round(duration, 3),
                "output_chars": len(output_text),
                "max_output_chars": config.max_output_chars,
                "run_dir": str(run_dir),
            },
            stdout=stdout,
            stderr=stderr,
        )

    return AgentRunResult(
        command=tuple(argv),
        exit_code=completed.returncode,
        stdout=stdout,
        stderr=stderr,
        output_text=output_text,
        duration_seconds=duration,
        run_dir=run_dir,
        prompt_path=prompt_path,
        output_path=output_path,
    )


def _execute_cli(
    argv: list[str],
    cwd: Path,
    environment: dict[str, str],
    prompt: str | None,
    *,
    timeout: float,
    cancellation: threading.Event | None = None,
    stream_callback: Callable[[str, str], None] | None = None,
    manage_completed_tree: bool = False,
) -> subprocess.CompletedProcess[bytes]:
    # File-backed streams cannot be held open by a descendant's pipe handles.
    with (
        tempfile.TemporaryFile() as stdin,
        tempfile.TemporaryFile() as stdout,
        tempfile.TemporaryFile() as stderr,
    ):
        if prompt is not None:
            stdin.write(prompt.encode("utf-8"))
            stdin.seek(0)
        creationflags = subprocess.CREATE_NEW_PROCESS_GROUP if sys.platform == "win32" else 0
        if sys.platform == "win32" and manage_completed_tree:
            from paperflow.core.windows_job import CREATE_SUSPENDED

            creationflags |= CREATE_SUSPENDED
        with (
            subprocess.Popen(
                argv,
                shell=False,
                cwd=cwd,
                env=environment,
                stdin=stdin if prompt is not None else subprocess.DEVNULL,
                stdout=stdout,
                stderr=stderr,
                start_new_session=os.name != "nt",
                creationflags=creationflags,
            ) as process,
            _manage_process_tree(process, manage_completed_tree) as stop_tree,
        ):
            deadline = time.monotonic() + timeout
            out_pos = 0
            err_pos = 0
            out_buf = ""
            err_buf = ""

            def _drain(stream_obj: Any, pos: int, buf: str, name: str) -> tuple[int, str]:
                if stream_callback is None:
                    return pos, buf
                stream_obj.seek(pos)
                chunk = stream_obj.read()
                if not chunk:
                    return pos, buf
                pos += len(chunk)
                decoded = chunk.decode("utf-8", errors="replace")
                buf += decoded.replace("\r\n", "\n").replace("\r", "\n")
                while "\n" in buf:
                    line, buf = buf.split("\n", 1)
                    stream_callback(name, line)
                return pos, buf

            try:
                while True:
                    out_pos, out_buf = _drain(stdout, out_pos, out_buf, "stdout")
                    err_pos, err_buf = _drain(stderr, err_pos, err_buf, "stderr")
                    exit_code = process.poll()
                    if exit_code is not None:
                        break
                    if cancellation is not None and cancellation.is_set():
                        stop_tree()
                        with suppress(subprocess.TimeoutExpired):
                            process.wait(timeout=3)
                        stdout.seek(0)
                        stderr.seek(0)
                        raise AgentRunError(
                            "ERR_AGENT_CANCELLED",
                            "The Agent task was cancelled.",
                            "The subprocess tree has been terminated.",
                            stdout=_coerce_text(stdout.read()),
                            stderr=_coerce_text(stderr.read()),
                        )
                    if time.monotonic() >= deadline:
                        stop_tree()
                        with suppress(subprocess.TimeoutExpired):
                            process.wait(timeout=3)
                        stdout.seek(0)
                        stderr.seek(0)
                        raise subprocess.TimeoutExpired(
                            argv, timeout, output=stdout.read(), stderr=stderr.read()
                        )
                    time.sleep(0.05)
                out_pos, out_buf = _drain(stdout, out_pos, out_buf, "stdout")
                err_pos, err_buf = _drain(stderr, err_pos, err_buf, "stderr")
                if stream_callback is not None:
                    if out_buf:
                        stream_callback("stdout", out_buf)
                    if err_buf:
                        stream_callback("stderr", err_buf)
            except BaseException:
                if process.poll() is None:
                    stop_tree()
                    with suppress(subprocess.TimeoutExpired):
                        process.wait(timeout=3)
                raise
        stdout.seek(0)
        stderr.seek(0)
        return subprocess.CompletedProcess(argv, exit_code, stdout.read(), stderr.read())


@contextmanager
def _manage_process_tree(
    process: subprocess.Popen[bytes], manage_after_exit: bool,
) -> Iterator[Callable[[], None]]:
    if sys.platform == "win32" and manage_after_exit:
        from paperflow.core.windows_job import manage_suspended_process

        try:
            with manage_suspended_process(process.pid) as terminate:
                yield terminate
        except BaseException:
            if process.poll() is None:
                process.kill()
            raise
    else:
        try:
            yield lambda: _stop_process_tree(process)
        finally:
            if sys.platform != "win32" and manage_after_exit:
                _stop_process_tree(process)


def _stop_process_tree(process: subprocess.Popen[bytes]) -> None:
    if sys.platform == "win32":
        taskkill = shutil.which("taskkill.exe")
        if taskkill is not None:
            with suppress(OSError, subprocess.TimeoutExpired):
                subprocess.run(
                    [taskkill, "/T", "/F", "/PID", str(process.pid)],
                    shell=False,
                    stdin=subprocess.DEVNULL,
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    timeout=3,
                )
    else:
        with suppress(ProcessLookupError):
            os.killpg(process.pid, signal.SIGKILL)
    if process.poll() is None:
        process.kill()


def _validate_templates(config: AgentRuntimeConfig, path: Path) -> None:
    if config.protocol is not None:
        return
    tokens = config.command
    if config.prompt_mode is AgentPromptMode.FILE and not any(
        "{prompt_file}" in token for token in tokens
    ):
        raise AgentRunError(
            "ERR_AGENT_CONFIG_INVALID",
            "prompt_mode=file requires a {prompt_file} placeholder in command.",
            "Add {prompt_file} to the argv template or switch prompt_mode to stdin.",
            details={"runtime_path": str(path)},
        )
    if config.output_mode is AgentOutputMode.FILE and not any(
        "{output_file}" in token for token in tokens
    ):
        raise AgentRunError(
            "ERR_AGENT_CONFIG_INVALID",
            "output_mode=file requires an {output_file} placeholder in command.",
            "Add {output_file} to the argv template or switch output_mode to stdout.",
            details={"runtime_path": str(path)},
        )
    for token in tokens:
        residual = token
        for placeholder in _KNOWN_PLACEHOLDERS:
            residual = residual.replace(placeholder, "")
        if "{" in residual or "}" in residual:
            raise AgentRunError(
                "ERR_AGENT_CONFIG_INVALID",
                f"Unknown command placeholder in token {token!r}.",
                "Use only {workspace}, {prompt_file}, {output_file}, {run_dir} "
                "or {slot_id}.",
                details={"runtime_path": str(path)},
            )


def _new_run_dir(root: Path) -> Path:
    stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%S")
    run_dir = root / ".paperflow" / "cache" / "agent" / f"{stamp}-{uuid4().hex[:8]}"
    try:
        run_dir.mkdir(parents=True, exist_ok=False)
    except OSError as exc:
        raise AgentRunError(
            "ERR_AGENT_RUN_DIR",
            f"Could not create Agent run directory {run_dir}: {exc}",
            "Check workspace permissions and retry.",
            details={"run_dir": str(run_dir)},
        ) from exc
    return run_dir


def _working_directory(root: Path, value: str) -> Path:
    try:
        target = (root / Path(value).expanduser()).resolve()
        target.relative_to(root)
    except (OSError, ValueError, RuntimeError) as exc:
        raise AgentRunError(
            "ERR_AGENT_WORKDIR",
            f"working_directory must stay inside the workspace: {value}",
            "Use a relative path such as . or draft_md.",
        ) from exc
    if not target.is_dir():
        raise AgentRunError(
            "ERR_AGENT_WORKDIR",
            f"working_directory does not exist: {target}",
            "Create the directory or use working_directory: .",
            details={"working_directory": str(target)},
        )
    return target


def _resolve_executable(token: str, root: Path) -> Path:
    candidate = Path(token).expanduser()
    if candidate.is_absolute():
        if candidate.is_file():
            return candidate
    elif len(candidate.parts) > 1:
        local = (root / candidate).resolve()
        if local.is_file():
            return local
    elif candidate.is_file():
        return candidate.resolve()
    found = shutil.which(token)
    if found is not None:
        return Path(found)
    raise AgentRunError(
        "ERR_AGENT_MISSING",
        f"Agent CLI executable was not found: {token}",
        "Install the local Agent CLI, log in once, or set an absolute command path "
        "in .paperflow/runtime.yaml.",
    )


def _workspace_path(root: Path, value: str | Path) -> Path:
    try:
        target = (root / Path(value).expanduser()).resolve()
        target.relative_to(root)
    except (OSError, ValueError, RuntimeError) as exc:
        raise AgentRunError(
            "ERR_AGENT_CONFIG_INVALID",
            f"Runtime configuration path must stay inside the workspace: {value}",
            "Use .paperflow/runtime.yaml.",
        ) from exc
    return target


def _record_run(
    run_dir: Path,
    *,
    runtime_path: Path,
    argv: list[str],
    exit_code: int | None,
    duration: float,
    timed_out: bool,
    stdout: str,
    stderr: str,
    output_path: Path | None,
    identity: dict[str, object] | None = None,
    error_code: str | None = None,
) -> None:
    _write_text(run_dir / "stdout.txt", stdout)
    _write_text(run_dir / "stderr.txt", stderr)
    metadata: dict[str, object] = {
        "runtime_path": str(runtime_path),
        "command": argv,
        "exit_code": exit_code,
        "duration_seconds": round(duration, 3),
        "timed_out": timed_out,
        "stdout_path": "stdout.txt",
        "stderr_path": "stderr.txt",
        "output_path": str(output_path) if output_path is not None else None,
    }
    if identity is not None:
        metadata["agent_identity"] = identity
    if error_code is not None:
        metadata["error_code"] = error_code
    _write_text(
        run_dir / "run.json",
        json.dumps(metadata, ensure_ascii=False, indent=2) + "\n",
    )


def _write_text(path: Path, content: str) -> None:
    try:
        path.write_text(content, encoding="utf-8", newline="\n")
    except OSError as exc:
        raise AgentRunError(
            "ERR_AGENT_RUN_DIR",
            f"Could not write Agent run artifact {path}: {exc}",
            "Check workspace permissions and retry.",
            details={"path": str(path)},
        ) from exc


def _coerce_text(value: object) -> str:
    if value is None:
        return ""
    if isinstance(value, bytes):
        return value.decode("utf-8", errors="replace").replace("\r\n", "\n").replace("\r", "\n")
    return str(value)


def _tail(text: str, limit: int = _OUTPUT_TAIL) -> str:
    return text if len(text) <= limit else text[-limit:]


__all__ = [
    "DEFAULT_RUNTIME_PATH",
    "AgentRunError",
    "AgentRunResult",
    "load_runtime_config",
    "run_agent",
]
