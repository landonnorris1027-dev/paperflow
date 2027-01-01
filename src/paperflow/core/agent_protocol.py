"""Local Codex App Server and ACP transports for isolated slot expansion."""

from __future__ import annotations

import json
import ntpath
import os
import queue
import stat
import subprocess
import sys
import tempfile
import threading
import time
from collections.abc import Callable, Iterator, Sequence
from contextlib import contextmanager, suppress
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path, PureWindowsPath
from typing import Any
from uuid import uuid4

from paperflow.core.agent_runner import (
    RASTER_IMAGE_MIMES,
    AgentImageAttachment,
    AgentPermissionHandler,
    AgentRunError,
    AgentRunResult,
    _new_run_dir,
    _record_run,
    _stop_process_tree,
    checked_image_bytes,
)
from paperflow.core.models import (
    AgentPermissionChoice,
    AgentPermissionPrompt,
    AgentRuntimeConfig,
    AgentTaskIdentity,
    ProtocolAgent,
    ProtocolAgentConfig,
)
from paperflow.core.runtime import AGENT_LAUNCH_ARGUMENT, cli_command, is_bundled

MCP_SERVER = "paperflow_candidate"
LOOKUPS = ["search_library", "read_ref_page", "get_asset_fact"]
COMMANDS = {
    ProtocolAgent.CODEX: ("codex", "app-server", "--listen", "stdio://"),
    ProtocolAgent.OPENCODE: ("opencode", "acp"),
    ProtocolAgent.ANTIGRAVITY: ("agy", "acp", "--stdio", "--sandbox"),
}
_HINT = "Check the selected local Agent and model, then retry."
_CODEX_APPROVALS = {
    "item/commandExecution/requestApproval",
    "item/fileChange/requestApproval",
    "item/permissions/requestApproval",
}


def _failure(code: str, message: str) -> AgentRunError:
    return AgentRunError(f"ERR_AGENT_{code}", message, _HINT)


def _argv(config: ProtocolAgentConfig, runtime: AgentRuntimeConfig | None = None) -> list[str]:
    from paperflow.core.agent_programs import identify
    from paperflow.core.models import AgentRunnerKind

    program = identify(AgentRunnerKind(config.agent.value), runtime, config.executable)
    if not program.path or (
        sys.platform == "win32" and Path(program.path).suffix.lower() != ".exe"
    ):
        raise _failure("MISSING", program.detail + " 请指定原生程序。")
    return [program.path, *COMMANDS[config.agent][1:]]


_REPARSE_POINT_ATTRIBUTE = int(getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0x0400))


def _is_link_or_reparse(entry: os.stat_result) -> bool:
    if stat.S_ISLNK(entry.st_mode):
        return True
    attributes = int(getattr(entry, "st_file_attributes", 0))
    reparse_tag = int(getattr(entry, "st_reparse_tag", 0))
    return bool(attributes & _REPARSE_POINT_ATTRIBUTE) or reparse_tag != 0


def _windows_long_path(path: Path) -> str | None:
    """Expand Windows 8.3 short components without following reparse points."""
    if sys.platform != "win32":
        return None
    try:
        import ctypes
        from ctypes import wintypes
    except (ImportError, ValueError):
        return None
    try:
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        get_long_path_name = kernel32.GetLongPathNameW
        get_long_path_name.argtypes = [wintypes.LPCWSTR, wintypes.LPWSTR, wintypes.DWORD]
        get_long_path_name.restype = wintypes.DWORD
        buffer = ctypes.create_unicode_buffer(32_768)
        length = get_long_path_name(str(path), buffer, len(buffer))
    except (AttributeError, OSError, ValueError):
        return None
    if not length or length >= len(buffer):
        return None
    return str(buffer.value)


def _windows_short_path(path: Path) -> str | None:
    """Resolve the 8.3 alias of a trusted path prefix."""
    if sys.platform != "win32":
        return None
    try:
        import ctypes
        from ctypes import wintypes
    except (ImportError, ValueError):
        return None
    try:
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        get_short_path_name = kernel32.GetShortPathNameW
        get_short_path_name.argtypes = [wintypes.LPCWSTR, wintypes.LPWSTR, wintypes.DWORD]
        get_short_path_name.restype = wintypes.DWORD
        buffer = ctypes.create_unicode_buffer(32_768)
        length = get_short_path_name(str(path), buffer, len(buffer))
    except (AttributeError, OSError, ValueError):
        return None
    if not length or length >= len(buffer):
        return None
    return str(buffer.value)


_CSTR_EQUAL = 2


def _windows_component_equal(left: str, right: str) -> bool:
    """Compare one Windows path component with ordinal ignore-case semantics.

    ``str.casefold()`` equates strings such as ``ß`` and ``ss`` that
    ``CompareStringOrdinal(..., ignoreCase=TRUE)`` keeps distinct, which would
    widen the trusted-root alias match beyond what Windows itself accepts.
    """
    if sys.platform != "win32":
        return left == right
    try:
        import ctypes
        from ctypes import wintypes
    except (ImportError, ValueError):
        return False
    try:
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        compare = kernel32.CompareStringOrdinal
        compare.argtypes = [
            wintypes.LPCWSTR,
            ctypes.c_int,
            wintypes.LPCWSTR,
            ctypes.c_int,
            wintypes.BOOL,
        ]
        compare.restype = ctypes.c_int
        result = int(compare(left, -1, right, -1, True))
    except Exception:
        return False
    return result == _CSTR_EQUAL


def _windows_prefix_equal(left: str, right: str) -> bool:
    """Compare two Windows anchors or path prefixes component by component."""
    left_parts = tuple(part for part in left.replace("/", "\\").split("\\") if part)
    right_parts = tuple(part for part in right.replace("/", "\\").split("\\") if part)
    if len(left_parts) != len(right_parts):
        return False
    return all(
        _windows_component_equal(left_part, right_part)
        for left_part, right_part in zip(left_parts, right_parts, strict=True)
    )


_DISALLOWED_WINDOWS_PREFIXES = ("\\\\.", "\\\\?", "\\??\\")


def _has_control_characters(value: str) -> bool:
    return any(ord(character) < 0x20 or ord(character) == 0x7F for character in value)


def _windows_component(part: str) -> str | None:
    """Return a safe single Windows component, rejecting drives, anchors and streams."""
    if not part or part in {".", ".."} or _has_control_characters(part):
        return None
    if any(character in part for character in (":", "/", "\\")):
        return None
    parsed = PureWindowsPath(part)
    if parsed.drive or parsed.root or parsed.anchor or parsed.parts != (part,):
        return None
    return part


def _windows_lexical_parts(value: str) -> tuple[str, tuple[str, ...]] | None:
    if not value or _has_control_characters(value):
        return None
    raw = value.replace("/", "\\")
    if raw.startswith(_DISALLOWED_WINDOWS_PREFIXES):
        return None
    drive, rest = ntpath.splitdrive(raw)
    if not drive:
        return None
    if drive.startswith("\\\\"):
        if len([part for part in drive.split("\\") if part]) < 2:
            return None
        if rest and not rest.startswith("\\"):
            return None
    else:
        if (
            len(drive) != 2
            or drive[1] != ":"
            or not drive[0].isascii()
            or not drive[0].isalpha()
        ):
            return None
        if not rest.startswith("\\"):
            return None
    if rest in ("", "\\"):
        return drive, ()
    parts = tuple(rest[1:].split("\\"))
    if any(_windows_component(part) is None for part in parts):
        return None
    return drive, parts


def _posix_lexical_parts(value: str) -> tuple[str, tuple[str, ...]] | None:
    if not value or _has_control_characters(value):
        return None
    if not value.startswith("/") or value.startswith("//"):
        return None
    parts = tuple(part for part in value.split("/") if part)
    if any(part in {".", ".."} for part in parts):
        return None
    return "/", parts


def _posix_direct_child(current: Path, part: str) -> Path | None:
    """Accept one POSIX component only when it is exactly one child of current."""
    if not part or part in {".", ".."} or "/" in part or _has_control_characters(part):
        return None
    child = current / part
    if child.parent != current or child.name != part:
        return None
    return child


def _lexical_parts(value: str, *, windows: bool) -> tuple[str, tuple[str, ...]] | None:
    if windows:
        # Unit tests on POSIX hosts use tmp_path strings to exercise Windows 8.3
        # logic without a Windows filesystem.
        if sys.platform != "win32" and value.startswith("/") and not value.startswith("//"):
            return _posix_lexical_parts(value)
        return _windows_lexical_parts(value)
    return _posix_lexical_parts(value)


def _raw_absolute_path(value: str, *, windows: bool) -> tuple[str, tuple[str, ...]] | None:
    """Validate an absolute path string before ``Path`` can normalize it."""
    if not value or _has_control_characters(value):
        return None
    if value.endswith(("/", "\\") if windows else "/"):
        return None
    if windows:
        return _windows_lexical_parts(value)
    if not value.startswith("/") or value.startswith("//"):
        return None
    parts = tuple(value[1:].split("/"))
    if any(not part or part in {".", ".."} for part in parts):
        return None
    return "/", parts


def _raw_relative_path(value: str) -> tuple[str, ...] | None:
    """Validate a relative path string before ``Path`` can normalize it."""
    if not value or _has_control_characters(value):
        return None
    if value.startswith(("/", "\\")) or value.endswith(("/", "\\")):
        return None
    parts = tuple(value.replace("\\", "/").split("/"))
    if any(_windows_component(part) is None for part in parts):
        return None
    return parts


def _raw_acp_path(value: object, *, windows: bool) -> bool:
    if not isinstance(value, str) or not value:
        return False
    return (
        _raw_absolute_path(value, windows=windows) is not None
        or _raw_relative_path(value) is not None
    )


@dataclass(frozen=True)
class _LocalPathBoundary:
    windows: bool
    resolved: Path
    entry: os.stat_result
    form: str
    unc: bool
    anchor: str
    components: tuple[str, ...]
    aliases: tuple[frozenset[str], ...]


def _windows_prefix(anchor: str, parts: Sequence[str]) -> str:
    if anchor.startswith("\\\\"):
        return anchor + ("\\" + "\\".join(parts) if parts else "")
    return anchor + "\\" + "\\".join(parts)


def _local_path_boundary(root: Path, *, windows: bool | None = None) -> _LocalPathBoundary | None:
    if windows is None:
        windows = sys.platform == "win32"
    try:
        resolved = root.resolve(strict=True)
        entry = os.lstat(resolved)
        parsed = _lexical_parts(str(resolved), windows=windows)
        if parsed is None:
            return None
        anchor, components = parsed
        if windows:
            if sys.platform == "win32":
                # Path.resolve uses GetFinalPathNameByHandleW and therefore
                # already returns the long canonical path for an existing root.
                form = ntpath.normcase(ntpath.normpath(str(resolved)))
            else:
                form = ntpath.normcase(ntpath.normpath(str(resolved).replace("/", "\\")))
        else:
            form = os.path.normcase(os.path.normpath(str(resolved)))
        if _is_link_or_reparse(entry) or not stat.S_ISDIR(entry.st_mode):
            return None
        if windows:
            aliases_list: list[frozenset[str]] = []
            for index in range(1, len(components) + 1):
                names = {components[index - 1]}
                if sys.platform == "win32":
                    prefix = _windows_prefix(anchor, components[:index])
                    short = _windows_short_path(Path(prefix))
                    parsed_short = _windows_lexical_parts(short) if short else None
                    if (
                        parsed_short is not None
                        and parsed_short[0].startswith("\\\\") == anchor.startswith("\\\\")
                        and _windows_prefix_equal(parsed_short[0], anchor)
                        and len(parsed_short[1]) == index
                    ):
                        names.add(parsed_short[1][-1])
                aliases_list.append(frozenset(names))
            aliases = tuple(aliases_list)
            unc = anchor.startswith("\\\\")
        else:
            aliases = tuple(frozenset({part}) for part in components)
            unc = False
    except (OSError, RuntimeError, ValueError):
        return None
    return _LocalPathBoundary(
        windows=windows,
        resolved=resolved,
        entry=entry,
        form=form,
        unc=unc,
        anchor=anchor,
        components=components,
        aliases=aliases,
    )


def _lexical_path_precheck(path: Path, boundary: _LocalPathBoundary) -> bool:
    """Pure lexical syntax/anchor check before any trusted-root alias lookup."""
    parsed = _lexical_parts(str(path), windows=boundary.windows)
    if parsed is None:
        return False
    anchor, components = parsed
    if boundary.windows:
        if anchor.startswith("\\\\") != boundary.unc:
            return False
        if not _windows_prefix_equal(anchor, boundary.anchor):
            return False
        return len(components) >= len(boundary.components)
    return anchor == boundary.anchor and len(components) >= len(boundary.components)


def _local_path_precheck(path: Path, boundary: _LocalPathBoundary) -> bool:
    """Check both lexical syntax and the trusted root component prefix."""
    if not _lexical_path_precheck(path, boundary):
        return False
    parsed = _lexical_parts(str(path), windows=boundary.windows)
    assert parsed is not None
    components = parsed[1]
    if boundary.windows:
        return all(
            any(
                _windows_component_equal(components[index], alias)
                for alias in allowed
            )
            for index, allowed in enumerate(boundary.aliases)
        )
    return components[: len(boundary.components)] == boundary.components


def _windows_direct_child(current: Path, expanded: str) -> Path | None:
    """Accept a single-step name or expanded path only as exactly one child of current."""
    parsed_expanded = _lexical_parts(expanded, windows=True)
    parsed_current = _lexical_parts(str(current), windows=True)
    if parsed_expanded is None or parsed_current is None:
        return None
    expanded_anchor, expanded_parts = parsed_expanded
    current_anchor, current_parts = parsed_current
    if any(_windows_component(part) is None for part in (*expanded_parts, *current_parts)):
        return None
    if expanded_anchor.startswith("\\\\") != current_anchor.startswith("\\\\"):
        return None
    if not _windows_prefix_equal(expanded_anchor, current_anchor):
        return None
    if len(expanded_parts) != len(current_parts) + 1:
        return None
    if not all(
        _windows_component_equal(left, right)
        for left, right in zip(expanded_parts[:-1], current_parts, strict=True)
    ):
        return None
    long_name = _windows_component(expanded_parts[-1])
    if long_name is None:
        return None
    child = current / long_name
    if child.parent != current or child.name != long_name:
        return None
    parsed_child = _lexical_parts(str(child), windows=True)
    if parsed_child is None:
        return None
    child_anchor, child_parts = parsed_child
    if (
        child_anchor.startswith("\\\\") != current_anchor.startswith("\\\\")
        or not _windows_prefix_equal(child_anchor, current_anchor)
        or child_parts != (*current_parts, long_name)
    ):
        return None
    return child


def _resolve_local_candidate(
    path: Path, boundary: _LocalPathBoundary
) -> tuple[Path, os.stat_result, tuple[str, ...]] | None:
    """Resolve a candidate under the trusted root one verified component at a time.

    Each parent is stat'ed without following links before GetLongPathNameW can
    see the next single-step child. A link/reparse component is rejected before
    any expansion of that component or anything below it.
    """
    try:
        if not _local_path_precheck(path, boundary):
            return None
        parsed = _lexical_parts(str(path), windows=boundary.windows)
        if parsed is None:
            return None
        components = parsed[1]
        relative_parts = components[len(boundary.components):]
        current = boundary.resolved
        entry = boundary.entry
        for part in relative_parts:
            parent_entry = os.lstat(current)
            if _is_link_or_reparse(parent_entry):
                return None
            if boundary.windows:
                if _windows_component(part) is None:
                    return None
                candidate = _windows_direct_child(current, str(current / part))
            else:
                candidate = _posix_direct_child(current, part)
            if candidate is None:
                return None
            candidate_entry = os.lstat(candidate)
            if _is_link_or_reparse(candidate_entry):
                return None
            if boundary.windows:
                expanded = _windows_long_path(candidate)
                if expanded is None:
                    return None
                child = _windows_direct_child(current, expanded)
                if child is None:
                    return None
                child_entry = os.lstat(child)
                if _is_link_or_reparse(child_entry):
                    return None
                current = child
                entry = child_entry
            else:
                current = candidate
                entry = candidate_entry
        return current, entry, relative_parts
    except (OSError, RuntimeError, ValueError):
        return None


def _local_path_form_in_boundary(path: Path, boundary: _LocalPathBoundary) -> str | None:
    try:
        resolved_candidate = _resolve_local_candidate(path, boundary)
        if resolved_candidate is None:
            return None
        current, _entry, _parts = resolved_candidate
        if boundary.windows:
            return ntpath.normcase(ntpath.normpath(str(current)))
        return os.path.normcase(os.path.normpath(str(current)))
    except (OSError, RuntimeError, ValueError):
        return None


def _local_path_form(
    path: Path,
    *,
    windows: bool | None = None,
    root: Path | None = None,
    boundary: _LocalPathBoundary | None = None,
) -> str | None:
    """Return a comparison form with 8.3 components expanded and links untouched.

    Windows expansion requires a trusted workspace boundary. Without one the
    path is rejected after pure lexical checks so an untrusted path can never
    trigger GetLongPathNameW (including SMB lookups).
    """
    if windows is None:
        windows = sys.platform == "win32"
    if boundary is not None:
        if boundary.windows != windows:
            return None
        return _local_path_form_in_boundary(path, boundary)
    if root is not None:
        boundary = _local_path_boundary(root, windows=windows)
        if boundary is None:
            return None
        return _local_path_form_in_boundary(path, boundary)
    if _lexical_parts(str(path), windows=windows) is None:
        return None
    if windows:
        return None
    return os.path.normcase(os.path.normpath(str(path)))


def _local_read_paths(values: object, root: Path) -> list[str]:
    if not isinstance(values, list) or not 1 <= len(values) <= 20:
        return []
    try:
        boundary = _local_path_boundary(root)
        if boundary is None:
            return []
        root_form_path = Path(boundary.form)
    except (OSError, RuntimeError, ValueError):
        return []
    root_resolved = boundary.resolved
    root_entry = boundary.entry
    relative: list[str] = []
    for value in values:
        if not isinstance(value, str) or not value:
            return []
        if _raw_absolute_path(value, windows=boundary.windows) is None:
            return []
        try:
            path = Path(value)
            if not _local_path_precheck(path, boundary):
                return []
            form = _local_path_form(path, boundary=boundary)
            if form is None:
                return []
            expanded = Path(form)
            if not expanded.is_relative_to(root_form_path):
                return []
            parts = expanded.relative_to(root_form_path).parts
            if not parts or any(part in ("", ".", "..") for part in parts):
                return []
            current = root_resolved
            entry = root_entry
            for part in parts:
                current = current / part
                entry = os.lstat(current)
                if _is_link_or_reparse(entry):
                    return []
            if not stat.S_ISREG(entry.st_mode):
                return []
            resolved = path.resolve(strict=True)
            resolved_entry = os.lstat(resolved)
            resolved_form = _local_path_form(resolved, boundary=boundary)
            if (
                resolved_form is None
                or resolved_form != form
                or _is_link_or_reparse(resolved_entry)
                or not stat.S_ISREG(resolved_entry.st_mode)
                or not resolved.is_file()
                or not resolved.is_relative_to(root_resolved)
            ):
                return []
            relative.append(resolved.relative_to(root_resolved).as_posix())
        except (OSError, RuntimeError, ValueError):
            return []
    return relative


def _codex_read_scope(profile: object) -> tuple[list[object], dict[str, object]]:
    if not isinstance(profile, dict) or set(profile) - {"fileSystem", "network"}:
        return [], {}
    fs = profile.get("fileSystem")
    network = profile.get("network")
    if (
        network not in (None, {}, {"enabled": None}, {"enabled": False})
        or not isinstance(fs, dict)
        or set(fs) - {"read", "write", "entries", "globScanMaxDepth"}
        or fs.get("write") not in (None, [])
        or fs.get("globScanMaxDepth") is not None
    ):
        return [], {}
    entries, legacy = fs.get("entries"), fs.get("read")
    if entries in (None, []) and isinstance(legacy, list):
        return legacy, {"fileSystem": {"read": legacy}}
    if not isinstance(entries, list) or legacy not in (None, []):
        return [], {}
    paths = []
    read_entries = []
    for entry in entries:
        if not isinstance(entry, dict) or entry.get("access") != "read":
            return [], {}
        path = entry.get("path")
        if not isinstance(path, dict) or path.get("type") != "path":
            return [], {}
        paths.append(path.get("path"))
        read_entries.append({"access": "read", "path": {"type": "path", "path": path.get("path")}})
    return paths, {"fileSystem": {"entries": read_entries}}


class _Stdio:
    def __init__(
        self,
        process: subprocess.Popen[bytes],
        deadline: float,
        cancellation: threading.Event,
        progress: Callable[[str], None],
        cwd: Path,
    ) -> None:
        self.process = process
        self.deadline = deadline
        self.cancellation = cancellation
        self.progress = progress
        self.messages: queue.Queue[dict[str, Any] | None] = queue.Queue(maxsize=128)
        self.stderr: bytes = b""
        self.seq = 0
        self.stage = "initialize"
        self.event: Callable[[str, dict[str, Any]], None] = lambda *_: None
        self.on_cancel: Callable[[], None] = lambda: None
        self.cwd = cwd.resolve()
        self.agent: ProtocolAgent | None = None
        self.permission: AgentPermissionHandler | None = None
        self.tool_titles: dict[str, str] = {}
        self.session_id: str | None = None
        self.model: str | None = None
        self.turn_id: str | None = None
        self.exit_code: int | None = None
        self.closed = threading.Event()
        self.readers = [
            threading.Thread(target=self._read_stdout, daemon=True),
            threading.Thread(target=self._read_stderr, daemon=True),
        ]
        for reader in self.readers:
            reader.start()

    def _enqueue(self, value: dict[str, Any] | None) -> None:
        while not self.closed.is_set():
            try:
                self.messages.put(value, timeout=0.1)
                return
            except queue.Full:
                pass

    def _read_stdout(self) -> None:
        assert self.process.stdout is not None
        try:
            while line := self.process.stdout.readline(2_000_001):
                if len(line) > 2_000_000:
                    break
                with suppress(UnicodeError, ValueError):
                    message = json.loads(line)
                    if isinstance(message, dict):
                        self._enqueue(message)
        except OSError:
            pass
        finally:
            self._enqueue(None)

    def _read_stderr(self) -> None:
        assert self.process.stderr is not None
        with suppress(OSError):
            while block := os.read(self.process.stderr.fileno(), 4096):
                self.stderr = (self.stderr + block)[-16_000:]

    def send(self, **message: object) -> None:
        assert self.process.stdin is not None
        try:
            self.process.stdin.write(json.dumps({"jsonrpc": "2.0", **message}).encode() + b"\n")
            self.process.stdin.flush()
        except OSError as exc:
            raise _failure("EXIT", f"The Agent closed stdio during {self.stage}.") from exc

    def request(self, method: str, **params: object) -> dict[str, Any]:
        self.stage = method
        self.progress(method)
        self.seq += 1
        self.send(id=self.seq, method=method, params=params)
        while True:
            reply = self.receive()
            if reply.get("id") == self.seq and "method" not in reply:
                if "error" in reply:
                    error = reply["error"]
                    message = (
                        error.get("message", "RPC rejected") if isinstance(error, dict) else error
                    )
                    raise _failure("RPC", f"{method}: {str(message)[:500]}")
                result = reply.get("result")
                if isinstance(result, dict):
                    return result
                raise _failure("RPC", f"{method} returned an invalid result.")

    def receive(self) -> dict[str, Any]:
        while True:
            if self.cancellation.is_set():
                with suppress(AgentRunError):
                    self.on_cancel()
                raise _failure("CANCELLED", "The Agent task was cancelled.")
            remaining = self.deadline - time.monotonic()
            if remaining <= 0:
                with suppress(AgentRunError):
                    self.on_cancel()
                raise _failure("TIMEOUT", f"The Agent timed out during {self.stage}.")
            try:
                message = self.messages.get(timeout=min(remaining, 0.2))
            except queue.Empty:
                continue
            if message is None:
                with suppress(subprocess.TimeoutExpired):
                    self.exit_code = self.process.wait(timeout=min(remaining, 0.2))
                raise _failure("EXIT", f"The Agent stopped responding during {self.stage}.")
            method = message.get("method")
            params = message.get("params", {})
            if isinstance(method, str) and isinstance(params, dict):
                if "id" in message:
                    self._respond(message["id"], method, params)
                else:
                    self._remember_tool_call(method, params)
                    self.event(method, params)
            return message

    def _remember_tool_call(self, method: str, params: dict[str, Any]) -> None:
        if method != "session/update" or params.get("sessionId") != self.session_id:
            return
        update = params.get("update")
        if not isinstance(update, dict) or update.get("sessionUpdate") not in {
            "tool_call",
            "tool_call_update",
        }:
            return
        tool_id = update.get("toolCallId")
        title = update.get("title")
        if isinstance(tool_id, str) and isinstance(title, str):
            self.tool_titles[tool_id] = title[:200]
            if len(self.tool_titles) > 128:
                del self.tool_titles[next(iter(self.tool_titles))]

    def _decide(self, title: object, paths: list[object]) -> bool:
        read_paths = _local_read_paths(paths, self.cwd)
        if self.permission is None or self.agent is None:
            return False
        label = " ".join(title.split())[:200] if isinstance(title, str) else ""
        self.progress("Waiting for author permission")
        decision = self.permission(
            AgentPermissionPrompt(
                request_id=uuid4(),
                agent=self.agent,
                title=label or "Agent tool permission",
                read_paths=read_paths,
            ),
            self.deadline,
        )
        accepted = (
            decision is AgentPermissionChoice.ALLOW_ONCE
            and bool(read_paths)
            and not self.cancellation.is_set()
            and time.monotonic() < self.deadline
            and _local_read_paths(paths, self.cwd) == read_paths
        )
        if accepted:
            self.progress("Author approved the displayed read scope")
        return accepted

    def _acp_permission(self, params: dict[str, Any]) -> tuple[bool, dict[str, object]]:
        cancelled: dict[str, object] = {"outcome": {"outcome": "cancelled"}}
        if self.session_id is None or params.get("sessionId") != self.session_id:
            return False, cancelled
        update = params.get("toolCall")
        call = update if isinstance(update, dict) else {}
        tool_id = call.get("toolCallId")
        cached_title = self.tool_titles.get(tool_id) if isinstance(tool_id, str) else None
        options = params.get("options")
        ids: dict[str, str] = {}
        if isinstance(options, list):
            for option in options:
                if not isinstance(option, dict):
                    ids.clear()
                    break
                kind, option_id = option.get("kind"), option.get("optionId")
                if (
                    not isinstance(kind, str)
                    or not isinstance(option_id, str)
                    or not option_id
                    or kind in ids
                    or option_id in ids.values()
                ):
                    ids.clear()
                    break
                ids[kind] = option_id
        locations = call.get("locations")
        raw_input = call.get("rawInput")
        paths: list[object] = []
        if (
            "allow_once" in ids
            and call.get("kind") == "read"
            and (call.get("name") or call.get("title")) == "read"
            and isinstance(raw_input, dict)
            and isinstance(locations, list)
            and not (raw_input.keys() - {"path", "filePath", "filepath", "offset", "limit"})
        ):
            targets = [
                raw_input[key] for key in ("path", "filePath", "filepath") if key in raw_input
            ]
            if (
                len(targets) == len(locations) == 1
                and isinstance(locations[0], dict)
                and isinstance(targets[0], str)
                and isinstance(locations[0].get("path"), str)
            ):
                try:
                    boundary = _local_path_boundary(self.cwd)
                    if (
                        boundary is not None
                        and _raw_acp_path(targets[0], windows=boundary.windows)
                        and _raw_acp_path(locations[0]["path"], windows=boundary.windows)
                    ):
                        target = Path(targets[0])
                        if not target.anchor:
                            target = self.cwd / target
                        location = Path(locations[0]["path"])
                        if _local_path_precheck(target, boundary) and _local_path_precheck(
                            location, boundary
                        ):
                            target_form = _local_path_form(target, boundary=boundary)
                            location_form = _local_path_form(location, boundary=boundary)
                            if target_form is not None and target_form == location_form:
                                paths = [str(target)]
                except (OSError, RuntimeError, ValueError):
                    paths = []
        accepted = self._decide(call.get("title") or cached_title, paths)
        choice = "allow_once" if accepted else "reject_once"
        if choice in ids and not self.cancellation.is_set() and time.monotonic() < self.deadline:
            return accepted, {"outcome": {"outcome": "selected", "optionId": ids[choice]}}
        return False, cancelled

    def _respond(self, request_id: object, method: str, params: dict[str, Any]) -> None:
        accepted = False
        result: dict[str, object]
        if method == "session/request_permission":
            accepted, result = self._acp_permission(params)
        elif method in _CODEX_APPROVALS:
            bound = self.session_id is not None and params.get("threadId") == self.session_id
            if method == "item/permissions/requestApproval":
                paths, grant = _codex_read_scope(params.get("permissions"))
                accepted = bound and self._decide(params.get("reason"), paths)
                result = {"permissions": grant if accepted else {}, "scope": "turn"}
            else:
                if bound:
                    self._decide(params.get("reason") or method, [])
                result = {"decision": "decline"}
        elif method == "item/tool/requestUserInput":
            result = {"answers": {}}
        else:
            self.send(id=request_id, error={"code": -32601, "message": "Unsupported by PaperFlow"})
            return
        if accepted:
            self.send(id=request_id, result=result)
            return
        with suppress(AgentRunError):
            self.send(id=request_id, result=result)
            self.on_cancel()
        if self.cancellation.is_set():
            raise _failure("CANCELLED", "The Agent task was cancelled.")
        if time.monotonic() >= self.deadline:
            raise _failure("TIMEOUT", "The Agent timed out waiting for author permission.")
        raise _failure("PERMISSION_DENIED", f"Permission denied during {method}.")


@contextmanager
def _isolated_directory(prefix: str) -> Iterator[Path]:
    folder = tempfile.TemporaryDirectory(prefix=prefix)
    try:
        yield Path(folder.name)
    finally:
        for attempt in range(5):
            try:
                # Wait for a Windows child to release its current working directory.
                folder.cleanup()
                break
            except PermissionError as exc:
                if attempt == 4:
                    raise _failure(
                        "CLEANUP",
                        f"Could not release Agent directory {folder.name}.",
                    ) from exc
                time.sleep(0.2 * (attempt + 1))


@contextmanager
def _connect(
    argv: list[str],
    cwd: Path,
    cancellation: threading.Event,
    progress: Callable[[str], None],
    deadline: float,
    env: dict[str, str] | None = None,
) -> Iterator[_Stdio]:
    windows = sys.platform == "win32"
    # Assign the launcher to a kill-on-close job before the Agent can spawn tools.
    command = cli_command(AGENT_LAUNCH_ARGUMENT, *argv) if windows else argv
    try:
        process = subprocess.Popen(
            command,
            cwd=cwd,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            shell=False,
            start_new_session=not windows,
            env=env,
            creationflags=subprocess.CREATE_NO_WINDOW if windows else 0,
        )
    except OSError as exc:
        raise _failure("START", f"Could not start the Agent: {exc}") from exc
    client = _Stdio(process, deadline, cancellation, progress, cwd)
    try:
        yield client
    finally:
        client.closed.set()
        with suppress(OSError):
            if not windows or process.poll() is None:
                _stop_process_tree(process)
        with suppress(subprocess.TimeoutExpired):
            process.wait(timeout=3)
        for reader in client.readers:
            reader.join(timeout=1)
        for pipe in (process.stdin, process.stdout, process.stderr):
            if pipe is not None:
                pipe.close()


def _model_options(options: list[dict[str, Any]]) -> tuple[str | None, list[str]]:
    for option in options:
        if option.get("category") == "model":
            values = [
                entry["value"]
                for group in option.get("options", [])
                for entry in group.get("options", [group])
                if isinstance(entry.get("value"), str)
            ]
            return option.get("currentValue"), values
    return None, []


def _open_acp(
    client: _Stdio,
    cwd: Path,
    mcp: list[dict[str, Any]],
    selected: str | None,
) -> tuple[str, list[str]]:
    info = client.request("initialize", protocolVersion=1, clientCapabilities={})
    if info.get("protocolVersion") != 1:
        raise _failure("RPC", "The Agent did not negotiate ACP version 1.")
    session = client.request("session/new", cwd=str(cwd), mcpServers=mcp)
    client.session_id = session["sessionId"]
    client.on_cancel = lambda: client.send(
        method="session/cancel",
        params={"sessionId": client.session_id},
    )
    options = session.get("configOptions", [])
    current, models = _model_options(options)
    if not current:
        legacy = session.get("models", {})
        current = legacy.get("currentModelId")
        models = [entry["modelId"] for entry in legacy.get("availableModels", [])]
    model_option = next((o for o in options if o.get("category") == "model"), None)
    if selected and (model_option is not None or selected != current):
        if selected not in models or model_option is None:
            raise _failure("MODEL", f"The Agent cannot select model {selected!r} in this session.")
        updated = client.request(
            "session/set_config_option",
            sessionId=client.session_id,
            configId=model_option["id"],
            value=selected,
        )
        options=updated.get("configOptions",[])
        current, _ = _model_options(options)
        if current != selected:
            raise _failure("MODEL", f"The Agent did not confirm model {selected!r}.")
    if not current:
        raise _failure("MODEL", "The Agent did not identify its active model.")
    from paperflow.core.model_catalog import requested_effort

    effort = requested_effort.get()
    if effort and selected and client.agent == ProtocolAgent.OPENCODE:
        setting = next(
            (
                opt
                for opt in options
                if opt.get("category") == "thought_level" or opt.get("id") == "effort"
            ),
            None,
        )
        if not setting or effort not in [v.get("value") for v in setting.get("options", [])]:
            raise _failure("MODEL", "Unsupported reasoning effort for the selected model.")
        updated = client.request(
            "session/set_config_option",
            sessionId=client.session_id,
            configId=setting["id"],
            value=effort,
        )
        options = updated.get("configOptions", [])
        if _model_options(options)[0] != selected or not any(
            opt.get("id") == setting["id"] and opt.get("currentValue") == effort for opt in options
        ):
            raise _failure("MODEL", "The Agent did not confirm the requested model and effort.")
    client.model = current
    return current, models


def _open_codex(client: _Stdio) -> None:
    from paperflow import __version__

    client.request("initialize", clientInfo={"name": "paperflow", "version": __version__})
    client.send(method="initialized")


def _prepare(
    argv: list[str],
    config: ProtocolAgentConfig,
    cwd: Path,
    workspace: Path,
    slot: str | None,
    restricted: bool = False,
    figure_auth_path: Path | None = None,
) -> list[dict[str, Any]]:
    entry = Path(sys.executable).with_name("pf.exe" if sys.platform == "win32" else "pf")
    command, *args = [str(entry)] if not is_bundled() and entry.is_file() else cli_command()
    args.extend(["mcp", "serve", "--workspace", str(workspace)])
    if slot is not None:
        args.extend(["--slot", slot])
    args.append("--read-only")
    if figure_auth_path is not None:
        args.extend(["--figure-auth", str(figure_auth_path)])
        if restricted:
            args.append("--figures-only")

    if restricted:
        allowed_tools = ["read_figure_image"] if figure_auth_path is not None else []
    else:
        allowed_tools = (
            [*LOOKUPS, "read_figure_image"] if figure_auth_path is not None else list(LOOKUPS)
        )

    if config.agent is ProtocolAgent.CODEX:
        if not allowed_tools:
            return []
        key = f"mcp_servers.{MCP_SERVER}"
        argv.extend(
            [
                "-c",
                f"{key}.command={json.dumps(command)}",
                "-c",
                f"{key}.args={json.dumps(args, ensure_ascii=False)}",
                "-c",
                f"{key}.required=true",
                "-c",
                f"{key}.enabled_tools={json.dumps(allowed_tools)}",
                "-c",
                f'{key}.default_tools_approval_mode="approve"',
            ]
        )
        return []
    if config.agent is ProtocolAgent.ANTIGRAVITY:
        config_directory = cwd / ".agents"
        agent_directory = config_directory / "agents"
        agent_directory.mkdir(parents=True)
        # Native --sandbox still inherits the user's terminal policy. Select a
        # workspace-local main agent with lookup-only capabilities for candidates.
        (agent_directory / "paperflow-candidate.md").write_text(
            "---\nname: paperflow-candidate\ndescription: PaperFlow writing candidate\n"
            "mainAgent: true\nsubagent: false\ncommandExecutionPolicy: off\ntools: []\n---\n"
            "Use the PaperFlow evidence MCP lookups. Return the candidate in your final answer.\n",
            encoding="utf-8",
            newline="\n",
        )
        argv.extend(["--agent", "paperflow-candidate"])
        document = (
            {
                "mcpServers": {
                    MCP_SERVER: {
                        "command": command,
                        "args": args,
                        "enabledTools": allowed_tools,
                        "alwaysAllow": allowed_tools,
                    }
                }
            }
            if allowed_tools
            else {"mcpServers": {}}
        )
        (config_directory / "mcp_config.json").write_text(
            json.dumps(document, ensure_ascii=False),
            encoding="utf-8",
        )
    else:
        (cwd / "opencode.json").write_text(
            json.dumps(
                {
                    "permissions": [
                        {"action": "*", "resource": "*", "effect": "ask"},
                        {"action": f"{MCP_SERVER}_*", "resource": "*", "effect": "allow"},
                    ],
                }
            ),
            encoding="utf-8",
        )
    if not allowed_tools:
        return []
    return [{"name": MCP_SERVER, "command": command, "args": args, "env": []}]


def probe_protocol(config: ProtocolAgentConfig) -> dict[str, object]:
    with (
        _isolated_directory("PaperFlow Agent ") as cwd,
        _connect(
            _argv(config), cwd, threading.Event(), lambda _: None, time.monotonic() + 15
        ) as client,
    ):
        if config.agent is ProtocolAgent.CODEX:
            _open_codex(client)
            listing = client.request("model/list")
            current = next((m["id"] for m in listing["data"] if m.get("isDefault")), None)
            models = [item["id"] for item in listing["data"]]
        else:
            current, models = _open_acp(client, cwd, [], None)
    return {"agent": config.agent.value, "default_model": current, "models": models}


def _turn(
    client: _Stdio,
    config: ProtocolAgentConfig,
    cwd: Path,
    mcp: list[dict[str, Any]],
    prompt: str,
    limit: int,
    *,
    local_images: Sequence[AgentImageAttachment] = (),
) -> str:
    chunks: list[str] = []
    length = 0
    completed: dict[str, Any] | None = None
    last_codex_message: str | None = None

    def append(text: object) -> None:
        nonlocal length
        if isinstance(text, str):
            length += len(text)
            if length > limit:
                raise _failure("OUTPUT_TOO_LARGE", f"The Agent exceeded {limit} output characters.")
            chunks.append(text)

    def event(method: str, params: dict[str, Any]) -> None:
        nonlocal completed, last_codex_message
        if method == "session/update" and params.get("sessionId") == client.session_id:
            update = params.get("update", {})
            kind = update.get("sessionUpdate")
            if kind == "agent_message_chunk":
                append(update.get("content", {}).get("text"))
            elif kind in {"tool_call", "tool_call_update"}:
                client.progress("Agent tool " + str(update.get("status", "started")))
            elif isinstance(kind, str) and "retry" in kind.lower():
                client.progress("Agent provider retry")
        elif params.get("threadId") == client.session_id:
            if method == "item/completed" and params.get("item", {}).get("type") == "agentMessage":
                item = params["item"]
                if item.get("phase") != "commentary" and isinstance(item.get("text"), str):
                    last_codex_message = item["text"]
            elif method == "turn/completed":
                completed = params.get("turn")
            elif method == "item/started":
                client.progress("Agent item started")

    client.event = event
    if config.agent is ProtocolAgent.CODEX:
        _open_codex(client)
        params: dict[str, object] = {
            "cwd": str(cwd),
            "approvalPolicy": "on-request",
            "sandbox": "read-only",
            "ephemeral": True,
        }
        if config.model:
            params["model"] = config.model
        thread = client.request("thread/start", **params)
        client.session_id = thread["thread"]["id"]
        client.model = thread["model"]
        if config.model and config.model != client.model:
            raise _failure("MODEL", "Codex did not confirm the selected model.")
        client.progress(f"Codex started with {client.model}")
        turn_input: list[dict[str, object]] = [{"type": "text", "text": prompt}]
        for img in local_images:
            turn_input.append({"type": "localImage", "path": str(img.file_path.resolve())})
        from paperflow.core.model_catalog import confirmed_model, requested_effort
        confirmed_model.set(client.model)
        effort = requested_effort.get()
        turn = client.request(
            "turn/start",
            **({"effort":effort} if effort else {}),
            threadId=client.session_id,
            input=turn_input,
        )
        client.turn_id = turn["turn"]["id"]
        client.stage = "turn/completed"
        client.on_cancel = lambda: client.send(
            method="turn/interrupt",
            id=-1,
            params={"threadId": client.session_id, "turnId": client.turn_id},
        )
        while completed is None:
            client.receive()
        if completed.get("status") != "completed":
            info = completed.get("error") or {}
            raise _failure("TURN", f"Codex turn failed: {str(info.get('message', ''))[:500]}")
        append(last_codex_message)
    else:
        from paperflow.core.model_catalog import confirmed_model
        _open_acp(client, cwd, mcp, config.model)
        confirmed_model.set(client.model)
        client.progress(f"{config.agent.value} started with {client.model}")
        result = client.request(
            "session/prompt",
            sessionId=client.session_id,
            prompt=[{"type": "text", "text": prompt}],
        )
        if result.get("stopReason") != "end_turn":
            raise _failure("TURN", f"ACP stopped with {result.get('stopReason')!r}.")
    answer = "".join(chunks)
    if not answer.strip():
        raise _failure("OUTPUT_MISSING", "The Agent completed without returning a candidate.")
    return answer


def _write_figure_grant(
    run_dir: Path,
    workspace: Path,
    task_id: str | None,
    images: Sequence[AgentImageAttachment] | None,
    timeout_seconds: float,
    direct: bool = False,
) -> tuple[Path | None, Path | None, list[AgentImageAttachment]]:
    if not images:
        return None, None, []
    valid = [img for img in images if img.mime_type.lower() in RASTER_IMAGE_MIMES]
    for img in valid:
        checked_image_bytes(workspace, img)
    if direct or not valid:
        return None, None, valid
    grant_path = run_dir / "figure-grant.json"
    audit_log_path = run_dir / "figure-tool-calls.jsonl"
    expires_at = (
        (datetime.now(UTC) + timedelta(seconds=max(60.0, timeout_seconds + 30.0)))
        .isoformat(timespec="seconds")
        .replace("+00:00", "Z")
    )
    payload = {
        "workspace": str(workspace.resolve()),
        "task_id": task_id or run_dir.name,
        "expires_at": expires_at,
        "revoked": False,
        "allowed_fig_keys": [img.fig_key for img in valid],
        "figures": {
            img.fig_key: {
                "rel_path": img.rel_path,
                "sha256": img.sha256,
                "mime_type": img.mime_type,
                "byte_size": img.byte_size,
            }
            for img in valid
        },
        "audit_log_path": str(audit_log_path),
    }
    grant_path.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8", newline="\n")
    return grant_path, audit_log_path, valid


def _read_figure_audit_log(audit_log_path: Path | None) -> list[str]:
    if audit_log_path is None or not audit_log_path.is_file():
        return []
    keys: list[str] = []
    for line in audit_log_path.read_text(encoding="utf-8", errors="replace").splitlines():
        line = line.strip()
        if not line:
            continue
        with suppress(json.JSONDecodeError):
            entry = json.loads(line)
            if isinstance(entry, dict) and entry.get("returned_image") is True:
                key = str(entry.get("fig_key") or "").strip()
                if key and key not in keys:
                    keys.append(key)
    return keys


def run_protocol(
    workspace: Path,
    slot: str | None,
    prompt: str,
    runtime_path: Path,
    runtime: AgentRuntimeConfig,
    *,
    cancellation: threading.Event | None = None,
    progress: Callable[[str], None] | None = None,
    permission: AgentPermissionHandler | None = None,
    working_dir_override: Path | None = None,
    model_override: str | None = None,
    images: Sequence[AgentImageAttachment] | None = None,
    task_id: str | None = None,
) -> AgentRunResult:
    config = runtime.protocol
    assert config is not None
    if model_override is not None:
        config = config.model_copy(update={"model": model_override})
    argv = _argv(config, runtime) if runtime.env else _argv(config)
    run_dir = _new_run_dir(workspace)
    grant_path, audit_log_path, valid_images = _write_figure_grant(
        run_dir, workspace, task_id, images, float(runtime.timeout_seconds),
        direct=config.agent is ProtocolAgent.CODEX,
    )
    started = time.monotonic()
    client: _Stdio | None = None
    failure: AgentRunError | None = None
    output = ""
    milestones: list[str] = []

    def log(message: str) -> None:
        milestones.append(message[:200])
        del milestones[:-200]
        if progress is not None:
            progress(message)

    try:
        if working_dir_override is not None:
            mcp = _prepare(
                argv,
                config,
                working_dir_override,
                workspace,
                slot,
                runtime._restricted_materials,
                figure_auth_path=grant_path,
            )
            with _connect(
                argv,
                working_dir_override,
                cancellation or threading.Event(),
                log,
                started + runtime.timeout_seconds,
                env={**os.environ, **runtime.env},
            ) as client:
                client.agent = config.agent
                client.permission = permission
                output = _turn(
                    client,
                    config,
                    working_dir_override,
                    mcp,
                    prompt,
                    runtime.max_output_chars,
                    local_images=valid_images if config.agent is ProtocolAgent.CODEX else (),
                )
        else:
            with _isolated_directory("PaperFlow Candidate ") as cwd:
                mcp = _prepare(
                    argv,
                    config,
                    cwd,
                    workspace,
                    slot,
                    runtime._restricted_materials,
                    figure_auth_path=grant_path,
                )
                with _connect(
                    argv,
                    cwd,
                    cancellation or threading.Event(),
                    log,
                    started + runtime.timeout_seconds,
                    env={**os.environ, **runtime.env},
                ) as client:
                    client.agent = config.agent
                    client.permission = permission
                    output = _turn(
                        client,
                        config,
                        cwd,
                        mcp,
                        prompt,
                        runtime.max_output_chars,
                        local_images=valid_images if config.agent is ProtocolAgent.CODEX else (),
                    )
    except AgentRunError as exc:
        failure = exc
    except (KeyError, TypeError, AttributeError, OSError) as exc:
        failure = _failure("RPC", f"Could not complete the stdio exchange: {exc}")
    finally:
        if grant_path is not None:
            with suppress(OSError):
                grant_path.unlink(missing_ok=True)
    tool_read_figures = _read_figure_audit_log(audit_log_path)
    stderr = client.stderr.decode("utf-8", errors="replace") if client else ""
    duration = time.monotonic() - started
    exit_code = (client.exit_code if client else None) if failure else 0
    identity: dict[str, object] = AgentTaskIdentity(
        workspace=str(workspace),
        slot_id=slot or "__workspace__",
        agent=config.agent,
        model=client.model if client else None,
        session_id=client.session_id if client else None,
        turn_id=client.turn_id if client else None,
        run_id=run_dir.name,
    ).model_dump(mode="json")
    if grant_path is not None:
        identity["tool_authorized"] = True
        identity["tool_authorized_figures"] = [img.fig_key for img in valid_images]
        identity["tool_invoked"] = bool(tool_read_figures)
        identity["tool_read_figures"] = tool_read_figures
    if config.agent is ProtocolAgent.CODEX and valid_images and client and client.turn_id:
        identity["transmitted_figures"] = [img.fig_key for img in valid_images]
    _record_run(
        run_dir,
        runtime_path=runtime_path,
        argv=argv,
        exit_code=exit_code,
        duration=duration,
        timed_out=bool(failure and failure.code == "ERR_AGENT_TIMEOUT"),
        stdout=output,
        stderr=stderr,
        output_path=None,
        identity=identity,
        error_code=failure.code if failure else None,
    )
    (run_dir / "protocol-progress.txt").write_text(
        "\n".join(milestones) + "\n",
        encoding="utf-8",
        newline="\n",
    )
    if failure:
        failure.details.update(
            identity,
            run_dir=str(run_dir),
            duration_seconds=round(duration, 3),
            exit_code=exit_code,
        )
        failure.stderr = stderr
        raise failure
    return AgentRunResult(
        tuple(argv),
        0,
        output,
        stderr,
        output,
        duration,
        run_dir,
        None,
        None,
        identity=identity,
    )
