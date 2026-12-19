"""Document-First manuscript engine for PaperFlow v2.0 (Milestone 2).

Handles:
- ``manuscript/`` single-file (``paper.md``) and multi-file (``manuscript/*.md``)
  discovery, reading, section anchor parsing (``<!-- pf:sec=... -->``), and
  LF-normalized SHA-256 versioning;
- Read-only compatibility detection for v1 ``draft_md/draft.md`` +
  ``prewrite/outline.yaml`` workspaces without mutating v1 files;
- Explicit, non-destructive atomic migration from v1 to ``manuscript/``;
- Version-checked saving (``PUT /api/document``) under the shared publish lock;
- Full-context prompt assembly (outline, preceding context, trailing 300 words
  & terminology list, references, and locked asset facts) for M2 tasks.
"""

# ruff: noqa: RUF001

from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import sqlite3
import subprocess
import sys
import time
from collections.abc import Iterator, Mapping
from contextlib import closing, contextmanager, suppress
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Literal
from uuid import uuid4

from paperflow.core.db import PaperFlowError, connect_database, database_path, resolve_workspace
from paperflow.core.models import DocumentSection, DocumentSourceMode
from paperflow.engines.assets import AssetError, load_locked_manifest
from paperflow.selection import prepare_markdown_selection

MANUSCRIPT_DIR = "manuscript"
SINGLE_FILE_NAME = "paper.md"
LEGACY_DRAFT_REL = Path("draft_md") / "draft.md"
LEGACY_OUTLINE_REL = Path("prewrite") / "outline.yaml"

_ANCHOR_RE = re.compile(r"^\s*<!--\s*pf:sec=([A-Za-z0-9_.:-]+)\s*-->\s*$")
_HEADING_RE = re.compile(r"^(#{1,6})\s+(.+?)\s*$")
_FENCE_RE = re.compile(r"^\s*(```|~~~)")
_SLOT_COMMENT_RE = re.compile(r"^\s*<!--\s*SLOT_(?:START|END)(?::\s*[^>]*)?\s*-->\s*$")
_SLOT_TEX_RE = re.compile(r"^\s*%\s*SLOT_(?:START|END)(?::\s*.*)?\s*$")
_WINDOWS_RESERVED = frozenset(
    {
        "CON",
        "PRN",
        "AUX",
        "NUL",
        *(f"COM{i}" for i in range(1, 10)),
        *(f"LPT{i}" for i in range(1, 10)),
    }
)
_WORD_TOKEN_RE = re.compile(r"[\u4e00-\u9fff]|[A-Za-z0-9_'-]+")
_TERM_TOKEN_RE = re.compile(r"\b[A-Za-z][A-Za-z0-9_-]{2,}\b")


class DocumentError(PaperFlowError):
    """Structured error for Document-First operations."""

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
class DocumentState:
    source_mode: DocumentSourceMode
    read_only: bool
    migration_available: bool
    file_path: str | None
    files: list[str]
    content: str
    doc_sha256: str
    head_commit: str | None
    sections: list[DocumentSection]
    file_contents: dict[str, str]


@dataclass(frozen=True)
class DocumentSaveResult:
    file_path: str
    doc_sha256: str
    updated_at: str


@dataclass(frozen=True)
class DocumentMigrateResult:
    source_mode: DocumentSourceMode
    files: list[str]
    doc_sha256: str


@dataclass(frozen=True)
class DocumentCommitEntry:
    commit_sha: str
    subject: str
    can_undo: bool


def normalize_lf(text: str) -> str:
    return text.replace("\r\n", "\n").replace("\r", "\n")


def detect_eol_bytes(raw: bytes) -> str:
    """Detect whether raw file bytes use CRLF or LF line endings."""

    return "\r\n" if b"\r\n" in raw else "\n"


def apply_eol_text(text: str, eol: str) -> str:
    """Normalize text to LF and convert to ``eol`` (``\\r\\n`` or ``\\n``)."""

    lf = normalize_lf(text)
    return lf.replace("\n", "\r\n") if eol == "\r\n" else lf


def sha256_lf(text: str) -> str:
    return hashlib.sha256(normalize_lf(text).encode("utf-8")).hexdigest()


def compute_files_sha256(root: Path, rel_paths: list[str]) -> str:
    """Compute document SHA-256 matching v2_api_contract.md §4.4.

    Single file: SHA-256 of UTF-8 LF-normalized text (or compact JSON array if
    missing). Multi-file: sorted ``[[rel_path, sha256_or_null], ...]`` compact
    UTF-8 JSON array hashed with SHA-256.
    """

    contents: dict[str, str | None] = {}
    for rel in dict.fromkeys(rel_paths):
        target = root / rel
        contents[rel] = target.read_text(encoding="utf-8") if target.is_file() else None
    return _content_sha256(contents)


def _content_sha256(contents: Mapping[str, str | None]) -> str:
    entries = [
        [rel, sha256_lf(text) if text is not None else None]
        for rel, text in sorted(contents.items())
    ]
    if len(entries) == 1 and entries[0][1] is not None:
        return entries[0][1]
    payload = json.dumps(entries, separators=(",", ":"), ensure_ascii=False)
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


@contextmanager
def workspace_publish_lock(workspace: Path) -> Iterator[None]:
    """Cross-process lock shared by PUT /api/document, Accept, and Undo."""

    root = resolve_workspace(workspace)
    lock_dir = root / ".paperflow" / "cache" / "merge"
    lock_dir.mkdir(parents=True, exist_ok=True)
    lock_path = lock_dir / "publish.lock"
    handle = lock_path.open("a+b")
    try:
        if sys.platform == "win32":
            import msvcrt

            deadline = time_monotonic_deadline(5.0)
            while True:
                handle.seek(0)
                try:
                    msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
                    break
                except OSError as exc:
                    if time_monotonic_now() >= deadline:
                        raise DocumentError(
                            "ERR_WORKTREE_GIT_BUSY",
                            "另一个写入或合并发布操作正在进行，请稍后重试。",
                            "等待当前保存或合并完成后重试。",
                        ) from exc
                    time_sleep(0.05)
        else:
            import fcntl

            fcntl.flock(handle.fileno(), fcntl.LOCK_EX)
        try:
            yield
        finally:
            if sys.platform == "win32":
                import msvcrt

                handle.seek(0)
                with suppress(OSError):
                    msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)
            else:
                import fcntl

                with suppress(OSError):
                    fcntl.flock(handle.fileno(), fcntl.LOCK_UN)
    finally:
        handle.close()


def time_monotonic_now() -> float:
    import time

    return time.monotonic()


def time_monotonic_deadline(seconds: float) -> float:
    import time

    return time.monotonic() + seconds


def time_sleep(seconds: float) -> None:
    import time

    time.sleep(seconds)


class ConcurrentFileEditError(OSError):
    """The expected file image changed before an atomic write completed."""


def _read_text_utf8_retry(path: Path, *, attempts: int = 10, delay_s: float = 0.015) -> str:
    """Read UTF-8 text while tolerating brief Windows file-replacement locks."""

    for attempt in range(attempts):
        try:
            return path.read_text(encoding="utf-8")
        except PermissionError:
            if attempt >= attempts - 1:
                raise
            time.sleep(delay_s)
    return path.read_text(encoding="utf-8")


def atomic_write_bytes(
    path: Path,
    data: bytes,
    *,
    expected: bytes | None = None,
    recovery_file: Path | None = None,
    restore_displaced: bool = True,
) -> None:
    """Atomically replace a file with raw bytes, using ReplaceFileW on Windows."""

    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.{os.getpid()}.{uuid4().hex[:6]}.tmp")
    backup = path.with_name(f".{path.name}.{os.getpid()}.{uuid4().hex[:6]}.bak")
    preserve_backup = False
    try:
        with tmp.open("wb") as handle:
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
        if expected is not None and (not path.is_file() or path.read_bytes() != expected):
            raise ConcurrentFileEditError(f"File changed before replacement: {path}")
        if os.name == "nt" and (expected is not None or path.is_file()):
            import ctypes

            kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
            replaced = 0
            err = 0
            for attempt in range(8):
                replaced = int(
                    kernel32.ReplaceFileW(
                        str(path),
                        str(tmp),
                        str(backup),
                        0x00000001,  # REPLACEFILE_WRITE_THROUGH
                        None,
                        None,
                    )
                )
                if replaced:
                    break
                err = ctypes.get_last_error()
                if err not in {5, 32} or attempt >= 7:
                    break
                time.sleep(0.015)
            if not replaced:
                raise OSError(err, f"ReplaceFileW failed with winerror {err}")
            if expected is not None:
                preserve_backup = True
                displaced = backup.read_bytes()
                if displaced != expected:
                    if recovery_file is not None:
                        recovery_file.parent.mkdir(parents=True, exist_ok=True)
                        os.replace(backup, recovery_file)
                    if restore_displaced and path.is_file() and path.read_bytes() == data:
                        retry_recovery = (
                            recovery_file.with_name(f"{uuid4().hex}-{recovery_file.name}")
                            if recovery_file is not None
                            else None
                        )
                        atomic_write_bytes(
                            path,
                            displaced,
                            expected=data,
                            recovery_file=retry_recovery,
                            restore_displaced=False,
                        )
                    raise ConcurrentFileEditError(f"File changed during replacement: {path}")
                preserve_backup = False
        else:
            os.replace(tmp, path)
    finally:
        tmp.unlink(missing_ok=True)
        if not preserve_backup:
            backup.unlink(missing_ok=True)


def atomic_write_text(path: Path, content: str, *, preserve_eol: bool = True) -> None:
    """Atomically replace a file with UTF-8 text while preserving existing CRLF/LF EOL."""

    if preserve_eol and path.is_file():
        eol = detect_eol_bytes(path.read_bytes())
    else:
        eol = "\r\n" if (preserve_eol and "\r\n" in content) else "\n"
    encoded = apply_eol_text(content, eol).encode("utf-8")
    atomic_write_bytes(path, encoded)


def validate_manuscript_rel_path(root: Path, raw_path: str) -> str:
    """Validate that a relative POSIX path stays inside ``manuscript/*.md``."""

    candidate = raw_path.strip()
    if not candidate or "\\" in candidate or candidate.startswith("/") or ":" in candidate:
        raise DocumentError(
            "ERR_DOC_PATH_INVALID",
            f"非法文稿路径：{raw_path!r}。",
            "请使用相对工作区的正斜杠路径（例如 manuscript/paper.md）。",
        )
    parts = candidate.split("/")
    if any(part in {"", ".", ".."} for part in parts):
        raise DocumentError(
            "ERR_DOC_PATH_INVALID",
            f"文稿路径不得包含相对跳转段：{raw_path!r}。",
            "请使用 manuscript/ 目录下的有效相对路径。",
        )
    if parts[0] != MANUSCRIPT_DIR or not candidate.lower().endswith(".md"):
        raise DocumentError(
            "ERR_DOC_PATH_INVALID",
            f"只允许写入 manuscript/ 下的 Markdown 文件：{raw_path!r}。",
            "请指定 manuscript/*.md 路径。",
        )
    for part in parts:
        stem = part.split(".", 1)[0].upper()
        if stem in _WINDOWS_RESERVED:
            raise DocumentError(
                "ERR_DOC_PATH_INVALID",
                f"路径包含系统保留文件名：{raw_path!r}。",
                "请更换文件名后重试。",
            )
    manuscript_root = (root / MANUSCRIPT_DIR).resolve()
    resolved = (root / candidate).resolve()
    try:
        manuscript_root.relative_to(root)
        resolved.relative_to(manuscript_root)
    except ValueError as exc:
        raise DocumentError(
            "ERR_DOC_PATH_INVALID",
            f"文稿路径越界：{raw_path!r}。",
            "路径必须严格位于 manuscript/ 目录内。",
        ) from exc
    return candidate


def list_manuscript_paths(root: Path) -> list[Path]:
    manuscript_root = root / MANUSCRIPT_DIR
    if not manuscript_root.resolve().is_relative_to(root):
        raise DocumentError("ERR_DOC_PATH_INVALID", "文稿目录必须位于论文工作区内。")
    if not manuscript_root.is_dir():
        return []
    entries = (
        validate_manuscript_rel_path(root, path.relative_to(root).as_posix())
        for path in manuscript_root.rglob("*.md")
        if path.is_file()
    )
    return [root / entry for entry in sorted(entries)]


def _discover_source_mode(root: Path) -> tuple[DocumentSourceMode, list[str]]:
    md_files = list_manuscript_paths(root)
    if md_files:
        return DocumentSourceMode.V2_MANUSCRIPT, [
            path.relative_to(root).as_posix() for path in md_files
        ]

    legacy_draft = root / LEGACY_DRAFT_REL
    if legacy_draft.is_file():
        return DocumentSourceMode.V1_READONLY_COMPAT, [LEGACY_DRAFT_REL.as_posix()]

    raise DocumentError(
        "ERR_DOC_NOT_FOUND",
        "当前工作区未找到主稿文件（manuscript/*.md 或 draft_md/draft.md）。",
        "请先创建 manuscript/paper.md，或确认旧稿文件存在。",
    )


def _slugify_section_id(title: str, used: set[str], fallback_index: int) -> str:
    ascii_slug = re.sub(r"[^a-z0-9]+", "-", title.lower()).strip("-")
    base = ascii_slug[:40] if ascii_slug else f"sec-{fallback_index}"
    candidate = base
    suffix = 2
    while candidate in used:
        candidate = f"{base}-{suffix}"
        suffix += 1
    used.add(candidate)
    return candidate


def parse_file_sections(
    file_path: str,
    markdown_text: str,
    *,
    used_ids: set[str] | None = None,
) -> list[DocumentSection]:
    """Parse ``<!-- pf:sec=<id> -->`` anchors and Markdown headings from one file."""

    used = used_ids if used_ids is not None else set()
    normalized = normalize_lf(markdown_text)
    lines = normalized.split("\n")
    total_lines = max(1, len(lines))

    raw_starts: list[tuple[int, str | None, int, str]] = []
    in_fence = False
    pending_anchor: tuple[int, str] | None = None

    for idx, line in enumerate(lines, start=1):
        if _FENCE_RE.match(line):
            in_fence = not in_fence
            pending_anchor = None
            continue
        if in_fence:
            continue

        anchor_match = _ANCHOR_RE.match(line)
        if anchor_match:
            if pending_anchor is not None:
                # Previous standalone anchor without heading
                raw_starts.append((pending_anchor[0], pending_anchor[1], 2, pending_anchor[1]))
            pending_anchor = (idx, anchor_match.group(1))
            continue

        heading_match = _HEADING_RE.match(line)
        if heading_match:
            level = len(heading_match.group(1))
            title = heading_match.group(2).strip()
            if pending_anchor is not None:
                start_line, explicit_id = pending_anchor
                pending_anchor = None
                raw_starts.append((start_line, explicit_id, level, title))
            else:
                raw_starts.append((idx, None, level, title))
            continue

        if line.strip() and pending_anchor is not None:
            # Non-blank non-heading line immediately after anchor: standalone anchored section
            start_line, explicit_id = pending_anchor
            pending_anchor = None
            preview = line.strip()[:60]
            raw_starts.append((start_line, explicit_id, 2, preview))

    if pending_anchor is not None:
        raw_starts.append((pending_anchor[0], pending_anchor[1], 2, pending_anchor[1]))

    if not raw_starts:
        fallback_id = Path(file_path).stem
        if fallback_id in used:
            fallback_id = _slugify_section_id(fallback_id, used, 1)
        else:
            used.add(fallback_id)
        first_line = next((ln.strip() for ln in lines if ln.strip()), Path(file_path).stem)
        return [
            DocumentSection(
                section_id=fallback_id,
                title=first_line[:80],
                file_path=file_path,
                level=1,
                start_line=1,
                end_line=total_lines,
            )
        ]

    sections: list[DocumentSection] = []
    for i, (sec_start, raw_explicit_id, sec_level, sec_title) in enumerate(raw_starts):
        end_line = raw_starts[i + 1][0] - 1 if i + 1 < len(raw_starts) else total_lines
        end_line = max(sec_start, end_line)
        if raw_explicit_id is not None:
            sec_id = raw_explicit_id
            if sec_id in used:
                sec_id = _slugify_section_id(raw_explicit_id, used, i + 1)
            else:
                used.add(sec_id)
        else:
            sec_id = _slugify_section_id(sec_title, used, i + 1)
        sections.append(
            DocumentSection(
                section_id=sec_id,
                title=sec_title,
                file_path=file_path,
                level=sec_level,
                start_line=sec_start,
                end_line=end_line,
            )
        )
    return sections


def _git_head_commit(root: Path) -> str | None:
    if not (root / ".git").exists():
        return None
    git = shutil.which("git")
    if git is None:
        return None
    proc = subprocess.run(
        [git, "-C", str(root), "rev-parse", "--verify", "HEAD"],
        shell=False,
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        check=False,
    )
    if proc.returncode != 0:
        return None
    sha = proc.stdout.strip()
    return sha if re.fullmatch(r"[0-9a-f]{40}", sha) else None


def load_document(workspace: str | Path | None) -> DocumentState:
    """Load the active manuscript (or read-only v1 legacy draft) and parse sections."""

    root = resolve_workspace(workspace)
    mode, files = _discover_source_mode(root)
    used_ids: set[str] = set()
    sections: list[DocumentSection] = []
    file_contents: dict[str, str] = {}

    for rel in files:
        raw = _read_text_utf8_retry(root / rel)
        normalized = normalize_lf(raw)
        file_contents[rel] = normalized
        sections.extend(parse_file_sections(rel, normalized, used_ids=used_ids))

    content = (
        file_contents[files[0]]
        if len(files) == 1
        else "\n\n".join(file_contents[rel] for rel in files)
    )
    doc_sha256 = _content_sha256(file_contents)
    resolved_file_path: str | None = files[0] if len(files) == 1 else None
    return DocumentState(
        source_mode=mode,
        read_only=(mode is DocumentSourceMode.V1_READONLY_COMPAT),
        migration_available=(mode is DocumentSourceMode.V1_READONLY_COMPAT),
        file_path=resolved_file_path,
        files=files,
        content=content,
        doc_sha256=doc_sha256,
        head_commit=_git_head_commit(root),
        sections=sections,
        file_contents=file_contents,
    )


def get_document_outline(workspace: str | Path | None) -> list[DocumentSection]:
    return load_document(workspace).sections


def get_document_section(
    workspace: str | Path | None,
    section_id: str,
) -> tuple[DocumentSection, str, int]:
    state = load_document(workspace)
    target = next((sec for sec in state.sections if sec.section_id == section_id), None)
    if target is None:
        raise DocumentError(
            "ERR_DOC_SECTION_NOT_FOUND",
            f"未找到章节：{section_id!r}。",
            "请刷新大纲并选择有效章节。",
            details={"section_id": section_id},
        )
    file_text = state.file_contents[target.file_path]
    lines = file_text.split("\n")
    chunk = "\n".join(lines[target.start_line - 1 : target.end_line])
    word_count = len(_WORD_TOKEN_RE.findall(chunk))
    return target, chunk, word_count


def save_document(
    workspace: str | Path | None,
    *,
    content: str,
    expected_doc_sha256: str,
    file_path: str | None = None,
) -> DocumentSaveResult:
    """Persist an editor change with full-manuscript version check and publish lock."""

    root = resolve_workspace(workspace)
    with workspace_publish_lock(root):
        state = load_document(root)
        if state.read_only:
            raise DocumentError(
                "ERR_DOC_READONLY_COMPAT",
                "当前工作区处于旧稿只读兼容模式，无法直接保存修改。",
                "请先确认迁徙至新版文稿目录后再编辑保存。",
            )

        if len(state.files) > 1:
            if not file_path:
                raise DocumentError(
                    "ERR_DOC_PATH_INVALID",
                    "多文件章节模式下保存必须指定目标文件路径。",
                    "请传入要保存的 manuscript/*.md 相对路径。",
                )
            target_rel = validate_manuscript_rel_path(root, file_path)
            if target_rel not in state.files:
                raise DocumentError(
                    "ERR_DOC_NOT_FOUND",
                    f"目标章节文件不存在：{target_rel}",
                    "请刷新文稿列表后重试。",
                )
        else:
            if file_path is not None:
                target_rel = validate_manuscript_rel_path(root, file_path)
                if target_rel != state.files[0]:
                    raise DocumentError(
                        "ERR_DOC_NOT_FOUND",
                        f"目标文稿文件不存在：{target_rel}",
                        f"当前主稿为 {state.files[0]}。",
                    )
            else:
                target_rel = state.files[0]

        if expected_doc_sha256 != state.doc_sha256:
            raise DocumentError(
                "ERR_DOC_VERSION_CONFLICT",
                "文稿已在外部或另一操作中更新，当前版本已过期。",
                "请重新读取最新文稿内容后决定保留或覆盖。",
                details={"current_doc_sha256": state.doc_sha256},
            )

        target = root / target_rel
        try:
            original = target.read_bytes()
            if normalize_lf(original.decode("utf-8")) != state.file_contents[target_rel]:
                raise ConcurrentFileEditError(str(target))
            encoded = apply_eol_text(content, detect_eol_bytes(original)).encode("utf-8")
            recovery_file = (
                root
                / ".paperflow"
                / "cache"
                / "merge"
                / "editor-save-conflicts"
                / f"{uuid4().hex}-{target.name}"
            )
            atomic_write_bytes(target, encoded, expected=original, recovery_file=recovery_file)
        except (ConcurrentFileEditError, FileNotFoundError) as exc:
            raise DocumentError(
                "ERR_DOC_VERSION_CONFLICT",
                "保存期间文稿已在外部更新，已保留检测到的外部版本。",
                "请重新读取最新文稿内容后再保存。",
                details={"current_doc_sha256": compute_files_sha256(root, state.files)},
            ) from exc
        # Never acknowledge an intervening writer's bytes as this editor's baseline.
        expected_after = _content_sha256({**state.file_contents, target_rel: normalize_lf(content)})
        try:
            after = load_document(root)
            if after.doc_sha256 != expected_after or target.read_bytes() != encoded:
                raise ConcurrentFileEditError(str(target))
        except (OSError, UnicodeError, DocumentError, ConcurrentFileEditError) as exc:
            raise DocumentError(
                "ERR_DOC_VERSION_CONFLICT",
                "保存后磁盘内容已变化，请重新读取并比对两个版本。",
                details={"current_doc_sha256": compute_files_sha256(root, state.files)},
            ) from exc
        new_sha = expected_after
        updated_at = datetime.now(UTC).isoformat(timespec="seconds").replace("+00:00", "Z")
        return DocumentSaveResult(
            file_path=target_rel,
            doc_sha256=new_sha,
            updated_at=updated_at,
        )


def _strip_v1_fences_with_anchors(raw_text: str) -> str:
    """Convert v1 fenced draft into clean Document-First Markdown with ``pf:sec`` anchors."""

    lines = normalize_lf(raw_text).split("\n")
    out: list[str] = []
    heading_count = 0
    used: set[str] = set()
    active_slot_id: str | None = None

    for line in lines:
        slot_start = re.match(r"^\s*<!--\s*SLOT_START:\s*([A-Za-z0-9_.-]+)\s*-->\s*$", line)
        if slot_start:
            active_slot_id = slot_start.group(1)
            continue
        if _SLOT_COMMENT_RE.match(line) or _SLOT_TEX_RE.match(line):
            active_slot_id = None
            continue

        heading_match = _HEADING_RE.match(line)
        if heading_match:
            heading_count += 1
            prev_non_blank = next((ln for ln in reversed(out) if ln.strip()), "")
            if not _ANCHOR_RE.match(prev_non_blank):
                sec_id = _slugify_section_id(heading_match.group(2), used, heading_count)
                out.append(f"<!-- pf:sec={sec_id} -->")
            out.append(line)
            active_slot_id = None
            continue

        if active_slot_id is not None and line.strip():
            # Keep track of first slot body when no heading exists
            prev_non_blank = next((ln for ln in reversed(out) if ln.strip()), "")
            if not prev_non_blank:
                out.append(f"<!-- pf:sec={active_slot_id} -->")
            active_slot_id = None

        out.append(line)

    cleaned = "\n".join(out)
    cleaned = re.sub(r"\n{3,}", "\n\n", cleaned).strip() + "\n"
    return cleaned


def _split_markdown_by_section(cleaned_md: str) -> list[tuple[str, str]]:
    """Split Markdown at level-1/2 headings (with their preceding ``pf:sec`` anchor)."""

    lines = normalize_lf(cleaned_md).split("\n")
    chunks: list[tuple[str, list[str]]] = []
    current_name = "00_frontmatter.md"
    current_lines: list[str] = []
    pending_anchor: str | None = None
    section_idx = 0
    in_fence = False

    for line in lines:
        if _FENCE_RE.match(line):
            in_fence = not in_fence
            if pending_anchor is not None:
                current_lines.append(pending_anchor)
                pending_anchor = None
            current_lines.append(line)
            continue
        if not in_fence and _ANCHOR_RE.match(line):
            if pending_anchor is not None:
                current_lines.append(pending_anchor)
            pending_anchor = line
            continue

        heading = _HEADING_RE.match(line) if not in_fence else None
        if heading and len(heading.group(1)) <= 2:
            if any(ln.strip() for ln in current_lines):
                chunks.append((current_name, current_lines))
            section_idx += 1
            anchor_match = _ANCHOR_RE.match(pending_anchor) if pending_anchor else None
            slug = (
                anchor_match.group(1)
                if anchor_match
                else re.sub(r"[^a-z0-9]+", "-", heading.group(2).lower()).strip("-")[:32]
                or f"sec_{section_idx}"
            )
            current_name = f"{section_idx:02d}_{slug}.md"
            current_lines = [pending_anchor, line] if pending_anchor else [line]
            pending_anchor = None
            continue

        if pending_anchor is not None:
            current_lines.append(pending_anchor)
            pending_anchor = None
        current_lines.append(line)

    if pending_anchor is not None:
        current_lines.append(pending_anchor)
    if any(ln.strip() for ln in current_lines) or not chunks:
        chunks.append((current_name, current_lines))

    return [(name, "\n".join(body).strip() + "\n") for name, body in chunks]


def migrate_v1_to_v2(
    workspace: str | Path | None,
    *,
    confirm: str,
    target_layout: str = "single_file",
) -> DocumentMigrateResult:
    """Non-destructively copy v1 ``draft_md/draft.md`` into ``manuscript/``."""

    if confirm != "MIGRATE_TO_V2":
        raise DocumentError(
            "ERR_DOC_MIGRATION_CONFIRMATION_REQUIRED",
            "迁徙至新版文稿格式需要显式确认。",
            "请确认并传入 confirm='MIGRATE_TO_V2'。",
        )
    if target_layout not in {"single_file", "by_section"}:
        raise DocumentError(
            "ERR_REQUEST_INVALID",
            f"不支持的目标布局：{target_layout!r}。",
            "请使用 'single_file' 或 'by_section'。",
        )

    root = resolve_workspace(workspace)
    with workspace_publish_lock(root):
        manuscript_root = root / MANUSCRIPT_DIR
        if manuscript_root.is_dir() and any(p.is_file() for p in manuscript_root.rglob("*.md")):
            raise DocumentError(
                "ERR_DOC_ALREADY_MIGRATED",
                "manuscript/ 主稿目录已存在，拒绝重复覆写。",
                "可直接编辑 manuscript/ 下的文稿文件。",
            )

        legacy_draft = root / LEGACY_DRAFT_REL
        if not legacy_draft.is_file():
            raise DocumentError(
                "ERR_DRAFT_MISSING",
                "未找到可迁徙的旧稿 draft_md/draft.md。",
                "请确认工作区包含 draft_md/draft.md，或直接新建 manuscript/paper.md。",
            )

        raw_draft = legacy_draft.read_text(encoding="utf-8")
        cleaned = _strip_v1_fences_with_anchors(raw_draft)

        staging = root / ".paperflow" / "cache" / f"migrate_v2_{uuid4().hex[:8]}"
        staging.mkdir(parents=True, exist_ok=True)
        try:
            if target_layout == "single_file":
                (staging / SINGLE_FILE_NAME).write_text(cleaned, encoding="utf-8", newline="\n")
            else:
                for filename, text in _split_markdown_by_section(cleaned):
                    (staging / filename).write_text(text, encoding="utf-8", newline="\n")

            if manuscript_root.exists():
                # Existing empty manuscript dir: move files in atomically
                for src in sorted(staging.glob("*.md")):
                    os.replace(src, manuscript_root / src.name)
            else:
                os.replace(staging, manuscript_root)
        finally:
            if staging.exists():
                shutil.rmtree(staging, ignore_errors=True)

        state = load_document(root)
        return DocumentMigrateResult(
            source_mode=state.source_mode,
            files=state.files,
            doc_sha256=state.doc_sha256,
        )


def list_document_history(
    workspace: str | Path | None,
    *,
    limit: int = 50,
) -> list[DocumentCommitEntry]:
    """Return Git commit history for manuscript/ with undoable PaperFlow merge flags."""

    root = resolve_workspace(workspace)
    if not (root / ".git").exists():
        return []
    git = shutil.which("git")
    if git is None:
        return []

    head = _git_head_commit(root)
    if head is None:
        return []

    proc = subprocess.run(
        [git, "-C", str(root), "log", f"-n{max(1, min(limit, 200))}", "--format=%H%x09%s"],
        shell=False,
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        check=False,
    )
    if proc.returncode != 0:
        return []

    undoable: set[str] = set()
    db_file = database_path(root)
    if db_file.is_file():
        try:
            with closing(connect_database(db_file, load_vector=False, must_exist=True)) as conn:
                has_tbl = conn.execute(
                    "SELECT 1 FROM sqlite_master WHERE type='table' AND name='merge_history'"
                ).fetchone()
                if has_tbl is not None:
                    rows = conn.execute(
                        "SELECT commit_sha FROM merge_history WHERE reverted = 0"
                    ).fetchall()
                    undoable = {str(r[0]) for r in rows}
        except sqlite3.Error:
            undoable = set()

    entries: list[DocumentCommitEntry] = []
    for line in proc.stdout.splitlines():
        if "\t" not in line:
            continue
        sha, subject = line.split("\t", 1)
        sha = sha.strip()
        if re.fullmatch(r"[0-9a-f]{40}", sha):
            entries.append(
                DocumentCommitEntry(
                    commit_sha=sha,
                    subject=subject.strip(),
                    can_undo=(sha in undoable),
                )
            )
    return entries


DEFAULT_FULL_DOC_SEGMENT_CHARS = 24_000
_MIN_SEGMENT_CHARS = 200
_DELETE_INTENT_RE = re.compile(
    r"(?:\b(?:delete|remove|drop|trim|shorten|condense|compress|cut|omit|prune|strip)\b"
    r"|删除|删去|删掉|移除|去除|裁掉|裁剪|精简|压缩|缩减|去掉)",
    re.I,
)
_NEGATED_DELETE_RE = re.compile(
    r"(?:不(?:要|得|许|可|能)?|切勿|勿|避免|禁止|无需|严禁|别|"
    r"\b(?:never|not|avoid|without|don['’]t)\b)[^。；，,.;\n]{0,16}"
    + _DELETE_INTENT_RE.pattern, re.I,
)


@dataclass(frozen=True)
class FullDocSegment:
    """One deterministic segment of a full-document drafting/polishing plan."""

    segment_index: int
    total_segments: int
    file_path: str
    start_line: int
    end_line: int
    section_ids: tuple[str, ...]
    original_text: str
    segment_sha256: str
    is_full_file: bool


@dataclass(frozen=True)
class FullDocPlan:
    """Delivery plan for full-document tasks (single-pass or managed segmentation)."""

    strategy: Literal["single_pass", "segmented"]
    segment_max_chars: int
    total_chars: int
    target_files: tuple[str, ...]
    expected_anchors: tuple[str, ...]
    segments: tuple[FullDocSegment, ...]
    prompts: tuple[str, ...] = ()


class CandidateCoverageError(PaperFlowError):
    """Raised when a candidate misses required chapters/files or is abnormally truncated."""

    def __init__(
        self,
        message: str,
        hint: str = "",
        *,
        details: dict[str, object] | None = None,
    ) -> None:
        super().__init__(message)
        self.code = "ERR_AGENT_OUTPUT_INVALID"
        self.message = message
        self.hint = hint
        self.details = details or {}


def configured_segment_max_chars() -> int:
    """Return the configured per-segment character threshold for full-document tasks."""

    raw = os.environ.get("PAPERFLOW_FULL_DOC_SEGMENT_CHARS", "").strip()
    if raw:
        with suppress(ValueError):
            parsed = int(raw)
            if parsed >= _MIN_SEGMENT_CHARS:
                return parsed
    return DEFAULT_FULL_DOC_SEGMENT_CHARS


def _line_chunks_within_limit(
    lines: list[str],
    start_line: int,
    end_line: int,
    max_chars: int,
) -> list[tuple[int, int]]:
    """Split line range [start_line..end_line] (1-based inclusive) into <= max_chars chunks."""

    chunks: list[tuple[int, int]] = []
    cur_start = start_line
    cur_chars = 0
    for ln in range(start_line, end_line + 1):
        line_len = len(lines[ln - 1]) + 1
        if cur_chars > 0 and cur_chars + line_len > max_chars:
            chunks.append((cur_start, ln - 1))
            cur_start = ln
            cur_chars = line_len
        else:
            cur_chars += line_len
    if cur_start <= end_line:
        chunks.append((cur_start, end_line))
    # An oversized paragraph can leave a blank-only segment at either edge.
    # Attach its separators to adjacent content instead of requesting an empty rewrite.
    merged: list[tuple[int, int]] = []
    next_start = start_line
    for left, right in chunks:
        if not any(line.strip() for line in lines[left - 1:right]):
            if merged:
                merged[-1] = (merged[-1][0], right)
                next_start = right + 1
            continue
        merged.append((next_start, right))
        next_start = right + 1
    return merged or chunks


def _partition_file_segments(
    rel_path: str,
    text: str,
    max_chars: int,
) -> list[tuple[int, int, tuple[str, ...], str, bool]]:
    """Partition a single file into contiguous line ranges preserving section anchors."""

    normalized = normalize_lf(text)
    if len(normalized) <= max_chars:
        lines = normalized.split("\n")
        sec_ids = tuple(sec.section_id for sec in parse_file_sections(rel_path, normalized))
        return [(1, len(lines), sec_ids, normalized, True)]

    lines = normalized.split("\n")
    total_lines = len(lines)
    sections = parse_file_sections(rel_path, normalized)
    if not sections:
        ranges = _line_chunks_within_limit(lines, 1, total_lines, max_chars)
        return [
            (s, e, (), "\n".join(lines[s - 1 : e]), len(ranges) == 1)
            for s, e in ranges
        ]

    # Build atomic section spans covering 1..total_lines without gaps
    spans: list[tuple[int, int, tuple[str, ...]]] = []
    if sections[0].start_line > 1:
        spans.append((1, sections[0].start_line - 1, ()))
    for idx, sec in enumerate(sections):
        span_end = (
            sections[idx + 1].start_line - 1
            if idx + 1 < len(sections)
            else total_lines
        )
        spans.append((sec.start_line, span_end, (sec.section_id,)))

    grouped: list[tuple[int, int, tuple[str, ...]]] = []
    cur_s: int | None = None
    cur_e = 0
    cur_secs: list[str] = []
    cur_len = 0

    for s, e, sec_ids in spans:
        span_text = "\n".join(lines[s - 1 : e])
        span_len = len(span_text) + 1
        if span_len > max_chars:
            if cur_s is not None:
                grouped.append((cur_s, cur_e, tuple(cur_secs)))
                cur_s = None
                cur_secs = []
                cur_len = 0
            for sub_s, sub_e in _line_chunks_within_limit(lines, s, e, max_chars):
                grouped.append((sub_s, sub_e, sec_ids))
            continue

        if cur_s is not None and cur_len + span_len > max_chars:
            grouped.append((cur_s, cur_e, tuple(cur_secs)))
            cur_s = s
            cur_e = e
            cur_secs = list(sec_ids)
            cur_len = span_len
        else:
            if cur_s is None:
                cur_s = s
            cur_e = e
            cur_secs.extend(sec_ids)
            cur_len += span_len

    if cur_s is not None:
        grouped.append((cur_s, cur_e, tuple(cur_secs)))

    is_single = len(grouped) == 1
    out: list[tuple[int, int, tuple[str, ...], str, bool]] = []
    for s, e, sec_ids in grouped:
        chunk_text = "\n".join(lines[s - 1 : e])
        if e == total_lines and normalized.endswith("\n") and not chunk_text.endswith("\n"):
            chunk_text += "\n"
        out.append((s, e, sec_ids, chunk_text, is_single))
    return out


def build_full_document_plan(
    state: DocumentState,
    target_files: list[str],
    *,
    segment_max_chars: int | None = None,
    pure_text_mode: bool = False,
) -> FullDocPlan:
    """Create a single-pass or segmented delivery plan for full-document targets."""

    max_chars = (
        max(_MIN_SEGMENT_CHARS, segment_max_chars)
        if segment_max_chars is not None
        else configured_segment_max_chars()
    )
    ordered_files = tuple(target_files)
    total_chars = sum(len(state.file_contents.get(f, "")) for f in ordered_files)
    anchors: list[str] = []
    for rel in ordered_files:
        for line in normalize_lf(state.file_contents.get(rel, "")).splitlines():
            m = _ANCHOR_RE.match(line)
            if m:
                anchors.append(m.group(1))

    if not pure_text_mode or total_chars <= max_chars:
        return FullDocPlan(
            strategy="single_pass",
            segment_max_chars=max_chars,
            total_chars=total_chars,
            target_files=ordered_files,
            expected_anchors=tuple(anchors),
            segments=(),
        )

    raw_segments: list[tuple[str, int, int, tuple[str, ...], str, bool]] = []
    for rel in ordered_files:
        text = state.file_contents.get(rel, "")
        for s, e, sec_ids, chunk_text, is_full_file in _partition_file_segments(
            rel, text, max_chars
        ):
            raw_segments.append((rel, s, e, sec_ids, chunk_text, is_full_file))

    if len(raw_segments) <= 1:
        return FullDocPlan(
            strategy="single_pass",
            segment_max_chars=max_chars,
            total_chars=total_chars,
            target_files=ordered_files,
            expected_anchors=tuple(anchors),
            segments=(),
        )

    total_segments = len(raw_segments)
    segments = tuple(
        FullDocSegment(
            segment_index=idx,
            total_segments=total_segments,
            file_path=rel,
            start_line=s,
            end_line=e,
            section_ids=sec_ids,
            original_text=chunk_text,
            segment_sha256=sha256_lf(chunk_text),
            is_full_file=is_full_file,
        )
        for idx, (rel, s, e, sec_ids, chunk_text, is_full_file) in enumerate(raw_segments)
    )
    return FullDocPlan(
        strategy="segmented",
        segment_max_chars=max_chars,
        total_chars=total_chars,
        target_files=ordered_files,
        expected_anchors=tuple(anchors),
        segments=segments,
    )


def assemble_segmented_files(
    plan: FullDocPlan,
    outputs_by_index: Mapping[int, str],
) -> dict[str, str]:
    """Assemble ordered segment candidate outputs back into full file texts."""

    by_file: dict[str, list[str]] = {rel: [] for rel in plan.target_files}
    for seg in plan.segments:
        raw = outputs_by_index.get(seg.segment_index)
        if raw is None or not raw.strip():
            raise CandidateCoverageError(
                f"分段任务第 {seg.segment_index + 1}/{seg.total_segments} 段（{seg.file_path}）"
                "候选结果为空，无法组装完整稿件。",
                "请重试该任务或缩短单次处理范围。",
                details={
                    "reason": "segment_empty",
                    "segment_index": seg.segment_index,
                    "file_path": seg.file_path,
                },
            )
        # Candidate markers strip exterior blank lines. Restore the original separators.
        original = seg.original_text
        leading = original[:len(original) - len(original.lstrip("\n"))]
        trailing = original[len(original.rstrip("\n")):]
        by_file[seg.file_path].append(leading + normalize_lf(raw).strip("\n") + trailing)

    assembled: dict[str, str] = {}
    for rel in plan.target_files:
        parts = by_file.get(rel, [])
        if not parts:
            raise CandidateCoverageError(
                f"分段组装失败：缺少目标文件 {rel} 的输出。",
                "请重新生成完整稿件。",
                details={"reason": "segment_missing_file", "file_path": rel},
            )
        assembled[rel] = "\n".join(parts)
    return assembled


def _has_deletion_intent(instruction: str) -> bool:
    return bool(_DELETE_INTENT_RE.search(_NEGATED_DELETE_RE.sub("", instruction)))


@dataclass(frozen=True)
class _SectionCoverage:
    key: str
    anchored: bool
    title: str
    body_chars: int


def _section_coverage(path: str, text: str) -> list[_SectionCoverage]:
    """Use editor boundaries, preserving duplicate titles and originally empty sections."""
    lines = normalize_lf(text).split("\n")
    sections: list[_SectionCoverage] = []
    for section in parse_file_sections(path, text):
        start = section.start_line - 1
        anchor = _ANCHOR_RE.match(lines[start])
        if anchor:
            start += 1
            while start < section.end_line and not lines[start].strip():
                start += 1
        heading = start < section.end_line and _HEADING_RE.match(lines[start])
        if not anchor and not heading:
            continue  # synthetic fallback for a document without headings
        if heading:
            start += 1
        body = "\n".join(lines[start:section.end_line])
        visible = re.sub(r"<!--.*?-->", "", body, flags=re.S)
        visible = re.sub(r"[\s\u200b-\u200d\ufeff]", "", visible)
        sections.append(_SectionCoverage(
            key=anchor.group(1) if anchor else section.title.casefold(),
            anchored=bool(anchor),
            title=section.title if heading else "",
            body_chars=len(visible),
        ))
    return sections


def _explicit_removal(section: _SectionCoverage, instruction: str) -> bool:
    """Only authorize removal when the whole section is the direct object."""
    names = "|".join(re.escape(n) for n in (section.key, section.title) if n)
    if not names:
        return False
    target = rf"(?:{names})"
    english = (
        r"(?:please\s+)?(?:delete|remove|drop|omit)\s+(?:the\s+)?"
        r"(?:(?:entire|whole)\s+)?(?:(?:section|chapter)\s+)?"
        + target + r"(?:\s+(?:section|chapter))?"
    )
    verb = r"(?:删除|删去|删掉|移除|去掉)"
    chapter = rf"(?:整个|整章|整节)?\s*{target}\s*(?:章节|章|节)?"
    chinese = rf"(?:请)?\s*(?:{verb}\s*{chapter}|(?:将|把)\s*{chapter}\s*{verb})"
    for clause in re.split(r"[，。；,;\n]", instruction):
        if re.fullmatch(rf"(?:{english}|{chinese})[.!！]?", clause.strip(), re.I):
            return True
    return False


def validate_candidate_coverage(
    *,
    baseline_files: Mapping[str, str],
    candidate_files: Mapping[str, str],
    instruction: str,
    section_id: str | None = None,
    selection_active: bool = False,
    skill: str = "custom",
    pure_text_files_written: set[str] | None = None,
) -> list[str]:
    """Validate chapter/anchor coverage and detect abnormal deletions.

    Returns a list of writer-facing warning strings for large edits/deletions
    that are permitted (e.g. author-requested deletions or partial reductions),
    and raises ``CandidateCoverageError`` when a candidate is empty, missing
    target files/chapters, or truncated to a fragment.
    """

    if selection_active:
        return []

    warnings: list[str] = []
    has_delete_intent = _has_deletion_intent(instruction)

    if (
        pure_text_files_written is not None
        and section_id is None
        and len(baseline_files) > 1
        and skill != "rebuttal-draft"
    ):
        missing_files = [
            rel for rel in baseline_files if rel not in pure_text_files_written
        ]
        if missing_files:
            raise CandidateCoverageError(
                f"多文件全文任务遗漏了目标文件：{', '.join(missing_files)}。",
                "纯文本引擎必须完整输出所有目标文件，已拦截此次片段结果，主稿未受影响。",
                details={
                    "reason": "missing_target_files",
                    "missing_files": missing_files,
                },
            )

    for rel, raw_base in baseline_files.items():
        base_text = normalize_lf(raw_base)
        cand_text = normalize_lf(candidate_files.get(rel, ""))

        if base_text.strip() and not cand_text.strip():
            raise CandidateCoverageError(
                f"候选结果为空：{rel}，已拦截并保留原稿。",
                "请检查模型输出或换用其他引擎重试。",
                details={"reason": "empty_candidate", "file_path": rel},
            )

        original = _section_coverage(rel, base_text)
        proposed = _section_coverage(rel, cand_text)
        # Match the nth occurrence, not just the presence of a key somewhere in the file.
        groups: dict[tuple[bool, str], list[_SectionCoverage]] = {}
        for part in reversed(proposed):
            groups.setdefault((part.anchored, part.key), []).append(part)
        missing_anchors: list[str] = []
        missing_heads: list[str] = []
        emptied: list[str] = []
        for part in original:
            matches = groups.get((part.anchored, part.key))
            replacement = matches.pop() if matches else None
            if section_id is not None:
                if not part.anchored or part.key != section_id:
                    continue
                if replacement is None:
                    raise CandidateCoverageError(
                        f"候选结果缺少目标章节标记（{section_id}）。",
                        "章节任务必须保留原有章节定位锚点，已退回此次候选。",
                        details={
                            "reason": "missing_section_anchor",
                            "file_path": rel,
                            "missing_sections": [section_id],
                        },
                    )
            if replacement and (not part.body_chars or replacement.body_chars):
                if (
                    part.body_chars >= 120
                    and replacement.body_chars * 10 <= part.body_chars * 3
                ):
                    label = "大段删除确认" if has_delete_intent else "异常大段删除"
                    warnings.append(f"{label}提醒：{rel} 的 {part.key} 章节删减至少 70%，请核对。")
                continue
            if _explicit_removal(part, instruction):
                warnings.append(f"整章删除提醒：{rel} 按指令移除章节 {part.key} 的内容，请核对。")
            elif replacement:
                emptied.append(part.key)
            elif part.anchored:
                missing_anchors.append(part.key)
            else:
                missing_heads.append(part.key)

        if missing_anchors or missing_heads or emptied:
            reason = (
                "missing_sections" if missing_anchors
                else "missing_headings" if missing_heads
                else "empty_sections"
            )
            names = ", ".join(missing_anchors + missing_heads + emptied)
            raise CandidateCoverageError(
                f"候选稿件遗漏章节或清空了章节正文（{names}），已拒绝生成 Diff。",
                "主稿未被修改，请重试任务或改为按单章起草。",
                details={
                    "reason": reason,
                    "file_path": rel,
                    "missing_sections": missing_anchors,
                    "missing_headings": missing_heads,
                    "empty_sections": emptied,
                },
            )

        base_len = len(base_text.strip())
        cand_len = len(cand_text.strip())
        deleted_chars = max(0, base_len - cand_len)
        deleted_ratio = (deleted_chars / base_len) if base_len > 0 else 0.0

        if (
            not has_delete_intent
            and section_id is None
            and deleted_chars > 0
            and "\n\n" in base_text.strip()
            and base_text.strip().endswith("\n\n" + cand_text.strip())
        ):
            raise CandidateCoverageError(
                f"候选只返回了 {rel} 的末尾段落。",
                "请重新生成完整稿件。",
                details={"reason": "tail_only", "file_path": rel},
            )
        if base_len >= 200 and deleted_ratio >= 0.70 and not has_delete_intent:
            raise CandidateCoverageError(
                f"候选在未收到删减指令的情况下删除了 {rel} 约 "
                f"{round(deleted_ratio * 100)}% 的正文（减少 {deleted_chars} 字符），"
                "疑似内容截断。",
                "已拦截此候选并保留原稿，请重试或缩小润色范围。",
                details={
                    "reason": "abnormal_truncation",
                    "file_path": rel,
                    "deleted_chars": deleted_chars,
                    "deleted_ratio": round(deleted_ratio, 3),
                },
            )
        if base_len >= 120 and (deleted_ratio >= 0.30 or deleted_chars >= 300):
            pct = round(deleted_ratio * 100)
            if has_delete_intent:
                warnings.append(
                    f"大段删除确认提醒：{rel} 按您的要求删减了约 {pct}% 内容"
                    f"（减少 {deleted_chars} 字符），请核对 Before / After Diff 后确认采纳。"
                )
            else:
                warnings.append(
                    f"异常大段删除提醒：{rel} 删减了约 {pct}% 正文"
                    f"（减少 {deleted_chars} 字符），请仔细核对被删段落后再决定采纳或拒绝。"
                )

    return warnings


def _trailing_words(text: str, max_words: int = 300) -> str:
    tokens = text.split()
    if len(tokens) <= max_words:
        return text.strip()
    return " ".join(tokens[-max_words:])


def _extract_terminology(text: str, *, limit: int = 24) -> list[str]:
    counts: dict[str, int] = {}
    for token in _TERM_TOKEN_RE.findall(text):
        if token.lower() in {"the", "and", "for", "with", "that", "this", "from", "are", "was"}:
            continue
        counts[token] = counts.get(token, 0) + 1
    ranked = sorted(counts.items(), key=lambda item: (-item[1], item[0]))
    return [term for term, _ in ranked[:limit]]


def build_segment_prompt(
    workspace: Path,
    *,
    skill: str,
    instruction: str,
    segment: FullDocSegment,
    state: DocumentState,
    prior_tail_text: str = "",
    ref_keys: list[str] | None = None,
    metric_table_ids: list[str] | None = None,
    include_context: bool = True,
    report: dict[str, Any] | None = None,
) -> str:
    """Build a traceable prompt for one managed segment of a full-document task."""

    outline_lines = (
        [
            f"- [{sec.section_id}] ({sec.file_path}:L{sec.start_line}-L{sec.end_line}) "
            f"{'#' * sec.level} {sec.title}"
            for sec in state.sections
        ]
        if include_context
        else []
    )
    continuity_tail = _trailing_words(prior_tail_text, 300) if include_context else ""
    terms = (
        _extract_terminology("\n".join(state.file_contents.values()))
        if include_context
        else []
    )

    ref_summaries: list[str] = []
    db_file = database_path(workspace)
    if db_file.is_file() and ref_keys:
        try:
            with closing(connect_database(db_file, load_vector=False, must_exist=True)) as conn:
                placeholders = ",".join("?" for _ in ref_keys)
                rows = conn.execute(
                    f"SELECT cite_key,title,year,page_count FROM references_meta "
                    f"WHERE cite_key IN ({placeholders}) ORDER BY cite_key",
                    tuple(ref_keys),
                ).fetchall()
                for row in rows:
                    ref_summaries.append(
                        f"- @{row['cite_key']}: {row['title']} "
                        f"({row['year'] or 'n.d.'}, {row['page_count']} pages)"
                    )
        except sqlite3.Error:
            pass

    anchor_list = ", ".join(segment.section_ids) if segment.section_ids else "(none)"
    parts: list[str] = [
        "# PaperFlow Document-First Segmented Full-Document Task",
        f"Skill: {skill}",
        f"Segment: {segment.segment_index + 1} of {segment.total_segments}",
        f"Target file: {segment.file_path} (lines {segment.start_line}..{segment.end_line})",
        f"Document version (doc_sha256): {state.doc_sha256}",
        f"Segment SHA-256: {segment.segment_sha256}",
        f"Required section anchors in this segment: {anchor_list}",
        "",
        "## Instructions",
        instruction.strip()
        or "Refine and polish this manuscript segment coherently in academic prose.",
        "",
        "## Rules",
        "- Return ONLY the updated Markdown for this exact segment between "
        "<<<PAPERFLOW_BODY>>> and <<<END_PAPERFLOW_BODY>>> on their own lines.",
        "- Do NOT omit, truncate, or drop any paragraph or `<!-- pf:sec=... -->` section anchor "
        "present in this segment unless explicitly instructed above.",
        "- Keep continuity with the full manuscript outline and preceding segment window.",
        "- Use only the materials attached in this request.",
    ]
    if outline_lines:
        parts.extend(["", "## Full Manuscript Outline", *outline_lines])
    if continuity_tail:
        parts.extend(["", "## Preceding Segment Continuity (Trailing 300 Words)", continuity_tail])
    if terms:
        parts.extend(["", "## Terminology Consistency List", ", ".join(terms)])
    if ref_summaries:
        parts.extend(["", "## Available Literature References", *ref_summaries])
    parts.extend(
        [
            "",
            (
                f"## Target Segment Content "
                f"({segment.file_path}:L{segment.start_line}-L{segment.end_line})"
            ),
            "````markdown",
            segment.original_text.rstrip("\n"),
            "````",
        ]
    )
    if report is not None and segment.segment_index == 0:
        report.setdefault("references", [])
    return "\n".join(parts).strip() + "\n"


_SELECTION_SOURCE_NAMES = {
    "outline": "论文大纲",
    "neighbors": "前后段落",
    "terms": "当前文件术语",
    "section": "选区所在章节",
    "document": "全文",
}


def _selection_context(
    state: DocumentState,
    rel: str,
    start: int,
    end: int,
    sources: tuple[str, ...],
    report: dict[str, Any] | None,
) -> list[str]:
    """Build only explicitly authorized read context from the resolved LF snapshot."""
    text = state.file_contents[rel]
    remaining = 4000
    blocks: list[str] = []
    for source in dict.fromkeys(sources):
        label = _SELECTION_SOURCE_NAMES[source]
        clipped = False
        content = ""
        if source == "neighbors":
            # A partial paragraph contributes only its part outside the target.
            before = re.split(r"\n[ \t]*\n", text[:start].rstrip())[-1]
            after = re.split(r"\n[ \t]*\n", text[end:].lstrip(), maxsplit=1)[0]
            clipped = max(len(before), len(after)) > 1000
            content = "\n\n".join(filter(None, (before[-1000:], after[:1000])))
        elif source == "terms":
            content = ", ".join(_extract_terminology(text))
        elif source == "outline":
            # A fallback DocumentSection.title may be private body text, not a heading.
            headings: list[str] = []
            for path in state.files:
                lines = state.file_contents[path].split("\n")
                for section in state.sections:
                    if section.file_path != path:
                        continue
                    for index in range(section.start_line - 1, section.end_line):
                        line = lines[index]
                        if not line.strip() or _ANCHOR_RE.match(line):
                            continue
                        if _HEADING_RE.match(line):
                            headings.append(line)
                        break
            content = "\n".join(headings)
        elif source == "section":
            first = text.count("\n", 0, start) + 1
            last = text.count("\n", 0, end - 1) + 1
            lines = text.split("\n")
            content = "\n\n".join(
                "\n".join(lines[sec.start_line - 1 : sec.end_line])
                for sec in state.sections
                if sec.file_path == rel and sec.start_line <= last and first <= sec.end_line
            )
        elif source == "document":
            content = "\n\n".join(state.file_contents[path] for path in state.files)
        content = content.strip()
        value = content[:remaining]
        if report is not None:
            if not content:
                report["omitted"].append(f"{label}（未找到）")
            elif clipped or len(content) > remaining:
                report["omitted"].append(f"{label}（已截断，附带 {len(value)} 字）")
            if value:
                report.setdefault("automatic", []).append(f"{label} · {len(value)} 字")
                if source == "outline":
                    report["outline"] = True
        if value:
            blocks.extend(["", f"### {label}", value])
            remaining -= len(value)
    if not blocks:
        return []
    return [
        "",
        "## Read-only context",
        "Reference only. Never edit or include these blocks in the replacement.",
        *blocks,
    ]


def build_drafting_prompt(
    workspace: Path,
    *,
    skill: str,
    instruction: str,
    file_path: str | None = None,
    section_id: str | None = None,
    selection_start: int | None = None,
    selection_end: int | None = None,
    ref_keys: list[str] | None = None,
    metric_table_ids: list[str] | None = None,
    document: DocumentState | None = None,
    include_context: bool = True,
    selection_sources: tuple[str, ...] = (),
    report: dict[str, Any] | None = None,
    pure_text_mode: bool = False,
    segment_max_chars: int | None = None,
) -> tuple[str, list[str]]:
    """Assemble full-context prompt (outline, prior sections, full target content, refs, assets)."""

    state = document or load_document(workspace)
    if state.read_only:
        raise DocumentError(
            "ERR_DOC_READONLY_COMPAT",
            "当前工作区处于旧稿只读兼容模式，无法发起修改任务。",
            "请先迁徙至 manuscript/ 后再起草。",
        )

    # Never apply section/file-wide automatic windows to selection requests.
    if selection_start is not None:
        if not include_context:
            selection_sources = ()
        include_context = False
    target_section: DocumentSection | None = None
    if section_id is not None:
        target_section = next(
            (sec for sec in state.sections if sec.section_id == section_id),
            None,
        )
        if target_section is None:
            raise DocumentError(
                "ERR_DOC_SECTION_NOT_FOUND",
                f"未找到目标章节：{section_id!r}。",
                "请选择当前文稿中存在的章节。",
            )

    if target_section is not None:
        target_files = [target_section.file_path]
    elif file_path is not None:
        validated = validate_manuscript_rel_path(workspace, file_path)
        if validated not in state.files:
            raise DocumentError(
                "ERR_DOC_NOT_FOUND",
                f"目标文件不存在：{validated}",
                "请选择工作区 manuscript/ 中的有效文件。",
            )
        target_files = [validated]
    else:
        target_files = list(state.files)

    outline_lines = [
        f"- [{sec.section_id}] ({sec.file_path}:L{sec.start_line}-L{sec.end_line}) "
        f"{'#' * sec.level} {sec.title}"
        for sec in state.sections
    ]

    prior_context_blocks: list[str] = []
    full_doc_plan: FullDocPlan | None = None
    is_full_target = target_section is None and selection_start is None
    if target_section is not None:
        target_idx = state.sections.index(target_section)
        for prev in state.sections[:target_idx]:
            prev_lines = state.file_contents[prev.file_path].split("\n")[
                prev.start_line - 1 : prev.end_line
            ]
            prev_text = "\n".join(prev_lines).strip()
            snippet = _trailing_words(prev_text, 120)
            prior_context_blocks.append(f"### {prev.title} ({prev.section_id})\n{snippet}")

        target_lines = state.file_contents[target_section.file_path].split("\n")[
            target_section.start_line - 1 : target_section.end_line
        ]
        target_text = "\n".join(target_lines).strip()
        tail_300 = _trailing_words(target_text, 300)
        terms = _extract_terminology("\n".join(state.file_contents.values()))
    else:
        target_text = ""
        focus = "\n".join(state.file_contents[f] for f in target_files)
        tail_300 = "" if is_full_target else _trailing_words(focus, 300)
        terms = _extract_terminology(focus)
        if is_full_target:
            full_doc_plan = build_full_document_plan(
                state,
                target_files,
                segment_max_chars=segment_max_chars,
                pure_text_mode=pure_text_mode,
            )

    if report is not None:
        report.update(
            outline=bool(include_context),
            prior_sections=len(prior_context_blocks) if include_context else 0,
            tail_limit=300 if (include_context and not is_full_target) else 0,
            terms_limit=24 if include_context else 0,
            target_section=section_id,
            selection=[selection_start, selection_end] if selection_start is not None else None,
            references=[],
            omitted=[],
            tables=[],
            figures=[],
            recommendations=[],
            full_doc_strategy=(full_doc_plan.strategy if full_doc_plan else "scoped"),
            segment_max_chars=(full_doc_plan.segment_max_chars if full_doc_plan else 0),
            segments=(
                [
                    {
                        "segment_index": seg.segment_index,
                        "total_segments": seg.total_segments,
                        "file_path": seg.file_path,
                        "start_line": seg.start_line,
                        "end_line": seg.end_line,
                        "section_ids": list(seg.section_ids),
                        "char_count": len(seg.original_text),
                        "segment_sha256": seg.segment_sha256,
                    }
                    for seg in full_doc_plan.segments
                ]
                if full_doc_plan
                else []
            ),
            coverage_targets={
                "files": list(target_files),
                "sections": [
                    sec.section_id
                    for sec in state.sections
                    if sec.file_path in target_files
                    and (target_section is None or sec.section_id == target_section.section_id)
                ],
                "anchors": list(full_doc_plan.expected_anchors) if full_doc_plan else [],
            },
        )
        if (
            include_context
            and not is_full_target
            and len((target_text if target_section else focus).split()) > 300
        ):
            report["omitted"].append("continuity:tail_300")
        for prev in state.sections[: len(prior_context_blocks)] if include_context else []:
            if (
                len(
                    "\n".join(
                        state.file_contents[prev.file_path].split("\n")[
                            prev.start_line - 1 : prev.end_line
                        ]
                    ).split()
                )
                > 120
            ):
                report["omitted"].append("prior:tail_120:" + prev.section_id)
    if not include_context:
        outline_lines = []
        prior_context_blocks = []
        terms = []
        tail_300 = ""
        if selection_start is not None:
            target_text = ""

    # Load reference metadata from SQLite if initialized
    ref_summaries: list[str] = []
    db_file = database_path(workspace)
    if db_file.is_file() and ref_keys:
        try:
            with closing(connect_database(db_file, load_vector=False, must_exist=True)) as conn:
                placeholders = ",".join("?" for _ in ref_keys)
                rows = conn.execute(
                    f"SELECT cite_key,title,year,page_count FROM references_meta "
                    f"WHERE cite_key IN ({placeholders}) ORDER BY cite_key",
                    tuple(ref_keys),
                ).fetchall()
                if report is not None:
                    report["references"] = [dict(row) for row in rows]
                for row in rows:
                    ref_summaries.append(
                        f"- @{row['cite_key']}: {row['title']} "
                        f"({row['year'] or 'n.d.'}, {row['page_count']} pages)"
                    )
        except sqlite3.Error:
            pass

    if report is not None:
        present = {r["cite_key"] for r in report["references"]}
        report["omitted"].extend(
            "missing_ref:" + key for key in (ref_keys or []) if key not in present
        )
    try:
        assets = load_locked_manifest(workspace).manifest.assets if report is None else []
    except AssetError:
        assets = []
    selected_assets = [
        asset for asset in assets if not metric_table_ids or asset.asset_id in metric_table_ids
    ]
    asset_summary = "\n".join(
        f"- {asset.asset_id}: "
        + ", ".join(
            f"{metric.metric_key}={metric.value} {metric.unit}" for metric in asset.metrics[:6]
        )
        for asset in selected_assets[:10]
    )

    selection_block = ""
    if selection_start is not None and selection_end is not None:
        base_doc = state.file_contents[target_files[0]]
        selection = prepare_markdown_selection(base_doc, selection_start, selection_end)
        selected_slice = base_doc[selection.start : selection.end]
        selection_block = (
            f"\n## Selected Text Span (chars {selection.start}..{selection.end})\n"
            "Return only the replacement for this span within the candidate markers. "
            "Keep all selected section anchors. PaperFlow will join the replacement to "
            "the unchanged text and preserve formatting outside the selection.\n"
            f"````markdown\n{selected_slice}\n````\n"
        )

    parts: list[str] = [
        "# PaperFlow Document-First Drafting Task",
        f"Skill: {skill}",
        f"Target files (relative to worktree root): {', '.join(target_files)}",
        "Target: selected text span only" if selection_block else
        f"Target section: {target_section.section_id if target_section else '(full document)'}",
        f"Document version (doc_sha256): {state.doc_sha256}",
        "",
        "## Instructions",
        instruction.strip() or "Draft and refine the target section coherently in academic prose.",
        "",
        "## Rules",
        "- Edit only the target file(s) inside the current Git worktree working directory.",
        "- If the worktree is read-only and there is exactly one target file, return only "
        "the updated Markdown for the selected span, section, or entire file (in that order "
        "of precedence). Put it between <<<PAPERFLOW_BODY>>> and <<<END_PAPERFLOW_BODY>>> "
        "on their own lines. Include the original section heading and anchor when returning "
        "a whole section or full file. Keep diagnostics outside those markers.",
        "- For whole-document changes spanning multiple target files in pure-text mode, "
        "output EVERY target file in full inside:\n"
        "  <<<PAPERFLOW_FILE: manuscript/<file>.md>>>\n"
        "  ...complete Markdown file content...\n"
        "  <<<PAPERFLOW_END_FILE>>>\n"
        "  Every path must be in Target files above, appear at most once, and close properly.",
        "- If you cannot produce that scoped replacement, report the problem without "
        "candidate markers.",
        "- Preserve existing `<!-- pf:sec=<section_id> -->` section anchor comments.",
        "- Use only the materials attached in this request. Do not fetch other sources.",
        "",
        "## Full Manuscript Outline" if include_context else "",
        *outline_lines,
    ]
    if prior_context_blocks:
        parts.extend(["", "## Preceding Sections Context", *prior_context_blocks])
    if target_text:
        parts.extend(["", "## Current Target Section Content", target_text])
    elif is_full_target and full_doc_plan is not None:
        if full_doc_plan.strategy == "segmented":
            parts.extend(
                [
                    "",
                    "## Managed Full-Document Segmentation Plan",
                    f"Total characters: {full_doc_plan.total_chars}; "
                    f"Segment limit: {full_doc_plan.segment_max_chars}; "
                    f"Segments: {len(full_doc_plan.segments)}",
                ]
            )
            for seg in full_doc_plan.segments:
                sec_note = ", ".join(seg.section_ids) if seg.section_ids else "(preamble/body)"
                parts.extend(
                    [
                        "",
                        f"### Segment {seg.segment_index + 1}/{seg.total_segments}: "
                        f"{seg.file_path} (L{seg.start_line}-L{seg.end_line}, "
                        f"sections: {sec_note})",
                        "````markdown",
                        seg.original_text.rstrip("\n"),
                        "````",
                    ]
                )
        else:
            parts.extend(["", "## Full Target Document Contents"])
            total_files = len(target_files)
            for idx, rel in enumerate(target_files, start=1):
                file_secs = [s.section_id for s in state.sections if s.file_path == rel]
                sec_desc = ", ".join(file_secs) if file_secs else "(no explicit section anchors)"
                parts.extend(
                    [
                        "",
                        f"### Target File {idx}/{total_files}: {rel} (sections: {sec_desc})",
                        "````markdown",
                        state.file_contents[rel].rstrip("\n"),
                        "````",
                    ]
                )
    if selection_block:
        if selection_sources:
            parts.extend(
                _selection_context(
                    state, target_files[0], selection.start, selection.end,
                    selection_sources, report
                )
            )
        parts.append(selection_block)
    if tail_300:
        parts.extend(["", "## Trailing 300-Word Continuity Window", tail_300])
    if terms:
        parts.extend(["", "## Terminology Consistency List", ", ".join(terms)])
    if ref_summaries:
        parts.extend(["", "## Available Literature References", *ref_summaries])
    if asset_summary:
        parts.extend(["", "## Locked Experimental Facts", asset_summary])

    return "\n".join(parts).strip() + "\n", target_files


def list_all_references_and_assets(workspace: Path) -> dict[str, Any]:
    """Read-only helper returning summary metadata for prompts."""

    return {"workspace": str(workspace)}


__all__ = [
    "DEFAULT_FULL_DOC_SEGMENT_CHARS",
    "LEGACY_DRAFT_REL",
    "LEGACY_OUTLINE_REL",
    "MANUSCRIPT_DIR",
    "SINGLE_FILE_NAME",
    "CandidateCoverageError",
    "DocumentCommitEntry",
    "DocumentError",
    "DocumentMigrateResult",
    "DocumentSaveResult",
    "DocumentState",
    "FullDocPlan",
    "FullDocSegment",
    "apply_eol_text",
    "assemble_segmented_files",
    "atomic_write_bytes",
    "atomic_write_text",
    "build_drafting_prompt",
    "build_full_document_plan",
    "build_segment_prompt",
    "compute_files_sha256",
    "configured_segment_max_chars",
    "detect_eol_bytes",
    "get_document_outline",
    "get_document_section",
    "list_document_history",
    "load_document",
    "migrate_v1_to_v2",
    "normalize_lf",
    "parse_file_sections",
    "save_document",
    "sha256_lf",
    "validate_candidate_coverage",
    "validate_manuscript_rel_path",
    "workspace_publish_lock",
]
