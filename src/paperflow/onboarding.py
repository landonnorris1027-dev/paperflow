"""First-use workspace onboarding: create a blank paper or import Markdown safely."""

# ruff: noqa: RUF001

from __future__ import annotations

import os
from pathlib import Path
from typing import Any
from uuid import uuid4

from paperflow.core.db import PaperFlowError, init_workspace, resolve_workspace
from paperflow.core.db_migrate import (
    ensure_v2_m2_schema,
    ensure_v2_m3_schema,
    ensure_v2_m4_schema,
)
from paperflow.drafting import (
    MANUSCRIPT_DIR,
    DocumentError,
    load_document,
    validate_manuscript_rel_path,
    workspace_publish_lock,
)

BLANK_PAPER_FILE = "paper.md"
LEGACY_DRAFT_REL = Path("draft_md") / "draft.md"


class OnboardingError(PaperFlowError):
    """Structured error raised by first-use onboarding operations."""

    def __init__(self, code: str, message: str, hint: str = "") -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.hint = hint


def _existing_manuscript_paths(root: Path) -> list[str]:
    manuscript_root = root / MANUSCRIPT_DIR
    if not manuscript_root.is_dir():
        return []
    return sorted(
        path.relative_to(root).as_posix()
        for path in manuscript_root.rglob("*.md")
        if path.is_file()
    )


def _ensure_no_legacy_only(root: Path) -> None:
    if (root / LEGACY_DRAFT_REL).is_file() and not _existing_manuscript_paths(root):
        raise OnboardingError(
            "ERR_WORKSPACE_LEGACY_PRESENT",
            "当前工作区包含旧版只读草稿 draft_md/draft.md，请先显式迁移后再新建或导入。",
            "在画布中确认「升级为可编辑文稿」，原旧稿与大纲会原样保留。",
        )


def _write_new_file_exclusive(path: Path, data: bytes) -> None:
    """Create a file without ever replacing an existing one."""

    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("xb") as handle:
            try:
                handle.write(data)
                handle.flush()
                os.fsync(handle.fileno())
            except BaseException:
                handle.close()
                path.unlink(missing_ok=True)
                raise
    except FileExistsError as exc:
        raise OnboardingError(
            "ERR_DOC_ALREADY_EXISTS",
            f"目标文件已存在：{path.name}",
            "请更换文件名，或直接打开已有论文。",
        ) from exc
    except OSError as exc:
        raise OnboardingError(
            "ERR_WORKSPACE_WRITE_FAILED",
            f"无法写入论文文件：{exc}",
            "请确认目标目录可写并检查磁盘空间后重试。",
        ) from exc


def _validate_title(title: str | None) -> str:
    if title is None:
        return "Introduction"
    cleaned = " ".join(title.replace("\r", " ").replace("\n", " ").split())
    if not cleaned:
        return "Introduction"
    if len(cleaned) > 200:
        cleaned = cleaned[:200].rstrip()
    return cleaned


def _blank_paper_markdown(title: str | None) -> str:
    heading = _validate_title(title)
    return f"<!-- pf:sec=intro -->\n# {heading}\n\n"


def create_blank_paper(
    workspace: str | Path | None,
    *,
    title: str | None = None,
) -> dict[str, Any]:
    """Create manuscript/paper.md in an empty workspace without overwriting anything."""

    root = resolve_workspace(workspace)
    if root.exists() and not root.is_dir():
        raise OnboardingError(
            "ERR_DOC_PATH_INVALID",
            "工作区路径必须是目录。",
            "请选择一个新的空目录作为论文工作区。",
        )
    with workspace_publish_lock(root):
        rel = _validate_import_filename(root, BLANK_PAPER_FILE)
        existing = _existing_manuscript_paths(root)
        if existing:
            raise OnboardingError(
                "ERR_PAPER_ALREADY_EXISTS",
                "当前工作区已包含论文主稿，无法再次新建。",
                "可直接打开现有论文编辑，或选择另一个空目录。",
            )
        _ensure_no_legacy_only(root)
        target = root / rel
        if target.exists() or target.is_symlink():
            raise OnboardingError(
                "ERR_DOC_ALREADY_EXISTS",
                "manuscript/paper.md 已存在，未覆盖原文件。",
                "请直接打开现有论文或更换工作区。",
            )
        init_workspace(root)
        ensure_v2_m2_schema(root)
        ensure_v2_m3_schema(root)
        ensure_v2_m4_schema(root)
        content = _blank_paper_markdown(title)
        _write_new_file_exclusive(target, content.encode("utf-8"))
        state = load_document(root)
        return {
            "ok": True,
            "file_path": f"{MANUSCRIPT_DIR}/{BLANK_PAPER_FILE}",
            "files": state.files,
            "doc_sha256": state.doc_sha256,
            "source_mode": state.source_mode.value,
            "content": state.content,
        }


def _validate_import_filename(root: Path, filename: str) -> str:
    raw = (filename or "").strip()
    if not raw or any(ch in raw for ch in ("\x00", "\r", "\n")):
        raise OnboardingError(
            "ERR_DOC_PATH_INVALID",
            "导入文件名无效。",
            "请选择单个 .md 文件的文件名。",
        )
    if "/" in raw or "\\" in raw or ":" in raw or raw in {".", ".."}:
        raise OnboardingError(
            "ERR_DOC_PATH_INVALID",
            "导入文件名不能包含路径分隔符或目录跳转。",
            "请只提供文件名（例如 paper.md 或 我的章节.md）。",
        )
    rel = f"{MANUSCRIPT_DIR}/{raw}"
    try:
        return validate_manuscript_rel_path(root, rel)
    except DocumentError as exc:
        raise OnboardingError(
            "ERR_DOC_PATH_INVALID",
            "主稿路径无效或指向工作区外部。",
            "请检查主稿目录位置，使用有效的 .md 文件名。",
        ) from exc


def import_markdown(
    workspace: str | Path | None,
    *,
    filename: str,
    content: str,
) -> dict[str, Any]:
    """Import one Markdown file into manuscript/ without touching the source file."""

    root = resolve_workspace(workspace)
    if root.exists() and not root.is_dir():
        raise OnboardingError(
            "ERR_DOC_PATH_INVALID",
            "工作区路径必须是目录。",
            "请选择有效的论文工作区目录。",
        )
    if not isinstance(content, str) or not content.strip():
        raise OnboardingError(
            "ERR_IMPORT_EMPTY",
            "导入的 Markdown 内容为空。",
            "请选择包含正文的 Markdown 文件。",
        )
    if "\x00" in content:
        raise OnboardingError(
            "ERR_IMPORT_INVALID",
            "导入的 Markdown 包含非法控制字符。",
            "请使用 UTF-8 文本重新保存后导入。",
        )
    with workspace_publish_lock(root):
        rel = _validate_import_filename(root, filename)
        target = root / rel
        _ensure_no_legacy_only(root)
        if target.exists() or target.is_symlink():
            raise OnboardingError(
                "ERR_DOC_ALREADY_EXISTS",
                f"manuscript/{Path(rel).name} 已存在，未覆盖原文件。",
                "请重命名要导入的文件，或先备份原文件后再导入。",
            )
        init_workspace(root)
        ensure_v2_m2_schema(root)
        ensure_v2_m3_schema(root)
        ensure_v2_m4_schema(root)
        _write_new_file_exclusive(target, content.encode("utf-8"))
        try:
            state = load_document(root)
        except DocumentError as exc:
            # Keep the written file for user inspection, but surface readable error.
            raise OnboardingError(
                "ERR_IMPORT_READ_FAILED",
                f"导入完成但无法读取文稿：{exc}",
                "请检查文件编码是否为 UTF-8 后刷新。",
            ) from exc
        return {
            "ok": True,
            "file_path": rel,
            "files": state.files,
            "doc_sha256": state.doc_sha256,
            "source_mode": state.source_mode.value,
        }


def temp_import_filename(filename: str) -> str:
    """Reserved helper for future conflict-safe rename; kept deterministic for tests."""

    return f"{uuid4().hex[:8]}-{filename}"


__all__ = [
    "BLANK_PAPER_FILE",
    "OnboardingError",
    "create_blank_paper",
    "import_markdown",
]
