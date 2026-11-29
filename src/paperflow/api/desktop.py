"""Private stdio protocol between the desktop shell and its workbench process."""

from __future__ import annotations

import json
import os
import socket
import subprocess
import sys
import threading
from collections.abc import Callable
from contextlib import suppress
from pathlib import Path
from tempfile import TemporaryFile

import uvicorn

from paperflow.api.app import create_app
from paperflow.api.static import default_dist_dir
from paperflow.core.db import SCHEMA_VERSION, inspect_workspace

Frame = dict[str, object]


class DesktopServer(uvicorn.Server):
    def __init__(self, config: uvicorn.Config, ready: Callable[[], None]) -> None:
        super().__init__(config)
        self._ready = ready

    async def startup(self, sockets: list[socket.socket] | None = None) -> None:
        await super().startup(sockets)
        if self.started and not self.should_exit:
            self._ready()


def serve_desktop(
    workspace: Path,
    *,
    session_id: str,
    initialize: bool,
    offline: bool,
    papilot_source: Path | None,
) -> None:
    """Start a single socket-bound service and own its process lifetime."""
    workspace = workspace.resolve(strict=True)
    if not workspace.is_dir():
        raise OSError(f"Workspace is not a directory: {workspace}")

    protocol = sys.stdout
    sys.stdout = sys.stderr

    def send(frame: Frame) -> None:
        print(json.dumps(frame, ensure_ascii=True), file=protocol, flush=True)

    if sys.platform == "win32":
        from paperflow.core.windows_job import own_process_tree

        own_process_tree()

    # The controller closes the pipe on a failed launch. A killed controller also
    # closes it, even while application imports, inspection or a job are in progress.
    shutdown = threading.Event()
    server: DesktopServer | None = None
    application = None

    def control() -> None:
        for line in sys.stdin:
            command = line.strip()
            if command == "stop":
                shutdown.set()
                if server is not None:
                    server.should_exit = True
            elif application is not None:
                if command == "pause":
                    send({"event": "paused", "active": application.state.jobs.pause()})
                elif command == "resume":
                    application.state.jobs.resume()
                    send({"event": "resumed"})
        os._exit(1)

    threading.Thread(target=control, name="desktop-control", daemon=True).start()
    try:
        info = inspect_workspace(workspace)
        if not info.database_exists:
            if info.database_path.exists():
                raise OSError(f"Database path is not a file: {info.database_path}")
            if not initialize:
                send({"event": "uninitialized", "id": session_id, "workspace": str(workspace)})
                return
            subprocess.run(
                [sys.executable, "-m", "paperflow.cli", "init", "--workspace", str(workspace)],
                stdin=subprocess.DEVNULL,
                stdout=sys.stderr,
                stderr=sys.stderr,
                shell=False,
                check=True,
            )
            info = inspect_workspace(workspace)

        if info.schema_version != SCHEMA_VERSION:
            raise OSError(
                f"Incompatible workspace database: found schema {info.schema_version!r}, "
                f"expected {SCHEMA_VERSION!r}. Run pf doctor for details."
            )

        # Exercise permissions using the same directory where SQLite writes its WAL.
        for directory in (workspace, info.database_path.parent):
            with TemporaryFile(dir=directory):
                pass
        if not os.access(info.database_path, os.W_OK):
            raise PermissionError(f"Database is not writable: {info.database_path}")

        dist = default_dist_dir()
        if not (dist / "index.html").is_file():
            raise OSError(f"Missing production web assets in {dist}. Run npm run build in web/.")

        with socket.socket() as listener:
            if sys.platform == "win32":
                listener.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
            listener.bind(("127.0.0.1", 0))
            port = listener.getsockname()[1]
            application = create_app(
                workspace, port=port, dist_dir=dist, offline=offline, papilot_source=papilot_source
            )

            def ready() -> None:
                send(
                    {
                        "event": "ready",
                        "id": session_id,
                        "workspace": str(workspace),
                        "port": port,
                        "pid": os.getpid(),
                    }
                )

            server = DesktopServer(uvicorn.Config(application, proxy_headers=False), ready)
            if not shutdown.is_set():
                server.run(sockets=[listener])
    except Exception as exc:
        with suppress(OSError):
            send({"event": "error", "id": session_id, "message": str(exc)})
        raise
    finally:
        sys.stdout = protocol
