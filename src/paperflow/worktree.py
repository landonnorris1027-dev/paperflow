"""Git Worktree isolation, BlockDiff, isolated 3-way merge, and crash-safe publish (M2).

Implements the exact protocol specified in ``docs/specs/v2_api_contract.md`` §6:
- Isolated Git worktrees under ``.paperflow/worktrees/<task_id>/`` on branch
  ``pf/wt/<task_id>``;
- Deterministic block-level ``BlockDiffDocument`` / ``DiffHunk`` extraction;
- Isolated 3-way merge in ``.paperflow/cache/merge/<op_id>/`` via
  ``git merge-file -p`` (preserving concurrent uncommitted human edits);
- Isolated ``GIT_INDEX_FILE`` commits (optional ``pre_merge_commit`` +
  ``merged_commit``) and candidate index construction preserving unrelated
  staged files;
- Cross-process publish lock + exclusive ``index.lock`` + durable publish log +
  Windows ``ReplaceFileW`` atomic file replacement + ``git update-ref`` CAS +
  idempotent SQLite commit and forward/backward crash recovery.
"""

# ruff: noqa: RUF001

from __future__ import annotations

import base64
import difflib
import hashlib
import json
import logging
import os
import re
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import time
from collections.abc import Callable
from contextlib import closing, nullcontext, suppress
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from uuid import uuid4

from paperflow.core.db import PaperFlowError, connect_database, database_path, resolve_workspace
from paperflow.core.db_migrate import ensure_v2_m2_schema
from paperflow.core.models import (
    BlockDiffDocument,
    DiffHunk,
    DiffHunkComment,
    DiffHunkOp,
    DiffHunkStatus,
    EventCursor,
    WorktreeStatus,
    WorktreeTask,
)
from paperflow.drafting import (
    apply_eol_text,
    atomic_write_bytes,
    compute_files_sha256,
    detect_eol_bytes,
    normalize_lf,
    parse_file_sections,
    workspace_publish_lock,
)

_WORKTREES_REL = Path(".paperflow") / "worktrees"
_MERGE_CACHE_REL = Path(".paperflow") / "cache" / "merge"
_PUBLISH_LOG_NAME = "publish_log.json"
_GIT_SHA_RE = re.compile(r"^[0-9a-f]{40}$")
_PAPERFLOW_LOCK_RE = re.compile(rb"paperflow:([1-9][0-9]{0,9})(?:\r?\n)?")
_logger = logging.getLogger("paperflow.worktree")


class WorktreeError(PaperFlowError):
    """Structured error for Worktree, Diff, Merge, and Undo operations."""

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


@dataclass(frozen=True)
class AcceptResult:
    task_id: str
    merged_commit: str
    pre_merge_commit: str | None
    applied_hunk_ids: list[str]
    remaining_hunk_ids: list[str]
    preserved_user_edits: bool
    worktree_cleaned: bool


@dataclass(frozen=True)
class RejectResult:
    task_id: str
    rejected_hunk_ids: list[str]
    remaining_hunk_ids: list[str]
    status: WorktreeStatus
    worktree_cleaned: bool


@dataclass(frozen=True)
class UndoResult:
    commit_sha: str
    undo_commit: str
    reverted: bool


def _now_iso() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds").replace("+00:00", "Z")


def _require_git() -> str:
    git = shutil.which("git")
    if git is None:
        raise WorktreeError(
            "ERR_WORKTREE_GIT_MISSING",
            "未检测到可用的 git 可执行文件。",
            "请安装 Git 并确保 git 已加入 PATH。",
        )
    return git


def _run_git(
    args: list[str],
    *,
    cwd: Path,
    env: dict[str, str] | None = None,
    input_bytes: bytes | None = None,
    check: bool = True,
) -> subprocess.CompletedProcess[bytes]:
    git = _require_git()
    full_env = os.environ.copy()
    if env:
        full_env.update(env)
    proc = subprocess.run(
        [git, *args],
        shell=False,
        cwd=cwd,
        env=full_env,
        input=input_bytes,
        stdin=subprocess.DEVNULL if input_bytes is None else None,
        capture_output=True,
        check=False,
    )
    if check and proc.returncode != 0:
        stderr = proc.stderr.decode("utf-8", errors="replace").strip()
        stdout = proc.stdout.decode("utf-8", errors="replace").strip()
        raise WorktreeError(
            "ERR_WORKTREE_PUBLISH_FAILED",
            f"Git command failed ({' '.join(args[:3])}): {stderr or stdout}",
        )
    return proc


def _ensure_exclude(root: Path) -> None:
    exclude_path = root / ".git" / "info" / "exclude"
    exclude_path.parent.mkdir(parents=True, exist_ok=True)
    existing = (
        exclude_path.read_text(encoding="utf-8", errors="replace")
        if exclude_path.is_file()
        else ""
    )
    lines = [ln.strip() for ln in existing.splitlines()]
    needed = [".paperflow/", ".paperflow/worktrees/", ".paperflow/cache/"]
    missing = [entry for entry in needed if entry not in lines]
    if missing:
        prefix = existing if (not existing or existing.endswith("\n")) else existing + "\n"
        exclude_path.write_text(
            prefix + "\n".join(missing) + "\n",
            encoding="utf-8",
            newline="\n",
        )


def _git_head_sha(root: Path) -> str | None:
    proc = _run_git(["rev-parse", "--verify", "HEAD"], cwd=root, check=False)
    if proc.returncode != 0:
        return None
    sha = proc.stdout.decode("utf-8", errors="replace").strip()
    return sha if _GIT_SHA_RE.fullmatch(sha) else None


def _git_head_ref(root: Path) -> str:
    proc = _run_git(["symbolic-ref", "-q", "HEAD"], cwd=root, check=False)
    if proc.returncode == 0:
        ref = proc.stdout.decode("utf-8", errors="replace").strip()
        if ref:
            return ref
    return "HEAD"


def _ensure_git_identity(root: Path) -> None:
    name_proc = _run_git(["config", "--get", "user.name"], cwd=root, check=False)
    if name_proc.returncode != 0 or not name_proc.stdout.strip():
        _run_git(["config", "user.name", "PaperFlow"], cwd=root)
    email_proc = _run_git(["config", "--get", "user.email"], cwd=root, check=False)
    if email_proc.returncode != 0 or not email_proc.stdout.strip():
        _run_git(["config", "user.email", "paperflow@local"], cwd=root)


def ensure_git_workspace(workspace: str | Path, *, snapshot_initial_files: bool = True) -> str:
    """Ensure ``workspace`` is an initialized Git repo with a valid HEAD commit."""

    root = resolve_workspace(workspace)
    _require_git()
    if not (root / ".git").exists():
        _run_git(["init"], cwd=root)
        if snapshot_initial_files:
            _ensure_exclude(root)
            _ensure_git_identity(root)
            _run_git(["add", "-A"], cwd=root)
            _run_git(
                ["commit", "--allow-empty", "-m", "chore(paperflow): baseline workspace"],
                cwd=root,
            )
    if _git_head_sha(root) is None:
        _initialize_unborn_workspace(root)
    _ensure_exclude(root)
    head = _git_head_sha(root)
    if head is None:
        raise WorktreeError(
            "ERR_WORKTREE_GIT_MISSING",
            "无法确定当前 Git 仓库 HEAD 提交。",
        )
    return head


def _initialize_unborn_workspace(root: Path) -> None:
    """Publish an empty root commit without changing the real index."""
    real_index = _real_git_index_path(root)
    lock = _acquire_git_index_lock(real_index)
    try:
        if _git_head_sha(root) is not None:
            return
        if _run_git(["ls-files", "--stage", "-z"], cwd=root).stdout:
            raise WorktreeError(
                "ERR_WORKTREE_STALE",
                "Git 仓库尚无首个提交，暂存区已有用户变更。",
                "请先提交已有暂存内容，再重试。",
            )
        _ensure_git_identity(root)
        tree = _run_git(["mktree"], cwd=root, input_bytes=b"").stdout.decode("ascii").strip()
        commit = _run_git(
            ["commit-tree", tree, "-m", "chore(paperflow): baseline workspace"], cwd=root,
        ).stdout.decode("ascii").strip()
        branch_ref = _git_head_ref(root)
        _run_git(["update-ref", branch_ref, commit, "0" * len(commit)], cwd=root)
    finally:
        lock.release()


def _real_git_index_path(root: Path) -> Path:
    proc = _run_git(["rev-parse", "--git-path", "index"], cwd=root)
    raw = proc.stdout.decode("utf-8", errors="replace").strip()
    candidate = Path(raw)
    return candidate if candidate.is_absolute() else (root / candidate).resolve()


def _git_blob_bytes(root: Path, rev: str, rel_path: str) -> tuple[bool, bytes, str]:
    """Return ``(exists, bytes, mode)`` for ``rev:rel_path``."""

    ls = _run_git(["ls-tree", rev, "--", rel_path], cwd=root, check=False)
    if ls.returncode != 0 or not ls.stdout.strip():
        return False, b"", "100644"
    line = ls.stdout.decode("utf-8", errors="replace").splitlines()[0]
    mode = line.split(" ", 1)[0].strip() or "100644"
    cat = _run_git(["cat-file", "-p", f"{rev}:{rel_path}"], cwd=root, check=False)
    if cat.returncode != 0:
        return False, b"", mode
    return True, cat.stdout, mode


def _git_blob_text(root: Path, rev: str, rel_path: str) -> tuple[bool, str]:
    exists, data, _ = _git_blob_bytes(root, rev, rel_path)
    if not exists:
        return False, ""
    return True, normalize_lf(data.decode("utf-8", errors="replace"))


def read_worktree_base_file(workspace: Path, base_commit: str, file_path: str) -> str | None:
    """Read the immutable text used to calculate the candidate's hunk line ranges."""
    exists, content = _git_blob_text(workspace, base_commit, file_path)
    return content if exists else None


def _publish_log_path(root: Path) -> Path:
    return root / _MERGE_CACHE_REL / _PUBLISH_LOG_NAME


def _write_json_atomic(path: Path, payload: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.{os.getpid()}.{uuid4().hex[:6]}.tmp")
    text = json.dumps(payload, ensure_ascii=False, indent=2) + "\n"
    try:
        with tmp.open("w", encoding="utf-8", newline="\n") as handle:
            handle.write(text)
            handle.flush()
            os.fsync(handle.fileno())
        # A Windows reader without FILE_SHARE_DELETE can transiently block replacement.
        # Retry the same fsynced file only. Never remove the last durable journal.
        for attempt in range(7):
            try:
                os.replace(tmp, path)
                break
            except PermissionError as exc:
                if getattr(exc, "winerror", None) not in {5, 32, 33} or attempt == 6:
                    raise
                time.sleep(0.01 * 2**attempt)
    finally:
        tmp.unlink(missing_ok=True)


def _split_lines_exact(text: str) -> list[str]:
    normalized = normalize_lf(text)
    return [] if normalized == "" else normalized.split("\n")


def _join_lines_exact(lines: list[str]) -> str:
    return "" if not lines else "\n".join(lines)


def _unified_range(start: int, end: int) -> str:
    size = end - start
    return str(start + 1) if size == 1 else f"{start + (size > 0)},{size}"


def _extract_file_hunks(
    file_path: str,
    base_text: str,
    candidate_text: str,
) -> list[DiffHunk]:
    base_lines = _split_lines_exact(base_text)
    after_lines = _split_lines_exact(candidate_text)
    if base_lines == after_lines:
        return []

    sections = parse_file_sections(file_path, base_text or candidate_text)

    def find_section(line_no: int) -> str | None:
        for sec in sections:
            if sec.start_line <= line_no <= sec.end_line:
                return sec.section_id
        return sections[-1].section_id if sections else None

    matcher = difflib.SequenceMatcher(None, base_lines, after_lines, autojunk=False)
    hunks: list[DiffHunk] = []
    opcodes = matcher.get_opcodes()
    for idx, (tag, i1, i2, j1, j2) in enumerate(opcodes):
        if tag == "equal":
            continue
        if tag == "insert":
            op = DiffHunkOp.INSERT
            b_start, b_end = i1 + 1, i1
            a_start, a_end = j1 + 1, j2
            before_md = ""
            after_md = "\n".join(after_lines[j1:j2])
        elif tag == "delete":
            op = DiffHunkOp.DELETE
            b_start, b_end = i1 + 1, i2
            a_start, a_end = j1 + 1, j1
            before_md = "\n".join(base_lines[i1:i2])
            after_md = ""
        else:
            op = DiffHunkOp.REPLACE
            b_start, b_end = i1 + 1, i2
            a_start, a_end = j1 + 1, j2
            before_md = "\n".join(base_lines[i1:i2])
            after_md = "\n".join(after_lines[j1:j2])

        left = min(3, i1 - opcodes[idx - 1][1]) if idx and opcodes[idx - 1][0] == "equal" else 0
        right = (
            min(3, opcodes[idx + 1][2] - i2)
            if idx + 1 < len(opcodes) and opcodes[idx + 1][0] == "equal" else 0
        )
        before_range = _unified_range(i1 - left, i2 + right)
        after_range = _unified_range(j1 - left, j2 + right)
        patch_lines = [
            f"--- a/{file_path}",
            f"+++ b/{file_path}",
            f"@@ -{before_range} +{after_range} @@",
            *(f" {line}" for line in base_lines[i1 - left:i1]),
            *(f"-{line}" for line in base_lines[i1:i2]),
            *(f"+{line}" for line in after_lines[j1:j2]),
            *(f" {line}" for line in base_lines[i2:i2 + right]),
        ]
        after_hash = hashlib.sha256(after_md.encode("utf-8")).hexdigest()[:12]
        hunk_id = hashlib.sha256(
            f"{file_path}:{b_start}:{b_end}:{after_hash}:{idx}".encode()
        ).hexdigest()[:16]
        hunks.append(
            DiffHunk(
                hunk_id=hunk_id,
                file_path=file_path,
                section_id=find_section(max(1, b_start)),
                op=op,
                before_start_line=b_start,
                before_end_line=b_end,
                after_start_line=a_start,
                after_end_line=a_end,
                before_markdown=before_md,
                after_markdown=after_md,
                unified_patch="\n".join(patch_lines),
                status=DiffHunkStatus.PENDING,
                comments=[],
            )
        )
    return hunks


def _apply_hunks_to_base(base_text: str, hunks: list[DiffHunk]) -> str:
    """Reconstruct ``theirs`` by applying selected disjoint hunks onto ``base_text``."""

    base_lines = _split_lines_exact(base_text)
    if not hunks:
        return normalize_lf(base_text)

    ordered = sorted(hunks, key=lambda h: (h.before_start_line, h.before_end_line))
    out: list[str] = []
    cursor = 0
    for hunk in ordered:
        start_idx = hunk.before_start_line - 1
        end_idx = hunk.before_end_line  # for insert: end_idx == start_idx
        if start_idx < cursor:
            raise WorktreeError(
                "ERR_WORKTREE_PUBLISH_FAILED",
                f"Overlapping hunk ranges for {hunk.file_path}",
            )
        out.extend(base_lines[cursor:start_idx])
        if hunk.op is not DiffHunkOp.DELETE and hunk.after_end_line >= hunk.after_start_line:
            out.extend(hunk.after_markdown.split("\n"))
        cursor = end_idx
    out.extend(base_lines[cursor:])
    return _join_lines_exact(out)


def _open_v2_db(root: Path) -> sqlite3.Connection:
    ensure_v2_m2_schema(root)
    return connect_database(database_path(root), load_vector=False, must_exist=True)


def _open_existing_v2_db(root: Path) -> sqlite3.Connection | None:
    db_file = database_path(root)
    if not db_file.is_file():
        return None
    conn = connect_database(db_file, load_vector=False, must_exist=True)
    has_tbl = conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name='worktree_tasks'"
    ).fetchone()
    if has_tbl is None:
        conn.close()
        return None
    return conn


def create_worktree_task(
    workspace: str | Path,
    *,
    task_id: str,
    target_files: list[str],
    source_files: dict[str, str] | None = None,
) -> WorktreeTask:
    """Create an isolated Git worktree for ``task_id`` and persist its metadata."""

    root = resolve_workspace(workspace)
    base_commit = ensure_git_workspace(root)
    if source_files is None and not _run_git(["ls-tree", "-z", base_commit], cwd=root).stdout:
        # An empty root commit has no draft files until the worktree snapshot.
        source_files = {}
        for rel in target_files:
            path = (root / rel).resolve()
            if path.is_relative_to(root) and path.is_file():
                source_files[rel] = normalize_lf(path.read_text(encoding="utf-8"))
    if source_files:
        base_commit = _snapshot_manuscript(root, base_commit, source_files)
    branch_name = f"pf/wt/{task_id}"
    rel_wt = (_WORKTREES_REL / task_id).as_posix()
    abs_wt = root / rel_wt
    abs_wt.parent.mkdir(parents=True, exist_ok=True)
    if abs_wt.exists():
        shutil.rmtree(abs_wt, ignore_errors=True)

    # Clean stale branch if a previous attempt died prematurely
    _run_git(["worktree", "prune"], cwd=root, check=False)
    _run_git(["branch", "-D", branch_name], cwd=root, check=False)

    proc = _run_git(
        ["worktree", "add", "-b", branch_name, str(abs_wt), base_commit],
        cwd=root,
        check=False,
    )
    if proc.returncode != 0:
        shutil.rmtree(abs_wt, ignore_errors=True)
        _run_git(["branch", "-D", branch_name], cwd=root, check=False)
        _run_git(["worktree", "prune"], cwd=root, check=False)
        detail = proc.stderr.decode("utf-8", errors="replace").strip()
        raise WorktreeError(
            "ERR_WORKTREE_CREATE_FAILED",
            f"创建隔离工作区失败：{detail}",
            "请检查 Git 状态后重试。",
        )

    created_at = _now_iso()
    ordered_targets = sorted(dict.fromkeys(target_files))
    wt_task = WorktreeTask(
        task_id=task_id,
        branch_name=branch_name,
        worktree_path=rel_wt,
        base_commit=base_commit,
        head_commit=None,
        status=WorktreeStatus.RUNNING,
        target_files=ordered_targets,
        created_at=created_at,
        cleaned_at=None,
    )
    with closing(_open_v2_db(root)) as conn:
        conn.execute("BEGIN IMMEDIATE")
        try:
            conn.execute(
                """
                INSERT INTO worktree_tasks(
                    task_id, branch_name, worktree_path, base_commit, head_commit,
                    status, target_files_json, hunks_json, created_at, cleaned_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, '[]', ?, NULL)
                """,
                (
                    wt_task.task_id,
                    wt_task.branch_name,
                    wt_task.worktree_path,
                    wt_task.base_commit,
                    wt_task.head_commit,
                    wt_task.status.value,
                    json.dumps(wt_task.target_files, ensure_ascii=False),
                    wt_task.created_at,
                ),
            )
            conn.execute("COMMIT")
        except BaseException:
            if conn.in_transaction:
                conn.execute("ROLLBACK")
            cleanup_worktree(root, task_id, status=WorktreeStatus.FAILED)
            raise
    return wt_task


def _ensure_worktree_warnings_column(conn: sqlite3.Connection) -> None:
    cols = {str(r[1]) for r in conn.execute("PRAGMA table_info(worktree_tasks)").fetchall()}
    if "warnings_json" not in cols:
        conn.execute(
            "ALTER TABLE worktree_tasks ADD COLUMN warnings_json TEXT NOT NULL DEFAULT '[]'"
        )


def finalize_worktree_diff(
    workspace: str | Path,
    task_id: str,
    *,
    warnings: list[str] | None = None,
) -> tuple[WorktreeTask, list[DiffHunk]]:
    """Compute and persist ``DiffHunk`` items from worktree edits vs ``base_commit``."""

    root = resolve_workspace(workspace)
    conn = _open_existing_v2_db(root)
    if conn is None:
        raise WorktreeError("ERR_WORKTREE_NOT_FOUND", f"未找到 Worktree 任务：{task_id}")
    with closing(conn):
        row = conn.execute(
            "SELECT * FROM worktree_tasks WHERE task_id = ?",
            (task_id,),
        ).fetchone()
    if row is None:
        raise WorktreeError(
            "ERR_WORKTREE_NOT_FOUND",
            f"未找到 Worktree 任务：{task_id}",
        )

    base_commit = str(row["base_commit"])
    wt_rel = str(row["worktree_path"])
    wt_abs = root / wt_rel
    target_files: list[str] = json.loads(str(row["target_files_json"]))
    if not wt_abs.is_dir():
        raise WorktreeError(
            "ERR_WORKTREE_STALE",
            f"隔离工作区目录已不存在：{wt_rel}",
        )

    all_hunks: list[DiffHunk] = []
    for rel in target_files:
        _, base_text = _git_blob_text(root, base_commit, rel)
        cand_file = wt_abs / rel
        cand_text = (
            normalize_lf(cand_file.read_text(encoding="utf-8"))
            if cand_file.is_file()
            else ""
        )
        all_hunks.extend(_extract_file_hunks(rel, base_text, cand_text))

    head_commit: str | None = None
    status_proc = _run_git(["status", "--porcelain", "--", *target_files], cwd=wt_abs, check=False)
    if status_proc.returncode == 0 and status_proc.stdout.strip():
        _ensure_git_identity(wt_abs)
        _run_git(["add", "-A", "--", *target_files], cwd=wt_abs)
        _run_git(
            ["commit", "-m", f"chore(paperflow): candidate {task_id}"],
            cwd=wt_abs,
        )
        head_commit = _git_head_sha(wt_abs)

    with closing(_open_v2_db(root)) as conn:
        conn.execute("BEGIN IMMEDIATE")
        try:
            _ensure_worktree_warnings_column(conn)
            conn.execute(
                """
                UPDATE worktree_tasks
                SET head_commit = ?, status = ?, hunks_json = ?, warnings_json = ?
                WHERE task_id = ?
                """,
                (
                    head_commit,
                    WorktreeStatus.DIFF_READY.value,
                    json.dumps(
                        [h.model_dump(mode="json") for h in all_hunks],
                        ensure_ascii=False,
                    ),
                    json.dumps(list(warnings or []), ensure_ascii=False),
                    task_id,
                ),
            )
            conn.execute("COMMIT")
        except BaseException:
            if conn.in_transaction:
                conn.execute("ROLLBACK")
            raise

    wt_task = get_worktree_task(root, task_id)
    return wt_task, all_hunks


def cleanup_worktree(
    workspace: str | Path,
    task_id: str,
    *,
    status: WorktreeStatus | None = None,
) -> bool:
    """Force-remove a worktree directory, delete its temp branch, and prune."""

    root = resolve_workspace(workspace)
    wt_abs = root / _WORKTREES_REL / task_id
    branch_name = f"pf/wt/{task_id}"
    git = shutil.which("git")
    if git is not None and (root / ".git").exists():
        if wt_abs.exists():
            _run_git(
                ["worktree", "remove", "--force", str(wt_abs)],
                cwd=root,
                check=False,
            )
        if wt_abs.exists():
            return False
        _run_git(["worktree", "prune"], cwd=root, check=False)
        _run_git(["branch", "-D", branch_name], cwd=root, check=False)
        branch = _run_git(
            ["show-ref", "--verify", "--quiet", f"refs/heads/{branch_name}"],
            cwd=root,
            check=False,
        )
        if branch.returncode != 1:
            return False
    elif wt_abs.exists():
        shutil.rmtree(wt_abs, ignore_errors=True)
    if wt_abs.exists():
        return False

    cleaned_at = _now_iso()
    conn = _open_existing_v2_db(root)
    if conn is not None:
        try:
            with closing(conn):
                conn.execute("BEGIN IMMEDIATE")
                try:
                    if status is not None:
                        conn.execute(
                            "UPDATE worktree_tasks SET status = ?, cleaned_at = ? "
                            "WHERE task_id = ?",
                            (status.value, cleaned_at, task_id),
                        )
                    else:
                        conn.execute(
                            "UPDATE worktree_tasks SET cleaned_at = ? WHERE task_id = ?",
                            (cleaned_at, task_id),
                        )
                    conn.execute("COMMIT")
                except BaseException:
                    if conn.in_transaction:
                        conn.execute("ROLLBACK")
                    raise
        except sqlite3.Error:
            return False
    return True


def _row_to_worktree_task(row: sqlite3.Row) -> WorktreeTask:
    return WorktreeTask(
        task_id=str(row["task_id"]),
        branch_name=str(row["branch_name"]),
        worktree_path=str(row["worktree_path"]),
        base_commit=str(row["base_commit"]),
        head_commit=str(row["head_commit"]) if row["head_commit"] else None,
        status=WorktreeStatus(str(row["status"])),
        target_files=list(json.loads(str(row["target_files_json"]))),
        created_at=str(row["created_at"]),
        cleaned_at=str(row["cleaned_at"]) if row["cleaned_at"] else None,
    )


def _load_hunks_with_comments(
    conn: sqlite3.Connection,
    task_id: str,
    hunks_json: str,
) -> list[DiffHunk]:
    raw_hunks = json.loads(hunks_json)
    comment_rows = conn.execute(
        """
        SELECT comment_id, hunk_id, comment, followup_task_id, created_at
        FROM worktree_diff_comments
        WHERE task_id = ?
        ORDER BY created_at ASC
        """,
        (task_id,),
    ).fetchall()
    by_hunk: dict[str, list[DiffHunkComment]] = {}
    for c in comment_rows:
        item = DiffHunkComment(
            comment_id=str(c["comment_id"]),
            hunk_id=str(c["hunk_id"]),
            comment=str(c["comment"]),
            followup_task_id=str(c["followup_task_id"]) if c["followup_task_id"] else None,
            created_at=str(c["created_at"]),
        )
        by_hunk.setdefault(item.hunk_id, []).append(item)

    result: list[DiffHunk] = []
    for entry in raw_hunks:
        entry_copy = dict(entry)
        entry_copy["comments"] = [
            c.model_dump(mode="json") for c in by_hunk.get(str(entry_copy["hunk_id"]), [])
        ]
        result.append(DiffHunk.model_validate(entry_copy))
    return result


def get_worktree_task(workspace: str | Path, task_id: str) -> WorktreeTask:
    root = resolve_workspace(workspace)
    conn = _open_existing_v2_db(root)
    if conn is None:
        raise WorktreeError("ERR_WORKTREE_NOT_FOUND", f"未找到 Worktree 任务：{task_id}")
    with closing(conn):
        row = conn.execute(
            "SELECT * FROM worktree_tasks WHERE task_id = ?",
            (task_id,),
        ).fetchone()
    if row is None:
        raise WorktreeError("ERR_WORKTREE_NOT_FOUND", f"未找到 Worktree 任务：{task_id}")
    return _row_to_worktree_task(row)


def list_worktree_tasks(workspace: str | Path) -> tuple[list[WorktreeTask], dict[str, int]]:
    root = resolve_workspace(workspace)
    conn = _open_existing_v2_db(root)
    if conn is None:
        return [], {}
    with closing(conn):
        rows = conn.execute(
            "SELECT * FROM worktree_tasks ORDER BY created_at DESC"
        ).fetchall()
        tasks: list[WorktreeTask] = []
        pending_counts: dict[str, int] = {}
        for row in rows:
            task = _row_to_worktree_task(row)
            tasks.append(task)
            raw_hunks = json.loads(str(row["hunks_json"]))
            pending_counts[task.task_id] = sum(
                1
                for h in raw_hunks
                if h.get("status")
                in {DiffHunkStatus.PENDING.value, DiffHunkStatus.CONFLICTED.value}
            )
    return tasks, pending_counts


def get_block_diff(
    workspace: str | Path,
    task_id: str,
    *,
    event_cursor: EventCursor,
) -> BlockDiffDocument:
    root = resolve_workspace(workspace)
    _require_git()
    conn = _open_existing_v2_db(root)
    if conn is None:
        raise WorktreeError("ERR_WORKTREE_NOT_FOUND", f"未找到 Worktree 任务：{task_id}")
    with closing(conn):
        row = conn.execute(
            "SELECT * FROM worktree_tasks WHERE task_id = ?",
            (task_id,),
        ).fetchone()
        if row is None:
            raise WorktreeError("ERR_WORKTREE_NOT_FOUND", f"未找到 Worktree 任务：{task_id}")
        task = _row_to_worktree_task(row)
        hunks = _load_hunks_with_comments(conn, task_id, str(row["hunks_json"]))
        raw_warnings: object = "[]"
        with suppress(IndexError):
            raw_warnings = row["warnings_json"]
        try:
            parsed_warnings = json.loads(str(raw_warnings or "[]"))
            warnings = (
                [str(w) for w in parsed_warnings]
                if isinstance(parsed_warnings, list)
                else []
            )
        except ValueError:
            warnings = []

    current_head = _git_head_sha(root) or task.base_commit
    current_doc_sha = compute_files_sha256(root, task.target_files)
    has_concurrent = current_head != task.base_commit
    if not has_concurrent:
        for rel in task.target_files:
            _, head_text = _git_blob_text(root, current_head, rel)
            disk_path = root / rel
            disk_text = (
                normalize_lf(disk_path.read_text(encoding="utf-8"))
                if disk_path.is_file()
                else ""
            )
            if disk_text != head_text:
                has_concurrent = True
                break

    return BlockDiffDocument(
        task_id=task.task_id,
        base_commit=task.base_commit,
        current_head_commit=current_head,
        current_doc_sha256=current_doc_sha,
        has_concurrent_user_edits=has_concurrent,
        hunks=hunks,
        warnings=warnings,
        event_cursor=event_cursor,
    )


def _is_pid_alive(pid: int) -> bool:
    if pid <= 0:
        return False
    if sys.platform == "win32":
        import ctypes
        from ctypes import wintypes

        process_query_limited = 0x1000
        still_active = 259
        error_access_denied = 5
        error_invalid_parameter = 87
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        handle = kernel32.OpenProcess(process_query_limited, False, pid)
        if not handle:
            err = ctypes.get_last_error()
            if err == error_invalid_parameter:
                return False
            if err == error_access_denied:
                return True
            return True
        try:
            exit_code = wintypes.DWORD()
            if kernel32.GetExitCodeProcess(handle, ctypes.byref(exit_code)):
                return int(exit_code.value) == still_active
            return True
        finally:
            kernel32.CloseHandle(handle)
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    except OSError:
        return True
    return True


def _lock_unchanged(current: os.stat_result, original: os.stat_result) -> bool:
    return os.path.samestat(current, original) and (
        current.st_mtime_ns, current.st_size
    ) == (original.st_mtime_ns, original.st_size)


def _unlink_index_lock_if_current(path: Path, identity: os.stat_result, marker: bytes) -> bool:
    if sys.platform == "win32":
        import ctypes
        import msvcrt
        from ctypes import wintypes

        delete_access = 0x10000
        generic_read = 0x80000000
        share_read_write_delete = 0x7
        open_existing = 3
        open_reparse_point = 0x200000
        file_disposition_info = 4
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        open_file = kernel32.CreateFileW
        open_file.argtypes = [
            wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, wintypes.LPVOID,
            wintypes.DWORD, wintypes.DWORD, wintypes.HANDLE,
        ]
        open_file.restype = wintypes.HANDLE
        file_handle = open_file(
            str(path), generic_read | delete_access, share_read_write_delete, None,
            open_existing, open_reparse_point, None,
        )
        if file_handle == wintypes.HANDLE(-1).value:
            raise ctypes.WinError(ctypes.get_last_error())
        try:
            fd = msvcrt.open_osfhandle(file_handle, os.O_RDONLY | os.O_BINARY)
        except OSError:
            kernel32.CloseHandle(wintypes.HANDLE(file_handle))
            raise
        with os.fdopen(fd, "rb") as stream:
            if not _lock_unchanged(os.fstat(fd), identity) or stream.read(32) != marker:
                return False
            disposition = wintypes.BOOL(True)
            deleted = kernel32.SetFileInformationByHandle(
                wintypes.HANDLE(file_handle), file_disposition_info,
                ctypes.byref(disposition), ctypes.sizeof(disposition),
            )
            if not deleted:
                raise ctypes.WinError(ctypes.get_last_error())
        return True

    with path.open("rb") as stream:
        if not _lock_unchanged(os.fstat(stream.fileno()), identity) or stream.read(32) != marker:
            return False
    if not _lock_unchanged(path.stat(), identity):
        return False
    path.unlink(missing_ok=True)
    return True


def _try_clean_stale_paperflow_index_lock(lock_path: Path) -> bool:
    try:
        with lock_path.open("rb") as handle:
            observed = os.fstat(handle.fileno())
            raw = handle.read(32)
    except OSError:
        return False
    match = _PAPERFLOW_LOCK_RE.fullmatch(raw)
    if match is None:
        return False
    pid = int(match.group(1))
    if pid > 2**31 - 1 or _is_pid_alive(pid):
        return False
    try:
        if not _unlink_index_lock_if_current(lock_path, observed, raw):
            return False
        age = max(0.0, time.time() - observed.st_mtime)
    except OSError:
        return False
    _logger.warning(
        "Removing stale PaperFlow git index lock %s (exited pid=%s, age=%.1fs)",
        lock_path,
        pid,
        age,
    )
    return True


@dataclass(frozen=True)
class _OwnedIndexLock:
    path: Path
    identity: os.stat_result
    marker: bytes

    def release(self) -> None:
        with suppress(FileNotFoundError):
            _unlink_index_lock_if_current(self.path, self.identity, self.marker)


def _acquire_git_index_lock(real_index: Path) -> _OwnedIndexLock:
    lock_path = real_index.with_name(real_index.name + ".lock")
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    for attempt in range(2):
        try:
            flags = os.O_CREAT | os.O_EXCL | os.O_WRONLY | getattr(os, "O_BINARY", 0)
            fd = os.open(str(lock_path), flags)
            try:
                marker = f"paperflow:{os.getpid()}\n".encode("ascii")
                os.write(fd, marker)
                return _OwnedIndexLock(lock_path, os.fstat(fd), marker)
            finally:
                os.close(fd)
        except FileExistsError as exc:
            if attempt == 0 and _try_clean_stale_paperflow_index_lock(lock_path):
                continue
            raise WorktreeError(
                "ERR_WORKTREE_GIT_BUSY",
                "Git 索引当前正被另一进程占用（.git/index.lock）。",
                "请稍后重试。",
            ) from exc
    raise WorktreeError(
        "ERR_WORKTREE_GIT_BUSY",
        "Git 索引当前正被另一进程占用（.git/index.lock）。",
        "请稍后重试。",
    )


def _check_target_staged_clean(root: Path, target_files: list[str]) -> None:
    if not target_files:
        return
    unmerged = _run_git(["ls-files", "--unmerged", "--", *target_files], cwd=root, check=False)
    if unmerged.returncode == 0 and unmerged.stdout.strip():
        raise WorktreeError(
            "ERR_WORKTREE_STALE",
            "目标文稿文件在 Git 暂存区存在未解决的冲突条目，已中止合入。",
            "请先处理暂存区冲突后再重试采纳。",
        )
    staged = _run_git(
        ["diff", "--cached", "--name-only", "--", *target_files],
        cwd=root,
        check=False,
    )
    if staged.returncode == 0 and staged.stdout.strip():
        files_str = ", ".join(staged.stdout.decode("utf-8", errors="replace").splitlines())
        raise WorktreeError(
            "ERR_WORKTREE_STALE",
            f"目标文件在 Git 暂存区已有未提交变更（{files_str}），已安全拒绝以免覆盖暂存。",
            "请先提交或取消暂存目标文件后再采纳修改。",
        )


def _git_clean_blob_bytes(root: Path, rel_path: str, disk_bytes: bytes) -> bytes:
    proc = _run_git(
        ["hash-object", "-w", "--stdin", "--path", rel_path],
        cwd=root,
        input_bytes=disk_bytes,
    )
    oid = proc.stdout.decode("utf-8", errors="replace").strip()
    cat = _run_git(["cat-file", "-p", oid], cwd=root)
    return cat.stdout


def _git_hash_object_write(root: Path, rel_path: str, raw_bytes: bytes) -> str:
    proc = _run_git(
        ["hash-object", "-w", "--stdin", "--path", rel_path],
        cwd=root,
        input_bytes=raw_bytes,
    )
    return proc.stdout.decode("utf-8", errors="replace").strip()


def _update_index_entries(
    root: Path,
    index_path: Path,
    entries: dict[str, tuple[bool, str, str]],
) -> None:
    """Update only ``entries`` inside ``index_path``, leaving all other staged files untouched."""

    env = {"GIT_INDEX_FILE": str(index_path)}
    for rel_path, (exists, mode, oid) in entries.items():
        if exists:
            _run_git(
                ["update-index", "--add", "--cacheinfo", f"{mode},{oid},{rel_path}"],
                cwd=root,
                env=env,
            )
        else:
            _run_git(
                ["update-index", "--force-remove", "--", rel_path],
                cwd=root,
                env=env,
                check=False,
            )


def _snapshot_manuscript(root: Path, head: str, source_files: dict[str, str]) -> str:
    """Pin the prompt's exact manuscript version without publishing to the author branch."""
    entries = {}
    for path, content in source_files.items():
        exists, blob, mode = _git_blob_bytes(root, head, path)
        if exists and normalize_lf(blob.decode("utf-8")) == content:
            continue
        entries[path] = (True, mode, _git_hash_object_write(root, path, content.encode("utf-8")))
    tracked = _run_git(["ls-tree", "-r", "--name-only", "-z", head, "--", "manuscript"], cwd=root)
    for path in tracked.stdout.decode("utf-8").split("\0"):
        if path.endswith(".md") and path not in source_files and not (root / path).is_file():
            entries[path] = (False, "100644", "")
    if not entries:
        return head

    cache = root / _MERGE_CACHE_REL
    cache.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="snapshot-", dir=cache) as temporary:
        index = Path(temporary) / "source.index"
        env = {"GIT_INDEX_FILE": str(index)}
        _run_git(["read-tree", head], cwd=root, env=env)
        _update_index_entries(root, index, entries)
        tree = _run_git(["write-tree"], cwd=root, env=env).stdout.decode("ascii").strip()
        _ensure_git_identity(root)
        commit = _run_git(
            ["commit-tree", tree, "-p", head, "-m", "paperflow: snapshot manuscript"], cwd=root,
        )
        return commit.stdout.decode("ascii").strip()


def _read_index_entry(root: Path, index_path: Path, rel_path: str) -> tuple[bool, str, str]:
    env = {"GIT_INDEX_FILE": str(index_path)}
    proc = _run_git(["ls-files", "--stage", "--", f":(literal){rel_path}"], cwd=root, env=env)
    if not proc.stdout.strip():
        return False, "100644", ""
    # Format: "<mode> <oid> <stage>\t<path>"
    lines = proc.stdout.decode("utf-8", errors="replace").splitlines()
    meta = lines[0].split("\t", 1)[0].split()
    if len(lines) != 1 or meta[2] != "0":
        raise WorktreeError(
            "ERR_WORKTREE_STALE", f"目标文件在 Git 暂存区存在未合并条目：{rel_path}。"
        )
    return True, meta[0], meta[1]


def _merge_three_way_file(
    root: Path,
    merge_dir: Path,
    rel_path: str,
    *,
    base_exists: bool,
    base_text: str,
    ours_exists: bool,
    ours_bytes: bytes,
    theirs_exists: bool,
    theirs_text: str,
) -> tuple[bool, bool, bytes, dict[str, object] | None]:
    """Perform isolated 3-way merge using ``git merge-file -p``.

    Returns ``(ok, result_exists, result_bytes, conflict_detail)``.
    """

    eol = detect_eol_bytes(ours_bytes) if ours_exists else "\n"
    ours_text = normalize_lf(ours_bytes.decode("utf-8", errors="replace")) if ours_exists else ""
    base_norm = normalize_lf(base_text) if base_exists else ""
    theirs_norm = normalize_lf(theirs_text) if theirs_exists else ""

    if ours_exists and base_exists and theirs_exists:
        safe = rel_path.replace("/", "__")
        ours_f = merge_dir / f"{safe}.ours"
        base_f = merge_dir / f"{safe}.base"
        theirs_f = merge_dir / f"{safe}.theirs"
        ours_f.write_text(ours_text, encoding="utf-8", newline="\n")
        base_f.write_text(base_norm, encoding="utf-8", newline="\n")
        theirs_f.write_text(theirs_norm, encoding="utf-8", newline="\n")
        proc = _run_git(
            [
                "merge-file",
                "-p",
                "-L",
                "ours",
                "-L",
                "base",
                "-L",
                "theirs",
                str(ours_f),
                str(base_f),
                str(theirs_f),
            ],
            cwd=root,
            check=False,
        )
        if proc.returncode == 0:
            merged_lf = normalize_lf(proc.stdout.decode("utf-8", errors="replace"))
            return True, True, apply_eol_text(merged_lf, eol).encode("utf-8"), None
        if proc.returncode > 0:
            preview = proc.stdout.decode("utf-8", errors="replace")
            return (
                False,
                True,
                b"",
                {
                    "file_path": rel_path,
                    "conflict_preview": preview[:1200],
                    "base_excerpt": base_norm[:500],
                    "ours_excerpt": ours_text[:500],
                    "theirs_excerpt": theirs_norm[:500],
                },
            )
        stderr = proc.stderr.decode("utf-8", errors="replace").strip()
        raise WorktreeError(
            "ERR_WORKTREE_PUBLISH_FAILED",
            f"git merge-file internal error on {rel_path}: {stderr}",
        )

    # Single-sided add / delete rules (§6.2.2 Step 3.2)
    if ours_exists == theirs_exists and ours_text == theirs_text:
        return True, ours_exists, ours_bytes if ours_exists else b"", None
    if ours_exists == base_exists and ours_text == base_norm:
        return (
            True,
            theirs_exists,
            apply_eol_text(theirs_norm, eol).encode("utf-8") if theirs_exists else b"",
            None,
        )
    if theirs_exists == base_exists and theirs_text == base_norm:
        return True, ours_exists, ours_bytes if ours_exists else b"", None

    return (
        False,
        ours_exists,
        b"",
        {
            "file_path": rel_path,
            "conflict_preview": (
                f"<<<<<<< ours\n{ours_text[:400]}\n=======\n{theirs_norm[:400]}\n>>>>>>> theirs"
            ),
            "base_excerpt": base_norm[:400],
            "ours_excerpt": ours_text[:400],
            "theirs_excerpt": theirs_norm[:400],
        },
    )


def _is_ancestor(root: Path, ancestor: str, descendant: str) -> bool:
    proc = _run_git(["merge-base", "--is-ancestor", ancestor, descendant], cwd=root, check=False)
    return proc.returncode == 0


def _publish_ref_has_commit(root: Path, log: dict[str, Any]) -> bool:
    ref = _run_git(["rev-parse", "--verify", str(log["branch_ref"])], cwd=root, check=False)
    if ref.returncode != 0:
        return False
    ref_sha = ref.stdout.decode("ascii").strip()
    new_ref = str(log["new_ref"])
    return ref_sha == new_ref or _is_ancestor(root, new_ref, ref_sha)


def _require_publish_checkout(root: Path, log: dict[str, Any]) -> None:
    if _git_head_ref(root) != log["branch_ref"]:
        raise WorktreeError(
            "ERR_WORKTREE_STALE",
            "已切换 Git 分支，已保留发布日志和文稿以便恢复。",
            "请切回日志中的原分支再重试。",
            details={"branch_ref": log["branch_ref"], "publish_log": str(_publish_log_path(root))},
        )


def _sqlite_publish_committed(root: Path, log: dict[str, Any]) -> bool:
    db_file = database_path(root)
    if not db_file.is_file():
        return False
    with closing(_open_v2_db(root)) as conn:
        op_kind = str(log.get("kind") or "")
        if op_kind == "accept":
            row = conn.execute(
                "SELECT 1 FROM merge_history WHERE op_id = ? OR commit_sha = ?",
                (str(log.get("op_id") or ""), str(log.get("new_ref") or "")),
            ).fetchone()
            return row is not None
        if op_kind == "undo":
            row = conn.execute(
                "SELECT reverted, undo_commit_sha FROM merge_history WHERE commit_sha = ?",
                (str(log.get("target_commit_sha") or ""),),
            ).fetchone()
            return (
                row is not None
                and int(row["reverted"]) == 1
                and str(row["undo_commit_sha"] or "") == str(log.get("new_ref") or "")
            )
    return False


def _verify_four_way_published_state(
    root: Path,
    log: dict[str, Any],
    *,
    real_index: Path,
) -> None:
    """Verify disk files, git ref, target index entries, and SQLite DB all match published state."""

    new_ref = str(log["new_ref"])
    files_spec: list[dict[str, Any]] = list(log.get("files", []))

    # 1. Files on disk
    for item in files_spec:
        rel_path = str(item["file_path"])
        target = root / rel_path
        after_exists = bool(item["after_exists"])
        after_bytes = base64.b64decode(str(item["after_b64"])) if after_exists else b""
        cur_exists = target.is_file()
        cur_bytes = target.read_bytes() if cur_exists else b""
        if cur_exists != after_exists or cur_bytes != after_bytes:
            raise WorktreeError(
                "ERR_WORKTREE_PUBLISH_FAILED",
                f"发布后磁盘校验不一致：{rel_path} 与预期发布内容不符。",
                details={
                    "file_path": rel_path,
                    "publish_log": str(_publish_log_path(root)),
                    "recovery_dir": str(root / _MERGE_CACHE_REL / str(log["op_id"])),
                },
            )

    # 2. Git ref
    _require_publish_checkout(root, log)
    if not _publish_ref_has_commit(root, log):
        raise WorktreeError(
            "ERR_WORKTREE_PUBLISH_FAILED",
            "发布后 HEAD 校验失败。",
        )

    # 3. Git target index entries
    for item in files_spec:
        rel_path = str(item["file_path"])
        idx_exists, idx_mode, idx_oid = _read_index_entry(root, real_index, rel_path)
        exp_exists = bool(item["post_index_exists"])
        exp_mode = str(item["post_index_mode"])
        exp_oid = str(item["post_index_oid"])
        if idx_exists != exp_exists or (
            exp_exists and (idx_mode != exp_mode or idx_oid != exp_oid)
        ):
            raise WorktreeError(
                "ERR_WORKTREE_PUBLISH_FAILED",
                f"发布后 Git 索引校验不一致：{rel_path}。",
                details={
                    "file_path": rel_path,
                    "publish_log": str(_publish_log_path(root)),
                    "recovery_dir": str(root / _MERGE_CACHE_REL / str(log["op_id"])),
                },
            )

    # 4. SQLite DB
    with closing(_open_v2_db(root)) as conn:
        op_kind = str(log["kind"])
        if op_kind == "accept":
            hist = conn.execute(
                "SELECT 1 FROM merge_history WHERE op_id = ? AND commit_sha = ?",
                (str(log["op_id"]), new_ref),
            ).fetchone()
            if hist is None:
                raise WorktreeError(
                    "ERR_WORKTREE_PUBLISH_FAILED",
                    "发布后 SQLite 合入历史校验失败。",
                )
            wt_row = conn.execute(
                "SELECT status FROM worktree_tasks WHERE task_id = ?",
                (str(log["task_id"]),),
            ).fetchone()
            expected_status = (
                WorktreeStatus.PARTIAL.value
                if log.get("remaining_hunk_ids")
                else WorktreeStatus.MERGED.value
            )
            if wt_row is None or str(wt_row["status"]) != expected_status:
                raise WorktreeError(
                    "ERR_WORKTREE_PUBLISH_FAILED",
                    "发布后 SQLite Worktree 状态校验失败。",
                )
        elif op_kind == "undo":
            hist = conn.execute(
                "SELECT reverted, undo_commit_sha FROM merge_history WHERE commit_sha = ?",
                (str(log["target_commit_sha"]),),
            ).fetchone()
            if (
                hist is None
                or int(hist["reverted"]) != 1
                or str(hist["undo_commit_sha"] or "") != new_ref
            ):
                raise WorktreeError(
                    "ERR_WORKTREE_PUBLISH_FAILED",
                    "发布后 SQLite 撤销状态校验失败。",
                )


def _publish_file_image(item: dict[str, Any], side: str) -> bytes | None:
    return base64.b64decode(str(item[f"{side}_b64"])) if item[f"{side}_exists"] else None


def _read_publish_file(path: Path) -> bytes | None:
    try:
        return path.read_bytes()
    except FileNotFoundError:
        return None


def _replace_publish_file(
    path: Path, before: bytes | None, after: bytes | None, recovery_dir: Path
) -> None:
    """Apply or roll back one image while preserving a concurrent external save."""

    if path.is_symlink() or path.is_junction():
        raise OSError(f"Unexpected link at publish target: {path}")
    if before is None:
        assert after is not None
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("xb") as handle:
            handle.write(after)
            handle.flush()
            os.fsync(handle.fileno())
        return

    recovery = recovery_dir / "displaced" / f"{uuid4().hex}-{path.name}"
    if after is not None:
        atomic_write_bytes(path, after, expected=before, recovery_file=recovery)
        return

    recovery.parent.mkdir(parents=True, exist_ok=True)
    os.replace(path, recovery)
    if recovery.read_bytes() != before:
        with suppress(FileExistsError):
            os.link(recovery, path)
        raise OSError(f"File changed during removal: {path}")


def _rollback_publish_files(
    root: Path, recovery_dir: Path, items: list[dict[str, Any]]
) -> None:
    third_state: list[str] = []
    for item in items:
        rel_path = str(item["file_path"])
        target = root / rel_path
        before = _publish_file_image(item, "before")
        after = _publish_file_image(item, "after")
        current = _read_publish_file(target)
        if current == before:
            continue
        if current == after:
            try:
                _replace_publish_file(target, after, before, recovery_dir)
                continue
            except OSError:
                _logger.exception("Could not safely roll back %s", target)
        third_state.append(rel_path)
    if third_state:
        raise WorktreeError(
            "ERR_WORKTREE_PUBLISH_FAILED",
            "无法安全回滚部分稿件，已保留当前文件、发布日志与恢复目录。",
            "请检查发布日志中的前后版本和恢复目录后重试。",
            details={
                "third_state_files": third_state,
                "publish_log": str(_publish_log_path(root)),
                "recovery_dir": str(recovery_dir),
            },
        )


def _apply_publish_step_2_and_3_4_5(
    root: Path,
    log: dict[str, Any],
    *,
    real_index: Path,
    step_hook: Callable[[str], None] | None = None,
) -> None:
    """Execute Steps 2-5 of the durable publish protocol (idempotent for recovery)."""

    branch_ref: str = str(log["branch_ref"])
    old_ref: str = str(log["old_ref"])
    new_ref: str = str(log["new_ref"])
    files_spec: list[dict[str, Any]] = list(log["files"])

    _require_publish_checkout(root, log)
    cas_already_published = _publish_ref_has_commit(root, log)
    sqlite_already_committed = _sqlite_publish_committed(root, log)
    durable_cas = log["step"] in {"cas_committed", "index_committed"}
    forward_only = cas_already_published or sqlite_already_committed or durable_cas
    if forward_only and not cas_already_published:
        raise WorktreeError(
            "ERR_WORKTREE_STALE", "已发布的 Git 分支发生外部变更，已保留恢复日志。"
        )

    # Step 2: Atomic per-file replacement with third-state protection and durable progress.
    recovery_dir = root / _MERGE_CACHE_REL / str(log["op_id"])
    replaced_paths: list[dict[str, Any]] = []
    for item in files_spec:
        rel_path = str(item["file_path"])
        target = root / rel_path
        before = _publish_file_image(item, "before")
        after = _publish_file_image(item, "after")
        current = _read_publish_file(target)
        if current == after:
            if not item.get("disk_written"):
                item["disk_written"] = True
                _write_json_atomic(_publish_log_path(root), log)
            continue
        if current != before:
            if not forward_only:
                _rollback_publish_files(root, recovery_dir, replaced_paths)
            raise WorktreeError(
                "ERR_WORKTREE_PUBLISH_FAILED",
                f"发布期间检测到外部编辑器改写了 {rel_path}，已暂停以保留当前内容。",
                "请检查当前稿件和发布日志后重试。",
                details={
                    "file_path": rel_path,
                    "op_id": log["op_id"],
                    "third_state_files": [rel_path],
                    "publish_log": str(_publish_log_path(root)),
                    "recovery_dir": str(recovery_dir),
                },
            )
        try:
            _replace_publish_file(target, before, after, recovery_dir)
            replaced_paths.append(item)
            if _read_publish_file(target) != after:
                raise OSError("Replaced file bytes verification mismatch")
            item["disk_written"] = True
            _write_json_atomic(_publish_log_path(root), log)
        except OSError as exc:
            if not forward_only:
                _rollback_publish_files(root, recovery_dir, replaced_paths)
            raise WorktreeError(
                "ERR_WORKTREE_PUBLISH_FAILED",
                f"发布文件 {rel_path} 失败：{exc}",
                "请检查当前稿件和发布日志后重试。",
                details={
                    "publish_log": str(_publish_log_path(root)),
                    "recovery_dir": str(recovery_dir),
                },
            ) from exc

    if not forward_only:
        log["step"] = "files_written"
    _write_json_atomic(_publish_log_path(root), log)
    if step_hook is not None:
        step_hook("after_write")

    # Step 3: CAS update-ref
    _require_publish_checkout(root, log)
    cas_already_published = _publish_ref_has_commit(root, log)
    if forward_only and not cas_already_published:
        raise WorktreeError(
            "ERR_WORKTREE_STALE", "已发布的 Git 分支发生外部变更，已保留恢复日志。"
        )
    if not cas_already_published:
        cas_proc = _run_git(
            ["update-ref", branch_ref, new_ref, old_ref],
            cwd=root,
            check=False,
        )
        if cas_proc.returncode != 0 and not _publish_ref_has_commit(root, log):
            _require_publish_checkout(root, log)
            if not _sqlite_publish_committed(root, log):
                _rollback_publish_files(root, recovery_dir, files_spec)
                _publish_log_path(root).unlink(missing_ok=True)
            raise WorktreeError(
                "ERR_WORKTREE_STALE",
                "分支 HEAD 在发布期间发生并发推进，已安全回滚本次合入。",
                "请刷新 Diff 状态后重试。",
            )

    log["step"] = "cas_committed"
    _write_json_atomic(_publish_log_path(root), log)
    if step_hook is not None:
        step_hook("after_cas")

    # Step 4: Atomic index update preserving unrelated staged entries
    cand_index = Path(str(log["candidate_index_path"]))
    if log.get("step_index_mode") == "recover_from_live":
        # Recovery path: copy live real_index and update only entries still matching pre-image
        recover_idx = cand_index.with_name("recover.index")
        if real_index.is_file():
            shutil.copy2(real_index, recover_idx)
        else:
            recover_idx.unlink(missing_ok=True)
        updates: dict[str, tuple[bool, str, str]] = {}
        for item in files_spec:
            rel_path = str(item["file_path"])
            current_index = _read_index_entry(root, recover_idx, rel_path)
            before_index = (
                bool(item["pre_index_exists"]),
                str(item["pre_index_mode"]),
                str(item["pre_index_oid"]),
            )
            after_index = (
                bool(item["post_index_exists"]),
                str(item["post_index_mode"]),
                str(item["post_index_oid"]),
            )
            if current_index == after_index or not (current_index[0] or after_index[0]):
                continue
            if current_index == before_index or not (current_index[0] or before_index[0]):
                updates[rel_path] = after_index
            else:
                raise WorktreeError(
                    "ERR_WORKTREE_PUBLISH_FAILED",
                    f"恢复期间发现 {rel_path} 暂存区已被人工改写，已保留当前暂存状态待人工处理。",
                )
        if updates:
            _update_index_entries(root, recover_idx, updates)
            shutil.copy2(recover_idx, cand_index)
        else:
            cand_index.unlink(missing_ok=True)

    if cand_index.is_file():
        tmp_idx = real_index.with_name(f".{real_index.name}.{os.getpid()}.cand")
        shutil.copy2(cand_index, tmp_idx)
        os.replace(tmp_idx, real_index)

    log["step"] = "index_committed"
    _write_json_atomic(_publish_log_path(root), log)
    if step_hook is not None:
        step_hook("after_index")

    # Step 5: Idempotent SQLite update + worktree cleanup + remove log
    if step_hook is not None:
        step_hook("before_sqlite")
    with closing(_open_v2_db(root)) as conn:
        conn.execute("BEGIN IMMEDIATE")
        try:
            op_kind = str(log["kind"])
            if op_kind == "accept":
                task_id = str(log["task_id"])
                existing_hist = conn.execute(
                    "SELECT 1 FROM merge_history WHERE op_id = ? OR commit_sha = ?",
                    (str(log["op_id"]), new_ref),
                ).fetchone()
                if existing_hist is None:
                    conn.execute(
                        """
                        INSERT INTO merge_history(
                            commit_sha, op_id, task_id, pre_merge_commit, base_commit,
                            subject, target_files_json, hunk_ids_json, reverted,
                            undo_commit_sha, created_at, reverted_at
                        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, 0, NULL, ?, NULL)
                        """,
                        (
                            new_ref,
                            str(log["op_id"]),
                            task_id,
                            log.get("pre_merge_commit"),
                            str(log["base_commit"]),
                            str(log["subject"]),
                            json.dumps(
                                [f["file_path"] for f in files_spec], ensure_ascii=False
                            ),
                            json.dumps(list(log["applied_hunk_ids"]), ensure_ascii=False),
                            _now_iso(),
                        ),
                    )
                wt_row = conn.execute(
                    "SELECT hunks_json FROM worktree_tasks WHERE task_id = ?",
                    (task_id,),
                ).fetchone()
                if wt_row is not None:
                    applied_set = set(log["applied_hunk_ids"])
                    raw_hunks = json.loads(str(wt_row["hunks_json"]))
                    remaining = 0
                    for h in raw_hunks:
                        if h.get("hunk_id") in applied_set:
                            h["status"] = DiffHunkStatus.ACCEPTED.value
                        elif h.get("status") in {
                            DiffHunkStatus.PENDING.value,
                            DiffHunkStatus.CONFLICTED.value,
                        }:
                            remaining += 1
                    next_status = (
                        WorktreeStatus.MERGED.value
                        if remaining == 0
                        else WorktreeStatus.PARTIAL.value
                    )
                    conn.execute(
                        "UPDATE worktree_tasks SET status = ?, hunks_json = ? WHERE task_id = ?",
                        (next_status, json.dumps(raw_hunks, ensure_ascii=False), task_id),
                    )
                word = log.get("word_proposal")
                if word is not None:
                    conn.execute(
                        "UPDATE word_proposals SET status = 'accepted', decided_at = ?, "
                        "mapping_status = 'mapped', raw_payload_json = ? "
                        "WHERE proposal_id = ? AND status = 'pending'",
                        (_now_iso(), word["payload"], word["id"]),
                    )
            elif op_kind == "undo":
                target_commit = str(log["target_commit_sha"])
                conn.execute(
                    """
                    UPDATE merge_history
                    SET reverted = 1, undo_commit_sha = ?, reverted_at = ?
                    WHERE commit_sha = ?
                    """,
                    (new_ref, _now_iso(), target_commit),
                )
            conn.execute("COMMIT")
        except BaseException:
            if conn.in_transaction:
                conn.execute("ROLLBACK")
            raise

    # Verify final 4-way published state (files, ref, target index, DB) before clearing publish log
    _verify_four_way_published_state(root, log, real_index=real_index)
    if (
        log["kind"] == "accept"
        and not log.get("remaining_hunk_ids")
        and not cleanup_worktree(root, str(log["task_id"]), status=WorktreeStatus.MERGED)
    ):
        raise WorktreeError(
            "ERR_WORKTREE_PUBLISH_FAILED",
            "稿件已合入，但候选工作目录尚未清理。",
            "请释放候选工作目录的 Git 或文件锁后重试恢复。",
            details={"publish_log": str(_publish_log_path(root))},
        )

    _publish_log_path(root).unlink(missing_ok=True)
    merge_dir = root / _MERGE_CACHE_REL / str(log["op_id"])
    if merge_dir.is_dir():
        shutil.rmtree(merge_dir, ignore_errors=True)


def recover_pending_publish(workspace: str | Path) -> bool:
    """Idempotently recover any interrupted Accept/Undo publish on startup or next op."""

    root = resolve_workspace(workspace)
    with workspace_publish_lock(root):
        return _recover_pending_publish(root)


def _recover_pending_publish(root: Path) -> bool:
    log_path = _publish_log_path(root)
    if not log_path.is_file():
        return False

    log = json.loads(log_path.read_text(encoding="utf-8"))
    real_index = _real_git_index_path(root)
    index_lock: _OwnedIndexLock | None = None
    try:
        index_lock = _acquire_git_index_lock(real_index)
        _require_publish_checkout(root, log)
        if (
            _publish_ref_has_commit(root, log)
            or log["step"] in {"cas_committed", "index_committed"}
            or _sqlite_publish_committed(root, log)
        ):
            # Forward recovery: ensure disk files (where still before), ref, index, and SQLite match
            log["step_index_mode"] = "recover_from_live"
            _apply_publish_step_2_and_3_4_5(root, log, real_index=real_index)
        else:
            # Neither CAS nor SQLite committed: restore before-images if disk matches after-image.
            # Preserve user file, publish_log.json, and recovery dir on external 3rd-state edits.
            merge_dir = root / _MERGE_CACHE_REL / str(log["op_id"])
            _rollback_publish_files(root, merge_dir, list(log["files"]))
            log_path.unlink(missing_ok=True)
            if merge_dir.is_dir():
                shutil.rmtree(merge_dir, ignore_errors=True)
        return True
    finally:
        if index_lock is not None:
            index_lock.release()


def accept_worktree_diff(
    workspace: str | Path,
    task_id: str,
    *,
    scope: str,
    hunk_ids: list[str] | None = None,
    expected_base_commit: str,
    expected_head_commit: str,
    expected_doc_sha256: str,
    commit_message: str | None = None,
    step_hook: Callable[[str], None] | None = None,
    _word_proposal: tuple[str, str] | None = None,
) -> AcceptResult:
    """Perform isolated 3-way merge & isolated-index publish for a worktree task."""

    if scope not in {"task", "hunk"}:
        raise WorktreeError("ERR_REQUEST_INVALID", f"Invalid scope: {scope!r}")
    if scope == "hunk" and not hunk_ids:
        raise WorktreeError(
            "ERR_REQUEST_INVALID",
            "scope='hunk' 时必须提供非空的 hunk_ids 列表。",
        )

    root = resolve_workspace(workspace)
    _require_git()
    # Word approval holds the same lock while preparing the candidate and decision.
    with (workspace_publish_lock(root) if _word_proposal is None else nullcontext()):
        _recover_pending_publish(root)

        conn = _open_existing_v2_db(root)
        if conn is None:
            raise WorktreeError("ERR_WORKTREE_NOT_FOUND", f"未找到 Worktree 任务：{task_id}")
        with closing(conn):
            row = conn.execute(
                "SELECT * FROM worktree_tasks WHERE task_id = ?",
                (task_id,),
            ).fetchone()
            if row is None:
                raise WorktreeError("ERR_WORKTREE_NOT_FOUND", f"未找到 Worktree 任务：{task_id}")
            task = _row_to_worktree_task(row)
            hunks = _load_hunks_with_comments(conn, task_id, str(row["hunks_json"]))
            # Undo retains historical hunk status. Replay only live accept records.
            accepted_ids = {
                hid
                for record in conn.execute(
                    "SELECT hunk_ids_json FROM merge_history WHERE task_id = ? AND reverted = 0",
                    (task_id,),
                )
                for hid in json.loads(record["hunk_ids_json"])
            }

        if task.status in {
            WorktreeStatus.MERGED,
            WorktreeStatus.REJECTED,
            WorktreeStatus.ABORTED,
            WorktreeStatus.FAILED,
            WorktreeStatus.RUNNING,
        }:
            raise WorktreeError(
                "ERR_WORKTREE_STALE",
                f"任务当前状态为 {task.status.value}，无法采纳修改。",
            )

        branch_ref = _git_head_ref(root)
        if branch_ref == "HEAD":
            raise WorktreeError(
                "ERR_WORKTREE_STALE",
                "当前 Git 仓库处于游离 HEAD（detached HEAD）状态，无法安全合入修改。",
                "请先切回目标分支后重试。",
            )

        current_head = _git_head_sha(root)
        if (
            expected_base_commit != task.base_commit
            or current_head is None
            or expected_head_commit != current_head
        ):
            raise WorktreeError(
                "ERR_WORKTREE_STALE",
                "工作区基准提交或分支 HEAD 已变化，请刷新 Diff 后重试。",
            )

        current_doc_sha = compute_files_sha256(root, task.target_files)
        if expected_doc_sha256 != current_doc_sha:
            raise WorktreeError(
                "ERR_DOC_VERSION_CONFLICT",
                "主稿内容在打开审阅后发生变更，请刷新后再采纳。",
                details={"current_doc_sha256": current_doc_sha},
            )

        pending_hunks = [
            h
            for h in hunks
            if h.status in {DiffHunkStatus.PENDING, DiffHunkStatus.CONFLICTED}
        ]
        if not pending_hunks:
            raise WorktreeError(
                "ERR_WORKTREE_STALE",
                "当前任务没有待采纳的修改块。",
            )
        if scope == "task":
            selected_hunks = pending_hunks
        else:
            by_id = {h.hunk_id: h for h in pending_hunks}
            requested = list(dict.fromkeys(hunk_ids or []))
            invalid = [hid for hid in requested if hid not in by_id]
            if invalid:
                raise WorktreeError(
                    "ERR_REQUEST_INVALID",
                    f"包含不存在或不可合并的修改块：{', '.join(invalid)}",
                )
            selected_hunks = [by_id[hid] for hid in requested]

        applied_ids = [h.hunk_id for h in selected_hunks]
        remaining_ids = [h.hunk_id for h in pending_hunks if h.hunk_id not in set(applied_ids)]

        real_index = _real_git_index_path(root)
        index_lock: _OwnedIndexLock | None = None
        op_id = f"accept_{task_id}_{uuid4().hex[:8]}"
        merge_dir = root / _MERGE_CACHE_REL / op_id
        merge_dir.mkdir(parents=True, exist_ok=True)
        try:
            index_lock = _acquire_git_index_lock(real_index)
            _check_target_staged_clean(root, task.target_files)

            # Re-verify HEAD and doc sha after holding index.lock
            if _git_head_sha(root) != expected_head_commit:
                raise WorktreeError("ERR_WORKTREE_STALE", "分支 HEAD 已更新。")
            recheck_sha = compute_files_sha256(root, task.target_files)
            if recheck_sha != expected_doc_sha256:
                raise WorktreeError(
                    "ERR_DOC_VERSION_CONFLICT",
                    "主稿内容已更新。",
                    details={"current_doc_sha256": recheck_sha},
                )

            selected_by_file: dict[str, list[DiffHunk]] = {}
            for h in selected_hunks:
                selected_by_file.setdefault(h.file_path, []).append(h)

            conflicts: list[dict[str, object]] = []
            conflicted_hunk_ids: list[str] = []
            merged_files: list[dict[str, Any]] = []
            preserved_user_edits = False

            for rel in task.target_files:
                file_hunks = selected_by_file.get(rel, [])
                if not file_hunks:
                    continue
                base_exists, base_text = _git_blob_text(root, task.base_commit, rel)
                head_exists, head_bytes, head_mode = _git_blob_bytes(
                    root, expected_head_commit, rel
                )
                target_path = root / rel
                ours_exists = target_path.is_file()
                ours_bytes = target_path.read_bytes() if ours_exists else b""
                # Both sides use original coordinates. Rebase this selection on the
                # predicted previous accepts, never on the author's actual edits.
                prior = [
                    h for h in hunks
                    if h.file_path == rel and h.hunk_id in accepted_ids
                    and h.status == DiffHunkStatus.ACCEPTED
                ]
                theirs_text = _apply_hunks_to_base(base_text, [*prior, *file_hunks])
                theirs_exists = base_exists or bool(theirs_text)
                if prior:
                    base_text = _apply_hunks_to_base(base_text, prior)
                    base_exists = base_exists or bool(base_text)

                # Check uncommitted human edits vs HEAD
                if ours_exists != head_exists:
                    preserved_user_edits = True
                elif ours_exists:
                    cleaned_ours = _git_clean_blob_bytes(root, rel, ours_bytes)
                    if cleaned_ours != head_bytes:
                        preserved_user_edits = True

                ok, after_exists, after_bytes, conflict = _merge_three_way_file(
                    root,
                    merge_dir,
                    rel,
                    base_exists=base_exists,
                    base_text=base_text,
                    ours_exists=ours_exists,
                    ours_bytes=ours_bytes,
                    theirs_exists=theirs_exists,
                    theirs_text=theirs_text,
                )
                if not ok:
                    assert conflict is not None
                    conflicts.append(conflict)
                    conflicted_hunk_ids.extend(h.hunk_id for h in file_hunks)
                    continue

                pre_idx_ex, pre_idx_mode, pre_idx_oid = _read_index_entry(root, real_index, rel)
                merged_files.append(
                    {
                        "file_path": rel,
                        "mode": head_mode or "100644",
                        "before_exists": ours_exists,
                        "before_b64": base64.b64encode(ours_bytes).decode("ascii"),
                        "after_exists": after_exists,
                        "after_b64": base64.b64encode(after_bytes).decode("ascii"),
                        "ours_exists": ours_exists,
                        "ours_bytes": ours_bytes,
                        "after_bytes": after_bytes,
                        "pre_index_exists": pre_idx_ex,
                        "pre_index_mode": pre_idx_mode,
                        "pre_index_oid": pre_idx_oid,
                    }
                )

            if conflicts:
                raise WorktreeError(
                    "ERR_MERGE_CONFLICT",
                    "所选修改与您刚编辑的同一段落存在冲突，主稿未受影响。",
                    "请刷新对比块，手动合并冲突处或单独拒绝冲突块后重试其余修改。",
                    details={
                        "conflicted_hunk_ids": conflicted_hunk_ids,
                        "conflicted_files": conflicts,
                    },
                )

            # Step 3: Isolated commit index (GIT_INDEX_FILE)
            _ensure_git_identity(root)
            commit_idx = merge_dir / "commit.index"
            _run_git(
                ["read-tree", expected_head_commit],
                cwd=root,
                env={"GIT_INDEX_FILE": str(commit_idx)},
            )
            pre_merge_commit: str | None = None
            parent_commit = expected_head_commit

            if preserved_user_edits:
                pre_entries: dict[str, tuple[bool, str, str]] = {}
                for item in merged_files:
                    rel = str(item["file_path"])
                    if item["ours_exists"]:
                        oid = _git_hash_object_write(root, rel, item["ours_bytes"])
                        pre_entries[rel] = (True, str(item["mode"]), oid)
                    else:
                        pre_entries[rel] = (False, str(item["mode"]), "")
                _update_index_entries(root, commit_idx, pre_entries)
                tree_proc = _run_git(
                    ["write-tree"],
                    cwd=root,
                    env={"GIT_INDEX_FILE": str(commit_idx)},
                )
                pre_tree = tree_proc.stdout.decode("utf-8", errors="replace").strip()
                c_proc = _run_git(
                    [
                        "commit-tree",
                        pre_tree,
                        "-p",
                        expected_head_commit,
                        "-m",
                        f"wip(paperflow): preserve author edits before {task_id}",
                    ],
                    cwd=root,
                )
                pre_merge_commit = c_proc.stdout.decode("utf-8", errors="replace").strip()
                parent_commit = pre_merge_commit

            post_entries: dict[str, tuple[bool, str, str]] = {}
            for item in merged_files:
                rel = str(item["file_path"])
                if item["after_exists"]:
                    oid = _git_hash_object_write(root, rel, item["after_bytes"])
                    post_entries[rel] = (True, str(item["mode"]), oid)
                    item["post_index_exists"] = True
                    item["post_index_mode"] = str(item["mode"])
                    item["post_index_oid"] = oid
                else:
                    post_entries[rel] = (False, str(item["mode"]), "")
                    item["post_index_exists"] = False
                    item["post_index_mode"] = str(item["mode"])
                    item["post_index_oid"] = ""

            _update_index_entries(root, commit_idx, post_entries)
            merged_tree = _run_git(
                ["write-tree"],
                cwd=root,
                env={"GIT_INDEX_FILE": str(commit_idx)},
            ).stdout.decode("utf-8", errors="replace").strip()

            subject = (commit_message or "").strip() or f"paperflow: accept draft task {task_id}"
            merged_commit = _run_git(
                ["commit-tree", merged_tree, "-p", parent_commit, "-m", subject],
                cwd=root,
            ).stdout.decode("utf-8", errors="replace").strip()

            # Build candidate index from REAL .git/index so unrelated staged files remain intact
            cand_idx = merge_dir / "candidate.index"
            if real_index.is_file():
                shutil.copy2(real_index, cand_idx)
            else:
                cand_idx.unlink(missing_ok=True)
            _update_index_entries(root, cand_idx, post_entries)

            # Strip raw bytes before writing publish log
            serializable_files = [
                {
                    k: v
                    for k, v in item.items()
                    if k not in {"ours_bytes", "after_bytes", "ours_exists"}
                }
                for item in merged_files
            ]
            branch_ref = _git_head_ref(root)
            if branch_ref == "HEAD":
                raise WorktreeError(
                    "ERR_WORKTREE_STALE",
                    "当前 Git 仓库处于游离 HEAD（detached HEAD）状态，无法安全合入修改。",
                )

            publish_log: dict[str, Any] = {
                "op_id": op_id,
                "kind": "accept",
                "task_id": task_id,
                "base_commit": task.base_commit,
                "pre_merge_commit": pre_merge_commit,
                "subject": subject,
                "branch_ref": branch_ref,
                "old_ref": expected_head_commit,
                "new_ref": merged_commit,
                "candidate_index_path": str(cand_idx),
                "applied_hunk_ids": applied_ids,
                "remaining_hunk_ids": remaining_ids,
                "files": serializable_files,
                "step": "prepared",
            }
            if _word_proposal is not None:
                proposal_id, payload = _word_proposal
                publish_log["word_proposal"] = {"id": proposal_id, "payload": payload}
            _write_json_atomic(_publish_log_path(root), publish_log)

            _apply_publish_step_2_and_3_4_5(
                root,
                publish_log,
                real_index=real_index,
                step_hook=step_hook,
            )

            return AcceptResult(
                task_id=task_id,
                merged_commit=merged_commit,
                pre_merge_commit=pre_merge_commit,
                applied_hunk_ids=applied_ids,
                remaining_hunk_ids=remaining_ids,
                preserved_user_edits=preserved_user_edits,
                worktree_cleaned=(len(remaining_ids) == 0),
            )
        except BaseException:
            if not _publish_log_path(root).is_file():
                shutil.rmtree(merge_dir, ignore_errors=True)
            raise
        finally:
            if index_lock is not None:
                index_lock.release()


def reject_worktree_diff(
    workspace: str | Path,
    task_id: str,
    *,
    scope: str,
    hunk_ids: list[str] | None = None,
    reason: str = "",
) -> RejectResult:
    if scope not in {"task", "hunk"}:
        raise WorktreeError("ERR_REQUEST_INVALID", f"Invalid scope: {scope!r}")
    if scope == "hunk" and not hunk_ids:
        raise WorktreeError("ERR_REQUEST_INVALID", "scope='hunk' 时必须提供非空 hunk_ids。")

    root = resolve_workspace(workspace)
    with workspace_publish_lock(root):
        _recover_pending_publish(root)
        conn = _open_existing_v2_db(root)
        if conn is None:
            raise WorktreeError("ERR_WORKTREE_NOT_FOUND", f"未找到 Worktree 任务：{task_id}")
        with closing(conn):
            conn.execute("BEGIN IMMEDIATE")
            try:
                row = conn.execute(
                    "SELECT * FROM worktree_tasks WHERE task_id = ?",
                    (task_id,),
                ).fetchone()
                if row is None:
                    raise WorktreeError(
                        "ERR_WORKTREE_NOT_FOUND",
                        f"未找到 Worktree 任务：{task_id}",
                    )
                task = _row_to_worktree_task(row)
                if task.status in {
                    WorktreeStatus.MERGED,
                    WorktreeStatus.REJECTED,
                    WorktreeStatus.ABORTED,
                    WorktreeStatus.FAILED,
                    WorktreeStatus.RUNNING,
                }:
                    raise WorktreeError(
                        "ERR_WORKTREE_STALE",
                        f"任务当前状态为 {task.status.value}，无法拒绝修改。",
                    )
                raw_hunks: list[dict[str, Any]] = json.loads(str(row["hunks_json"]))

                pending = [
                    h
                    for h in raw_hunks
                    if h.get("status")
                    in {DiffHunkStatus.PENDING.value, DiffHunkStatus.CONFLICTED.value}
                ]
                if scope == "task":
                    rejected_ids = [str(h["hunk_id"]) for h in pending]
                else:
                    by_id = {str(h["hunk_id"]): h for h in pending}
                    requested = list(dict.fromkeys(hunk_ids or []))
                    invalid = [hid for hid in requested if hid not in by_id]
                    if invalid:
                        raise WorktreeError(
                            "ERR_WORKTREE_HUNK_NOT_FOUND",
                            f"未找到可拒绝的修改块：{', '.join(invalid)}",
                        )
                    rejected_ids = requested

                rejected_set = set(rejected_ids)
                remaining_ids: list[str] = []
                for h in raw_hunks:
                    hid = str(h["hunk_id"])
                    if hid in rejected_set:
                        h["status"] = DiffHunkStatus.REJECTED.value
                    elif h.get("status") in {
                        DiffHunkStatus.PENDING.value,
                        DiffHunkStatus.CONFLICTED.value,
                    }:
                        remaining_ids.append(hid)

                should_clean = scope == "task" or len(remaining_ids) == 0
                next_status = WorktreeStatus.REJECTED if should_clean else WorktreeStatus.PARTIAL
                if (
                    any(h.get("status") == DiffHunkStatus.ACCEPTED.value for h in raw_hunks)
                    and should_clean
                ):
                    next_status = WorktreeStatus.MERGED

                conn.execute(
                    "UPDATE worktree_tasks SET status = ?, hunks_json = ? WHERE task_id = ?",
                    (next_status.value, json.dumps(raw_hunks, ensure_ascii=False), task_id),
                )
                conn.execute("COMMIT")
            except BaseException:
                if conn.in_transaction:
                    conn.execute("ROLLBACK")
                raise

        worktree_cleaned = False
        if should_clean:
            worktree_cleaned = cleanup_worktree(root, task_id, status=next_status)

    _ = (task, reason)
    return RejectResult(
        task_id=task_id,
        rejected_hunk_ids=rejected_ids,
        remaining_hunk_ids=remaining_ids,
        status=next_status,
        worktree_cleaned=worktree_cleaned,
    )


def persist_hunk_comment(
    conn: sqlite3.Connection, task_id: str, record: DiffHunkComment,
    followup_task_id: str | None = None,
) -> None:
    conn.execute(
        "INSERT INTO worktree_diff_comments "
        "(comment_id, task_id, hunk_id, comment, followup_task_id, created_at) "
        "VALUES (?, ?, ?, ?, ?, ?)",
        (record.comment_id, task_id, record.hunk_id, record.comment,
         followup_task_id, record.created_at),
    )


def add_hunk_comment(
    workspace: str | Path,
    task_id: str,
    *,
    hunk_id: str,
    comment: str,
    persist: bool = True,
) -> tuple[DiffHunkComment, DiffHunk]:
    """Persist a block-level Diff comment on a non-terminal Worktree hunk."""

    text = comment.strip()
    if not text:
        raise WorktreeError("ERR_REQUEST_INVALID", "批注内容不能为空。")

    root = resolve_workspace(workspace)
    with workspace_publish_lock(root):
        _recover_pending_publish(root)
        conn = _open_existing_v2_db(root)
        if conn is None:
            raise WorktreeError("ERR_WORKTREE_NOT_FOUND", f"未找到 Worktree 任务：{task_id}")
        with closing(conn):
            conn.execute("BEGIN IMMEDIATE")
            try:
                row = conn.execute(
                    "SELECT * FROM worktree_tasks WHERE task_id = ?",
                    (task_id,),
                ).fetchone()
                if row is None:
                    raise WorktreeError(
                        "ERR_WORKTREE_NOT_FOUND",
                        f"未找到 Worktree 任务：{task_id}",
                    )
                task = _row_to_worktree_task(row)
                if task.status in {
                    WorktreeStatus.MERGED,
                    WorktreeStatus.REJECTED,
                    WorktreeStatus.ABORTED,
                    WorktreeStatus.FAILED,
                }:
                    raise WorktreeError(
                        "ERR_WORKTREE_STALE",
                        f"任务已处于终态（{task.status.value}），无法新增块级批注。",
                    )
                hunks = _load_hunks_with_comments(conn, task_id, str(row["hunks_json"]))
                target_hunk = next((h for h in hunks if h.hunk_id == hunk_id), None)
                if target_hunk is None:
                    raise WorktreeError(
                        "ERR_WORKTREE_HUNK_NOT_FOUND",
                        f"未找到所属的修改块：{hunk_id}",
                    )

                record = DiffHunkComment(
                    comment_id=uuid4().hex,
                    hunk_id=hunk_id,
                    comment=text,
                    followup_task_id=None,
                    created_at=_now_iso(),
                )
                if not persist:
                    conn.rollback()
                    return record, target_hunk
                persist_hunk_comment(conn, task_id, record)
                conn.execute("COMMIT")
            except BaseException:
                if conn.in_transaction:
                    conn.execute("ROLLBACK")
                raise
    return record, target_hunk


def bind_comment_followup_task(
    workspace: str | Path,
    comment_id: str,
    followup_task_id: str,
) -> None:
    root = resolve_workspace(workspace)
    with closing(_open_v2_db(root)) as conn:
        conn.execute("BEGIN IMMEDIATE")
        try:
            conn.execute(
                "UPDATE worktree_diff_comments SET followup_task_id = ? WHERE comment_id = ?",
                (followup_task_id, comment_id),
            )
            conn.execute("COMMIT")
        except BaseException:
            if conn.in_transaction:
                conn.execute("ROLLBACK")
            raise


def undo_worktree_merge(
    workspace: str | Path,
    commit_sha: str,
    *,
    expected_head_commit: str | None = None,
    expected_doc_sha256: str | None = None,
    step_hook: Callable[[str], None] | None = None,
) -> UndoResult:
    """Safely undo a recorded PaperFlow merge commit via isolated reverse 3-way merge."""

    root = resolve_workspace(workspace)
    _require_git()
    with workspace_publish_lock(root):
        _recover_pending_publish(root)

        conn = _open_existing_v2_db(root)
        if conn is None:
            raise WorktreeError(
                "ERR_WORKTREE_COMMIT_NOT_FOUND",
                f"未找到可撤销的合入记录：{commit_sha}",
            )
        with closing(conn):
            row = conn.execute(
                "SELECT * FROM merge_history WHERE commit_sha = ?",
                (commit_sha,),
            ).fetchone()
        if row is None:
            raise WorktreeError(
                "ERR_WORKTREE_COMMIT_NOT_FOUND",
                f"未找到可撤销的合入记录：{commit_sha}",
            )
        if int(row["reverted"]) == 1:
            raise WorktreeError(
                "ERR_WORKTREE_ALREADY_UNDONE",
                f"该合入提交已被撤销：{commit_sha}",
            )

        target_files: list[str] = json.loads(str(row["target_files_json"]))
        branch_ref = _git_head_ref(root)
        if branch_ref == "HEAD":
            raise WorktreeError(
                "ERR_WORKTREE_STALE",
                "当前 Git 仓库处于游离 HEAD（detached HEAD）状态，无法安全撤销修改。",
                "请先切回目标分支后重试。",
            )
        current_head = _git_head_sha(root)
        if current_head is None:
            raise WorktreeError("ERR_WORKTREE_STALE", "当前仓库缺少有效 HEAD。")
        if expected_head_commit is not None and expected_head_commit != current_head:
            raise WorktreeError("ERR_WORKTREE_STALE", "分支 HEAD 已更新，请刷新后重试撤销。")
        current_doc_sha = compute_files_sha256(root, target_files)
        if expected_doc_sha256 is not None and expected_doc_sha256 != current_doc_sha:
            raise WorktreeError(
                "ERR_DOC_VERSION_CONFLICT",
                "主稿内容已更新，请刷新后再撤销。",
                details={"current_doc_sha256": current_doc_sha},
            )

        parent_proc = _run_git(["rev-parse", f"{commit_sha}^1"], cwd=root, check=False)
        if parent_proc.returncode != 0:
            raise WorktreeError(
                "ERR_WORKTREE_COMMIT_NOT_FOUND",
                f"无法解析提交 {commit_sha} 的父提交。",
            )
        parent_sha = parent_proc.stdout.decode("utf-8", errors="replace").strip()

        real_index = _real_git_index_path(root)
        index_lock: _OwnedIndexLock | None = None
        op_id = f"undo_{commit_sha[:12]}_{uuid4().hex[:8]}"
        merge_dir = root / _MERGE_CACHE_REL / op_id
        merge_dir.mkdir(parents=True, exist_ok=True)
        try:
            index_lock = _acquire_git_index_lock(real_index)
            _check_target_staged_clean(root, target_files)

            conflicts: list[dict[str, object]] = []
            undo_files: list[dict[str, Any]] = []
            for rel in target_files:
                base_exists, base_text = _git_blob_text(root, commit_sha, rel)
                theirs_exists, theirs_text = _git_blob_text(root, parent_sha, rel)
                _, _, head_mode = _git_blob_bytes(root, current_head, rel)
                target_path = root / rel
                ours_exists = target_path.is_file()
                ours_bytes = target_path.read_bytes() if ours_exists else b""

                ok, after_exists, after_bytes, conflict = _merge_three_way_file(
                    root,
                    merge_dir,
                    rel,
                    base_exists=base_exists,
                    base_text=base_text,
                    ours_exists=ours_exists,
                    ours_bytes=ours_bytes,
                    theirs_exists=theirs_exists,
                    theirs_text=theirs_text,
                )
                if not ok:
                    assert conflict is not None
                    conflicts.append(conflict)
                    continue

                pre_idx_ex, pre_idx_mode, pre_idx_oid = _read_index_entry(root, real_index, rel)
                undo_files.append(
                    {
                        "file_path": rel,
                        "mode": head_mode or "100644",
                        "before_exists": ours_exists,
                        "before_b64": base64.b64encode(ours_bytes).decode("ascii"),
                        "after_exists": after_exists,
                        "after_b64": base64.b64encode(after_bytes).decode("ascii"),
                        "after_bytes": after_bytes,
                        "pre_index_exists": pre_idx_ex,
                        "pre_index_mode": pre_idx_mode,
                        "pre_index_oid": pre_idx_oid,
                    }
                )

            if conflicts:
                raise WorktreeError(
                    "ERR_MERGE_CONFLICT",
                    "撤销该提交与您后续对同一段落的编辑存在冲突，主稿未受影响。",
                    "请手动解决冲突后再尝试撤销。",
                    details={"conflicted_hunk_ids": [], "conflicted_files": conflicts},
                )

            _ensure_git_identity(root)
            commit_idx = merge_dir / "commit.index"
            _run_git(
                ["read-tree", current_head],
                cwd=root,
                env={"GIT_INDEX_FILE": str(commit_idx)},
            )
            post_entries: dict[str, tuple[bool, str, str]] = {}
            for item in undo_files:
                rel = str(item["file_path"])
                if item["after_exists"]:
                    oid = _git_hash_object_write(root, rel, item["after_bytes"])
                    post_entries[rel] = (True, str(item["mode"]), oid)
                    item["post_index_exists"] = True
                    item["post_index_mode"] = str(item["mode"])
                    item["post_index_oid"] = oid
                else:
                    post_entries[rel] = (False, str(item["mode"]), "")
                    item["post_index_exists"] = False
                    item["post_index_mode"] = str(item["mode"])
                    item["post_index_oid"] = ""

            _update_index_entries(root, commit_idx, post_entries)
            undo_tree = _run_git(
                ["write-tree"],
                cwd=root,
                env={"GIT_INDEX_FILE": str(commit_idx)},
            ).stdout.decode("utf-8", errors="replace").strip()
            undo_commit = _run_git(
                [
                    "commit-tree",
                    undo_tree,
                    "-p",
                    current_head,
                    "-m",
                    f"paperflow: undo merge {commit_sha[:12]}",
                ],
                cwd=root,
            ).stdout.decode("utf-8", errors="replace").strip()

            cand_idx = merge_dir / "candidate.index"
            if real_index.is_file():
                shutil.copy2(real_index, cand_idx)
            else:
                cand_idx.unlink(missing_ok=True)
            _update_index_entries(root, cand_idx, post_entries)

            serializable_files = [
                {k: v for k, v in item.items() if k != "after_bytes"}
                for item in undo_files
            ]
            branch_ref = _git_head_ref(root)
            if branch_ref == "HEAD":
                raise WorktreeError(
                    "ERR_WORKTREE_STALE",
                    "当前 Git 仓库处于游离 HEAD（detached HEAD）状态，无法安全撤销修改。",
                )

            publish_log: dict[str, Any] = {
                "op_id": op_id,
                "kind": "undo",
                "target_commit_sha": commit_sha,
                "branch_ref": branch_ref,
                "old_ref": current_head,
                "new_ref": undo_commit,
                "candidate_index_path": str(cand_idx),
                "files": serializable_files,
                "step": "prepared",
            }
            _write_json_atomic(_publish_log_path(root), publish_log)

            _apply_publish_step_2_and_3_4_5(
                root,
                publish_log,
                real_index=real_index,
                step_hook=step_hook,
            )

            return UndoResult(
                commit_sha=commit_sha,
                undo_commit=undo_commit,
                reverted=True,
            )
        except BaseException:
            if not _publish_log_path(root).is_file():
                shutil.rmtree(merge_dir, ignore_errors=True)
            raise
        finally:
            if index_lock is not None:
                index_lock.release()


def list_pending_diff_count(workspace: str | Path) -> int:
    root = resolve_workspace(workspace)
    if not database_path(root).is_file():
        return 0
    try:
        db_file = database_path(root)
        with closing(connect_database(db_file, load_vector=False, must_exist=True)) as conn:
            has_tbl = conn.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name='worktree_tasks'"
            ).fetchone()
            if has_tbl is None:
                return 0
            rows = conn.execute(
                "SELECT hunks_json FROM worktree_tasks WHERE status IN ('diff_ready', 'partial')"
            ).fetchall()
            total = 0
            for row in rows:
                for hunk in json.loads(str(row["hunks_json"])):
                    if hunk.get("status") in {
                        DiffHunkStatus.PENDING.value,
                        DiffHunkStatus.CONFLICTED.value,
                    }:
                        total += 1
            return total
    except sqlite3.Error:
        return 0


__all__ = [
    "AcceptResult",
    "RejectResult",
    "UndoResult",
    "WorktreeError",
    "accept_worktree_diff",
    "add_hunk_comment",
    "bind_comment_followup_task",
    "cleanup_worktree",
    "create_worktree_task",
    "ensure_git_workspace",
    "finalize_worktree_diff",
    "get_block_diff",
    "get_worktree_task",
    "list_pending_diff_count",
    "list_worktree_tasks",
    "recover_pending_publish",
    "reject_worktree_diff",
    "undo_worktree_merge",
]
