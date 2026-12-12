"""Run local Agent CLIs or user-selected OpenAI-compatible HTTP endpoints.

PaperFlow defaults to local Agent CLIs (``codex``, ``claude_code``, ``cursor``,
``opencode``, ``antigravity``) executed with ``shell=False`` and Windows Job
Object / POSIX process-group isolation.  Users may also opt into an
``OpenAICompatibleApiRunner`` using lightweight ``httpx`` HTTP calls without
requiring any vendor SDK packages or API keys for CLI runners.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import signal
import subprocess
import sys
import tempfile
import threading
import time
from abc import ABC, abstractmethod
from collections.abc import Callable, Iterator, Sequence
from contextlib import contextmanager, suppress
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Literal
from uuid import uuid4

import httpx
import yaml  # type: ignore[import-untyped]
from pydantic import ValidationError

from paperflow.core.credentials import CredentialError, publish_runtime, resolve_key
from paperflow.core.db import PaperFlowError, resolve_workspace
from paperflow.core.models import (
    AgentOutputMode,
    AgentPermissionChoice,
    AgentPermissionPrompt,
    AgentPromptMode,
    AgentRunnerKind,
    AgentRuntimeConfig,
    OpenAICompatibleConfig,
    ProtocolAgent,
    ProtocolAgentConfig,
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
    """A local Agent CLI or API invocation failed with a stable error code."""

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
    """Captured result of one local Agent CLI or HTTP runner invocation."""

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


@dataclass(frozen=True)
class RunnerProbeInfo:
    """Availability and model probe summary for one runner adapter."""

    runner: AgentRunnerKind
    label: str
    kind: Literal["cli", "api"]
    available: bool
    executable: str | None = None
    version: str | None = None
    default_model: str | None = None
    models: tuple[str, ...] = ()
    requires_api_key: bool = False
    detail: str = ""
    error_code: str | None = None


def infer_command_runner(command: Sequence[str]) -> AgentRunnerKind:
    """Infer the runner kind represented by a custom ``runtime.yaml`` command."""

    if not command:
        return AgentRunnerKind.CODEX
    exe = Path(command[0]).stem.lower()
    if "claude" in exe:
        return AgentRunnerKind.CLAUDE_CODE
    if "cursor" in exe or exe == "agent":
        return AgentRunnerKind.CURSOR
    if "opencode" in exe:
        return AgentRunnerKind.OPENCODE
    if "agy" in exe or "antigravity" in exe:
        return AgentRunnerKind.ANTIGRAVITY
    return AgentRunnerKind.CODEX


def _cursor_identity(exe: Path, workspace: Path) -> tuple[bool, str, str]:
    """Recognize the print-mode agent, never an editor or a compatibility mention."""
    def read(flag: str) -> str:
        try:
            result = subprocess.run(
                [str(exe), flag], cwd=workspace, shell=False, stdin=subprocess.DEVNULL,
                capture_output=True, encoding="utf-8", errors="replace", timeout=5,
            )
        except (OSError, subprocess.TimeoutExpired):
            return ""
        return (result.stdout or result.stderr).strip() if result.returncode == 0 else ""

    version = (read("--version").splitlines() or [""])[0][:120]
    if re.match(r"(?i)^grok\b", version):
        return False, version, "Grok Build"
    branded = re.fullmatch(r"(?i)cursor[- ]agent(?: cli)? v?\d[\w.+-]*", version)
    if branded or re.fullmatch(r"v?\d[\w.+-]*", version):
        help_text = read("--help")
        product = re.search(r"(?im)^(?:usage:\s*)?cursor[- ]agent\b", help_text)
        print_mode = re.search(r"(?m)^\s*-p(?:,\s*--print)?(?:\s|$)", help_text)
        foreign = re.search(r"(?im)^(?:usage:\s*)?(?:grok|code|cursor\.exe)\b", help_text)
        if (branded or product) and print_mode and not foreign:
            return True, version, "Cursor Agent"
    return False, version, "Unrecognized CLI or editor"


def _resolve_configured_or_path_exe(
    candidates: Sequence[str],
    workspace: Path,
    *,
    explicit: str | None = None,
    candidate_validator: Callable[[str, Path, Path], bool] | None = None,
) -> Path | None:
    if explicit:
        candidate = Path(explicit).expanduser()
        if candidate.is_file():
            return candidate.resolve()
        found = shutil.which(explicit)
        if found:
            return Path(found)
        return None
    for token in candidates:
        try:
            exe = _resolve_executable(token, workspace)
        except AgentRunError:
            continue
        if candidate_validator is not None and not candidate_validator(token, exe, workspace):
            continue
        return exe
    return None


def _probe_cli_binary(
    runner: AgentRunnerKind,
    label: str,
    candidates: Sequence[str],
    workspace: Path,
    *,
    explicit: str | None = None,
    default_model: str | None = None,
    candidate_validator: Callable[[str, Path, Path], bool] | None = None,
) -> RunnerProbeInfo:
    exe = _resolve_configured_or_path_exe(
        candidates,
        workspace,
        explicit=explicit,
        candidate_validator=candidate_validator,
    )
    if exe is None:
        return RunnerProbeInfo(
            runner=runner,
            label=label,
            kind="cli",
            available=False,
            executable=None,
            default_model=default_model,
            models=(default_model,) if default_model else (),
            requires_api_key=False,
            detail=f"{candidates[0]} executable was not found on PATH.",
            error_code="ERR_TASK_RUNNER_UNAVAILABLE",
        )

    last_detail = ""
    for flag in ("--version", "--help"):
        try:
            proc = subprocess.run(
                [str(exe), flag],
                shell=False,
                cwd=workspace,
                stdin=subprocess.DEVNULL,
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=5.0,
                check=False,
            )
        except subprocess.TimeoutExpired:
            last_detail = f"{exe.name} {flag} timed out."
            continue
        except OSError as exc:
            return RunnerProbeInfo(
                runner=runner,
                label=label,
                kind="cli",
                available=False,
                executable=str(exe),
                default_model=default_model,
                models=(default_model,) if default_model else (),
                requires_api_key=False,
                detail=f"Could not start {exe.name}: {exc}",
                error_code="ERR_TASK_RUNNER_UNAVAILABLE",
            )
        if proc.returncode == 0:
            raw_ver = (proc.stdout or proc.stderr or "").strip().splitlines()
            ver = raw_ver[0].strip()[:120] if raw_ver else None
            return RunnerProbeInfo(
                runner=runner,
                label=label,
                kind="cli",
                available=True,
                executable=str(exe),
                version=ver,
                default_model=default_model,
                models=(default_model,) if default_model else (),
                requires_api_key=False,
                detail=ver or f"{exe.name} CLI available.",
            )
        err_text = (proc.stderr or proc.stdout or "").strip()
        last_detail = f"{exe.name} {flag} exited with {proc.returncode}: {err_text[:160]}"

    return RunnerProbeInfo(
        runner=runner,
        label=label,
        kind="cli",
        available=False,
        executable=str(exe),
        default_model=default_model,
        models=(default_model,) if default_model else (),
        requires_api_key=False,
        detail=last_detail or f"{exe.name} probe failed.",
        error_code="ERR_TASK_RUNNER_UNAVAILABLE",
    )


class BaseAgentRunner(ABC):
    """Common interface for PaperFlow local CLI and HTTP model runners."""

    runner_kind: AgentRunnerKind
    label: str
    transport_kind: Literal["cli", "api"]

    @abstractmethod
    def probe(
        self,
        workspace: Path,
        config: AgentRuntimeConfig | None = None,
        *,
        model: str | None = None,
        executable: str | None = None,
        openai_compat: OpenAICompatibleConfig | None = None,
        live_protocol: bool = False,
    ) -> RunnerProbeInfo:
        """Check availability and enumerate models honestly."""

    @abstractmethod
    def run(
        self,
        workspace: Path,
        prompt: str,
        *,
        runtime_path: Path,
        config: AgentRuntimeConfig,
        slot_id: str | None = None,
        template_values: dict[str, str] | None = None,
        model: str | None = None,
        cancellation: threading.Event | None = None,
        progress: Callable[[str], None] | None = None,
        permission: AgentPermissionHandler | None = None,
        working_dir_override: Path | None = None,
        stream_callback: Callable[[str, str], None] | None = None,
        token_callback: Callable[[str], None] | None = None,
        read_only: bool = False,
    ) -> AgentRunResult:
        """Execute one prompt against this runner and return captured artifacts."""


class _CliTemplateRunner(BaseAgentRunner):
    """Shared execution helper for local CLI runner adapters."""

    transport_kind: Literal["cli", "api"] = "cli"
    candidates: tuple[str, ...] = ()

    def _validate_candidate(self, token: str, exe: Path, workspace: Path) -> bool:
        del token, exe, workspace
        return True

    def _custom_command_matches(self, config: AgentRuntimeConfig) -> bool:
        return bool(config.command) and infer_command_runner(config.command) is self.runner_kind

    def _build_default_argv(
        self, executable: Path, model: str | None, *, read_only: bool = False
    ) -> list[str]:
        raise NotImplementedError

    def _configured_model(self, config: AgentRuntimeConfig | None, model: str | None) -> str | None:
        if model:
            return model
        if config is None:
            return None
        mapped = config.runner_models.get(self.runner_kind.value)
        if mapped:
            return mapped
        if config.default_runner is self.runner_kind and config.default_model:
            return config.default_model
        if config.protocol and config.protocol.agent.value == self.runner_kind.value:
            return config.protocol.model
        return None

    def _run_command_argv(
        self,
        workspace: Path,
        prompt: str,
        *,
        runtime_path: Path,
        config: AgentRuntimeConfig,
        argv_template: Sequence[str],
        prompt_mode: AgentPromptMode,
        output_mode: AgentOutputMode,
        slot_id: str | None,
        template_values: dict[str, str] | None,
        cancellation: threading.Event | None,
        working_dir_override: Path | None,
        stream_callback: Callable[[str, str], None] | None,
        identity: dict[str, object],
    ) -> AgentRunResult:
        run_dir = _new_run_dir(workspace)
        prompt_path = (
            run_dir / "prompt.md" if prompt_mode is AgentPromptMode.FILE else None
        )
        output_path = (
            run_dir / "last_message.txt" if output_mode is AgentOutputMode.FILE else None
        )
        if prompt_path is not None:
            _write_text(prompt_path, prompt)
        effective_ws = (
            working_dir_override.resolve() if working_dir_override is not None else workspace
        )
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
            for token in argv_template
        )
        working_directory = (
            _working_directory(workspace, str(working_dir_override.relative_to(workspace)))
            if working_dir_override is not None
            else _working_directory(workspace, config.working_directory)
        )
        executable = _resolve_executable(command[0], workspace)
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
                prompt if prompt_mode is AgentPromptMode.STDIN else None,
                timeout=config.timeout_seconds,
                cancellation=cancellation,
                stream_callback=stream_callback,
                manage_completed_tree=(
                    working_dir_override is not None or cancellation is not None
                ),
            )
        except AgentRunError as exc:
            duration = time.monotonic() - started
            _record_run(
                run_dir,
                runtime_path=runtime_path,
                argv=argv,
                exit_code=None,
                duration=duration,
                timed_out=False,
                stdout=exc.stdout,
                stderr=exc.stderr,
                output_path=output_path,
                identity=identity,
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
                runtime_path=runtime_path,
                argv=argv,
                exit_code=None,
                duration=duration,
                timed_out=True,
                stdout=stdout,
                stderr=stderr,
                output_path=output_path,
                identity=identity,
                error_code="ERR_AGENT_TIMEOUT",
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
                runtime_path=runtime_path,
                argv=argv,
                exit_code=None,
                duration=duration,
                timed_out=False,
                stdout="",
                stderr=str(exc),
                output_path=output_path,
                identity=identity,
                error_code="ERR_AGENT_START",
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
            runtime_path=runtime_path,
            argv=argv,
            exit_code=completed.returncode,
            duration=duration,
            timed_out=False,
            stdout=stdout,
            stderr=stderr,
            output_path=output_path,
            identity=identity,
            error_code="ERR_AGENT_EXIT" if completed.returncode != 0 else None,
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
                        "run_dir": str(run_dir),
                        "exit_code": completed.returncode,
                        "duration_seconds": round(duration, 3),
                        "output_path": str(output_path),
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
            identity=identity,
        )

    def probe(
        self,
        workspace: Path,
        config: AgentRuntimeConfig | None = None,
        *,
        model: str | None = None,
        executable: str | None = None,
        openai_compat: OpenAICompatibleConfig | None = None,
        live_protocol: bool = False,
    ) -> RunnerProbeInfo:
        del openai_compat, live_protocol
        chosen_model = self._configured_model(config, model)
        explicit_exe = executable
        if explicit_exe is None and config is not None and self._custom_command_matches(config):
            explicit_exe = config.command[0]
        return _probe_cli_binary(
            self.runner_kind,
            self.label,
            self.candidates,
            workspace,
            explicit=explicit_exe,
            default_model=chosen_model,
            candidate_validator=self._validate_candidate,
        )

    def run(
        self,
        workspace: Path,
        prompt: str,
        *,
        runtime_path: Path,
        config: AgentRuntimeConfig,
        slot_id: str | None = None,
        template_values: dict[str, str] | None = None,
        model: str | None = None,
        cancellation: threading.Event | None = None,
        progress: Callable[[str], None] | None = None,
        permission: AgentPermissionHandler | None = None,
        working_dir_override: Path | None = None,
        stream_callback: Callable[[str, str], None] | None = None,
        token_callback: Callable[[str], None] | None = None,
        read_only: bool = False,
    ) -> AgentRunResult:
        del progress, permission, token_callback
        chosen_model = self._configured_model(config, model)
        identity: dict[str, object] = {
            "agent": self.runner_kind.value,
            "model": chosen_model,
            "read_only": read_only,
        }
        pinned: str | None = None
        if self.runner_kind == AgentRunnerKind.CURSOR:
            checked = self.probe(workspace, config, model=model)
            if not checked.available or not checked.executable:
                raise AgentRunError("ERR_TASK_RUNNER_UNAVAILABLE", checked.detail)
            pinned = checked.executable
            identity["executable"] = pinned
            identity["version"] = checked.version
        if self._custom_command_matches(config) and not (pinned and config.cursor_executable):
            if read_only:
                raise AgentRunError(
                    "ERR_AGENT_CONFIG_INVALID",
                    "自定义命令无法确认启用了只读沙箱。",
                    "请使用内置运行方式执行只读核验。",
                )
            return self._run_command_argv(
                workspace,
                prompt,
                runtime_path=runtime_path,
                config=config,
                argv_template=[pinned, *config.command[1:]] if pinned else config.command,
                prompt_mode=config.prompt_mode,
                output_mode=config.output_mode,
                slot_id=slot_id,
                template_values=template_values,
                cancellation=cancellation,
                working_dir_override=working_dir_override,
                stream_callback=stream_callback,
                identity=identity,
            )

        exe = Path(pinned) if pinned else _resolve_configured_or_path_exe(
            self.candidates,
            workspace,
            candidate_validator=self._validate_candidate,
        )
        if exe is None:
            raise AgentRunError(
                "ERR_TASK_RUNNER_UNAVAILABLE",
                f"{self.label} executable was not found on PATH.",
                f"Install {self.candidates[0]} locally or select another available runner.",
                details={"runner": self.runner_kind.value},
            )
        argv = self._build_default_argv(exe, chosen_model, read_only=read_only)
        return self._run_command_argv(
            workspace,
            prompt,
            runtime_path=runtime_path,
            config=config,
            argv_template=argv,
            prompt_mode=AgentPromptMode.STDIN,
            output_mode=AgentOutputMode.STDOUT,
            slot_id=slot_id,
            template_values=template_values,
            cancellation=cancellation,
            working_dir_override=working_dir_override,
            stream_callback=stream_callback,
            identity=identity,
        )


class CodexCliRunner(_CliTemplateRunner):
    """Adapter for local Codex CLI (``codex app-server`` or ``codex exec``)."""

    runner_kind = AgentRunnerKind.CODEX
    label = "Codex CLI"
    candidates = ("codex",)

    def _build_default_argv(
        self, executable: Path, model: str | None, *, read_only: bool = False
    ) -> list[str]:
        argv = [str(executable), "exec", "--skip-git-repo-check"]
        if read_only:
            argv.extend(["--sandbox", "read-only"])
        if model:
            argv.extend(["--model", model])
        argv.append("-")
        return argv

    def probe(
        self,
        workspace: Path,
        config: AgentRuntimeConfig | None = None,
        *,
        model: str | None = None,
        executable: str | None = None,
        openai_compat: OpenAICompatibleConfig | None = None,
        live_protocol: bool = False,
    ) -> RunnerProbeInfo:
        del openai_compat
        chosen_model = self._configured_model(config, model)
        proto_cfg: ProtocolAgentConfig | None = None
        if config is not None and config.protocol is not None and (
            config.protocol.agent is ProtocolAgent.CODEX
        ):
            proto_cfg = config.protocol
        if live_protocol and (proto_cfg is not None or executable is not None):
            from paperflow.core.agent_protocol import probe_protocol

            cfg = proto_cfg or ProtocolAgentConfig(
                agent=ProtocolAgent.CODEX, model=chosen_model, executable=executable
            )
            if executable is not None:
                cfg = cfg.model_copy(update={"executable": executable})
            try:
                info = probe_protocol(cfg)
                raw_models = info.get("models")
                models = (
                    tuple(str(m) for m in raw_models)
                    if isinstance(raw_models, list)
                    else ()
                )
                raw_default = info.get("default_model")
                return RunnerProbeInfo(
                    runner=self.runner_kind,
                    label=self.label,
                    kind="cli",
                    available=True,
                    executable=cfg.executable or shutil.which("codex"),
                    default_model=(
                        str(raw_default) if isinstance(raw_default, str) else chosen_model
                    ),
                    models=models,
                    requires_api_key=False,
                    detail=f"Codex protocol ready ({len(models)} models).",
                )
            except AgentRunError as exc:
                return RunnerProbeInfo(
                    runner=self.runner_kind,
                    label=self.label,
                    kind="cli",
                    available=False,
                    executable=cfg.executable,
                    default_model=chosen_model,
                    models=(),
                    requires_api_key=False,
                    detail=str(exc),
                    error_code=exc.code,
                )
        return super().probe(
            workspace,
            config,
            model=model,
            executable=executable,
        )

    def run(
        self,
        workspace: Path,
        prompt: str,
        *,
        runtime_path: Path,
        config: AgentRuntimeConfig,
        slot_id: str | None = None,
        template_values: dict[str, str] | None = None,
        model: str | None = None,
        cancellation: threading.Event | None = None,
        progress: Callable[[str], None] | None = None,
        permission: AgentPermissionHandler | None = None,
        working_dir_override: Path | None = None,
        stream_callback: Callable[[str, str], None] | None = None,
        token_callback: Callable[[str], None] | None = None,
        read_only: bool = False,
    ) -> AgentRunResult:
        if config.protocol is not None and config.protocol.agent is ProtocolAgent.CODEX:
            from paperflow.core.agent_protocol import run_protocol

            return run_protocol(
                workspace,
                slot_id,
                prompt,
                runtime_path,
                config,
                cancellation=cancellation,
                progress=progress,
                permission=permission,
                working_dir_override=working_dir_override,
                model_override=model,
            )
        return super().run(
            workspace,
            prompt,
            runtime_path=runtime_path,
            config=config,
            slot_id=slot_id,
            template_values=template_values,
            model=model,
            cancellation=cancellation,
            progress=progress,
            permission=permission,
            working_dir_override=working_dir_override,
            stream_callback=stream_callback,
            token_callback=token_callback,
            read_only=read_only,
        )


class ClaudeCodeCliRunner(_CliTemplateRunner):
    """Adapter for local Claude Code CLI (``claude -p``)."""

    runner_kind = AgentRunnerKind.CLAUDE_CODE
    label = "Claude Code CLI"
    candidates = ("claude",)

    def _build_default_argv(
        self, executable: Path, model: str | None, *, read_only: bool = False
    ) -> list[str]:
        argv = [str(executable), "-p", "--output-format", "text"]
        if read_only:
            argv.extend(["--permission-mode", "plan"])
        if model:
            argv.extend(["--model", model])
        return argv


class CursorCliRunner(_CliTemplateRunner):
    """Adapter for local Cursor CLI (``cursor-agent`` / ``agent`` / ``cursor``)."""

    runner_kind = AgentRunnerKind.CURSOR
    label = "Cursor CLI"
    candidates = ("cursor-agent", "agent", "cursor")

    def probe(
        self,
        workspace: Path,
        config: AgentRuntimeConfig | None = None,
        *,
        model: str | None = None,
        executable: str | None = None,
        openai_compat: OpenAICompatibleConfig | None = None,
        live_protocol: bool = False,
    ) -> RunnerProbeInfo:
        explicit = executable
        if not explicit and config:
            explicit = config.cursor_executable
            if not explicit and self._custom_command_matches(config):
                explicit = config.command[0]
        rejected: list[str] = []
        seen: set[Path] = set()
        chosen = self._configured_model(config, model)
        for token in ([explicit] if explicit else self.candidates):
            for directory in os.get_exec_path():
                if not directory:
                    continue
                found = shutil.which(token, path=directory)
                if not found:
                    continue
                exe = Path(found).resolve()
                if exe in seen:
                    continue
                seen.add(exe)
                ok, version, product = _cursor_identity(exe, workspace)
                if ok:
                    return RunnerProbeInfo(
                        runner=self.runner_kind, label=self.label, kind="cli", available=True,
                        executable=str(exe), version=version, default_model=chosen,
                        models=(chosen,) if chosen else (), detail=f"{product} · {version}",
                    )
                rejected.append(f"{product} ({version or 'unknown version'}) · {exe}")
                if explicit:
                    break
        return RunnerProbeInfo(
            runner=self.runner_kind, label=self.label, kind="cli", available=False,
            detail="Cursor Agent unavailable. " + " | ".join(rejected),
            error_code="ERR_TASK_RUNNER_UNAVAILABLE",
        )

    def _build_default_argv(
        self, executable: Path, model: str | None, *, read_only: bool = False
    ) -> list[str]:
        argv = [str(executable), "-p"]
        if read_only:
            argv.extend(["--mode", "ask"])
        if model:
            argv.extend(["--model", model])
        return argv


class ProtocolCliRunner(_CliTemplateRunner):
    """Adapter for ACP protocol CLIs (``opencode``, ``antigravity``)."""

    def __init__(self, runner_kind: AgentRunnerKind, label: str, binary: str) -> None:
        self.runner_kind = runner_kind
        self.label = label
        self.candidates = (binary,)

    def _build_default_argv(
        self,
        executable: Path,
        model: str | None,
        *,
        read_only: bool = False,
    ) -> list[str]:
        del model, read_only
        return [str(executable)]

    def probe(
        self,
        workspace: Path,
        config: AgentRuntimeConfig | None = None,
        *,
        model: str | None = None,
        executable: str | None = None,
        openai_compat: OpenAICompatibleConfig | None = None,
        live_protocol: bool = False,
    ) -> RunnerProbeInfo:
        del openai_compat
        chosen_model = self._configured_model(config, model)
        if live_protocol:
            from paperflow.core.agent_protocol import probe_protocol

            proto = ProtocolAgent(self.runner_kind.value)
            cfg = ProtocolAgentConfig(
                agent=proto,
                model=chosen_model,
                executable=executable
                or (
                    config.protocol.executable
                    if config and config.protocol and config.protocol.agent == proto
                    else None
                ),
            )
            try:
                info = probe_protocol(cfg)
                raw_models = info.get("models")
                models = (
                    tuple(str(m) for m in raw_models)
                    if isinstance(raw_models, list)
                    else ()
                )
                raw_default = info.get("default_model")
                return RunnerProbeInfo(
                    runner=self.runner_kind,
                    label=self.label,
                    kind="cli",
                    available=True,
                    executable=cfg.executable or shutil.which(self.candidates[0]),
                    default_model=(
                        str(raw_default) if isinstance(raw_default, str) else chosen_model
                    ),
                    models=models,
                    requires_api_key=False,
                    detail=f"{self.label} protocol ready ({len(models)} models).",
                )
            except AgentRunError as exc:
                return RunnerProbeInfo(
                    runner=self.runner_kind,
                    label=self.label,
                    kind="cli",
                    available=False,
                    executable=cfg.executable,
                    default_model=chosen_model,
                    models=(),
                    requires_api_key=False,
                    detail=str(exc),
                    error_code=exc.code,
                )
        return super().probe(
            workspace,
            config,
            model=model,
            executable=executable,
        )

    def run(
        self,
        workspace: Path,
        prompt: str,
        *,
        runtime_path: Path,
        config: AgentRuntimeConfig,
        slot_id: str | None = None,
        template_values: dict[str, str] | None = None,
        model: str | None = None,
        cancellation: threading.Event | None = None,
        progress: Callable[[str], None] | None = None,
        permission: AgentPermissionHandler | None = None,
        working_dir_override: Path | None = None,
        stream_callback: Callable[[str, str], None] | None = None,
        token_callback: Callable[[str], None] | None = None,
        read_only: bool = False,
    ) -> AgentRunResult:
        if self._custom_command_matches(config):
            return super().run(
                workspace,
                prompt,
                runtime_path=runtime_path,
                config=config,
                slot_id=slot_id,
                template_values=template_values,
                model=model,
                cancellation=cancellation,
                progress=progress,
                permission=permission,
                working_dir_override=working_dir_override,
                stream_callback=stream_callback,
                token_callback=token_callback,
                read_only=read_only,
            )
        from paperflow.core.agent_protocol import run_protocol

        proto = ProtocolAgent(self.runner_kind.value)
        effective_cfg = config
        if config.protocol is None or config.protocol.agent is not proto:
            effective_cfg = config.model_copy(
                update={"protocol": ProtocolAgentConfig(agent=proto, model=model)}
            )
        return run_protocol(
            workspace,
            slot_id,
            prompt,
            runtime_path,
            effective_cfg,
            cancellation=cancellation,
            progress=progress,
            permission=permission,
            working_dir_override=working_dir_override,
            model_override=model,
        )


class OpenAICompatibleApiRunner(BaseAgentRunner):
    """Lightweight user-selectable HTTP runner via ``httpx`` (no vendor SDK)."""

    runner_kind = AgentRunnerKind.OPENAI_COMPAT
    label = "OpenAI-Compatible API"
    transport_kind: Literal["cli", "api"] = "api"

    @staticmethod
    def _effective_config(
        config: AgentRuntimeConfig | None,
        model: str | None,
        openai_compat: OpenAICompatibleConfig | None,
    ) -> OpenAICompatibleConfig | None:
        base = openai_compat or (config.openai_compat if config is not None else None)
        if base is None:
            return None
        if model and model != base.model:
            return base.model_copy(update={"model": model})
        return base

    @staticmethod
    def _resolve_service(
        workspace: Path, service: OpenAICompatibleConfig,
    ) -> OpenAICompatibleConfig:
        # Redact the exact bearer value sent on the wire, including in streamed
        # echoes. A legacy credential can have surrounding copy/paste spaces.
        key = resolve_key(workspace, service).strip()
        return service.model_copy(update={"api_key": key})

    @staticmethod
    def _redact_secret(text: str, api_key: str) -> str:
        if api_key:
            return text.replace(api_key, "[redacted]")
        return text

    @staticmethod
    def _headers(api_key: str) -> dict[str, str]:
        headers = {"Content-Type": "application/json"}
        if api_key:
            headers["Authorization"] = f"Bearer {api_key}"
        return headers

    def probe(
        self,
        workspace: Path,
        config: AgentRuntimeConfig | None = None,
        *,
        model: str | None = None,
        executable: str | None = None,
        openai_compat: OpenAICompatibleConfig | None = None,
        live_protocol: bool = False,
    ) -> RunnerProbeInfo:
        del executable, live_protocol
        compat = self._effective_config(config, model, openai_compat)
        if compat is None:
            return RunnerProbeInfo(
                runner=self.runner_kind,
                label=self.label,
                kind="api",
                available=False,
                executable=None,
                default_model=model,
                models=(),
                requires_api_key=False,
                detail=(
                    "OpenAI-compatible endpoint is not configured "
                    "(base_url and model required)."
                ),
                error_code="ERR_TASK_RUNNER_UNAVAILABLE",
            )
        try:
            compat = self._resolve_service(workspace, compat)
        except CredentialError as exc:
            return RunnerProbeInfo(
                runner=self.runner_kind, label=self.label, kind="api", available=False,
                requires_api_key=True, detail=exc.message, error_code=exc.code,
            )
        url = f"{compat.base_url.rstrip('/')}/models"
        try:
            with httpx.Client(timeout=5.0) as client:
                response = client.get(url, headers=self._headers(compat.api_key))
        except httpx.HTTPError as exc:
            return RunnerProbeInfo(
                runner=self.runner_kind,
                label=self.label,
                kind="api",
                available=False,
                executable=compat.base_url,
                default_model=compat.model,
                models=(compat.model,) if compat.model else (),
                requires_api_key=False,
                detail=self._redact_secret(
                    f"Cannot reach OpenAI-compatible endpoint {compat.base_url}: {exc}",
                    compat.api_key,
                ),
                error_code="ERR_TASK_RUNNER_UNAVAILABLE",
            )

        if response.status_code in {401, 403}:
            return RunnerProbeInfo(
                runner=self.runner_kind,
                label=self.label,
                kind="api",
                available=False,
                executable=compat.base_url,
                default_model=compat.model,
                models=(),
                requires_api_key=True,
                detail=f"OpenAI-compatible authentication failed (HTTP {response.status_code}).",
                error_code="ERR_TASK_RUNNER_UNAVAILABLE",
            )

        if response.status_code in {404, 405}:
            return RunnerProbeInfo(
                runner=self.runner_kind,
                label=self.label,
                kind="api",
                available=True,
                executable=compat.base_url,
                default_model=compat.model,
                models=(compat.model,),
                requires_api_key=False,
                detail="Endpoint reachable (/models unsupported; using configured model).",
            )

        if response.status_code >= 400:
            return RunnerProbeInfo(
                runner=self.runner_kind,
                label=self.label,
                kind="api",
                available=False,
                executable=compat.base_url,
                default_model=compat.model,
                models=(),
                requires_api_key=False,
                detail=f"OpenAI-compatible probe returned HTTP {response.status_code}.",
                error_code="ERR_TASK_RUNNER_UNAVAILABLE",
            )

        models: list[str] = []
        try:
            payload = response.json()
            data = payload.get("data") if isinstance(payload, dict) else None
            if isinstance(data, list):
                for entry in data:
                    if isinstance(entry, dict) and isinstance(entry.get("id"), str):
                        models.append(self._redact_secret(entry["id"], compat.api_key))
        except ValueError:
            pass
        if compat.model and compat.model not in models:
            models.insert(0, compat.model)
        default_m = compat.model or (models[0] if models else None)
        return RunnerProbeInfo(
            runner=self.runner_kind,
            label=self.label,
            kind="api",
            available=True,
            executable=compat.base_url,
            default_model=default_m,
            models=tuple(models),
            requires_api_key=False,
            detail=f"Connected to {compat.base_url} ({len(models)} models).",
        )

    def run(
        self,
        workspace: Path,
        prompt: str,
        *,
        runtime_path: Path,
        config: AgentRuntimeConfig,
        slot_id: str | None = None,
        template_values: dict[str, str] | None = None,
        model: str | None = None,
        cancellation: threading.Event | None = None,
        progress: Callable[[str], None] | None = None,
        permission: AgentPermissionHandler | None = None,
        working_dir_override: Path | None = None,
        stream_callback: Callable[[str, str], None] | None = None,
        token_callback: Callable[[str], None] | None = None,
        read_only: bool = False,
    ) -> AgentRunResult:
        del slot_id, template_values, permission, working_dir_override, read_only
        compat = self._effective_config(config, model, None)
        if compat is None:
            raise AgentRunError(
                "ERR_TASK_RUNNER_UNAVAILABLE",
                "OpenAI-compatible API runner is not configured.",
                "Set base_url and model in Settings -> AI Engine before running.",
                details={"runner": self.runner_kind.value},
            )

        run_dir = _new_run_dir(workspace)
        try:
            compat = self._resolve_service(workspace, compat)
        except CredentialError as exc:
            raise AgentRunError(exc.code, exc.message, exc.hint) from None
        endpoint = f"{compat.base_url.rstrip('/')}/chat/completions"
        timeout = float(min(config.timeout_seconds, compat.timeout_seconds))
        identity: dict[str, object] = {
            "agent": self.runner_kind.value,
            "model": compat.model,
            "run_id": run_dir.name,
        }
        request_body = {
            "model": compat.model,
            "messages": [{"role": "user", "content": prompt}],
            "stream": True,
        }
        started = time.monotonic()
        chunks: list[str] = []
        line_buf = ""

        # Hold only a possible credential prefix across streaming boundaries.
        secret = compat.api_key
        pending = ""

        def _emit_chunk(delta: str, *, final: bool = False) -> None:
            nonlocal line_buf, pending
            if secret:
                delta = (pending + delta).replace(secret, "[redacted]")
                pending = ""
                if not final:
                    for size in range(min(len(delta), len(secret) - 1), 0, -1):
                        if delta.endswith(secret[:size]):
                            pending, delta = delta[-size:], delta[:-size]
                            break
            if not delta:
                return
            chunks.append(delta)
            if token_callback is not None:
                token_callback(delta)
            if stream_callback is not None:
                line_buf += delta.replace("\r\n", "\n").replace("\r", "\n")
                while "\n" in line_buf:
                    line, line_buf = line_buf.split("\n", 1)
                    stream_callback("stdout", line)

        if progress is not None:
            progress(f"Calling {compat.base_url} ({compat.model})")

        try:
            with (
                httpx.Client(timeout=timeout) as client,
                client.stream(
                    "POST",
                    endpoint,
                    headers=self._headers(compat.api_key),
                    json=request_body,
                ) as response,
            ):
                if response.status_code >= 400:
                    err_body = response.read().decode("utf-8", errors="replace")
                    duration = time.monotonic() - started
                    safe_err = self._redact_secret(err_body, compat.api_key)
                    _record_run(
                        run_dir,
                        runtime_path=runtime_path,
                        argv=[endpoint, compat.model],
                        exit_code=response.status_code,
                        duration=duration,
                        timed_out=False,
                        stdout="",
                        stderr=safe_err,
                        output_path=None,
                        identity=identity,
                        error_code="ERR_AGENT_EXIT",
                    )
                    raise AgentRunError(
                        "ERR_AGENT_EXIT",
                        f"OpenAI-compatible endpoint returned HTTP {response.status_code}.",
                        "Verify base_url, model, and optional api_key in AI Engine settings.",
                        details={
                            "run_dir": str(run_dir),
                            "status_code": response.status_code,
                            "duration_seconds": round(duration, 3),
                        },
                        stderr=safe_err,
                    )

                content_type = response.headers.get("content-type", "").lower()
                if "text/event-stream" in content_type:
                    for raw_line in response.iter_lines():
                        if cancellation is not None and cancellation.is_set():
                            raise AgentRunError(
                                "ERR_AGENT_CANCELLED",
                                "The Agent task was cancelled.",
                                "HTTP streaming request was aborted.",
                            )
                        line = raw_line.strip()
                        if not line or line.startswith(":"):
                            continue
                        if line.startswith("data:"):
                            data_str = line[5:].strip()
                        else:
                            continue
                        if data_str == "[DONE]":
                            break
                        try:
                            event_obj = json.loads(data_str)
                        except ValueError:
                            continue
                        choices = event_obj.get("choices") if isinstance(event_obj, dict) else None
                        if isinstance(choices, list) and choices:
                            first = choices[0]
                            if isinstance(first, dict):
                                delta_obj = first.get("delta")
                                text_piece = ""
                                if isinstance(delta_obj, dict) and isinstance(
                                    delta_obj.get("content"), str
                                ):
                                    text_piece = delta_obj["content"]
                                elif isinstance(first.get("message"), dict) and isinstance(
                                    first["message"].get("content"), str
                                ):
                                    text_piece = first["message"]["content"]
                                _emit_chunk(text_piece)
                else:
                    if cancellation is not None and cancellation.is_set():
                        raise AgentRunError(
                            "ERR_AGENT_CANCELLED",
                            "The Agent task was cancelled.",
                            "HTTP request was aborted.",
                        )
                    raw_bytes = response.read()
                    try:
                        body = json.loads(raw_bytes.decode("utf-8", errors="replace"))
                    except ValueError as exc:
                        raise AgentRunError(
                            "ERR_AGENT_OUTPUT_INVALID",
                            f"Invalid JSON from OpenAI-compatible endpoint: {exc}",
                        ) from exc
                    text_piece = _extract_openai_message(body)
                    _emit_chunk(text_piece)
        except AgentRunError as exc:
            duration = time.monotonic() - started
            output_so_far = "".join(chunks)
            _record_run(
                run_dir,
                runtime_path=runtime_path,
                argv=[endpoint, compat.model],
                exit_code=None,
                duration=duration,
                timed_out=False,
                stdout=output_so_far,
                stderr=self._redact_secret(str(exc), compat.api_key),
                output_path=None,
                identity=identity,
                error_code=exc.code,
            )
            exc.details.setdefault("run_dir", str(run_dir))
            exc.details.setdefault("duration_seconds", round(duration, 3))
            raise
        except httpx.TimeoutException as exc:
            duration = time.monotonic() - started
            safe_msg = self._redact_secret(str(exc), compat.api_key)
            _record_run(
                run_dir,
                runtime_path=runtime_path,
                argv=[endpoint, compat.model],
                exit_code=None,
                duration=duration,
                timed_out=True,
                stdout="".join(chunks),
                stderr=safe_msg,
                output_path=None,
                identity=identity,
                error_code="ERR_AGENT_TIMEOUT",
            )
            raise AgentRunError(
                "ERR_AGENT_TIMEOUT",
                f"OpenAI-compatible request timed out after {timeout:.0f}s.",
                "Increase timeout_seconds or choose a faster model.",
                details={
                    "run_dir": str(run_dir),
                    "timed_out": True,
                    "duration_seconds": round(duration, 3),
                },
            ) from exc
        except httpx.HTTPError as exc:
            duration = time.monotonic() - started
            safe_msg = self._redact_secret(str(exc), compat.api_key)
            _record_run(
                run_dir,
                runtime_path=runtime_path,
                argv=[endpoint, compat.model],
                exit_code=None,
                duration=duration,
                timed_out=False,
                stdout="".join(chunks),
                stderr=safe_msg,
                output_path=None,
                identity=identity,
                error_code="ERR_AGENT_START",
            )
            raise AgentRunError(
                "ERR_AGENT_START",
                f"OpenAI-compatible HTTP request failed: {safe_msg}",
                "Verify the endpoint URL is reachable and retry.",
                details={"run_dir": str(run_dir), "duration_seconds": round(duration, 3)},
            ) from exc

        _emit_chunk("", final=True)
        if stream_callback is not None and line_buf:
            stream_callback("stdout", line_buf)

        output_text = "".join(chunks)
        duration = time.monotonic() - started
        if len(output_text) > config.max_output_chars:
            raise AgentRunError(
                "ERR_AGENT_OUTPUT_TOO_LARGE",
                f"Agent output has {len(output_text)} characters; limit is "
                f"{config.max_output_chars}.",
                "Ask for a shorter response or raise max_output_chars.",
                details={"run_dir": str(run_dir), "duration_seconds": round(duration, 3)},
            )
        if not output_text.strip():
            raise AgentRunError(
                "ERR_AGENT_OUTPUT_MISSING",
                "OpenAI-compatible endpoint returned an empty completion.",
                "Check the model configuration and prompt.",
                details={"run_dir": str(run_dir), "duration_seconds": round(duration, 3)},
            )

        _record_run(
            run_dir,
            runtime_path=runtime_path,
            argv=[endpoint, compat.model],
            exit_code=0,
            duration=duration,
            timed_out=False,
            stdout=output_text,
            stderr="",
            output_path=None,
            identity=identity,
        )
        return AgentRunResult(
            command=(endpoint, compat.model),
            exit_code=0,
            stdout=output_text,
            stderr="",
            output_text=output_text,
            duration_seconds=duration,
            run_dir=run_dir,
            prompt_path=None,
            output_path=None,
            identity=identity,
        )


def _extract_openai_message(body: object) -> str:
    if not isinstance(body, dict):
        return ""
    choices = body.get("choices")
    if isinstance(choices, list) and choices:
        first = choices[0]
        if isinstance(first, dict):
            msg = first.get("message")
            if isinstance(msg, dict):
                content = msg.get("content")
                if isinstance(content, str):
                    return content
            text = first.get("text")
            if isinstance(text, str):
                return text
    output_text = body.get("output_text")
    if isinstance(output_text, str):
        return output_text
    return ""


_RUNNERS: dict[AgentRunnerKind, BaseAgentRunner] = {
    AgentRunnerKind.CODEX: CodexCliRunner(),
    AgentRunnerKind.CLAUDE_CODE: ClaudeCodeCliRunner(),
    AgentRunnerKind.CURSOR: CursorCliRunner(),
    AgentRunnerKind.OPENAI_COMPAT: OpenAICompatibleApiRunner(),
    AgentRunnerKind.OPENCODE: ProtocolCliRunner(
        AgentRunnerKind.OPENCODE, "OpenCode CLI", "opencode"
    ),
    AgentRunnerKind.ANTIGRAVITY: ProtocolCliRunner(
        AgentRunnerKind.ANTIGRAVITY, "Antigravity CLI", "agy"
    ),
}


def get_runner_adapter(runner: AgentRunnerKind) -> BaseAgentRunner:
    """Return the registered adapter for ``runner``."""

    return _RUNNERS[runner]


def probe_runner(
    workspace: str | Path | None,
    runner: AgentRunnerKind,
    config: AgentRuntimeConfig | None = None,
    *,
    model: str | None = None,
    executable: str | None = None,
    openai_compat: OpenAICompatibleConfig | None = None,
    live_protocol: bool = False,
) -> RunnerProbeInfo:
    """Probe availability and models for a single runner."""

    root = resolve_workspace(workspace)
    return get_runner_adapter(runner).probe(
        root,
        config,
        model=model,
        executable=executable,
        openai_compat=openai_compat,
        live_protocol=live_protocol,
    )


def probe_all_runners(
    workspace: str | Path | None,
    config: AgentRuntimeConfig | None = None,
) -> list[RunnerProbeInfo]:
    """Probe all supported runners without executing heavyweight model calls."""

    root = resolve_workspace(workspace)
    ordered = (
        AgentRunnerKind.CODEX,
        AgentRunnerKind.CLAUDE_CODE,
        AgentRunnerKind.CURSOR,
        AgentRunnerKind.OPENAI_COMPAT,
        AgentRunnerKind.OPENCODE,
        AgentRunnerKind.ANTIGRAVITY,
    )
    return [get_runner_adapter(kind).probe(root, config) for kind in ordered]


def load_runtime_config(
    workspace: str | Path | None,
    *,
    runtime_path: str | Path | None = None,
) -> tuple[Path, AgentRuntimeConfig]:
    """Load and validate ``.paperflow/runtime.yaml`` without executing anything."""

    root = resolve_workspace(workspace)
    path = _workspace_path(root, runtime_path or DEFAULT_RUNTIME_PATH)
    if not path.is_file():
        raise AgentRunError(
            "ERR_AGENT_CONFIG_MISSING",
            f"Agent runtime configuration not found: {path}",
            "Create .paperflow/runtime.yaml or select an AI Engine in Settings.",
            details={"runtime_path": str(path)},
        )
    try:
        raw = path.read_bytes()
        document = yaml.safe_load(raw.decode("utf-8"))
        config = AgentRuntimeConfig.model_validate(document)
    except (OSError, UnicodeDecodeError, yaml.YAMLError, ValidationError):
        raise AgentRunError(
            "ERR_AGENT_CONFIG_INVALID",
            f"Could not read Agent runtime configuration {path}.",
            "Fix .paperflow/runtime.yaml and retry.",
            details={"runtime_path": str(path)},
        ) from None
    _validate_templates(config, path)
    if config.openai_compat and config.openai_compat.api_key:
        try:
            config = publish_runtime(root, path, config, raw)
        except CredentialError as err:
            raise AgentRunError(err.code, err.message, err.hint) from None
    return path, config


def _select_runner_kind(
    config: AgentRuntimeConfig, requested_runner: AgentRunnerKind | None
) -> AgentRunnerKind:
    if requested_runner is not None:
        return requested_runner
    if config.default_runner is not None:
        return config.default_runner
    if config.protocol is not None:
        return AgentRunnerKind(config.protocol.agent.value)
    if config.command:
        return infer_command_runner(config.command)
    if config.openai_compat is not None:
        return AgentRunnerKind.OPENAI_COMPAT
    return AgentRunnerKind.CODEX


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
    runner: AgentRunnerKind | None = None,
    model: str | None = None,
    token_callback: Callable[[str], None] | None = None,
    read_only: bool = False,
) -> AgentRunResult:
    """Execute the selected or configured runner once and capture its complete result."""

    root = resolve_workspace(workspace)
    if runtime_config is not None:
        runtime_path_resolved, config = runtime_config
    else:
        try:
            runtime_path_resolved, config = load_runtime_config(
                root, runtime_path=runtime_path
            )
        except AgentRunError as exc:
            if exc.code == "ERR_AGENT_CONFIG_MISSING" and runner is not None:
                runtime_path_resolved = _workspace_path(
                    root, runtime_path or DEFAULT_RUNTIME_PATH
                )
                config = AgentRuntimeConfig(default_runner=runner)
            else:
                raise

    chosen_kind = _select_runner_kind(config, runner)
    if (
        read_only
        and config.protocol is not None
        and config.protocol.agent.value == chosen_kind.value
        and config.protocol.executable is not None
    ):
        raise AgentRunError(
            "ERR_AGENT_CONFIG_INVALID",
            "自定义协议可执行文件无法确认启用了只读沙箱。",
            "请使用内置运行方式执行只读核验。",
        )
    adapter = get_runner_adapter(chosen_kind)
    return adapter.run(
        root,
        prompt,
        runtime_path=runtime_path_resolved,
        config=config,
        slot_id=slot_id,
        template_values=template_values,
        model=model,
        cancellation=cancellation,
        progress=progress,
        permission=permission,
        working_dir_override=working_dir_override,
        stream_callback=stream_callback,
        token_callback=token_callback,
        read_only=read_only,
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
        with suppress(subprocess.TimeoutExpired):
            process.wait(timeout=3)


def _validate_templates(config: AgentRuntimeConfig, path: Path) -> None:
    if config.protocol is not None or not config.command:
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
    "BaseAgentRunner",
    "ClaudeCodeCliRunner",
    "CodexCliRunner",
    "CursorCliRunner",
    "OpenAICompatibleApiRunner",
    "ProtocolCliRunner",
    "RunnerProbeInfo",
    "get_runner_adapter",
    "infer_command_runner",
    "load_runtime_config",
    "probe_all_runners",
    "probe_runner",
    "run_agent",
]
