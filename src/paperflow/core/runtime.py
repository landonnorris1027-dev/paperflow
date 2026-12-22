"""Shared entry points for a Python checkout and the bundled CLI."""

from __future__ import annotations

import ctypes
import os
import subprocess
import sys
from pathlib import Path

AGENT_LAUNCH_ARGUMENT = "--internal-agent-launch"
BUNDLED_MARKER_NAME = "paperflow-runtime.json"


def is_frozen() -> bool:
    return bool(getattr(sys, "frozen", False))


def is_bundled() -> bool:
    return is_frozen() or (
        Path(sys.executable).resolve().parent / BUNDLED_MARKER_NAME
    ).is_file()


def cli_command(*args: str) -> list[str]:
    if is_frozen():
        prefix = [sys.executable]
    elif is_bundled():
        prefix = [sys.executable, "-X", "utf8", "-m", "paperflow"]
    else:
        prefix = [sys.executable, "-m", "paperflow"]
    return [*prefix, *args]


def prepare_frozen_runtime() -> None:
    if is_frozen() and sys.platform == "win32":
        # Keep the bundle available to Python extensions without passing its DLL
        # search path to external tools such as Git or the author's local Agents.
        os.add_dll_directory(sys._MEIPASS)  # type: ignore[attr-defined]
        if not ctypes.windll.kernel32.SetDllDirectoryW(None):
            raise ctypes.WinError()


def launch_owned_agent(argv: list[str]) -> int:
    if sys.platform != "win32" or not argv:
        return 2
    from paperflow.core.windows_job import own_process_tree

    own_process_tree()
    return subprocess.run(argv, shell=False, check=False).returncode
