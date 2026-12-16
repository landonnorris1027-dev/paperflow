"""Paper Figure Library engine, metadata extraction, dynamic numbering, and export mappers (M4).

Handles:
- Uploading and storing PNG, JPG/JPEG, SVG, and PDF files under ``workspace/figures/``
  with strict workspace boundary checks (no traversal, ``..``, or Windows reserved names);
- Immutable ``fig:<slug>`` keys and unique safe filenames;
- Honest extraction of image dimensions and DPI (PIL for PNG/JPG, PyMuPDF for PDF,
  ``viewBox``/``width``/``height`` for SVG; ``dpi_x``/``dpi_y`` stay ``None`` when absent);
- SQLite persistence in the ``figures`` table with dynamic 1-based ``Fig. N`` numbering
  derived from ``gallery_order`` (and optional initialization from manuscript order);
- Document reference parsing/resolution for ``[Fig:fig:<slug>]`` tokens;
- M4 fixture helpers for Word dynamic captions/numbering and LaTeX ``\\label``/``\\ref``;
- Workspace-level read-only MCP helpers ``list_figures(workspace)`` and
  ``get_figure(workspace, fig_key)``;
- Emitting ``resource.invalidated`` via ``WorkspaceEventBus`` on mutations.
"""

# ruff: noqa: RUF001

from __future__ import annotations

import io
import json
import logging
import math
import os
import re
import sqlite3
import threading
import xml.etree.ElementTree as ET
from contextlib import closing, contextmanager, suppress
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from uuid import uuid4

import pymupdf
from PIL import Image, UnidentifiedImageError

from paperflow.core.db import PaperFlowError, connect_database, database_path, resolve_workspace
from paperflow.core.db_migrate import DbMigrationError, ensure_v2_m4_schema
from paperflow.core.events import WorkspaceEventBus
from paperflow.core.models import FigureRecord
from paperflow.drafting import DocumentError, load_document, normalize_lf

FIGURES_DIR = "figures"
MAX_FIGURE_BYTES = 50 * 1024 * 1024  # 50 MiB
MAX_FIGURE_TEXT_CHARS = 2000

ALLOWED_FIGURE_EXTENSIONS: dict[str, str] = {
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".svg": "image/svg+xml",
    ".pdf": "application/pdf",
}

FIGURE_KEY_RE = re.compile(r"^fig:[a-z0-9][a-z0-9_-]*$")
FIGURE_REF_TOKEN_RE = re.compile(r"\[Fig:(fig:[a-z0-9][a-z0-9_-]*)\]")

_SVG_LENGTH_RE = re.compile(
    r"^\s*([+-]?(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][+-]?\d+)?)\s*(px|pt|pc|in|cm|mm)?\s*$",
    re.IGNORECASE,
)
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
_CUSTOMIZED_ORDER_META_KEY = "figures_order_customized"

_WORKSPACE_FIGURE_LOCKS: dict[Path, threading.RLock] = {}
_GLOBAL_LOCK = threading.Lock()
_PENDING_UNLINK_REL = Path(".paperflow") / "figures_pending_unlink.json"
_FIGURE_TEMP_NAME = re.compile(r"\..+\.(?:png|jpe?g|svg|pdf)\.[0-9]+\.[0-9a-f]{6}\.tmp\Z")
_logger = logging.getLogger("paperflow.figures")


class FigureError(PaperFlowError):
    """Structured error for Paper Figure Library operations."""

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
class _ImageMetadata:
    mime_type: str
    width: int | None
    height: int | None
    dpi_x: float | None
    dpi_y: float | None


@dataclass(frozen=True)
class FigureReferenceOccurrence:
    fig_key: str
    token: str
    char_start: int
    char_end: int
    line: int


@dataclass(frozen=True)
class ResolvedFigureReference:
    fig_key: str
    token: str
    char_start: int
    char_end: int
    line: int
    resolved: bool
    display_number: int | None
    display_label: str
    caption: str | None
    file_path: str | None

    @property
    def fig_num(self) -> int | None:
        return self.display_number


@dataclass(frozen=True)
class WordFigureCaption:
    fig_key: str
    display_number: int
    label: str
    caption: str
    formatted_caption: str
    file_path: str

    @property
    def fig_num(self) -> int:
        return self.display_number


@dataclass(frozen=True)
class WordFigureMapping:
    rendered_markdown: str
    captions: list[WordFigureCaption]
    references: list[ResolvedFigureReference]
    unresolved_keys: list[str]


@dataclass(frozen=True)
class LatexFigureBlock:
    fig_key: str
    display_number: int
    label: str
    label_macro: str
    ref_macro: str
    file_path: str
    caption: str
    latex_snippet: str

    @property
    def fig_num(self) -> int:
        return self.display_number


@dataclass(frozen=True)
class LatexFigureMapping:
    latex_text: str
    figure_blocks: list[LatexFigureBlock]
    labels: dict[str, str]
    refs: dict[str, str]
    references: list[ResolvedFigureReference]
    unresolved_keys: list[str]


def _now_iso() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds").replace("+00:00", "Z")


@contextmanager
def _figure_write_lock(root: Path) -> Any:
    with _GLOBAL_LOCK:
        lock = _WORKSPACE_FIGURE_LOCKS.get(root)
        if lock is None:
            lock = threading.RLock()
            _WORKSPACE_FIGURE_LOCKS[root] = lock
    with lock:
        yield


def _has_figures_table(conn: sqlite3.Connection) -> bool:
    row = conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'figures'"
    ).fetchone()
    return row is not None


def _connect_readonly(db_file: Path) -> sqlite3.Connection:
    conn = sqlite3.connect(
        f"{db_file.resolve().as_uri()}?mode=ro",
        timeout=5.0,
        isolation_level=None,
        uri=True,
    )
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA busy_timeout = 5000")
    return conn


def validate_figure_key(raw_key: str) -> str:
    """Validate an immutable ``fig:<slug>`` figure identifier."""

    if not isinstance(raw_key, str) or not FIGURE_KEY_RE.fullmatch(raw_key):
        raise FigureError(
            "ERR_FIGURE_INVALID",
            f"非法图片键名：{raw_key!r}。",
            "请使用 fig:<slug> 格式（仅含小写字母、数字、连字符和下划线）。",
        )
    slug_part = raw_key[4:].upper()
    if slug_part in _WINDOWS_RESERVED:
        raise FigureError(
            "ERR_FIGURE_INVALID",
            f"图片键名包含系统保留字：{raw_key!r}。",
            "请更换 slug 后重试。",
        )
    return raw_key


def validate_figure_metadata_text(
    caption: str | None = None,
    ai_summary: str | None = None,
) -> None:
    """Enforce maximum character length for figure caption and AI summary."""

    if caption is not None and len(caption) > MAX_FIGURE_TEXT_CHARS:
        raise FigureError(
            "ERR_FIGURE_INVALID",
            f"图题长度超过限制（最多 {MAX_FIGURE_TEXT_CHARS} 字符）。",
            "请精简图题内容后重试。",
        )
    if ai_summary is not None and len(ai_summary) > MAX_FIGURE_TEXT_CHARS:
        raise FigureError(
            "ERR_FIGURE_INVALID",
            f"AI 图表要点说明长度超过限制（最多 {MAX_FIGURE_TEXT_CHARS} 字符）。",
            "请精简要点说明后重试。",
        )


def validate_upload_filename(raw_filename: str) -> tuple[str, str, str]:
    """Validate an uploaded basename against traversal, Windows reserved names, and types."""

    if not isinstance(raw_filename, str):
        raise FigureError("ERR_FIGURE_INVALID", "文件名不能为空。")
    name = raw_filename.strip()
    if (
        not name
        or "\x00" in name
        or "/" in name
        or "\\" in name
        or ":" in name
        or ".." in name
        or name in {".", ".."}
        or name.endswith(".")
        or name.endswith(" ")
        or any(ord(ch) < 32 for ch in name)
    ):
        raise FigureError(
            "ERR_FIGURE_INVALID",
            f"非法图片文件名：{raw_filename!r}。",
            "文件名不得包含路径分隔符、相对跳转段(..)或控制字符。",
        )
    stem_head = name.split(".", 1)[0].upper()
    if not stem_head or stem_head in _WINDOWS_RESERVED:
        raise FigureError(
            "ERR_FIGURE_INVALID",
            f"图片文件名包含系统保留名称：{raw_filename!r}。",
            "请重命名文件后重新上传。",
        )
    ext = Path(name).suffix.lower()
    mime_type = ALLOWED_FIGURE_EXTENSIONS.get(ext)
    if mime_type is None:
        raise FigureError(
            "ERR_FIGURE_INVALID",
            f"不支持的图片格式：{ext or '无扩展名'}。",
            "仅支持 PNG、JPG/JPEG、SVG 和 PDF 文件。",
        )
    return name, ext, mime_type


def validate_figure_rel_path(root: Path, rel_path: str) -> Path:
    """Verify that ``rel_path`` stays strictly inside ``workspace/figures/``."""

    candidate = rel_path.strip() if isinstance(rel_path, str) else ""
    if (
        not candidate
        or "\x00" in candidate
        or "\\" in candidate
        or candidate.startswith("/")
        or ":" in candidate
    ):
        raise FigureError(
            "ERR_FIGURE_INVALID",
            f"非法图片存储路径：{rel_path!r}。",
            "图片必须存储在工作区 figures/ 目录下。",
        )
    parts = candidate.split("/")
    if len(parts) < 2 or parts[0] != FIGURES_DIR or any(part in {"", ".", ".."} for part in parts):
        raise FigureError(
            "ERR_FIGURE_INVALID",
            f"图片路径越界：{rel_path!r}。",
            "图片路径必须位于 figures/ 目录内且不得包含 '..'。",
        )
    for part in parts:
        stem = part.split(".", 1)[0].upper()
        if stem in _WINDOWS_RESERVED:
            raise FigureError(
                "ERR_FIGURE_INVALID",
                f"图片路径包含系统保留名称：{rel_path!r}。",
            )
    ext = Path(parts[-1]).suffix.lower()
    if ext not in ALLOWED_FIGURE_EXTENSIONS:
        raise FigureError(
            "ERR_FIGURE_INVALID",
            f"不支持的图片文件扩展名：{rel_path!r}。",
        )

    figures_root = (root / FIGURES_DIR).resolve()
    raw_target = root / candidate
    # Check symlink components along the path when they exist
    current = root
    for part in parts:
        current = current / part
        if current.is_symlink():
            resolved_link = current.resolve()
            try:
                resolved_link.relative_to(figures_root)
            except ValueError as exc:
                raise FigureError(
                    "ERR_FIGURE_INVALID",
                    f"禁止通过符号链接越界访问：{rel_path!r}。",
                ) from exc

    resolved = raw_target.resolve()
    try:
        resolved.relative_to(figures_root)
    except ValueError as exc:
        raise FigureError(
            "ERR_FIGURE_INVALID",
            f"图片路径越出工作区边界：{rel_path!r}。",
        ) from exc
    if resolved == figures_root:
        raise FigureError("ERR_FIGURE_INVALID", f"图片路径必须指向具体文件：{rel_path!r}。")
    return resolved


def _parse_svg_length_px(raw: str | None) -> float | None:
    if not raw:
        return None
    match = _SVG_LENGTH_RE.fullmatch(raw)
    if match is None:
        return None
    try:
        value = float(match.group(1))
    except ValueError:
        return None
    if not math.isfinite(value) or value <= 0.0:
        return None
    unit = (match.group(2) or "px").lower()
    scale = {
        "px": 1.0,
        "pt": 96.0 / 72.0,
        "pc": 16.0,
        "in": 96.0,
        "cm": 96.0 / 2.54,
        "mm": 96.0 / 25.4,
    }.get(unit)
    if scale is None:
        return None
    px = value * scale
    return px if math.isfinite(px) and px > 0.0 else None


def _parse_svg_viewbox(raw: str | None) -> tuple[float, float] | None:
    if not raw:
        return None
    tokens = [tok for tok in re.split(r"[\s,]+", raw.strip()) if tok]
    if len(tokens) != 4:
        return None
    try:
        nums = [float(tok) for tok in tokens]
    except ValueError:
        return None
    if not all(math.isfinite(v) for v in nums):
        return None
    _, _, vb_w, vb_h = nums
    if vb_w <= 0.0 or vb_h <= 0.0:
        return None
    return vb_w, vb_h


def _extract_positive_dpi(raw_dpi: object) -> tuple[float | None, float | None]:
    if not isinstance(raw_dpi, (tuple, list)) or len(raw_dpi) != 2:
        return None, None
    try:
        dx = float(raw_dpi[0])
        dy = float(raw_dpi[1])
    except (TypeError, ValueError):
        return None, None
    dpi_x = dx if math.isfinite(dx) and dx > 0.0 else None
    dpi_y = dy if math.isfinite(dy) and dy > 0.0 else None
    return dpi_x, dpi_y


def _extract_image_metadata(data: bytes, ext: str, mime_type: str) -> _ImageMetadata:
    if not data:
        raise FigureError("ERR_FIGURE_INVALID", "上传的图片文件为空。")
    if len(data) > MAX_FIGURE_BYTES:
        raise FigureError(
            "ERR_FIGURE_TOO_LARGE",
            f"图片文件超过大小限制（最大 {MAX_FIGURE_BYTES // (1024 * 1024)} MB）。",
        )

    if ext in {".png", ".jpg", ".jpeg"}:
        if ext == ".png" and not data.startswith(b"\x89PNG\r\n\x1a\n"):
            raise FigureError(
                "ERR_FIGURE_INVALID",
                "PNG 文件头校验失败，文件可能已损坏或格式不符。",
            )
        if ext in {".jpg", ".jpeg"} and not data.startswith(b"\xff\xd8\xff"):
            raise FigureError(
                "ERR_FIGURE_INVALID",
                "JPEG 文件头校验失败，文件可能已损坏或格式不符。",
            )
        try:
            with Image.open(io.BytesIO(data)) as verify_img:
                verify_img.verify()
            with Image.open(io.BytesIO(data)) as img:
                expected_fmt = "PNG" if ext == ".png" else "JPEG"
                if img.format != expected_fmt:
                    raise FigureError(
                        "ERR_FIGURE_INVALID",
                        f"文件实际格式 ({img.format}) 与扩展名 ({ext}) 不一致。",
                    )
                img.load()  # verify() alone does not decode the JPEG scan data.
                width, height = img.size
                if width < 1 or height < 1:
                    raise FigureError("ERR_FIGURE_INVALID", "图片像素尺寸无效。")
                dpi_x, dpi_y = _extract_positive_dpi(img.info.get("dpi"))
                return _ImageMetadata(
                    mime_type=mime_type,
                    width=int(width),
                    height=int(height),
                    dpi_x=dpi_x,
                    dpi_y=dpi_y,
                )
        except FigureError:
            raise
        except (UnidentifiedImageError, OSError, ValueError, Image.DecompressionBombError) as exc:
            raise FigureError(
                "ERR_FIGURE_INVALID",
                f"无法解析图片文件：{exc}",
                "请确认上传有效的 PNG 或 JPG 图片。",
            ) from exc

    if ext == ".svg":
        try:
            text = data.decode("utf-8")
        except UnicodeDecodeError as exc:
            raise FigureError("ERR_FIGURE_INVALID", "SVG 文件必须为 UTF-8 编码。") from exc
        if "<!ENTITY" in text.upper() or "<!DOCTYPE" in text.upper():
            raise FigureError("ERR_FIGURE_INVALID", "SVG 文件不得包含 DOCTYPE 或实体声明。")
        try:
            svg_root = ET.fromstring(text)
        except ET.ParseError as exc:
            raise FigureError("ERR_FIGURE_INVALID", f"SVG XML 解析失败：{exc}") from exc
        local_name = svg_root.tag.rsplit("}", 1)[-1].lower()
        if local_name != "svg":
            raise FigureError("ERR_FIGURE_INVALID", "SVG 根节点必须为 <svg>。")
        w_px = _parse_svg_length_px(svg_root.attrib.get("width"))
        h_px = _parse_svg_length_px(svg_root.attrib.get("height"))
        vb = _parse_svg_viewbox(svg_root.attrib.get("viewBox") or svg_root.attrib.get("viewbox"))
        if w_px is None and vb is not None:
            w_px = vb[0]
        if h_px is None and vb is not None:
            h_px = vb[1]
        svg_width: int | None = max(1, round(w_px)) if w_px is not None else None
        svg_height: int | None = max(1, round(h_px)) if h_px is not None else None
        return _ImageMetadata(
            mime_type=mime_type,
            width=svg_width,
            height=svg_height,
            dpi_x=None,
            dpi_y=None,
        )

    if ext == ".pdf":
        if not data.startswith(b"%PDF-"):
            raise FigureError("ERR_FIGURE_INVALID", "PDF 文件头校验失败。")
        try:
            doc = pymupdf.open(stream=data, filetype="pdf")  # type: ignore[no-untyped-call]
            try:
                if len(doc) < 1:
                    raise FigureError("ERR_FIGURE_INVALID", "PDF 文件不包含任何页面。")
                rect = doc[0].rect
                pdf_width: int | None = (
                    max(1, round(rect.width))
                    if math.isfinite(rect.width) and rect.width > 0.0
                    else None
                )
                pdf_height: int | None = (
                    max(1, round(rect.height))
                    if math.isfinite(rect.height) and rect.height > 0.0
                    else None
                )
                return _ImageMetadata(
                    mime_type=mime_type,
                    width=pdf_width,
                    height=pdf_height,
                    dpi_x=None,
                    dpi_y=None,
                )
            finally:
                doc.close()  # type: ignore[no-untyped-call]
        except FigureError:
            raise
        except Exception as exc:
            raise FigureError("ERR_FIGURE_INVALID", f"无法解析 PDF 图片文件：{exc}") from exc

    raise FigureError("ERR_FIGURE_INVALID", f"不支持的图片格式：{ext}")


def _derive_slug_base(original_filename: str) -> str:
    stem = Path(original_filename).stem.lower()
    cleaned = re.sub(r"[^a-z0-9_-]+", "-", stem).strip("_-")
    cleaned = re.sub(r"^[^a-z0-9]+", "", cleaned)
    if not cleaned:
        return f"img-{uuid4().hex[:8]}"
    base = cleaned[:64].rstrip("_-")
    if not base or base.upper() in _WINDOWS_RESERVED:
        return f"img-{uuid4().hex[:8]}"
    return base


def _allocate_fig_key(
    conn: sqlite3.Connection,
    *,
    original_filename: str,
    requested_fig_key: str | None,
    requested_slug: str | None,
) -> str:
    if requested_fig_key is not None and requested_fig_key.strip():
        candidate = validate_figure_key(requested_fig_key.strip())
        exists = conn.execute(
            "SELECT 1 FROM figures WHERE fig_key = ?", (candidate,)
        ).fetchone()
        if exists is not None:
            raise FigureError(
                "ERR_FIGURE_CONFLICT",
                f"图片键 {candidate!r} 已存在。",
                "请使用不同的 fig_key 或留空以自动分配。",
            )
        return candidate

    if requested_slug is not None and requested_slug.strip():
        raw = requested_slug.strip()
        prefixed = raw if raw.startswith("fig:") else f"fig:{raw}"
        candidate = validate_figure_key(prefixed)
        exists = conn.execute(
            "SELECT 1 FROM figures WHERE fig_key = ?", (candidate,)
        ).fetchone()
        if exists is not None:
            raise FigureError(
                "ERR_FIGURE_CONFLICT",
                f"图片键 {candidate!r} 已存在。",
                "请更换 slug 或留空以自动分配。",
            )
        return candidate

    base = _derive_slug_base(original_filename)
    existing_keys = {
        str(row[0]) for row in conn.execute("SELECT fig_key FROM figures").fetchall()
    }
    candidate = f"fig:{base}"
    if candidate not in existing_keys:
        return candidate
    idx = 2
    while f"fig:{base}-{idx}" in existing_keys:
        idx += 1
    return f"fig:{base}-{idx}"


def _allocate_disk_path(root: Path, fig_key: str, ext: str) -> tuple[str, Path]:
    figures_dir = root / FIGURES_DIR
    figures_dir.mkdir(parents=True, exist_ok=True)
    stem = fig_key[4:]
    if stem.upper() in _WINDOWS_RESERVED:
        stem = f"fig-{stem}"
    candidate_name = f"{stem}{ext}"
    idx = 2
    while (figures_dir / candidate_name).exists():
        candidate_name = f"{stem}-{idx}{ext}"
        idx += 1
    rel_path = f"{FIGURES_DIR}/{candidate_name}"
    resolved = validate_figure_rel_path(root, rel_path)
    return rel_path, resolved


def _atomic_write_bytes(path: Path, data: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.{os.getpid()}.{uuid4().hex[:6]}.tmp")
    try:
        with tmp.open("wb") as handle:
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp, path)
    finally:
        tmp.unlink(missing_ok=True)


def _rows_to_records(rows: list[sqlite3.Row]) -> list[FigureRecord]:
    records: list[FigureRecord] = []
    for idx, row in enumerate(rows, start=1):
        records.append(
            FigureRecord(
                fig_key=str(row["fig_key"]),
                file_path=str(row["file_path"]),
                original_filename=str(row["original_filename"]),
                caption=str(row["caption"] or ""),
                mime_type=str(row["mime_type"]),
                width=int(row["width"]) if row["width"] is not None else None,
                height=int(row["height"]) if row["height"] is not None else None,
                dpi_x=float(row["dpi_x"]) if row["dpi_x"] is not None else None,
                dpi_y=float(row["dpi_y"]) if row["dpi_y"] is not None else None,
                file_size=int(row["file_size"]),
                gallery_order=int(row["gallery_order"]),
                display_number=idx,
                ai_summary=str(row["ai_summary"] or ""),
                created_at=str(row["created_at"]),
                updated_at=str(row["updated_at"]),
            )
        )
    return records


def _fetch_ordered_records(conn: sqlite3.Connection) -> list[FigureRecord]:
    if not _has_figures_table(conn):
        return []
    rows = conn.execute(
        "SELECT * FROM figures ORDER BY gallery_order ASC, created_at ASC, fig_key ASC"
    ).fetchall()
    return _rows_to_records(rows)


def _emit_invalidated(event_bus: WorkspaceEventBus | None) -> None:
    if event_bus is not None:
        event_bus.publish_invalidated(["/api/figures"])


@contextmanager
def _optional_barrier(event_bus: WorkspaceEventBus | None) -> Any:
    if event_bus is None:
        yield
    else:
        with event_bus.barrier():
            yield


def _ensure_m4_db(root: Path) -> Path:
    db_file = database_path(root)
    if not db_file.is_file():
        raise FigureError(
            "ERR_WORKSPACE_NOT_INITIALIZED",
            f"工作区数据库尚未初始化：{db_file}",
            "请先运行 `pf init`。",
        )
    try:
        ensure_v2_m4_schema(root)
    except DbMigrationError as exc:
        raise FigureError(exc.code, exc.message, exc.hint, details=exc.details) from exc
    return db_file


def list_figure_records(workspace: str | Path | None) -> list[FigureRecord]:
    """Read all figures ordered by ``gallery_order`` with computed ``display_number``."""

    root = resolve_workspace(workspace)
    db_file = database_path(root)
    if not db_file.is_file():
        return []
    with closing(_connect_readonly(db_file)) as conn:
        return _fetch_ordered_records(conn)


def get_figure_record(workspace: str | Path | None, fig_key: str) -> FigureRecord:
    """Fetch one figure record with its computed ``display_number``."""

    clean_key = validate_figure_key(fig_key)
    records = list_figure_records(workspace)
    for rec in records:
        if rec.fig_key == clean_key:
            return rec
    raise FigureError("ERR_FIGURE_NOT_FOUND", f"未找到图片：{clean_key}")


def upload_figure(
    workspace: str | Path | None,
    *,
    filename: str,
    data: bytes,
    caption: str = "",
    ai_summary: str = "",
    fig_key: str | None = None,
    slug: str | None = None,
    event_bus: WorkspaceEventBus | None = None,
) -> FigureRecord:
    """Validate, extract honest metadata, write file under ``figures/``, and persist to SQLite."""

    root = resolve_workspace(workspace)
    validate_figure_metadata_text(caption=caption, ai_summary=ai_summary)
    clean_name, ext, mime_type = validate_upload_filename(filename)
    meta = _extract_image_metadata(data, ext, mime_type)

    with _optional_barrier(event_bus), _figure_write_lock(root):
        db_file = _ensure_m4_db(root)
        written_path: Path | None = None
        with closing(connect_database(db_file, load_vector=False, must_exist=True)) as conn:
            conn.execute("BEGIN IMMEDIATE")
            try:
                allocated_key = _allocate_fig_key(
                    conn,
                    original_filename=clean_name,
                    requested_fig_key=fig_key,
                    requested_slug=slug,
                )
                rel_path, target_path = _allocate_disk_path(root, allocated_key, ext)
                max_row = conn.execute(
                    "SELECT COALESCE(MAX(gallery_order), -1) FROM figures"
                ).fetchone()
                next_order = int(max_row[0]) + 1 if max_row is not None else 0
                now = _now_iso()

                _atomic_write_bytes(target_path, data)
                written_path = target_path

                conn.execute(
                    """
                    INSERT INTO figures(
                        fig_key, file_path, original_filename, caption, mime_type,
                        width, height, dpi_x, dpi_y, file_size, gallery_order,
                        ai_summary, created_at, updated_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        allocated_key,
                        rel_path,
                        clean_name,
                        caption,
                        meta.mime_type,
                        meta.width,
                        meta.height,
                        meta.dpi_x,
                        meta.dpi_y,
                        len(data),
                        next_order,
                        ai_summary,
                        now,
                        now,
                    ),
                )
                records = _fetch_ordered_records(conn)
                conn.execute("COMMIT")
            except BaseException:
                if conn.in_transaction:
                    conn.execute("ROLLBACK")
                if written_path is not None:
                    written_path.unlink(missing_ok=True)
                raise

        _emit_invalidated(event_bus)
        for rec in records:
            if rec.fig_key == allocated_key:
                return rec
        raise FigureError("ERR_FIGURE_NOT_FOUND", f"图片写入后读取失败：{allocated_key}")


def update_figure(
    workspace: str | Path | None,
    fig_key: str,
    *,
    caption: str | None = None,
    ai_summary: str | None = None,
    event_bus: WorkspaceEventBus | None = None,
) -> FigureRecord:
    """Update ``caption`` and/or ``ai_summary`` for an existing figure."""

    clean_key = validate_figure_key(fig_key)
    if caption is None and ai_summary is None:
        raise FigureError(
            "ERR_FIGURE_INVALID",
            "至少需要提供 caption 或 ai_summary 其中一项进行更新。",
        )
    validate_figure_metadata_text(caption=caption, ai_summary=ai_summary)

    root = resolve_workspace(workspace)
    with _optional_barrier(event_bus), _figure_write_lock(root):
        db_file = _ensure_m4_db(root)
        with closing(connect_database(db_file, load_vector=False, must_exist=True)) as conn:
            conn.execute("BEGIN IMMEDIATE")
            try:
                existing = conn.execute(
                    "SELECT * FROM figures WHERE fig_key = ?", (clean_key,)
                ).fetchone()
                if existing is None:
                    raise FigureError("ERR_FIGURE_NOT_FOUND", f"未找到图片：{clean_key}")
                next_caption = caption if caption is not None else str(existing["caption"] or "")
                next_summary = (
                    ai_summary if ai_summary is not None else str(existing["ai_summary"] or "")
                )
                now = _now_iso()
                conn.execute(
                    """
                    UPDATE figures
                    SET caption = ?, ai_summary = ?, updated_at = ?
                    WHERE fig_key = ?
                    """,
                    (next_caption, next_summary, now, clean_key),
                )
                records = _fetch_ordered_records(conn)
                conn.execute("COMMIT")
            except BaseException:
                if conn.in_transaction:
                    conn.execute("ROLLBACK")
                raise

        _emit_invalidated(event_bus)
        for rec in records:
            if rec.fig_key == clean_key:
                return rec
        raise FigureError("ERR_FIGURE_NOT_FOUND", f"未找到图片：{clean_key}")


def inspect_image_path(resolved: Path, display_path: str | None = None) -> tuple[bool, str, str]:
    """Validate that ``resolved`` exists on disk and contains decodable image bytes."""

    label = display_path or resolved.as_posix()
    if not resolved.exists() or not resolved.is_file():
        return False, "missing_file", f"图片文件缺失或已被移动：{label}"

    ext = resolved.suffix.lower()
    mime_type = ALLOWED_FIGURE_EXTENSIONS.get(ext)
    if mime_type is None:
        return False, "invalid_format", f"不支持的图片格式：{ext or '无扩展名'}"

    try:
        size = resolved.stat().st_size
        if size <= 0:
            return False, "corrupted", f"图片文件为空：{label}"
        if size > MAX_FIGURE_BYTES:
            return (
                False,
                "invalid_format",
                f"图片文件超过大小限制（最大 {MAX_FIGURE_BYTES // (1024 * 1024)} MB）。",
            )
        data = resolved.read_bytes()
    except OSError as exc:
        return False, "unreadable", f"无法读取图片文件 {label}：{exc}"

    try:
        _extract_image_metadata(data, ext, mime_type)
    except FigureError as exc:
        return False, "corrupted", exc.message
    return True, "ok", ""


def inspect_figure_file(root: Path, rec: FigureRecord) -> tuple[bool, str, str]:
    """Check whether ``rec.file_path`` exists inside ``figures/`` and contains valid image bytes."""

    try:
        resolved = validate_figure_rel_path(root, rec.file_path)
    except FigureError as exc:
        return False, "invalid_path", exc.message

    return inspect_image_path(resolved, rec.file_path)


def relink_figure(
    workspace: str | Path | None,
    fig_key: str,
    *,
    filename: str,
    data: bytes,
    event_bus: WorkspaceEventBus | None = None,
) -> FigureRecord:
    """Replace ``fig_key`` file on disk while keeping key, caption, order, and display number."""

    clean_key = validate_figure_key(fig_key)
    clean_name, ext, mime_type = validate_upload_filename(filename)
    meta = _extract_image_metadata(data, ext, mime_type)

    root = resolve_workspace(workspace)
    with _optional_barrier(event_bus), _figure_write_lock(root):
        db_file = _ensure_m4_db(root)
        written_path: Path | None = None
        old_disk_to_unlink: Path | None = None
        old_rel_to_unlink: str | None = None
        backup_bytes: bytes | None = None
        overwrote_same_path = False

        with closing(connect_database(db_file, load_vector=False, must_exist=True)) as conn:
            conn.execute("BEGIN IMMEDIATE")
            try:
                existing = conn.execute(
                    "SELECT * FROM figures WHERE fig_key = ?", (clean_key,)
                ).fetchone()
                if existing is None:
                    raise FigureError("ERR_FIGURE_NOT_FOUND", f"未找到图片：{clean_key}")

                old_rel_path = str(existing["file_path"])
                old_ext = Path(old_rel_path).suffix.lower()
                reuse_old_path = False
                target_path: Path
                next_rel_path: str

                if old_ext == ext:
                    try:
                        candidate_path = validate_figure_rel_path(root, old_rel_path)
                        next_rel_path = old_rel_path
                        target_path = candidate_path
                        reuse_old_path = True
                        if candidate_path.is_file():
                            with suppress(OSError):
                                backup_bytes = candidate_path.read_bytes()
                    except FigureError:
                        reuse_old_path = False

                if not reuse_old_path:
                    next_rel_path, target_path = _allocate_disk_path(root, clean_key, ext)
                    with suppress(FigureError):
                        old_disk_to_unlink = validate_figure_rel_path(root, old_rel_path)
                        old_rel_to_unlink = old_rel_path

                _atomic_write_bytes(target_path, data)
                written_path = target_path
                overwrote_same_path = reuse_old_path

                now = _now_iso()
                conn.execute(
                    """
                    UPDATE figures
                    SET file_path = ?, original_filename = ?, mime_type = ?,
                        width = ?, height = ?, dpi_x = ?, dpi_y = ?,
                        file_size = ?, updated_at = ?
                    WHERE fig_key = ?
                    """,
                    (
                        next_rel_path,
                        clean_name,
                        meta.mime_type,
                        meta.width,
                        meta.height,
                        meta.dpi_x,
                        meta.dpi_y,
                        len(data),
                        now,
                        clean_key,
                    ),
                )
                records = _fetch_ordered_records(conn)
                conn.execute("COMMIT")
            except BaseException:
                if conn.in_transaction:
                    conn.execute("ROLLBACK")
                if written_path is not None:
                    if overwrote_same_path and backup_bytes is not None:
                        with suppress(OSError):
                            _atomic_write_bytes(written_path, backup_bytes)
                    elif not overwrote_same_path:
                        written_path.unlink(missing_ok=True)
                raise

        if old_disk_to_unlink is not None and old_disk_to_unlink != written_path:
            try:
                old_disk_to_unlink.unlink(missing_ok=True)
            except OSError as exc:
                _logger.warning(
                    "Failed to unlink previous figure file %s after relink: %s",
                    old_disk_to_unlink,
                    exc,
                )
                if old_rel_to_unlink is not None:
                    with suppress(OSError):
                        _record_pending_unlink(root, old_rel_to_unlink)

        _emit_invalidated(event_bus)
        for rec in records:
            if rec.fig_key == clean_key:
                return rec
        raise FigureError("ERR_FIGURE_NOT_FOUND", f"未找到图片：{clean_key}")


def reorder_figures(
    workspace: str | Path | None,
    fig_keys: list[str],
    *,
    event_bus: WorkspaceEventBus | None = None,
) -> list[FigureRecord]:
    """Atomically update ``gallery_order`` according to ``fig_keys``."""

    if not fig_keys:
        raise FigureError("ERR_FIGURE_INVALID", "图片排序列表不能为空。")
    cleaned_keys = [validate_figure_key(k) for k in fig_keys]
    if len(cleaned_keys) != len(set(cleaned_keys)):
        raise FigureError("ERR_FIGURE_INVALID", "图片排序列表中存在重复的 fig_key。")

    root = resolve_workspace(workspace)
    with _optional_barrier(event_bus), _figure_write_lock(root):
        db_file = _ensure_m4_db(root)
        with closing(connect_database(db_file, load_vector=False, must_exist=True)) as conn:
            conn.execute("BEGIN IMMEDIATE")
            try:
                rows = conn.execute("SELECT fig_key FROM figures").fetchall()
                existing_set = {str(r[0]) for r in rows}
                if set(cleaned_keys) != existing_set:
                    raise FigureError(
                        "ERR_FIGURE_INVALID",
                        "排序键列表必须与当前图库中的全部图片键完全一致。",
                        details={
                            "missing": sorted(existing_set - set(cleaned_keys)),
                            "unknown": sorted(set(cleaned_keys) - existing_set),
                        },
                    )
                now = _now_iso()
                for idx, key in enumerate(cleaned_keys):
                    conn.execute(
                        "UPDATE figures SET gallery_order = ?, updated_at = ? WHERE fig_key = ?",
                        (idx, now, key),
                    )
                conn.execute(
                    """
                    INSERT INTO system_meta(key, value, updated_at)
                    VALUES (?, '1', datetime('now'))
                    ON CONFLICT(key) DO UPDATE SET value = '1', updated_at = datetime('now')
                    """,
                    (_CUSTOMIZED_ORDER_META_KEY,),
                )
                records = _fetch_ordered_records(conn)
                conn.execute("COMMIT")
            except BaseException:
                if conn.in_transaction:
                    conn.execute("ROLLBACK")
                raise

        _emit_invalidated(event_bus)
        return records


def _record_pending_unlink(root: Path, rel_path: str) -> None:
    pending_file = root / _PENDING_UNLINK_REL
    existing: list[str] = []
    if pending_file.is_file():
        with suppress(OSError, json.JSONDecodeError):
            loaded = json.loads(pending_file.read_text(encoding="utf-8"))
            if isinstance(loaded, list):
                existing = [str(p) for p in loaded if isinstance(p, str)]
    if rel_path not in existing:
        existing.append(rel_path)
    pending_file.parent.mkdir(parents=True, exist_ok=True)
    _atomic_write_bytes(
        pending_file, json.dumps(existing, ensure_ascii=False).encode("utf-8")
    )


def cleanup_stale_figure_files(workspace: str | Path | None) -> int:
    """Clean up residual temp files and retry failed unlinks under ``figures/``."""

    root = resolve_workspace(workspace)
    removed = 0
    with _figure_write_lock(root):
        figures_dir = root / FIGURES_DIR
        if figures_dir.is_dir() and not figures_dir.is_symlink() and not figures_dir.is_junction():
            for entry in figures_dir.iterdir():
                if not _FIGURE_TEMP_NAME.fullmatch(entry.name):
                    continue
                with suppress(OSError):
                    if entry.is_file() and not entry.is_symlink():
                        entry.unlink(missing_ok=True)
                        removed += 1

        pending_file = root / _PENDING_UNLINK_REL
        if pending_file.is_file():
            try:
                raw_list = json.loads(pending_file.read_text(encoding="utf-8"))
            except (OSError, json.JSONDecodeError):
                raw_list = []
            still_pending: list[str] = []
            protected_paths: set[str] = set()
            db_file = database_path(root)
            if db_file.is_file():
                with closing(_connect_readonly(db_file)) as conn:
                    if _has_figures_table(conn):
                        protected_paths = {
                            str(row[0]) for row in conn.execute("SELECT file_path FROM figures")
                        }
            if isinstance(raw_list, list):
                for item in raw_list:
                    if not isinstance(item, str) or item in protected_paths:
                        continue
                    try:
                        target = validate_figure_rel_path(root, item)
                        if target.is_file():
                            target.unlink(missing_ok=True)
                            removed += 1
                    except FigureError:
                        continue
                    except OSError:
                        still_pending.append(item)
            if still_pending:
                with suppress(OSError):
                    _atomic_write_bytes(
                        pending_file,
                        json.dumps(still_pending, ensure_ascii=False).encode("utf-8"),
                    )
            else:
                with suppress(OSError):
                    pending_file.unlink(missing_ok=True)
    return removed


def delete_figure(
    workspace: str | Path | None,
    fig_key: str,
    *,
    event_bus: WorkspaceEventBus | None = None,
) -> tuple[str, list[FigureRecord]]:
    """Delete DB row + disk file safely under ``figures/`` and renumber remaining figures."""

    clean_key = validate_figure_key(fig_key)
    root = resolve_workspace(workspace)
    with _optional_barrier(event_bus), _figure_write_lock(root):
        db_file = _ensure_m4_db(root)
        target_disk_path: Path | None = None
        target_rel_path: str | None = None
        with closing(connect_database(db_file, load_vector=False, must_exist=True)) as conn:
            conn.execute("BEGIN IMMEDIATE")
            try:
                row = conn.execute(
                    "SELECT file_path FROM figures WHERE fig_key = ?", (clean_key,)
                ).fetchone()
                if row is None:
                    raise FigureError("ERR_FIGURE_NOT_FOUND", f"未找到图片：{clean_key}")
                target_rel_path = str(row["file_path"])
                target_disk_path = validate_figure_rel_path(root, target_rel_path)
                conn.execute("DELETE FROM figures WHERE fig_key = ?", (clean_key,))
                remaining = conn.execute(
                    "SELECT fig_key FROM figures "
                    "ORDER BY gallery_order ASC, created_at ASC, fig_key ASC"
                ).fetchall()
                now = _now_iso()
                for idx, rem in enumerate(remaining):
                    conn.execute(
                        "UPDATE figures SET gallery_order = ?, updated_at = ? WHERE fig_key = ?",
                        (idx, now, str(rem["fig_key"])),
                    )
                records = _fetch_ordered_records(conn)
                conn.execute("COMMIT")
            except BaseException:
                if conn.in_transaction:
                    conn.execute("ROLLBACK")
                raise

        if target_disk_path is not None:
            try:
                target_disk_path.unlink(missing_ok=True)
            except OSError as exc:
                _logger.warning(
                    "Failed to unlink deleted figure file %s: %s", target_disk_path, exc
                )
                if target_rel_path is not None:
                    with suppress(OSError):
                        _record_pending_unlink(root, target_rel_path)
        _emit_invalidated(event_bus)
        return clean_key, records


def read_figure_file(workspace: str | Path | None, fig_key: str) -> tuple[FigureRecord, Path]:
    """Validate and resolve a figure's file path inside ``workspace/figures/``."""

    root = resolve_workspace(workspace)
    record = get_figure_record(root, fig_key)
    resolved = validate_figure_rel_path(root, record.file_path)
    if not resolved.is_file():
        raise FigureError(
            "ERR_FIGURE_NOT_FOUND",
            f"图片文件在磁盘上不存在：{record.file_path}",
        )
    return record, resolved


def extract_figure_references(markdown_text: str) -> list[FigureReferenceOccurrence]:
    """Extract all ``[Fig:fig:<slug>]`` occurrences in document order."""

    normalized = normalize_lf(markdown_text)
    occurrences: list[FigureReferenceOccurrence] = []
    for match in FIGURE_REF_TOKEN_RE.finditer(normalized):
        start = match.start()
        line = normalized.count("\n", 0, start) + 1
        occurrences.append(
            FigureReferenceOccurrence(
                fig_key=match.group(1),
                token=match.group(0),
                char_start=start,
                char_end=match.end(),
                line=line,
            )
        )
    return occurrences


def initialize_gallery_order_from_manuscript(
    workspace: str | Path | None,
    *,
    markdown_text: str | None = None,
    only_if_unset: bool = True,
    event_bus: WorkspaceEventBus | None = None,
) -> list[FigureRecord]:
    """Initialize ``gallery_order`` from first reference order in manuscript if not yet set."""

    root = resolve_workspace(workspace)
    text = markdown_text
    if text is None:
        try:
            text = load_document(root).content
        except DocumentError:
            return list_figure_records(root)

    occurrences = extract_figure_references(text)
    first_seen_order: list[str] = []
    seen_keys: set[str] = set()
    for occ in occurrences:
        if occ.fig_key not in seen_keys:
            seen_keys.add(occ.fig_key)
            first_seen_order.append(occ.fig_key)

    with _optional_barrier(event_bus), _figure_write_lock(root):
        db_file = _ensure_m4_db(root)
        with closing(connect_database(db_file, load_vector=False, must_exist=True)) as conn:
            conn.execute("BEGIN IMMEDIATE")
            try:
                rows = conn.execute(
                    "SELECT fig_key, gallery_order FROM figures "
                    "ORDER BY gallery_order ASC, created_at ASC, fig_key ASC"
                ).fetchall()
                if not rows:
                    conn.execute("COMMIT")
                    return []
                meta_row = conn.execute(
                    "SELECT value FROM system_meta WHERE key = ?",
                    (_CUSTOMIZED_ORDER_META_KEY,),
                ).fetchone()
                customized = meta_row is not None and str(meta_row[0]) == "1"
                orders = [int(r["gallery_order"]) for r in rows]
                has_unset_orders = len(rows) > 1 and len(set(orders)) < len(orders)
                if only_if_unset and customized and not has_unset_orders:
                    records = _fetch_ordered_records(conn)
                    conn.execute("COMMIT")
                    return records

                existing_ordered = [str(r["fig_key"]) for r in rows]
                existing_set = set(existing_ordered)
                new_order = [k for k in first_seen_order if k in existing_set]
                for k in existing_ordered:
                    if k not in seen_keys:
                        new_order.append(k)

                if new_order != existing_ordered:
                    now = _now_iso()
                    for idx, key in enumerate(new_order):
                        conn.execute(
                            "UPDATE figures SET gallery_order = ?, updated_at = ? "
                            "WHERE fig_key = ?",
                            (idx, now, key),
                        )
                records = _fetch_ordered_records(conn)
                conn.execute("COMMIT")
            except BaseException:
                if conn.in_transaction:
                    conn.execute("ROLLBACK")
                raise

        _emit_invalidated(event_bus)
        return records


def resolve_figure_references(
    workspace: str | Path | None,
    markdown_text: str,
) -> list[ResolvedFigureReference]:
    """Resolve ``[Fig:fig:<slug>]`` tokens against persisted gallery order."""

    records_by_key = {rec.fig_key: rec for rec in list_figure_records(workspace)}
    resolved_list: list[ResolvedFigureReference] = []
    for occ in extract_figure_references(markdown_text):
        rec = records_by_key.get(occ.fig_key)
        if rec is not None and rec.display_number is not None:
            resolved_list.append(
                ResolvedFigureReference(
                    fig_key=occ.fig_key,
                    token=occ.token,
                    char_start=occ.char_start,
                    char_end=occ.char_end,
                    line=occ.line,
                    resolved=True,
                    display_number=rec.display_number,
                    display_label=f"Fig. {rec.display_number}",
                    caption=rec.caption,
                    file_path=rec.file_path,
                )
            )
        else:
            resolved_list.append(
                ResolvedFigureReference(
                    fig_key=occ.fig_key,
                    token=occ.token,
                    char_start=occ.char_start,
                    char_end=occ.char_end,
                    line=occ.line,
                    resolved=False,
                    display_number=None,
                    display_label=f"[Unresolved: {occ.fig_key}]",
                    caption=None,
                    file_path=None,
                )
            )
    return resolved_list


def render_markdown_figure_references(
    workspace: str | Path | None,
    markdown_text: str,
) -> str:
    """Replace ``[Fig:fig:<slug>]`` tokens with dynamic ``Fig. N`` or unresolved markers."""

    normalized = normalize_lf(markdown_text)
    records_by_key = {rec.fig_key: rec for rec in list_figure_records(workspace)}

    def _replace(match: re.Match[str]) -> str:
        key = match.group(1)
        rec = records_by_key.get(key)
        if rec is not None and rec.display_number is not None:
            return f"Fig. {rec.display_number}"
        return f"[Unresolved: {key}]"

    return FIGURE_REF_TOKEN_RE.sub(_replace, normalized)


def map_figures_for_word(
    workspace: str | Path | None,
    markdown_text: str,
) -> WordFigureMapping:
    """Map document references and figure captions for Word dynamic numbering (M4 helper)."""

    records = list_figure_records(workspace)
    references = resolve_figure_references(workspace, markdown_text)
    rendered = render_markdown_figure_references(workspace, markdown_text)
    captions: list[WordFigureCaption] = []
    for rec in records:
        num = rec.display_number or 1
        label = f"Fig. {num}"
        formatted = f"{label}: {rec.caption}" if rec.caption.strip() else f"{label}."
        captions.append(
            WordFigureCaption(
                fig_key=rec.fig_key,
                display_number=num,
                label=label,
                caption=rec.caption,
                formatted_caption=formatted,
                file_path=rec.file_path,
            )
        )
    unresolved = list(
        dict.fromkeys(ref.fig_key for ref in references if not ref.resolved)
    )
    return WordFigureMapping(
        rendered_markdown=rendered,
        captions=captions,
        references=references,
        unresolved_keys=unresolved,
    )


def _escape_latex_caption(text: str) -> str:
    replacements = (
        ("\\", r"\textbackslash{}"),
        ("&", r"\&"),
        ("%", r"\%"),
        ("$", r"\$"),
        ("#", r"\#"),
        ("_", r"\_"),
        ("{", r"\{"),
        ("}", r"\}"),
    )
    escaped = text
    for src, dst in replacements:
        escaped = escaped.replace(src, dst)
    return escaped


def map_figures_for_latex(
    workspace: str | Path | None,
    markdown_text: str,
) -> LatexFigureMapping:
    """Map ``[Fig:fig:<slug>]`` tokens to LaTeX ``\\ref{fig:...}`` and ``\\label{fig:...}``."""

    normalized = normalize_lf(markdown_text)
    records = list_figure_records(workspace)
    records_by_key = {rec.fig_key: rec for rec in records}
    references = resolve_figure_references(workspace, normalized)

    def _replace(match: re.Match[str]) -> str:
        key = match.group(1)
        if key in records_by_key:
            return f"Fig.~\\ref{{{key}}}"
        return f"[Unresolved: {key}]"

    latex_text = FIGURE_REF_TOKEN_RE.sub(_replace, normalized)
    figure_blocks: list[LatexFigureBlock] = []
    labels: dict[str, str] = {}
    refs: dict[str, str] = {}
    for rec in records:
        num = rec.display_number or 1
        label_macro = f"\\label{{{rec.fig_key}}}"
        ref_macro = f"\\ref{{{rec.fig_key}}}"
        escaped_caption = _escape_latex_caption(rec.caption)
        snippet = (
            "\\begin{figure}[htbp]\n"
            "  \\centering\n"
            f"  \\includegraphics[width=0.9\\linewidth]{{{rec.file_path}}}\n"
            f"  \\caption{{{escaped_caption}}}\n"
            f"  {label_macro}\n"
            "\\end{figure}"
        )
        figure_blocks.append(
            LatexFigureBlock(
                fig_key=rec.fig_key,
                display_number=num,
                label=rec.fig_key,
                label_macro=label_macro,
                ref_macro=ref_macro,
                file_path=rec.file_path,
                caption=rec.caption,
                latex_snippet=snippet,
            )
        )
        labels[rec.fig_key] = label_macro
        refs[rec.fig_key] = ref_macro

    unresolved = list(
        dict.fromkeys(ref.fig_key for ref in references if not ref.resolved)
    )
    return LatexFigureMapping(
        latex_text=latex_text,
        figure_blocks=figure_blocks,
        labels=labels,
        refs=refs,
        references=references,
        unresolved_keys=unresolved,
    )


def list_figures(workspace: str | Path | None) -> dict[str, Any]:
    """Read-only MCP helper returning figure metadata, fig_num, and resolved path."""

    root = resolve_workspace(workspace)
    records = list_figure_records(root)
    payload_figures: list[dict[str, Any]] = []
    for rec in records:
        resolved_path = validate_figure_rel_path(root, rec.file_path)
        payload_figures.append(
            {
                **rec.model_dump(mode="json"),
                "fig_num": rec.display_number,
                "resolved_file_path": str(resolved_path),
            }
        )
    return {"ok": True, "figures": payload_figures}


def get_figure(workspace: str | Path | None, fig_key: str) -> dict[str, Any]:
    """Workspace-level read-only MCP helper returning one figure's metadata and safe disk path."""

    root = resolve_workspace(workspace)
    rec, resolved_path = read_figure_file(root, fig_key)
    figure_payload = {
        **rec.model_dump(mode="json"),
        "fig_num": rec.display_number,
        "resolved_file_path": str(resolved_path),
    }
    return {
        "ok": True,
        "figure": figure_payload,
        "fig_key": rec.fig_key,
        "fig_num": rec.display_number,
        "display_number": rec.display_number,
        "file_path": rec.file_path,
        "resolved_file_path": str(resolved_path),
        "caption": rec.caption,
        "ai_summary": rec.ai_summary,
    }


__all__ = [
    "ALLOWED_FIGURE_EXTENSIONS",
    "FIGURES_DIR",
    "FIGURE_KEY_RE",
    "FIGURE_REF_TOKEN_RE",
    "MAX_FIGURE_BYTES",
    "FigureError",
    "FigureReferenceOccurrence",
    "LatexFigureBlock",
    "LatexFigureMapping",
    "ResolvedFigureReference",
    "WordFigureCaption",
    "WordFigureMapping",
    "delete_figure",
    "extract_figure_references",
    "get_figure",
    "get_figure_record",
    "initialize_gallery_order_from_manuscript",
    "inspect_figure_file",
    "inspect_image_path",
    "list_figure_records",
    "list_figures",
    "map_figures_for_latex",
    "map_figures_for_word",
    "read_figure_file",
    "relink_figure",
    "render_markdown_figure_references",
    "reorder_figures",
    "resolve_figure_references",
    "update_figure",
    "upload_figure",
    "validate_figure_key",
    "validate_figure_rel_path",
    "validate_upload_filename",
]
