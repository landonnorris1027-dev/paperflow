"""Persistent AgentTask execution engine for Milestone 2.

Supports ``draft-section`` and ``custom`` skills executed in isolated Git
worktrees via the workspace's configured local CLI / protocol runner, with
full-context prompt assembly, redacted ``task.log`` SSE streaming, and
process-tree + worktree cleanup on failure, timeout, or ``Abort``.
"""

# ruff: noqa: RUF001

from __future__ import annotations

import json
import re
import sqlite3
import threading
import time
from collections.abc import Callable
from concurrent.futures import Future, ThreadPoolExecutor
from contextlib import closing
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path
from uuid import uuid4

from paperflow.annotations import release_bundled_annotations
from paperflow.audit_async import annotation_bookkeeping
from paperflow.core.agent_runner import (
    AgentRunError,
    load_runtime_config,
    run_agent,
)
from paperflow.core.db import PaperFlowError, connect_database, database_path, resolve_workspace
from paperflow.core.db_migrate import ensure_v2_m2_schema
from paperflow.core.events import WorkspaceEventBus
from paperflow.core.models import (
    AgentPermissionChoice,
    AgentPermissionPrompt,
    AgentRunnerKind,
    AgentRuntimeConfig,
    AgentSkill,
    AgentTask,
    AgentTaskPermissionPrompt,
    AgentTaskScope,
    AgentTaskStatus,
    TaskErrorDetail,
    WorktreeStatus,
)
from paperflow.drafting import (
    DocumentError,
    atomic_write_text,
    build_drafting_prompt,
    get_document_section,
    load_document,
    normalize_lf,
)
from paperflow.selection import MarkdownSelection, prepare_markdown_selection
from paperflow.worktree import (
    WorktreeError,
    cleanup_worktree,
    create_worktree_task,
    finalize_worktree_diff,
)

_M2_SKILLS = frozenset({AgentSkill.DRAFT_SECTION, AgentSkill.CUSTOM})
_ACTIVE_TASK_STATUSES = frozenset(
    {
        AgentTaskStatus.QUEUED.value,
        AgentTaskStatus.RUNNING.value,
        AgentTaskStatus.WAITING_PERMISSION.value,
    }
)
_MAX_LOG_LINE_BYTES = 4096
_CREDENTIAL_LINE_RE = re.compile(
    r"(?im)^.*(?:authorization\s*[:=]|bearer\s+|"
    r"(?:api[-_ ]?key|access[-_ ]?token|password|credential|secret)\s*[\x22']?\s*[:=]).*$"
)
_TOKEN_RE = re.compile(r"\b(?:sk-[A-Za-z0-9_-]{12,}|gh[pousr]_[A-Za-z0-9]{20,})\b")
_MARKER_RE = re.compile(
    r"<<<PAPERFLOW_BODY>>>\s*\n(.*?)\n<<<END_PAPERFLOW_BODY>>>",
    re.S,
)
_FENCED_MD_RE = re.compile(r"^\s*```(?:markdown|md)?\s*\n(.*?)\n```\s*$", re.S)


class TaskError(PaperFlowError):
    """Structured error for AgentTask lifecycle operations."""

    def __init__(
        self,
        code: str,
        message: str,
        hint: str = "",
        *,
        details: dict[str, object] | None = None,
    ) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.hint = hint
        self.details = details or {}


@dataclass
class _LiveExecution:
    task_id: str
    cancel_event: threading.Event = field(default_factory=threading.Event)
    done_event: threading.Event = field(default_factory=threading.Event)
    future: Future[None] | None = None
    perm_event: threading.Event | None = None
    perm_request_id: str | None = None
    perm_decision: AgentPermissionChoice | None = None
    perm_deadline: float = 0.0


def _now_iso() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds").replace("+00:00", "Z")


def _redact_line(line: str, config: AgentRuntimeConfig | None) -> str:
    cleaned = _CREDENTIAL_LINE_RE.sub("[redacted]", line)
    cleaned = _TOKEN_RE.sub("[redacted]", cleaned)
    if config is not None:
        for secret in config.env.values():
            if secret and len(secret) >= 4:
                cleaned = cleaned.replace(secret, "[redacted]")
    return cleaned


def _redact_value(val: object, config: AgentRuntimeConfig | None) -> object:
    if isinstance(val, str):
        return _redact_line(val, config)
    if isinstance(val, dict):
        return {str(k): _redact_value(v, config) for k, v in val.items()}
    if isinstance(val, (list, tuple)):
        return [_redact_value(v, config) for v in val]
    return val


def _redact_details(
    details: dict[str, object] | None,
    config: AgentRuntimeConfig | None,
) -> dict[str, object] | None:
    if not details:
        return None
    return {str(k): _redact_value(v, config) for k, v in details.items()}


def _truncate_utf8(text: str, limit: int = _MAX_LOG_LINE_BYTES) -> tuple[str, bool]:
    encoded = text.encode("utf-8", errors="replace")
    if len(encoded) <= limit:
        return text, False
    sliced = encoded[:limit].decode("utf-8", errors="ignore")
    return sliced, True


def _infer_runner_and_model(
    workspace: Path,
    requested_runner: AgentRunnerKind | None,
    requested_model: str | None,
) -> tuple[AgentRunnerKind, str | None]:
    if requested_runner is not None:
        return requested_runner, requested_model
    try:
        _, config = load_runtime_config(workspace)
    except AgentRunError:
        return AgentRunnerKind.CODEX, requested_model

    if config.protocol is not None:
        return AgentRunnerKind(config.protocol.agent.value), (
            requested_model if requested_model is not None else config.protocol.model
        )
    if config.command:
        exe = Path(config.command[0]).stem.lower()
        if "claude" in exe:
            return AgentRunnerKind.CLAUDE_CODE, requested_model
        if "cursor" in exe:
            return AgentRunnerKind.CURSOR, requested_model
        if "opencode" in exe:
            return AgentRunnerKind.OPENCODE, requested_model
        if "agy" in exe or "antigravity" in exe:
            return AgentRunnerKind.ANTIGRAVITY, requested_model
    return AgentRunnerKind.CODEX, requested_model


def _scopes_conflict(a: AgentTaskScope, b: AgentTaskScope) -> bool:
    a_full = a.file_path is None and a.section_id is None
    b_full = b.file_path is None and b.section_id is None
    if a_full or b_full:
        return True
    if a.section_id is not None and b.section_id is not None:
        return a.section_id == b.section_id
    if a.file_path is not None and b.file_path is not None:
        return a.file_path == b.file_path
    return True


def _extract_candidate_markdown(raw_output: str) -> str:
    text = normalize_lf(raw_output).strip()
    marker = _MARKER_RE.search(text)
    if marker:
        return marker.group(1).strip()
    fenced = _FENCED_MD_RE.match(text)
    if fenced:
        return fenced.group(1).strip()
    return ""


def _apply_output_to_worktree(
    worktree_abs: Path,
    *,
    scope: AgentTaskScope,
    target_files: list[str],
    output_text: str,
) -> None:
    if not output_text.strip():
        return
    candidate = _extract_candidate_markdown(output_text)
    if not candidate or len(target_files) != 1:
        raise AgentRunError(
            "ERR_AGENT_OUTPUT_INVALID",
            "写作引擎没有交付可识别的候选修订。",
            "请在隔离工作区中保存文稿修改，或按任务要求返回带完整边界的单文件候选。",
        )

    if scope.selection is not None and target_files:
        rel = target_files[0]
        target = worktree_abs / rel
        if not target.is_file():
            raise AgentRunError("ERR_AGENT_OUTPUT_INVALID", "找不到选区对应的基准文稿。")
        original = normalize_lf(target.read_text(encoding="utf-8"))
        selection = prepare_markdown_selection(
            original, scope.selection.start, scope.selection.end,
        )
        _write_selection(target, selection, candidate)
        return

    if scope.section_id is not None:
        section, _, _ = get_document_section(worktree_abs, scope.section_id)
        target = worktree_abs / section.file_path
        if target.is_file():
            lines = normalize_lf(target.read_text(encoding="utf-8")).split("\n")
            orig_slice = lines[section.start_line - 1 : section.end_line]
            anchor_line = (
                orig_slice[0]
                if orig_slice and orig_slice[0].strip().startswith("<!-- pf:sec=")
                else None
            )
            cand_lines = candidate.split("\n")
            if anchor_line and not any(
                ln.strip().startswith(f"<!-- pf:sec={section.section_id}") for ln in cand_lines[:2]
            ):
                cand_lines = [anchor_line, *cand_lines]
            trailing = len(orig_slice)
            while trailing and not orig_slice[trailing - 1].strip():
                trailing -= 1
            new_lines = [
                *lines[: section.start_line - 1],
                *cand_lines,
                *orig_slice[trailing:],
                *lines[section.end_line :],
            ]
            atomic_write_text(target, "\n".join(new_lines))
            return

    if target_files:
        target = worktree_abs / target_files[0]
        atomic_write_text(target, candidate + "\n")


def _write_selection(target: Path, selection: MarkdownSelection, candidate: str) -> None:
    try:
        text = selection.replace(candidate)
    except ValueError as exc:
        raise AgentRunError("ERR_AGENT_OUTPUT_INVALID", "候选没有保留选区内的章节锚点。") from exc
    atomic_write_text(target, text)


def _validate_direct_selection(target: Path, original: str, start: int, end: int) -> None:
    selection = prepare_markdown_selection(original, start, end)
    if target.is_file():
        candidate_file = normalize_lf(target.read_text(encoding="utf-8"))
        replacement = selection.extract_direct(original, candidate_file, start, end)
        if replacement is not None:
            _write_selection(target, selection, replacement)
            return
    raise AgentRunError("ERR_AGENT_OUTPUT_INVALID", "写作引擎修改了选区外的内容。")


def _row_to_agent_task(row: sqlite3.Row) -> AgentTask:
    perm_raw = row["permission_prompt_json"]
    err_raw = row["error_json"]
    return AgentTask(
        task_id=str(row["task_id"]),
        skill=AgentSkill(str(row["skill"])),
        instruction=str(row["instruction"]),
        runner=AgentRunnerKind(str(row["runner"])),
        model=str(row["model"]) if row["model"] else None,
        status=AgentTaskStatus(str(row["status"])),
        permission_prompt=(
            AgentTaskPermissionPrompt.model_validate_json(str(perm_raw))
            if perm_raw
            else None
        ),
        scope=AgentTaskScope.model_validate_json(str(row["scope_json"])),
        ref_keys=list(json.loads(str(row["ref_keys_json"]))),
        metric_table_ids=list(json.loads(str(row["metric_table_ids_json"]))),
        worktree_task_id=str(row["worktree_task_id"]) if row["worktree_task_id"] else None,
        parent_task_id=str(row["parent_task_id"]) if row["parent_task_id"] else None,
        error=TaskErrorDetail.model_validate_json(str(err_raw)) if err_raw else None,
        created_at=str(row["created_at"]),
        finished_at=str(row["finished_at"]) if row["finished_at"] else None,
    )


class TaskManager:
    """Manages persistent M2 AgentTasks, background execution, and abort cleanup."""

    def __init__(
        self,
        workspace: Path,
        event_bus: WorkspaceEventBus,
        *,
        on_diff_ready: Callable[[str], None] | None = None,
    ) -> None:
        self.workspace = resolve_workspace(workspace)
        self.event_bus = event_bus
        self._executor = ThreadPoolExecutor(max_workers=2, thread_name_prefix="pf-v2-task")
        self._lock = threading.RLock()
        self._live: dict[str, _LiveExecution] = {}
        self._shutdown = False
        self._on_diff_ready = on_diff_ready

    def _open_db(self) -> sqlite3.Connection:
        ensure_v2_m2_schema(self.workspace)
        return connect_database(
            database_path(self.workspace),
            load_vector=False,
            must_exist=True,
        )

    def _open_existing_v2_db(self) -> sqlite3.Connection | None:
        db_file = database_path(self.workspace)
        if not db_file.is_file():
            return None
        conn = connect_database(db_file, load_vector=False, must_exist=True)
        has_tbl = conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='agent_tasks'"
        ).fetchone()
        if has_tbl is None:
            conn.close()
            return None
        return conn

    def recover_stale_tasks(self) -> None:
        """Mark leftover active tasks from an earlier server process as aborted."""

        conn = self._open_existing_v2_db()
        if conn is None:
            return
        with closing(conn):
            rows = conn.execute(
                "SELECT task_id, worktree_task_id FROM agent_tasks "
                "WHERE status IN ('queued', 'running', 'waiting_permission')"
            ).fetchall()
            if not rows:
                return
            now = _now_iso()
            for row in rows:
                tid = str(row["task_id"])
                wt_id = str(row["worktree_task_id"]) if row["worktree_task_id"] else tid
                cleanup_worktree(self.workspace, wt_id, status=WorktreeStatus.ABORTED)
                release_bundled_annotations(self.workspace, tid)
                conn.execute("BEGIN IMMEDIATE")
                try:
                    conn.execute(
                        "UPDATE agent_tasks SET status = 'aborted', permission_prompt_json = NULL, "
                        "finished_at = ? WHERE task_id = ?",
                        (now, tid),
                    )
                    conn.execute("COMMIT")
                except BaseException:
                    if conn.in_transaction:
                        conn.execute("ROLLBACK")
                    raise

    def list_tasks(
        self,
        *,
        offset: int = 0,
        limit: int = 50,
    ) -> tuple[list[AgentTask], int]:
        conn = self._open_existing_v2_db()
        if conn is None:
            return [], 0
        with closing(conn):
            total = int(conn.execute("SELECT count(*) FROM agent_tasks").fetchone()[0])
            rows = conn.execute(
                "SELECT * FROM agent_tasks ORDER BY created_at DESC, rowid DESC LIMIT ? OFFSET ?",
                (limit, offset),
            ).fetchall()
            return [_row_to_agent_task(r) for r in rows], total

    def get_task(self, task_id: str) -> AgentTask:
        conn = self._open_existing_v2_db()
        if conn is None:
            raise TaskError("ERR_TASK_NOT_FOUND", f"未找到任务：{task_id}")
        with closing(conn):
            row = conn.execute(
                "SELECT * FROM agent_tasks WHERE task_id = ?",
                (task_id,),
            ).fetchone()
        if row is None:
            raise TaskError("ERR_TASK_NOT_FOUND", f"未找到任务：{task_id}")
        return _row_to_agent_task(row)

    def create_task(
        self,
        *,
        skill: AgentSkill,
        instruction: str = "",
        scope: AgentTaskScope | None = None,
        runner: AgentRunnerKind | None = None,
        model: str | None = None,
        ref_keys: list[str] | None = None,
        metric_table_ids: list[str] | None = None,
        parent_task_id: str | None = None,
        expected_doc_sha256: str | None = None,
        on_persisted_tx: Callable[[sqlite3.Connection, AgentTask], None] | None = None,
    ) -> AgentTask:
        if skill not in _M2_SKILLS:
            raise TaskError(
                "ERR_REQUEST_INVALID",
                f"当前版本暂未开放技能 {skill.value!r}（仅支持 draft-section 与 custom）。",
                "请使用 draft-section 或 custom。",
            )
        if skill is AgentSkill.CUSTOM and not instruction.strip():
            raise TaskError(
                "ERR_REQUEST_INVALID",
                "custom 技能必须提供非空的指令内容。",
                "请输入明确的写作或修改指令后重试。",
            )

        doc_state = load_document(self.workspace)
        if doc_state.read_only:
            raise TaskError(
                "ERR_DOC_READONLY_COMPAT",
                "当前工作区处于旧稿只读兼容模式，无法发起 AI 起草或改写任务。",
                "请先确认迁徙至 manuscript/ 后重试。",
            )

        resolved_scope = scope or AgentTaskScope()
        if (
            resolved_scope.selection is not None
            and len(doc_state.files) > 1
            and not resolved_scope.file_path
        ):
            resolved_scope = resolved_scope.model_copy(
                update={"file_path": doc_state.files[0]}
            )

        with self._lock:
            if self._shutdown:
                raise TaskError("ERR_INTERNAL", "TaskManager is shutting down.")

            with closing(self._open_db()) as conn:
                active_rows = conn.execute(
                    "SELECT task_id, scope_json FROM agent_tasks "
                    "WHERE worktree_task_id IS NOT NULL "
                    "AND status IN ('queued', 'running', 'waiting_permission')"
                ).fetchall()
                for row in active_rows:
                    active_scope = AgentTaskScope.model_validate_json(str(row["scope_json"]))
                    if _scopes_conflict(resolved_scope, active_scope):
                        raise TaskError(
                            "ERR_TASK_BUSY",
                            "当前作用范围内已有正在执行的写作任务，请等待完成或中止后再试。",
                            details={"blocking_task_id": str(row["task_id"])},
                        )

            sel = resolved_scope.selection
            document = load_document(self.workspace)
            if expected_doc_sha256 is not None and document.doc_sha256 != expected_doc_sha256:
                raise TaskError(
                    "ERR_DOC_VERSION_CONFLICT",
                    "文稿已更新，重新核对批注位置后再派发。",
                    details={"current_doc_sha256": document.doc_sha256},
                )
            prompt, target_files = build_drafting_prompt(
                self.workspace,
                skill=skill.value,
                instruction=instruction,
                file_path=resolved_scope.file_path,
                section_id=resolved_scope.section_id,
                selection_start=sel.start if sel else None,
                selection_end=sel.end if sel else None,
                ref_keys=ref_keys,
                metric_table_ids=metric_table_ids,
                document=document,
            )

            chosen_runner, chosen_model = _infer_runner_and_model(
                self.workspace, runner, model
            )
            task_id = uuid4().hex
            created_at = _now_iso()
            wt_task = create_worktree_task(
                self.workspace,
                task_id=task_id,
                target_files=target_files,
                source_files=document.file_contents,
            )

            task = AgentTask(
                task_id=task_id,
                skill=skill,
                instruction=instruction,
                runner=chosen_runner,
                model=chosen_model,
                status=AgentTaskStatus.QUEUED,
                permission_prompt=None,
                scope=resolved_scope,
                ref_keys=list(ref_keys or []),
                metric_table_ids=list(metric_table_ids or []),
                worktree_task_id=wt_task.task_id,
                parent_task_id=parent_task_id,
                error=None,
                created_at=created_at,
                finished_at=None,
            )

            try:
                with closing(self._open_db()) as conn:
                    conn.execute("BEGIN IMMEDIATE")
                    try:
                        conn.execute(
                            """
                            INSERT INTO agent_tasks(
                                task_id, skill, instruction, runner, model, status,
                                permission_prompt_json, scope_json, ref_keys_json,
                                metric_table_ids_json, worktree_task_id, parent_task_id,
                                error_json, logs_json, summary, created_at, finished_at
                            ) VALUES (
                                ?, ?, ?, ?, ?, ?, NULL, ?, ?, ?, ?, ?, NULL, '[]', '', ?, NULL
                            )
                            """,
                            (
                                task.task_id,
                                task.skill.value,
                                task.instruction,
                                task.runner.value,
                                task.model,
                                task.status.value,
                                task.scope.model_dump_json(),
                                json.dumps(task.ref_keys, ensure_ascii=False),
                                json.dumps(task.metric_table_ids, ensure_ascii=False),
                                task.worktree_task_id,
                                task.parent_task_id,
                                task.created_at,
                            ),
                        )
                        if on_persisted_tx is not None:
                            on_persisted_tx(conn, task)
                        conn.execute("COMMIT")
                    except BaseException:
                        if conn.in_transaction:
                            conn.execute("ROLLBACK")
                        raise
            except BaseException:
                cleanup_worktree(self.workspace, task_id, status=WorktreeStatus.FAILED)
                raise

            live = _LiveExecution(task_id=task_id)
            self._live[task_id] = live

            with self.event_bus.barrier():
                self.event_bus.publish(
                    "task.queued",
                    {
                        "task_id": task.task_id,
                        "skill": task.skill.value,
                        "runner": task.runner.value,
                    },
                    task_id=task.task_id,
                )
                invalidated = ["/api/tasks", "/api/worktrees"]
                if task.scope.annotation_ids:
                    invalidated.append("/api/annotations")
                self.event_bus.publish_invalidated(invalidated)

            live.future = self._executor.submit(
                self._run_worker,
                task,
                wt_task.worktree_path,
                wt_task.base_commit,
                prompt,
                target_files,
                live,
            )
            return task

    def _update_task_row(
        self,
        task_id: str,
        *,
        status: AgentTaskStatus,
        error: TaskErrorDetail | None = None,
        finished_at: str | None = None,
        summary: str | None = None,
        permission_prompt: AgentTaskPermissionPrompt | None = None,
        clear_permission_prompt: bool = False,
    ) -> None:
        with closing(self._open_db()) as conn:
            conn.execute("BEGIN IMMEDIATE")
            try:
                if clear_permission_prompt:
                    conn.execute(
                        """
                        UPDATE agent_tasks
                        SET status = ?,
                            permission_prompt_json = NULL,
                            error_json = COALESCE(?, error_json),
                            finished_at = COALESCE(?, finished_at),
                            summary = COALESCE(?, summary)
                        WHERE task_id = ?
                        """,
                        (
                            status.value,
                            error.model_dump_json() if error is not None else None,
                            finished_at,
                            summary,
                            task_id,
                        ),
                    )
                else:
                    conn.execute(
                        """
                        UPDATE agent_tasks
                        SET status = ?,
                            permission_prompt_json = COALESCE(?, permission_prompt_json),
                            error_json = COALESCE(?, error_json),
                            finished_at = COALESCE(?, finished_at),
                            summary = COALESCE(?, summary)
                        WHERE task_id = ?
                        """,
                        (
                            status.value,
                            permission_prompt.model_dump_json()
                            if permission_prompt is not None
                            else None,
                            error.model_dump_json() if error is not None else None,
                            finished_at,
                            summary,
                            task_id,
                        ),
                    )
                conn.execute("COMMIT")
            except BaseException:
                if conn.in_transaction:
                    conn.execute("ROLLBACK")
                raise

    def reply_permission(
        self,
        task_id: str,
        *,
        request_id: str,
        decision: AgentPermissionChoice,
    ) -> AgentTask:
        """Answer an active ``waiting_permission`` prompt on ``task_id``."""

        current = self.get_task(task_id)
        if (
            current.status is not AgentTaskStatus.WAITING_PERMISSION
            or current.permission_prompt is None
            or current.permission_prompt.request_id != request_id
        ):
            raise TaskError(
                "ERR_AGENT_PERMISSION_REPLY",
                "权限请求不存在或与当前任务状态不匹配。",
                "请刷新任务状态后重试。",
            )
        try:
            expires_dt = datetime.fromisoformat(
                current.permission_prompt.expires_at.replace("Z", "+00:00")
            )
        except ValueError as exc:
            raise TaskError(
                "ERR_AGENT_PERMISSION_REPLY",
                "权限请求过期时间无效。",
            ) from exc
        if datetime.now(UTC) >= expires_dt:
            raise TaskError(
                "ERR_AGENT_PERMISSION_REPLY",
                "该权限请求已过期并自动拒绝。",
            )

        with self._lock:
            live = self._live.get(task_id)
            if (
                live is None
                or live.perm_event is None
                or live.perm_event.is_set()
                or live.cancel_event.is_set()
                or live.perm_request_id != request_id
                or time.monotonic() >= live.perm_deadline
            ):
                raise TaskError(
                    "ERR_AGENT_PERMISSION_REPLY",
                    "权限请求已失效或不再等待应答。",
                )
            live.perm_decision = decision
            live.perm_event.set()

        # The worker alone owns the persisted transition out of the permission wait.
        return current.model_copy(
            update={"status": AgentTaskStatus.RUNNING, "permission_prompt": None}
        )

    def _run_worker(
        self,
        task: AgentTask,
        worktree_rel: str,
        base_commit: str,
        prompt: str,
        target_files: list[str],
        live: _LiveExecution,
    ) -> None:
        task_id = task.task_id
        wt_abs = self.workspace / worktree_rel
        runtime_config_obj: AgentRuntimeConfig | None = None

        def emit_log(stream: str, line: str) -> None:
            safe = _redact_line(line, runtime_config_obj)
            clipped, truncated = _truncate_utf8(safe)
            self.event_bus.publish(
                "task.log",
                {
                    "task_id": task_id,
                    "stream": stream,
                    "line": clipped,
                    "truncated": truncated,
                },
                task_id=task_id,
            )

        cleaned = False
        terminal_emitted = False
        try:
            if live.cancel_event.is_set():
                raise AgentRunError("ERR_AGENT_CANCELLED", "任务已中止。")

            self._update_task_row(task_id, status=AgentTaskStatus.RUNNING)
            with self.event_bus.barrier():
                self.event_bus.publish(
                    "task.started",
                    {
                        "task_id": task_id,
                        "worktree_path": worktree_rel,
                        "base_commit": base_commit,
                    },
                    task_id=task_id,
                )
                self.event_bus.publish_invalidated(["/api/tasks", "/api/worktrees"])

            runtime_path, runtime_config_obj = load_runtime_config(self.workspace)
            emit_log("system", f"已在隔离工作区启动 {task.runner.value} 执行任务")

            def handle_permission(
                prompt_req: AgentPermissionPrompt, deadline: float
            ) -> AgentPermissionChoice | None:
                remaining = max(0.0, deadline - time.monotonic())
                if remaining <= 0 or live.cancel_event.is_set():
                    return AgentPermissionChoice.DENY
                req_id = str(prompt_req.request_id)
                expires_at = (
                    (datetime.now(UTC) + timedelta(seconds=remaining))
                    .isoformat(timespec="seconds")
                    .replace("+00:00", "Z")
                )
                task_prompt = AgentTaskPermissionPrompt(
                    request_id=req_id,
                    title=prompt_req.title,
                    read_paths=list(prompt_req.read_paths),
                    expires_at=expires_at,
                )
                gate = threading.Event()
                with self._lock:
                    live.perm_event = gate
                    live.perm_request_id = req_id
                    live.perm_decision = None
                    live.perm_deadline = deadline
                self._update_task_row(
                    task_id,
                    status=AgentTaskStatus.WAITING_PERMISSION,
                    permission_prompt=task_prompt,
                )
                with self.event_bus.barrier():
                    self.event_bus.publish(
                        "task.permission_required",
                        {
                            "task_id": task_id,
                            "request_id": req_id,
                            "title": task_prompt.title,
                            "read_paths": task_prompt.read_paths,
                            "expires_at": expires_at,
                        },
                        task_id=task_id,
                    )
                    self.event_bus.publish_invalidated(["/api/tasks"])
                while not gate.is_set():
                    if live.cancel_event.is_set() or time.monotonic() >= deadline:
                        break
                    gate.wait(timeout=0.2)
                with self._lock:
                    choice = live.perm_decision
                    live.perm_event = None
                    live.perm_request_id = None
                    live.perm_decision = None
                    live.perm_deadline = 0.0
                if not live.cancel_event.is_set():
                    self._update_task_row(
                        task_id,
                        status=AgentTaskStatus.RUNNING,
                        clear_permission_prompt=True,
                    )
                    with self.event_bus.barrier():
                        self.event_bus.publish_invalidated(["/api/tasks"])
                return choice if choice is not None else AgentPermissionChoice.DENY

            result = run_agent(
                self.workspace,
                prompt,
                runtime_config=(runtime_path, runtime_config_obj),
                slot_id=None,
                cancellation=live.cancel_event,
                progress=lambda msg: emit_log("system", msg),
                permission=handle_permission,
                working_dir_override=wt_abs,
                stream_callback=emit_log,
            )

            if live.cancel_event.is_set():
                raise AgentRunError("ERR_AGENT_CANCELLED", "任务已中止。")

            # If CLI did not write directly into worktree files, apply its output_text
            from paperflow.worktree import _git_blob_text, _run_git

            wt_dirty = _run_git(
                ["status", "--porcelain", "--", *target_files],
                cwd=wt_abs,
                check=False,
            )
            if wt_dirty.returncode == 0 and not wt_dirty.stdout.strip():
                _apply_output_to_worktree(
                    wt_abs,
                    scope=task.scope,
                    target_files=target_files,
                    output_text=result.output_text,
                )
            elif task.scope.selection is not None:
                rel = target_files[0]
                exists, original = _git_blob_text(wt_abs, base_commit, rel)
                if not exists:
                    raise AgentRunError("ERR_AGENT_OUTPUT_INVALID", "找不到选区对应的基准文稿。")
                _validate_direct_selection(
                    wt_abs / rel, original, task.scope.selection.start, task.scope.selection.end,
                )

            wt_done, hunks = finalize_worktree_diff(self.workspace, task_id)
            finished_at = _now_iso()
            summary = f"生成 {len(hunks)} 处块级修订候选"
            self._update_task_row(
                task_id,
                status=AgentTaskStatus.SUCCEEDED,
                finished_at=finished_at,
                summary=summary,
            )
            files_changed = sorted({h.file_path for h in hunks})
            with self.event_bus.barrier():
                self.event_bus.publish(
                    "worktree.diff_ready",
                    {
                        "task_id": task_id,
                        "worktree_task_id": wt_done.task_id,
                        "base_commit": wt_done.base_commit,
                        "hunk_count": len(hunks),
                        "files_changed": files_changed,
                    },
                    task_id=task_id,
                )
                self.event_bus.publish(
                    "task.completed",
                    {
                        "task_id": task_id,
                        "status": "succeeded",
                        "worktree_task_id": wt_done.task_id,
                        "summary": summary,
                    },
                    task_id=task_id,
                )
                self.event_bus.publish_invalidated(
                    [
                        "/api/tasks",
                        "/api/worktrees",
                        f"/api/worktrees/{task_id}/diff",
                    ]
                )
            terminal_emitted = True
            if self._on_diff_ready is not None and hunks:
                with annotation_bookkeeping():
                    self._on_diff_ready(task_id)
        except AgentRunError as exc:
            finished_at = _now_iso()
            released = release_bundled_annotations(self.workspace, task_id)
            if exc.code == "ERR_AGENT_CANCELLED" or live.cancel_event.is_set():
                cleaned = cleanup_worktree(
                    self.workspace, task_id, status=WorktreeStatus.ABORTED
                )
                self._update_task_row(
                    task_id,
                    status=AgentTaskStatus.ABORTED,
                    finished_at=finished_at,
                    clear_permission_prompt=True,
                )
                with self.event_bus.barrier():
                    self.event_bus.publish(
                        "task.aborted",
                        {
                            "task_id": task_id,
                            "reason": "user_aborted",
                            "cleaned_worktree": cleaned,
                        },
                        task_id=task_id,
                    )
                    invalidated = ["/api/tasks", "/api/worktrees"]
                    if released:
                        invalidated.append("/api/annotations")
                    self.event_bus.publish_invalidated(invalidated)
                terminal_emitted = True
            else:
                cleaned = cleanup_worktree(
                    self.workspace, task_id, status=WorktreeStatus.FAILED
                )
                raw_details = dict(exc.details) if exc.details else None
                err = TaskErrorDetail(
                    error_code=exc.code,
                    message=_redact_line(str(exc.message), runtime_config_obj),
                    hint=_redact_line(str(exc.hint), runtime_config_obj),
                    details=_redact_details(raw_details, runtime_config_obj),
                )
                self._update_task_row(
                    task_id,
                    status=AgentTaskStatus.FAILED,
                    error=err,
                    finished_at=finished_at,
                    clear_permission_prompt=True,
                )
                with self.event_bus.barrier():
                    self.event_bus.publish(
                        "task.failed",
                        {
                            "task_id": task_id,
                            "error": err.model_dump(mode="json"),
                            "cleaned_worktree": cleaned,
                        },
                        task_id=task_id,
                    )
                    invalidated = ["/api/tasks", "/api/worktrees"]
                    if released:
                        invalidated.append("/api/annotations")
                    self.event_bus.publish_invalidated(invalidated)
                terminal_emitted = True
        except (DocumentError, WorktreeError, PaperFlowError) as exc:
            finished_at = _now_iso()
            released = release_bundled_annotations(self.workspace, task_id)
            cleaned = cleanup_worktree(self.workspace, task_id, status=WorktreeStatus.FAILED)
            err = TaskErrorDetail(
                error_code=getattr(exc, "code", "ERR_ENGINE"),
                message=_redact_line(str(exc), runtime_config_obj),
                hint=_redact_line(str(getattr(exc, "hint", "")), runtime_config_obj),
            )
            self._update_task_row(
                task_id,
                status=AgentTaskStatus.FAILED,
                error=err,
                finished_at=finished_at,
                clear_permission_prompt=True,
            )
            with self.event_bus.barrier():
                self.event_bus.publish(
                    "task.failed",
                    {
                        "task_id": task_id,
                        "error": err.model_dump(mode="json"),
                        "cleaned_worktree": cleaned,
                    },
                    task_id=task_id,
                )
                invalidated = ["/api/tasks", "/api/worktrees"]
                if released:
                    invalidated.append("/api/annotations")
                self.event_bus.publish_invalidated(invalidated)
            terminal_emitted = True
        except Exception as exc:  # pragma: no cover - defensive cleanup
            finished_at = _now_iso()
            released = release_bundled_annotations(self.workspace, task_id)
            cleaned = cleanup_worktree(self.workspace, task_id, status=WorktreeStatus.FAILED)
            err = TaskErrorDetail(
                error_code="ERR_INTERNAL",
                message=f"Unexpected task failure: {exc}",
                hint="Inspect local run artifacts and retry.",
            )
            self._update_task_row(
                task_id,
                status=AgentTaskStatus.FAILED,
                error=err,
                finished_at=finished_at,
                clear_permission_prompt=True,
            )
            with self.event_bus.barrier():
                self.event_bus.publish(
                    "task.failed",
                    {
                        "task_id": task_id,
                        "error": err.model_dump(mode="json"),
                        "cleaned_worktree": cleaned,
                    },
                    task_id=task_id,
                )
                invalidated = ["/api/tasks", "/api/worktrees"]
                if released:
                    invalidated.append("/api/annotations")
                self.event_bus.publish_invalidated(invalidated)
            terminal_emitted = True
        finally:
            if not terminal_emitted and live.cancel_event.is_set():
                cleaned = cleanup_worktree(
                    self.workspace, task_id, status=WorktreeStatus.ABORTED
                )
            live.done_event.set()
            with self._lock:
                self._live.pop(task_id, None)

    def abort_task(self, task_id: str) -> AgentTask:
        """Abort an active task, wait for subprocess-tree + worktree cleanup, and return."""

        current = self.get_task(task_id)
        if current.status.value not in _ACTIVE_TASK_STATUSES:
            raise TaskError(
                "ERR_TASK_NOT_ABORTABLE",
                f"任务当前已处于终态（{current.status.value}），无法中止。",
            )

        with self._lock:
            live = self._live.get(task_id)

        if live is not None:
            live.cancel_event.set()
            if live.perm_event is not None:
                live.perm_decision = AgentPermissionChoice.DENY
                live.perm_event.set()
            # Wait until worker's finally block completes subprocess tree termination & cleanup
            live.done_event.wait(timeout=15.0)
            return self.get_task(task_id)

        with self.event_bus.barrier():
            # A background audit has no runner or worktree. Recheck its state
            # against the same event barrier used to publish audit results.
            current = self.get_task(task_id)
            if current.status.value not in _ACTIVE_TASK_STATUSES:
                raise TaskError("ERR_TASK_NOT_ABORTABLE", "任务已结束，无法中止。")
            released = 0
            cleaned = True
            if current.worktree_task_id is not None:
                released = release_bundled_annotations(self.workspace, task_id)
                cleaned = cleanup_worktree(self.workspace, task_id, status=WorktreeStatus.ABORTED)
            self._update_task_row(
                task_id,
                status=AgentTaskStatus.ABORTED,
                finished_at=_now_iso(),
                clear_permission_prompt=True,
            )
            self.event_bus.publish(
                "task.aborted",
                {
                    "task_id": task_id,
                    "reason": "user_aborted",
                    "cleaned_worktree": cleaned,
                },
                task_id=task_id,
            )
            invalidated = ["/api/tasks", "/api/worktrees"]
            if released:
                invalidated.append("/api/annotations")
            self.event_bus.publish_invalidated(invalidated)
        return self.get_task(task_id)

    def active_count(self) -> int:
        with self._lock:
            return len(self._live)

    def shutdown(self) -> None:
        with self._lock:
            self._shutdown = True
            lives = list(self._live.values())
        for live in lives:
            live.cancel_event.set()
            if live.perm_event is not None:
                live.perm_decision = AgentPermissionChoice.DENY
                live.perm_event.set()
        self._executor.shutdown(wait=True, cancel_futures=True)


__all__ = ["TaskError", "TaskManager"]
