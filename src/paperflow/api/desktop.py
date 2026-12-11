"""Private stdio protocol between the desktop shell and its workbench process."""

from __future__ import annotations

import os
import socket
import subprocess
import sys
import threading
from collections.abc import Callable
from contextlib import closing, suppress
from pathlib import Path
from tempfile import TemporaryFile
from uuid import UUID

import uvicorn

from paperflow.api.app import create_app
from paperflow.api.static import default_dist_dir
from paperflow.core.db import SCHEMA_VERSION, connect_database, inspect_workspace
from paperflow.core.models import (
    DesktopEvent,
    DesktopFailure,
    DesktopPapilotClosed,
    DesktopPapilotFailure,
    DesktopPapilotOpened,
    DesktopPaused,
    DesktopReady,
    DesktopResumed,
    DesktopUninitialized,
)
from paperflow.core.runtime import cli_command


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
    dist_dir: Path | None = None,
) -> None:
    """Start a single socket-bound service and own its process lifetime."""
    workspace = workspace.resolve(strict=True)
    if not workspace.is_dir():
        raise OSError(f"Workspace is not a directory: {workspace}")

    from paperflow.core.papilot_session import PapilotSession

    source_setting = os.environ.get("PAPERFLOW_PAPILOT_SOURCE")
    papilot_source = papilot_source or (Path(source_setting) if source_setting else None)
    data_setting = os.environ.get("PAPERFLOW_PAPILOT_DATA")
    data_root = Path(data_setting).resolve() if data_setting else None
    papilot = PapilotSession(workspace, data_root, papilot_source) if data_root else None
    protocol = sys.stdout
    sys.stdout = sys.stderr

    def send(
        frame: DesktopReady
        | DesktopUninitialized
        | DesktopFailure
        | DesktopPaused
        | DesktopResumed
        | DesktopPapilotOpened
        | DesktopPapilotClosed
        | DesktopPapilotFailure,
    ) -> None:
        print(DesktopEvent(frame).model_dump_json(ensure_ascii=True), file=protocol, flush=True)

    if sys.platform == "win32":
        from paperflow.core.windows_job import own_process_tree

        own_process_tree()

    # The controller closes the pipe on a failed launch. A killed controller also
    # closes it, even while application imports, inspection or a job are in progress.
    shutdown = threading.Event()
    server: DesktopServer | None = None
    application = None

    def control() -> None:
        try:
            for line in sys.stdin:
                command, _, arguments = line.strip().partition(" ")
                request, _, payload = arguments.partition(" ")
                if command == "stop":
                    shutdown.set()
                    if server is not None:
                        server.should_exit = True
                elif application is not None and request:
                    if command == "pause":
                        active_count = (
                            application.state.jobs.pause()
                            + application.state.task_manager.active_count()
                        )
                        send(DesktopPaused(request=request, active=active_count))
                    elif command == "resume":
                        application.state.jobs.resume()
                        send(DesktopResumed(request=request))
                    elif command in {"papilot-open", "papilot-close"}:
                        try:
                            if papilot is None:
                                raise OSError("Papilot 隔离数据目录未配置。")
                            if command == "papilot-open":
                                opened = papilot.open(UUID(payload))
                                send(DesktopPapilotOpened.model_validate({
                                    "request": request, **opened,
                                }))
                            else:
                                papilot.close()
                                send(DesktopPapilotClosed(request=request))
                        except Exception as exc:
                            send(DesktopPapilotFailure(request=request, message=str(exc)))
        finally:
            os._exit(1)

    threading.Thread(target=control, name="desktop-control", daemon=True).start()
    try:
        info = inspect_workspace(workspace)
        if not info.database_exists:
            if info.database_path.exists():
                raise OSError(f"Database path is not a file: {info.database_path}")
            if not initialize:
                send(DesktopUninitialized(id=session_id, workspace=str(workspace)))
                return
            subprocess.run(
                cli_command("init", "--workspace", str(workspace)),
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
        with info.database_path.open("r+b"):
            pass
        with closing(
            connect_database(info.database_path, load_vector=False, must_exist=True)
        ) as db:
            db.execute("BEGIN IMMEDIATE")
            db.rollback()

        dist = (dist_dir or default_dist_dir()).resolve()
        if not (dist / "index.html").is_file():
            raise OSError(f"Missing production web assets in {dist}.")

        with socket.socket() as listener:
            if sys.platform == "win32":
                listener.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
            listener.bind(("127.0.0.1", 0))
            port = listener.getsockname()[1]
            application = create_app(
                workspace,
                port=port,
                dist_dir=dist,
                offline=offline,
                papilot_source=papilot_source,
                desktop_mode=True,
            )

            def ready() -> None:
                send(
                    DesktopReady(
                        id=session_id, workspace=str(workspace), port=port, pid=os.getpid()
                    )
                )

            server = DesktopServer(uvicorn.Config(application, proxy_headers=False), ready)
            if not shutdown.is_set():
                server.run(sockets=[listener])
    except Exception as exc:
        with suppress(OSError):
            send(DesktopFailure(id=session_id, message=str(exc)))
        raise
    finally:
        if papilot is not None:
            papilot.close()
        sys.stdout = protocol
