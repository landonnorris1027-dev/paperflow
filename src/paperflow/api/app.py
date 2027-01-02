"""FastAPI application for the local workbench."""

from __future__ import annotations

import asyncio
import logging
import os
import shutil
import sqlite3
import tempfile
import time
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager, closing, suppress
from dataclasses import asdict
from pathlib import Path
from threading import Lock
from typing import Literal
from uuid import UUID

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, StrictBool, StrictStr
from starlette.middleware.base import RequestResponseEndpoint
from starlette.responses import Response

from paperflow import __version__
from paperflow.agents.tasks import TaskManager
from paperflow.api.agent import agent_router, is_agent_job_control
from paperflow.api.annotations import annotations_router
from paperflow.api.assets import assets_router
from paperflow.api.audit import audit_router
from paperflow.api.audits import audits_router
from paperflow.api.binding import (
    WorkspaceBinding,
    host_header_allowed,
    origin_allowed,
)
from paperflow.api.document import document_router
from paperflow.api.errors import ApiError, apply_response_headers, install_error_handlers
from paperflow.api.events import events_router
from paperflow.api.figures import figures_router
from paperflow.api.jobs import JobManager
from paperflow.api.metrics import metrics_router
from paperflow.api.migrations import migrations_router
from paperflow.api.models import (
    BaselineApproval,
    HealthResponse,
    SlotResponse,
    SlotsResponse,
    WorkspaceSnapshot,
)
from paperflow.api.rebuttal import rebuttal_router
from paperflow.api.refs import refs_router
from paperflow.api.review import review_router
from paperflow.api.search import search_router
from paperflow.api.search_runtime import SearchRuntime
from paperflow.api.static import install_spa
from paperflow.api.tasks import is_v2_task_abort, is_v2_task_permission, tasks_router
from paperflow.api.views import slot_snapshot, slots_snapshot, workspace_snapshot
from paperflow.api.worktrees import worktrees_router
from paperflow.audit_async import AuditManager, annotation_bookkeeping, audit_evidence_versions
from paperflow.build_info import get_build_info
from paperflow.core.db import database_path
from paperflow.core.db_migrate import (
    database_maintenance_pending,
    recover_interrupted_db_migration,
    wait_for_active_schema_upgrade,
)
from paperflow.core.doctor import run_doctor
from paperflow.core.events import WorkspaceEventBus
from paperflow.core.models import (
    DoctorCheckDiagnostic,
    DoctorCheckStatus,
    DoctorResponse,
)
from paperflow.core.papilot_probe import _launcher as find_papilot_launcher
from paperflow.core.papilot_session import PapilotSession, PapilotSessionError
from paperflow.demo import (
    DEMO_META_REL,
    bootstrap_demo_workspace,
    read_demo_readonly_diff,
)
from paperflow.drafting import DocumentError, load_document
from paperflow.engines.assets import META_PATH
from paperflow.engines.outline import (
    DEFAULT_OUTLINE_BASELINE_PATH,
    OutlineCompileError,
    compile_outline,
    preview_outline_protection,
    read_outline_baseline,
    write_outline_baseline,
)
from paperflow.figures import cleanup_stale_figure_files
from paperflow.metrics import recover_metrics_projection
from paperflow.onboarding import create_blank_paper, import_markdown
from paperflow.worktree import recover_pending_publish

_logger = logging.getLogger("paperflow.api")
_IN_PROCESS_SCHEMA_UPGRADE_WAIT_SECONDS = 5.0


class _PapilotOpenBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    migration_id: UUID


class _DemoBootstrapBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    force: StrictBool = False


class _NewPaperBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    title: StrictStr | None = None


class _ImportMarkdownBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    filename: StrictStr
    content: StrictStr


def _probe_capabilities(papilot_source: str | Path | None) -> dict[str, bool]:
    has_git = shutil.which("git") is not None
    has_pandoc = shutil.which("pandoc") is not None
    has_latex = shutil.which("latexmk") is not None and shutil.which("pdflatex") is not None
    has_papilot = False
    try:
        src_path = Path(papilot_source) if papilot_source is not None else None
        argv, _ = find_papilot_launcher(src_path, None, Path(tempfile.gettempdir()))
        has_papilot = argv is not None
    except Exception:
        has_papilot = False
    try:
        import sqlite_vec  # type: ignore[import-untyped] # noqa: F401

        has_vec = True
    except Exception:
        has_vec = False
    return {
        "word_export": has_pandoc,
        "latex_migrate": has_pandoc and has_latex and has_git,
        "papilot": has_papilot,
        "git": has_git,
        "vector_search": has_vec,
    }


def _binding(request: Request) -> WorkspaceBinding:
    value = request.app.state.binding
    if not isinstance(value, WorkspaceBinding):  # pragma: no cover - wiring guard
        raise RuntimeError("The application is missing its workspace binding.")
    return value


async def _wait_for_in_process_schema_upgrades(workspace: Path) -> bool:
    """Wait within a fixed budget for in-process schema upgrades to finish.

    Returns ``True`` when database maintenance is still pending afterwards.
    External process locks and leftover migration journals return immediately
    because no in-process upgrade event is registered for them.
    """

    deadline = time.monotonic() + _IN_PROCESS_SCHEMA_UPGRADE_WAIT_SECONDS
    while True:
        if not await asyncio.to_thread(database_maintenance_pending, workspace):
            return False
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            return True
        completed = await asyncio.to_thread(
            wait_for_active_schema_upgrade, workspace, remaining
        )
        if not completed:
            return await asyncio.to_thread(database_maintenance_pending, workspace)


async def _unload_idle_model(runtime: SearchRuntime) -> None:
    while True:
        await asyncio.sleep(5)
        await asyncio.to_thread(runtime.maybe_unload)


def _sample_workspace_doc_state(workspace: Path) -> tuple[str | None, str | None]:
    try:
        state = load_document(workspace)
        return state.doc_sha256, state.head_commit
    except DocumentError:
        return None, None


def _stat_token(path: Path) -> tuple[int, int] | None:
    try:
        st = path.stat()
        return st.st_mtime_ns, st.st_size
    except OSError:
        return None


def _read_prefix(path: Path, size: int, offset: int = 0) -> bytes | None:
    try:
        with path.open("rb") as handle:
            if offset:
                handle.seek(offset)
            return handle.read(size)
    except OSError:
        return None


def _probe_db_token(db_file: Path) -> tuple[object, ...] | None:
    if not db_file.is_file():
        return None
    wal_file = db_file.with_name(f"{db_file.name}-wal")
    journal_file = db_file.with_name(f"{db_file.name}-journal")
    return (
        _stat_token(db_file),
        _read_prefix(db_file, 4, offset=24),
        _stat_token(wal_file),
        _read_prefix(wal_file, 32) if wal_file.is_file() else None,
        _stat_token(journal_file),
    )


def _probe_external_snapshot(workspace: Path) -> tuple[object, ...]:
    manuscript_root = workspace / "manuscript"
    doc_stats: tuple[tuple[str, int, int], ...] = ()
    if manuscript_root.is_dir():
        items: list[tuple[str, int, int]] = []
        for path in sorted(manuscript_root.rglob("*.md")):
            tok = _stat_token(path)
            if tok is not None:
                items.append((path.relative_to(workspace).as_posix(), tok[0], tok[1]))
        doc_stats = tuple(items)
    elif (workspace / "draft_md" / "draft.md").is_file():
        tok = _stat_token(workspace / "draft_md" / "draft.md")
        if tok is not None:
            doc_stats = (("draft_md/draft.md", tok[0], tok[1]),)

    git_dir = workspace / ".git"
    head_path = git_dir / "HEAD"
    head_stat = _stat_token(head_path)
    ref_stat: tuple[int, int] | None = None
    if head_stat is not None:
        with suppress(OSError):
            head_txt = head_path.read_text(encoding="utf-8", errors="replace").strip()
            if head_txt.startswith("ref: "):
                ref_stat = _stat_token(git_dir / head_txt[5:].strip())
    packed_refs_stat = _stat_token(git_dir / "packed-refs") if git_dir.is_dir() else None
    v1_manifest_stat = _stat_token(workspace / "artifacts" / "results_manifest.json")

    return (
        doc_stats,
        head_stat,
        ref_stat,
        packed_refs_stat,
        v1_manifest_stat,
        _probe_db_token(database_path(workspace)),
    )


def _sample_task_state(workspace: Path) -> tuple[int, int, str, str] | None:
    db_file = database_path(workspace)
    if not db_file.is_file():
        return None
    db_uri = f"{db_file.resolve().as_uri()}?mode=ro"
    with suppress(sqlite3.Error), closing(
        sqlite3.connect(db_uri, uri=True, timeout=0.1)
    ) as conn:
        has_tbl = conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='agent_tasks'"
        ).fetchone()
        if has_tbl is None:
            return None
        row = conn.execute(
            "SELECT count(*), "
            "SUM(CASE WHEN status IN ('queued','running','waiting_permission') THEN 1 ELSE 0 END), "
            "COALESCE(MAX(finished_at), ''), "
            "COALESCE(MAX(created_at), '') "
            "FROM agent_tasks"
        ).fetchone()
        if row is None:
            return None
        return (int(row[0] or 0), int(row[1] or 0), str(row[2] or ""), str(row[3] or ""))
    return None


def _watch_evidence_paths(workspace: Path) -> tuple[Path, ...]:
    db_file = database_path(workspace)
    if not db_file.is_file():
        return ()
    db_uri = f"{db_file.resolve().as_uri()}?mode=ro"
    with closing(sqlite3.connect(db_uri, uri=True, timeout=0.1)) as conn:
        paths = {
            workspace / str(row[0]) for row in conn.execute(
                "SELECT pdf_path FROM references_meta WHERE pdf_path IS NOT NULL AND pdf_path <> ''"
            )
        }
        registered = conn.execute(
            "SELECT value FROM system_meta WHERE key = ?", (META_PATH,)
        ).fetchone()
        if registered is not None:
            paths.add(workspace / str(registered[0]))
    return tuple(sorted(paths))


def _collect_recovery_warnings(
    workspace: Path,
    startup_warnings: list[str],
) -> list[str]:
    publish_log = workspace / ".paperflow" / "cache" / "merge" / "publish_log.json"
    publish_pending = publish_log.is_file()
    warnings = [
        warning for warning in startup_warnings
        if publish_pending or not warning.startswith("worktree_publish_recovery:")
    ]
    if database_maintenance_pending(workspace):
        warnings.append("数据库迁移维护未完成 (存在未清理的迁移日志)。")
    if publish_pending:
        warnings.append("存在未完成的 Worktree 合入发布日志, 请检查或刷新恢复。")
    db_file = database_path(workspace)
    if db_file.is_file():
        with suppress(sqlite3.Error), closing(
            sqlite3.connect(
                f"{db_file.resolve().as_uri()}?mode=ro",
                timeout=1.0,
                isolation_level=None,
                uri=True,
            )
        ) as conn:
            has_tbl = conn.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' "
                "AND name='metrics_manifest_state'"
            ).fetchone()
            if has_tbl is not None:
                row = conn.execute(
                    "SELECT pending_publish FROM metrics_manifest_state WHERE id = 1"
                ).fetchone()
                if row is not None and int(row[0]) == 1:
                    warnings.append("实验数据表磁盘镜像处于待同步状态 (pending_publish=1)。")
    return warnings


def _deprecated_replacement(path: str, method: str) -> str | None:
    if path == "/api/slots":
        return "/api/document"
    if path.startswith("/api/slots/") and path.endswith("/expand"):
        return "/api/tasks"
    if path.startswith("/api/slots/") and path.endswith("/expand/latest"):
        return "/api/tasks"
    if path.startswith("/api/slots/") and path.count("/") == 3:
        return "/api/document/sections/{section_id}"
    if path == "/api/outline/baseline":
        return "/api/worktrees/{task_id}/accept" if method == "POST" else "/api/worktrees"
    if path.startswith("/api/agent/jobs/") and path.endswith("/confirm"):
        return "/api/worktrees/{task_id}/accept"
    if path == "/api/assets":
        return "/api/metrics/tables"
    if path == "/api/assets/register":
        return "/api/metrics/import"
    if path.startswith("/api/assets/"):
        return "/api/metrics/tables/{table_id}"
    return None


def create_app(
    workspace: str | Path | None = None,
    *,
    port: int = 8765,
    dist_dir: Path | None = None,
    offline: bool = False,
    papilot_source: str | Path | None = None,
    desktop_mode: bool = False,
) -> FastAPI:
    """Build the workbench app with a workspace bound at construction time."""

    papilot_source = papilot_source or os.environ.get("PAPERFLOW_PAPILOT_SOURCE")
    binding = WorkspaceBinding.create(workspace, port=port)
    runtime = SearchRuntime(binding.workspace, offline=offline)
    jobs = JobManager()
    event_bus = WorkspaceEventBus(binding.workspace)
    audit_manager = AuditManager(binding.workspace, event_bus)
    task_manager = TaskManager(
        binding.workspace,
        event_bus,
        on_diff_ready=audit_manager.schedule_candidate,
        instance_mode="desktop" if desktop_mode else "web",
    )
    papilot_session = PapilotSession(
        binding.workspace,
        Path(tempfile.gettempdir()) / "paperflow-papilot-web",
        Path(papilot_source) if papilot_source is not None else None,
    )
    papilot_lock = Lock()
    demo_bootstrap_lock = Lock()
    last_doc_state: list[tuple[str | None, str | None]] = [
        _sample_workspace_doc_state(binding.workspace)
    ]
    last_evidence: tuple[dict[str, str], str | None] | None = None
    with annotation_bookkeeping():
        last_evidence = audit_evidence_versions(binding.workspace)
    last_probe: tuple[object, ...] | None = None
    last_task_state: tuple[int, int, str, str] | None = _sample_task_state(binding.workspace)
    watch_paths: tuple[Path, ...] = ()
    last_evidence_stats: tuple[tuple[int, int] | None, ...] = ()
    startup_warnings: list[str] = []

    def _refresh_known_doc_state() -> None:
        last_doc_state[0] = _sample_workspace_doc_state(binding.workspace)

    def _check_external_changes() -> None:
        if not demo_bootstrap_lock.acquire(blocking=False):
            return
        try:
            _publish_external_changes()
        finally:
            demo_bootstrap_lock.release()

    def _publish_external_changes() -> None:
        nonlocal last_evidence, last_probe, last_task_state, watch_paths, last_evidence_stats
        if database_maintenance_pending(binding.workspace):
            return
        current_probe = _probe_external_snapshot(binding.workspace)
        if last_probe is None or current_probe[-1] != last_probe[-1]:
            watch_paths = _watch_evidence_paths(binding.workspace)
        current_evidence_stats = tuple(_stat_token(path) for path in watch_paths)
        if current_probe == last_probe and current_evidence_stats == last_evidence_stats:
            return
        with event_bus.barrier():
            if database_maintenance_pending(binding.workspace):
                return
            current = _sample_workspace_doc_state(binding.workspace)
            evidence = audit_evidence_versions(binding.workspace)
            current_task_state = _sample_task_state(binding.workspace)
            last_probe = current_probe
            last_evidence_stats = current_evidence_stats
            paths: list[str] = []
            if current != last_doc_state[0]:
                last_doc_state[0] = current
                paths.extend([
                    "/api/document", "/api/document/outline",
                    "/api/document/history", "/api/annotations",
                ])
            task_changed = (
                last_task_state is not None
                and current_task_state != last_task_state
            ) or (last_task_state is None and current_task_state is not None)
            if task_changed:
                last_task_state = current_task_state
                paths.extend(["/api/tasks", "/api/worktrees"])
            evidence_changed = evidence != last_evidence
            if evidence_changed:
                last_evidence = evidence
                paths.append("/api/audit/annotations")
            if paths:
                event_bus.publish_invalidated(list(dict.fromkeys(paths)))
                if evidence_changed or current != last_doc_state[0]:
                    audit_manager.schedule_debounced(
                        delay_seconds=0.01 if evidence_changed else None
                    )

    async def _watch_external_changes() -> None:
        while True:
            await asyncio.sleep(1.5)
            try:
                await asyncio.to_thread(_check_external_changes)
            except (OSError, sqlite3.Error):
                _logger.exception("External change probe failed; will retry")

    from paperflow.core.agent_login import Login
    login = Login(binding.workspace)

    @asynccontextmanager
    async def lifespan(_app: FastAPI) -> AsyncIterator[None]:
        nonlocal last_probe
        startup_warnings.clear()
        try:
            recover_interrupted_db_migration(binding.workspace)
        except Exception as exc:
            _logger.exception("Startup DB migration recovery failed")
            startup_warnings.append(f"db_migration_recovery: {exc}")
        try:
            if not database_maintenance_pending(binding.workspace):
                recover_metrics_projection(binding.workspace)
        except Exception as exc:
            _logger.exception("Startup metrics projection recovery failed")
            startup_warnings.append(f"metrics_projection_recovery: {exc}")
        try:
            if (binding.workspace / ".git").exists():
                recover_pending_publish(binding.workspace)
        except Exception as exc:
            _logger.exception("Startup worktree publish recovery failed")
            startup_warnings.append(f"worktree_publish_recovery: {exc}")
        try:
            task_manager.start_instance()
            task_manager.recover_stale_tasks()
        except Exception as exc:
            _logger.exception("Startup stale task recovery failed")
            startup_warnings.append(f"stale_task_recovery: {exc}")
        try:
            cleanup_stale_figure_files(binding.workspace)
        except Exception as exc:
            _logger.exception("Startup figure temp cleanup failed")
            startup_warnings.append(f"figure_cleanup: {exc}")
        _refresh_known_doc_state()
        last_probe = None
        idle_task = asyncio.create_task(_unload_idle_model(runtime))
        watch_task = asyncio.create_task(_watch_external_changes())
        try:
            yield
        finally:
            watch_task.cancel()
            idle_task.cancel()
            with suppress(asyncio.CancelledError):
                await watch_task
            with suppress(asyncio.CancelledError):
                await idle_task
            with suppress(Exception):
                papilot_session.close()
            event_bus.close_all()
            await asyncio.to_thread(login.shutdown)
            audit_manager.shutdown()
            task_manager.shutdown()
            jobs.shutdown()
            runtime.close()

    app = FastAPI(
        title="PaperFlow Web",
        version=__version__,
        docs_url=None,
        redoc_url=None,
        openapi_url="/api/openapi.json",
        lifespan=lifespan,
    )
    app.state.binding = binding
    app.state.search_runtime = runtime
    app.state.jobs = jobs
    app.state.event_bus = event_bus
    app.state.task_manager = task_manager
    app.state.audit_manager = audit_manager
    app.state.offline = offline
    app.state.started_at = time.monotonic()
    app.state.startup_warnings = startup_warnings
    install_error_handlers(app)

    @app.middleware("http")
    async def _local_guard(
        request: Request, call_next: RequestResponseEndpoint
    ) -> Response:
        response: Response
        host = request.headers.get("host", "")
        if not host_header_allowed(host):
            response = JSONResponse(
                status_code=403,
                content={
                    "ok": False,
                    "error_code": "ERR_HOST_FORBIDDEN",
                    "message": "This server only accepts loopback Host headers.",
                    "hint": "Open http://127.0.0.1:<port>/ from this machine.",
                },
            )
        elif not origin_allowed(
            request.headers.get("origin"), scheme=request.scope["scheme"], host=host
        ):
            response = JSONResponse(
                status_code=403,
                content={
                    "ok": False,
                    "error_code": "ERR_ORIGIN_FORBIDDEN",
                    "message": "Cross-origin requests are not allowed.",
                    "hint": "Use the workbench page served from this server.",
                },
            )
        else:
            maintenance_blocked = False
            if database_maintenance_pending(binding.workspace) and (
                request.url.path.startswith("/api/")
                and request.url.path not in {"/api/health", "/api/doctor"}
            ):
                maintenance_blocked = await _wait_for_in_process_schema_upgrades(
                    binding.workspace
                )
            if maintenance_blocked:
                response = JSONResponse(
                    status_code=409,
                    content={
                        "ok": False,
                        "error_code": "ERR_DB_MIGRATION_BUSY",
                        "message": "请在数据库维护完成后重试。",
                        "hint": "维护未完成时请关闭工作台并验证数据库与迁移备份。",
                    },
                )
            elif desktop_mode and request.method not in {"GET", "HEAD", "OPTIONS"}:
                if jobs.try_begin_write(
                    allow_paused=is_agent_job_control(request)
                    or is_v2_task_abort(request)
                    or is_v2_task_permission(request)
                ):
                    try:
                        response = await call_next(request)
                    finally:
                        jobs.end_write()
                else:
                    response = JSONResponse(
                        status_code=409,
                        content={
                            "ok": False,
                            "error_code": "ERR_WORKSPACE_SWITCH_PENDING",
                            "message": "工作区正在切换或关闭。暂时无法提交修改。",
                        },
                    )
            else:
                response = await call_next(request)
        replacement = _deprecated_replacement(request.url.path, request.method)
        if replacement is not None and response.status_code < 500:
            response.headers["Deprecation"] = "true"
            response.headers["X-PaperFlow-Replaced-By"] = replacement
        return apply_response_headers(response)

    @app.get("/api/health", response_model=HealthResponse)
    def health(request: Request) -> HealthResponse:
        ws = _binding(request).workspace
        uptime = time.monotonic() - float(request.app.state.started_at)
        warnings = _collect_recovery_warnings(
            ws, list(request.app.state.startup_warnings)
        )
        mode = "demo" if (ws / DEMO_META_REL).is_file() else "workbench"
        build = get_build_info()
        return HealthResponse(
            version=__version__,
            workspace=str(ws),
            uptime_seconds=round(uptime, 3),
            degraded=bool(warnings),
            warnings=warnings,
            mode=mode,
            capabilities=_probe_capabilities(papilot_source),
            build_id=str(build["build_id"]),
            git_commit=build["git_commit"],
            git_branch=build["git_branch"],
            product_snapshot_sha256=build["product_snapshot_sha256"],
            product_file_count=build["product_file_count"],
            built_at_utc=build["built_at_utc"],
            identity_source=str(build["identity_source"]),
        )

    @app.get("/api/workspace", response_model=WorkspaceSnapshot)
    def get_workspace(request: Request) -> WorkspaceSnapshot:
        return workspace_snapshot(_binding(request))

    @app.get("/api/slots", response_model=SlotsResponse)
    def slots(request: Request) -> SlotsResponse:
        return slots_snapshot(_binding(request))

    @app.get("/api/slots/{slot_id}", response_model=SlotResponse)
    def slot(request: Request, slot_id: str) -> SlotResponse:
        if not slot_id.strip() or "/" in slot_id or "\\" in slot_id:
            raise ApiError(
                "ERR_SLOT_ID_INVALID",
                "Slot ids must be non-empty and cannot contain path separators.",
                "Use a slot id returned by GET /api/slots.",
                status_code=422,
            )
        return SlotResponse(slot=slot_snapshot(_binding(request), slot_id))

    @app.post("/api/outline/compile")
    def compile_current_outline() -> dict[str, object]:
        return compile_outline(binding.workspace).to_dict()

    @app.get("/api/outline/baseline")
    def preview_baseline() -> dict[str, object]:
        root = binding.workspace
        draft_file, protected, protected_hash = preview_outline_protection(root)
        baseline_path = root / DEFAULT_OUTLINE_BASELINE_PATH
        approved_hash = None
        try:
            _, baseline = read_outline_baseline(root)
            approved_hash = baseline.protected_text_sha256
        except OutlineCompileError as exc:
            if exc.code != "ERR_OUTLINE_BASELINE_MISSING":
                raise
        return {
            "ok": True,
            "draft_file": str(draft_file),
            "baseline_path": str(baseline_path),
            "protected_text": protected,
            "protected_text_sha256": protected_hash,
            "approved_protected_text_sha256": approved_hash,
        }

    @app.post("/api/outline/baseline")
    def approve_baseline(
        request: Request, approval: BaselineApproval | None = None
    ) -> dict[str, object]:
        if (
            request.headers.get("content-type", "").split(";", 1)[0].strip().lower()
            != "application/json"
            or approval is None
            or approval.confirm != "REFRESH"
            or not approval.force
            or not approval.draft_file
            or approval.protected_text_sha256 is None
        ):
            raise ApiError(
                "ERR_BASELINE_CONFIRMATION_REQUIRED",
                "Baseline approval requires REFRESH, force, the previewed draft and its hash.",
                "请先预览保护区并输入 REFRESH 确认。",
            )
        path, baseline = write_outline_baseline(
            binding.workspace,
            force=approval.force,
            expected_protected_text_sha256=approval.protected_text_sha256,
            expected_draft_file=approval.draft_file,
        )
        return {
            "ok": True,
            "baseline_path": str(path),
            "baseline": baseline.model_dump(mode="json"),
        }

    @app.get("/api/doctor")
    def doctor(
        request: Request,
        strict: bool = False,
        scope: Literal["core", "optional", "all"] = "all",
    ) -> DoctorResponse:
        report = run_doctor(
            binding.workspace,
            strict=strict,
            desktop=desktop_mode,
            papilot_source=papilot_source,
            scope=scope,
        )
        payload = {
            "ok": True,
            **asdict(report),
            "passed": report.ok,
            "exit_code": report.exit_code,
        }
        warnings = (
            _collect_recovery_warnings(
                binding.workspace, list(request.app.state.startup_warnings)
            )
            if scope in {"core", "all"}
            else []
        )
        if warnings:
            checks = list(payload["checks"])
            checks.append(
                DoctorCheckDiagnostic(
                    name="Startup recovery",
                    status=DoctorCheckStatus.FAIL,
                    detail="; ".join(warnings),
                    required=False,
                ).model_dump(mode="python")
            )
            payload["checks"] = checks
        return DoctorResponse.model_validate(payload)

    @app.post("/api/papilot/open")
    def open_papilot(body: _PapilotOpenBody) -> dict[str, object]:
        try:
            with papilot_lock:
                opened = papilot_session.open(body.migration_id)
        except PapilotSessionError as exc:
            raise ApiError(
                exc.code,
                str(exc),
                "Install Papilot or set PAPERFLOW_PAPILOT_SOURCE to launch live TeX sync.",
                status_code=404 if exc.code == "ERR_MIGRATION_NOT_FOUND" else 422,
            ) from exc
        return {
            "ok": True,
            "migration_id": str(body.migration_id),
            "url": str(opened["origin"]),
            **opened,
        }

    @app.post("/api/demo/bootstrap")
    def demo_bootstrap(body: _DemoBootstrapBody | None = None) -> dict[str, object]:
        nonlocal last_evidence, last_probe
        force_val = bool(body.force) if body is not None else False
        with demo_bootstrap_lock:
            res = bootstrap_demo_workspace(binding.workspace, force=force_val)
            if not res.isolated_subdir:
                _refresh_known_doc_state()
                last_evidence = audit_evidence_versions(binding.workspace)
                last_probe = None
                event_bus.publish_invalidated([
                    "/api/document", "/api/document/outline", "/api/figures", "/api/metrics",
                    "/api/annotations", "/api/audit/annotations", "/api/worktrees", "/api/tasks",
                    "/api/rebuttal", "/api/refs", "/api/health",
                ])
        return res.to_dict()

    def _publish_workspace_ready() -> None:
        nonlocal last_evidence, last_probe
        _refresh_known_doc_state()
        last_evidence = audit_evidence_versions(binding.workspace)
        last_probe = None
        event_bus.publish_invalidated([
            "/api/document", "/api/document/outline", "/api/document/history",
            "/api/figures", "/api/metrics", "/api/annotations",
            "/api/audit/annotations", "/api/worktrees", "/api/tasks",
            "/api/rebuttal", "/api/refs", "/api/health",
        ])

    @app.post("/api/workspace/new-paper")
    def new_paper(body: _NewPaperBody | None = None) -> dict[str, object]:
        with demo_bootstrap_lock:
            result = create_blank_paper(
                binding.workspace,
                title=body.title if body is not None else None,
            )
            _publish_workspace_ready()
        return result

    @app.post("/api/workspace/import-markdown")
    def import_markdown_route(body: _ImportMarkdownBody) -> dict[str, object]:
        with demo_bootstrap_lock:
            result = import_markdown(
                binding.workspace,
                filename=body.filename,
                content=body.content,
            )
            _publish_workspace_ready()
        return result

    @app.get("/api/demo/readonly-diff")
    def demo_readonly_diff() -> dict[str, object]:
        if not (binding.workspace / DEMO_META_REL).is_file():
            raise ApiError(
                "ERR_DEMO_NOT_ACTIVE",
                "当前工作区不是离线示例。",
                "请先创建或打开离线示例论文。",
                status_code=404,
            )
        payload = read_demo_readonly_diff(binding.workspace)
        if payload is None:
            raise ApiError(
                "ERR_DEMO_READONLY_DIFF_MISSING",
                "离线示例缺少只读差异内容。",
                "请重新创建离线示例论文。",
                status_code=404,
            )
        return payload

    app.include_router(events_router(event_bus))
    app.include_router(
        document_router(
            binding,
            event_bus,
            on_document_mutated=_refresh_known_doc_state,
            audit_manager=audit_manager,
        )
    )
    app.include_router(
        worktrees_router(
            binding,
            event_bus,
            task_manager,
            on_document_mutated=_refresh_known_doc_state,
            audit_manager=audit_manager,
        )
    )
    app.include_router(tasks_router(event_bus, task_manager))
    app.include_router(
        metrics_router(binding, event_bus, task_manager, audit_manager=audit_manager)
    )
    app.include_router(figures_router(binding, event_bus))
    app.include_router(audit_router(binding, event_bus, audit_manager))
    app.include_router(annotations_router(binding, event_bus, task_manager))
    app.include_router(
        refs_router(binding, event_bus=event_bus, audit_manager=audit_manager)
    )
    app.include_router(search_router(binding, runtime, jobs))
    app.include_router(
        assets_router(binding, event_bus=event_bus, audit_manager=audit_manager)
    )
    app.include_router(audits_router(binding, desktop_mode=desktop_mode))
    app.include_router(
        review_router(
            binding,
            event_bus=event_bus,
            task_manager=task_manager,
            on_document_mutated=_refresh_known_doc_state,
            audit_manager=audit_manager,
        )
    )
    app.include_router(agent_router(binding, jobs, login=login,desktop_mode=desktop_mode))
    app.include_router(migrations_router(binding, jobs, papilot_source))
    app.include_router(rebuttal_router(binding, jobs))
    install_spa(app, dist_dir)
    return app


__all__ = ["create_app"]
