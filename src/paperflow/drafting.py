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
from collections.abc import Iterator, Mapping
from contextlib import closing, contextmanager, suppress
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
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
            replaced = kernel32.ReplaceFileW(
                str(path),
                str(tmp),
                str(backup),
                0x00000001,  # REPLACEFILE_WRITE_THROUGH
                None,
                None,
            )
            if not replaced:
                err = ctypes.get_last_error()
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
        raw = (root / rel).read_text(encoding="utf-8")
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
    report: dict[str, Any] | None = None,
) -> tuple[str, list[str]]:
    """Assemble full-context prompt (outline, prior sections, refs, assets) & target files."""

    state = document or load_document(workspace)
    if state.read_only:
        raise DocumentError(
            "ERR_DOC_READONLY_COMPAT",
            "当前工作区处于旧稿只读兼容模式，无法发起修改任务。",
            "请先迁徙至 manuscript/ 后再起草。",
        )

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
        tail_300 = _trailing_words(focus, 300)
        terms = _extract_terminology(focus)
    if report is not None:
        report.update(
            outline=bool(include_context),
            prior_sections=len(prior_context_blocks) if include_context else 0,
            tail_limit=300 if include_context else 0,
            terms_limit=24 if include_context else 0,
            target_section=section_id,
            selection=[selection_start, selection_end] if selection_start is not None else None,
            references=[],
            omitted=[],
            tables=[],
            figures=[],
            recommendations=[],
        )
        if include_context and len((target_text if target_section else focus).split()) > 300:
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
        f"Target section: {target_section.section_id if target_section else '(full document)'}",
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
        "a whole section. Keep diagnostics outside those markers.",
        "- For whole-document changes spanning multiple target files in pure-text mode, "
        "output each changed file in full inside:\n"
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
    if selection_block:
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
    "LEGACY_DRAFT_REL",
    "LEGACY_OUTLINE_REL",
    "MANUSCRIPT_DIR",
    "SINGLE_FILE_NAME",
    "DocumentCommitEntry",
    "DocumentError",
    "DocumentMigrateResult",
    "DocumentSaveResult",
    "DocumentState",
    "apply_eol_text",
    "atomic_write_bytes",
    "atomic_write_text",
    "build_drafting_prompt",
    "compute_files_sha256",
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
    "validate_manuscript_rel_path",
    "workspace_publish_lock",
]
