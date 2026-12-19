"""Run local Agent CLIs or user-selected OpenAI-compatible HTTP endpoints.

PaperFlow defaults to local Agent CLIs (``codex``, ``claude_code``, ``cursor``,
``opencode``, ``antigravity``) executed with ``shell=False`` and Windows Job
Object / POSIX process-group isolation.  Users may also opt into an
``OpenAICompatibleApiRunner`` using lightweight ``httpx`` HTTP calls without
requiring any vendor SDK packages or API keys for CLI runners.
"""

# ruff: noqa: RUF001

from __future__ import annotations

import base64
import hashlib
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
RASTER_IMAGE_MIMES = frozenset({"image/png", "image/jpeg", "image/webp"})
MAX_MULTIMODAL_IMAGE_BYTES = 10 * 1024 * 1024
_BASE64_IMAGE_URL_RE = re.compile(
    r"data:image/[A-Za-z0-9.+-]+;base64,[A-Za-z0-9+/=]+"
)


def redact_base64_images(text: str) -> str:
    """Strip inline base64 data URIs before writing diagnostics or logs."""

    if "data:image/" not in text:
        return text
    return _BASE64_IMAGE_URL_RE.sub("[redacted-image-data]", text)


@dataclass(frozen=True)
class AgentImageAttachment:
    """Validated workspace figure attached to one runner invocation."""

    fig_key: str
    fig_number: int
    file_path: Path
    rel_path: str
    mime_type: str
    byte_size: int
    sha256: str
    caption: str = ""


def checked_image_bytes(workspace: Path, img: AgentImageAttachment) -> bytes:
    from paperflow.figures import FigureError, validate_figure_rel_path

    try:
        path = validate_figure_rel_path(workspace, img.rel_path)
        if path != img.file_path.resolve() or not path.is_relative_to(workspace.resolve()):
            raise AgentRunError("ERR_FIGURE_INVALID", "Image path outside workspace.")
        with path.open("rb") as stream:
            raw = stream.read(MAX_MULTIMODAL_IMAGE_BYTES + 1)
    except (OSError, FigureError) as exc:
        raise AgentRunError("ERR_FIGURE_INVALID", "Invalid image path.") from exc
    if len(raw) > MAX_MULTIMODAL_IMAGE_BYTES:
        raise AgentRunError("ERR_FIGURE_TOO_LARGE", "Image exceeds 10 MiB.")
    if hashlib.sha256(raw).hexdigest() != img.sha256:
        raise AgentRunError("ERR_FIGURE_CHANGED", "Image changed since preview.")
    if not raster_matches(raw, img.mime_type):
        raise AgentRunError("ERR_FIGURE_TYPE_UNSUPPORTED", "Image type mismatch.")
    return raw


def raster_matches(raw: bytes, mime: str) -> bool:
    from io import BytesIO

    from PIL import Image

    try:
        with Image.open(BytesIO(raw), formats=["PNG", "JPEG", "WEBP"]) as image:
            if Image.MIME.get(image.format or "") != mime:
                return False
            image.verify()
            return True
    except (OSError, ValueError, SyntaxError, Image.DecompressionBombError):
        return False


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
    if exe == "grok":
        return AgentRunnerKind.GROK
    if "claude" in exe:
        return AgentRunnerKind.CLAUDE_CODE
    if "cursor" in exe or exe == "agent":
        return AgentRunnerKind.CURSOR
    if "opencode" in exe:
        return AgentRunnerKind.OPENCODE
    if "agy" in exe or "antigravity" in exe:
        return AgentRunnerKind.ANTIGRAVITY
    return AgentRunnerKind.CODEX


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
        images: Sequence[AgentImageAttachment] | None = None,
        task_id: str | None = None,
    ) -> AgentRunResult:
        """Execute one prompt against this runner and return captured artifacts."""


class _CliTemplateRunner(BaseAgentRunner):
    """Shared execution helper for local CLI runner adapters."""

    transport_kind: Literal["cli", "api"] = "cli"
    candidates: tuple[str, ...] = ()

    def _custom_command_matches(self, config: AgentRuntimeConfig) -> bool:
        return (
            bool(config.command)
            and self.runner_kind not in config.runner_paths
            and infer_command_runner(config.command) is self.runner_kind
        )

    def _build_default_argv(
        self, executable: Path, model: str | None, *, read_only: bool = False
    ) -> list[str]:
        raise NotImplementedError

    def _append_image_args(
        self,
        workspace: Path,
        argv: list[str],
        images: Sequence[AgentImageAttachment] | None,
    ) -> tuple[list[str], list[str]]:
        del workspace, images
        return argv, []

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
        prompt_path = run_dir / "prompt.md" if prompt_mode is AgentPromptMode.FILE else None
        output_path = run_dir / "last_message.txt" if output_mode is AgentOutputMode.FILE else None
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
        from paperflow.core.agent_programs import identify

        program = identify(self.runner_kind, config, executable)
        return RunnerProbeInfo(
            self.runner_kind,
            self.label,
            "cli",
            bool(program.path),
            executable=program.path,
            version=program.version,
            detail=program.detail,
            default_model=self._configured_model(config, model),
            error_code=None if program.path else "ERR_TASK_RUNNER_UNAVAILABLE",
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
        images: Sequence[AgentImageAttachment] | None = None,
        task_id: str | None = None,
    ) -> AgentRunResult:
        del progress, permission, token_callback, task_id
        chosen_model = self._configured_model(config, model)
        identity: dict[str, object] = {
            "agent": self.runner_kind.value,
            "model": chosen_model,
            "read_only": read_only,
        }
        pinned: str | None = None
        from paperflow.core.agent_programs import identify

        custom = self._custom_command_matches(config)
        named = custom and Path(config.command[0]).stem.lower() in self.candidates
        if not custom or named or self.runner_kind == AgentRunnerKind.CURSOR:
            program = identify(self.runner_kind, config)
            if not program.path:
                raise AgentRunError("ERR_TASK_RUNNER_UNAVAILABLE", program.detail)
            if read_only and not program.verified_readonly:
                raise AgentRunError("ERR_AGENT_CONFIG_INVALID", "无法确认只读隔离能力。")
            pinned = program.path
            identity.update(executable=pinned, version=program.version)
        if custom and not (pinned and config.cursor_executable):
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

        assert pinned
        exe = Path(pinned)
        if (
            exe.suffix.lower() == ".cmd"
            and chosen_model
            and not re.fullmatch(r"[a-zA-Z0-9_.:/+-]+", chosen_model)
        ):
            raise AgentRunError("ERR_AGENT_MODEL", "启动脚本不能安全传递该模型名。")
        argv = self._build_default_argv(exe, chosen_model, read_only=read_only)
        argv, transmitted = self._append_image_args(workspace, argv, images)
        if transmitted:
            identity["transmitted_figures"] = transmitted
            identity["image_input_mode"] = "multimodal_image"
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
        from paperflow.core.model_catalog import requested_effort
        if effort := requested_effort.get():
            argv.extend(["-c", f'model_reasoning_effort="{effort}"'])
        argv.append("-")
        return argv

    def _append_image_args(
        self,
        workspace: Path,
        argv: list[str],
        images: Sequence[AgentImageAttachment] | None,
    ) -> tuple[list[str], list[str]]:
        if not images:
            return argv, []
        valid = [img for img in images if img.mime_type.lower() in RASTER_IMAGE_MIMES]
        for img in valid:
            checked_image_bytes(workspace, img)
        if not valid:
            return argv, []
        image_flags = [tok for img in valid for tok in ("--image", str(img.file_path.resolve()))]
        if argv and argv[-1] == "-":
            return [*argv[:-1], *image_flags, "-"], [img.fig_key for img in valid]
        return [*argv, *image_flags], [img.fig_key for img in valid]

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
        images: Sequence[AgentImageAttachment] | None = None,
        task_id: str | None = None,
    ) -> AgentRunResult:
        if config.protocol is not None and config.protocol.agent is ProtocolAgent.CODEX:
            if read_only:
                raise AgentRunError("ERR_AGENT_CONFIG_INVALID", "此协议未确认只读权限。")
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
                images=images,
                task_id=task_id,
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
            images=images,
            task_id=task_id,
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


class GrokCliRunner(_CliTemplateRunner):
    runner_kind = AgentRunnerKind.GROK
    label = "Grok CLI"
    candidates = ("grok", "agent")

    def _build_default_argv(
        self, executable: Path, model: str | None, *, read_only: bool = False
    ) -> list[str]:
        from paperflow.core.model_catalog import requested_effort

        if read_only:
            raise AgentRunError("ERR_AGENT_CONFIG_INVALID", "未验证 Grok 只读沙箱。")
        argv = [
            str(executable),
            "--permission-mode",
            "plan",
            "--disable-web-search",
            "--tools",
            "",
            "--max-turns",
            "1",
        ]
        if model:
            argv.extend(["--model", model])
        if effort := requested_effort.get():
            argv.extend(["--reasoning-effort", effort])
        return [*argv, "--single"]


class CursorCliRunner(_CliTemplateRunner):
    """Adapter for local Cursor CLI (``cursor-agent`` / ``agent`` / ``cursor``)."""

    runner_kind = AgentRunnerKind.CURSOR
    label = "Cursor CLI"
    candidates = ("cursor-agent", "agent", "cursor")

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
        images: Sequence[AgentImageAttachment] | None = None,
        task_id: str | None = None,
    ) -> AgentRunResult:
        if read_only:
            raise AgentRunError("ERR_AGENT_CONFIG_INVALID", "此协议未确认只读权限。")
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
                images=images,
                task_id=task_id,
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
            images=images,
            task_id=task_id,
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
        workspace: Path,
        service: OpenAICompatibleConfig,
    ) -> OpenAICompatibleConfig:
        # Redact the exact bearer value sent on the wire, including in streamed
        # echoes. A legacy credential can have surrounding copy/paste spaces.
        key = resolve_key(workspace, service).strip()
        return service.model_copy(update={"api_key": key})

    @staticmethod
    def _redact_secret(text: str, api_key: str) -> str:
        safe = redact_base64_images(text)
        if api_key:
            return safe.replace(api_key, "[redacted]")
        return safe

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
                    "OpenAI-compatible endpoint is not configured (base_url and model required)."
                ),
                error_code="ERR_TASK_RUNNER_UNAVAILABLE",
            )
        try:
            compat = self._resolve_service(workspace, compat)
        except CredentialError as exc:
            return RunnerProbeInfo(
                runner=self.runner_kind,
                label=self.label,
                kind="api",
                available=False,
                requires_api_key=True,
                detail=exc.message,
                error_code=exc.code,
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
                models=(),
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
                models=(),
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
        images: Sequence[AgentImageAttachment] | None = None,
        task_id: str | None = None,
    ) -> AgentRunResult:
        del slot_id, template_values, permission, working_dir_override, read_only, task_id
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
        valid_images: list[AgentImageAttachment] = []
        encoded_images: list[str] = []
        content_payload: str | list[dict[str, object]] = prompt
        if images:
            image_parts: list[dict[str, object]] = []
            for img in images:
                if img.mime_type.lower() not in RASTER_IMAGE_MIMES:
                    continue
                raw = checked_image_bytes(workspace, img)
                b64 = base64.b64encode(raw).decode("ascii")
                encoded_images.append(b64)
                image_parts.append(
                    {
                        "type": "image_url",
                        "image_url": {"url": f"data:{img.mime_type};base64,{b64}"},
                    }
                )
                valid_images.append(img)
            if image_parts:
                content_payload = [{"type": "text", "text": prompt}, *image_parts]

        identity: dict[str, object] = {
            "agent": self.runner_kind.value,
            "model": compat.model,
            "run_id": run_dir.name,
            "transmitted_figures": [img.fig_key for img in valid_images],
            "image_input_mode": "multimodal_image" if valid_images else "none",
        }
        request_body = {
            "model": compat.model,
            "messages": [{"role": "user", "content": content_payload}],
            "stream": True,
        }
        started = time.monotonic()
        chunks: list[str] = []
        line_buf = ""

        # Hold only a possible credential prefix across streaming boundaries.
        secret = compat.api_key
        pending = ""

        image_reply: list[str] = []

        def _emit_chunk(delta: str, *, final: bool = False) -> None:
            nonlocal line_buf, pending
            # A data URL or echoed image can span arbitrary SSE fragments.
            if valid_images:
                if not final:
                    image_reply.append(delta)
                    return
                delta = redact_base64_images("".join(image_reply))
                for encoded in encoded_images:
                    delta = delta.replace(encoded, "[redacted-image-data]")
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
                    err_snippet = ""
                    with suppress(Exception):
                        err_snippet = response.read()[:512].decode("utf-8", errors="replace")
                    err_body = f"HTTP {response.status_code}: {err_snippet}".strip()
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
                    hint = "Verify base_url, model, and optional api_key in AI Engine settings."
                    if valid_images and response.status_code in {400, 415, 422}:
                        hint = (
                            "所选模型或兼容接口可能不支持多模态图片输入；"
                            "请切换支持视觉的模型，或取消图片直接发送并改用纯文字/受控工具模式。"
                        )
                    raise AgentRunError(
                        "ERR_AGENT_EXIT",
                        f"OpenAI-compatible endpoint returned HTTP {response.status_code}.",
                        hint,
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
    AgentRunnerKind.GROK: GrokCliRunner(),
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
    from paperflow.core.agent_status import discover

    return [
        RunnerProbeInfo(
            runner=AgentRunnerKind(report["runner"]),
            label=report["label"],
            kind=report["kind"],
            available=report["available"],
            executable=report["executable"],
            version=report["version"],
            default_model=report.get("selected_model"),
            models=tuple(report["models"]),
            detail=report["detail"],
        )
        for report in discover(root, list(ordered), config)
    ]


def load_runtime_config(
    workspace: str | Path | None,
    *,
    runtime_path: str | Path | None = None,
) -> tuple[Path, AgentRuntimeConfig]:
    """Load and validate ``.paperflow/runtime.yaml`` without executing anything."""

    root = resolve_workspace(workspace)
    path = _workspace_path(root, runtime_path or DEFAULT_RUNTIME_PATH)
    if runtime_path is None:
        from paperflow.core.agent_settings import effective

        return path, effective(root)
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
    except (OSError, ValueError, yaml.YAMLError, RecursionError):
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
    images: Sequence[AgentImageAttachment] | None = None,
    task_id: str | None = None,
) -> AgentRunResult:
    """Execute the selected or configured runner once and capture its complete result."""

    root = resolve_workspace(workspace)
    if runtime_config is not None:
        runtime_path_resolved, config = runtime_config
    else:
        try:
            runtime_path_resolved, config = load_runtime_config(root, runtime_path=runtime_path)
        except AgentRunError as exc:
            if exc.code == "ERR_AGENT_CONFIG_MISSING" and runner is not None:
                runtime_path_resolved = _workspace_path(root, runtime_path or DEFAULT_RUNTIME_PATH)
                config = AgentRuntimeConfig(default_runner=runner)
            else:
                raise

    chosen_kind = _select_runner_kind(config, runner)
    from paperflow.core.agent_programs import mode, template_model
    from paperflow.core.agent_settings import validate_model

    original_config = config
    model = model or config.runner_models.get(chosen_kind.value)
    if not model and config.default_runner == chosen_kind:
        model = config.default_model
    if not model and config.protocol and config.protocol.agent.value == chosen_kind.value:
        model = config.protocol.model
    validate_model(model)
    chosen_mode = mode(chosen_kind, config)
    from paperflow.core.model_catalog import check_effort, confirmed_model
    confirmed_model.set(None)
    check_effort(chosen_kind, config, model, chosen_mode)
    if chosen_mode == "template":
        fixed = template_model(config)
        if model and model != fixed:
            raise AgentRunError("ERR_AGENT_MODEL", "命令模板不支持覆盖模型。请核对模板或切换引擎。")
        model = fixed
    if read_only and chosen_mode not in {"exec", "http"}:
        raise AgentRunError("ERR_AGENT_CONFIG_INVALID", "此运行模式未确认只读权限。")
    if chosen_mode in {"acp", "app_server"}:
        from paperflow.core.agent_programs import configured

        config = config.model_copy(
            update={
                "protocol": ProtocolAgentConfig(
                    agent=ProtocolAgent(chosen_kind.value),
                    model=model or config.runner_models.get(chosen_kind.value),
                    executable=configured(chosen_kind, config),
                )
            }
        )
    elif config.protocol and config.protocol.agent.value == chosen_kind.value:
        config = config.model_copy(update={"protocol": None})
    adapter = get_runner_adapter(chosen_kind)
    from paperflow.core.agent_status import record_call

    with record_call(root, chosen_kind, original_config, model):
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
            images=images,
            task_id=task_id,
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
    process: subprocess.Popen[bytes],
    manage_after_exit: bool,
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
                "Use only {workspace}, {prompt_file}, {output_file}, {run_dir} or {slot_id}.",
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
        if candidate.is_file() and shutil.which(str(candidate)):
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
    _write_text(run_dir / "stdout.txt", redact_base64_images(stdout))
    _write_text(run_dir / "stderr.txt", redact_base64_images(stderr))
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
