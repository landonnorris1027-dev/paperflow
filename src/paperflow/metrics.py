"""SQLite-authoritative experiment metrics tables and materialized manifest (Milestone 4).

Provides:
- Strict parsing of CSV, XLSX (pure stdlib ``zipfile`` + ``xml.etree.ElementTree``),
  and JSON files up to 20 MB with finite-number and metadata validation;
- Stable ``table_id``, ``row_id`` (primary key, ``row_id`` column, or unique
  re-import mapping), and cross-table unpadded base64url ``asset_id``;
- Single in-process write lock + SQLite ``BEGIN IMMEDIATE`` (``busy_timeout=5000``)
  with optimistic ``expected_manifest_sha256`` concurrency checks;
- Two-step publish protocol: Step A commits SQLite ``metrics_tables`` and
  ``metrics_manifest_state`` (``pending_publish=1``); Step B opens a fresh
  ``BEGIN IMMEDIATE`` transaction, reads the latest committed revision/bytes,
  atomically writes ``.paperflow/results_manifest.json`` (unique temp file +
  ``fsync`` + ``os.replace`` + SHA-256 verification), and clears
  ``pending_publish=0`` for that revision;
- Startup and per-request projection self-healing via ``recover_metrics_projection``;
- Manuscript ``affected_references[]`` drift detection and ``sync-metrics`` task dispatch;
- Fresh read-only snapshot (``?mode=ro``) MCP helper ``get_asset_fact_for_mcp`` with
  automatic fallback to locked v1 ``artifacts/results_manifest.json``.
"""

# ruff: noqa: RUF001

from __future__ import annotations

import base64
import csv
import hashlib
import io
import json
import logging
import math
import os
import posixpath
import re
import sqlite3
import threading
import zipfile
import zlib
from collections.abc import Callable, Iterator, Mapping, Sequence
from contextlib import closing, contextmanager
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import TYPE_CHECKING, Any, Literal
from uuid import uuid4
from xml.etree import ElementTree as ET

from pydantic import ValidationError

from paperflow.core.db import PaperFlowError, connect_database, database_path, resolve_workspace
from paperflow.core.db_migrate import ensure_v2_m4_schema
from paperflow.core.events import WorkspaceEventBus
from paperflow.core.models import (
    AffectedReference,
    AgentRunnerKind,
    AgentSkill,
    AgentTask,
    AgentTaskScope,
    DispatchPreview,
    DocumentSection,
    MetricsCellUpdate,
    MetricsColumn,
    MetricsColumnReadiness,
    MetricsManifestV2,
    MetricsRow,
    MetricsTable,
    MetricsTableReadiness,
    MetricsTableSummary,
    MetricsUnitKind,
)
from paperflow.drafting import DocumentError, load_document, normalize_lf
from paperflow.engines.assets import AssetError, get_asset_facts

if TYPE_CHECKING:
    from paperflow.agents.tasks import TaskManager

MAX_METRICS_FILE_BYTES = 20 * 1024 * 1024
MAX_XLSX_ENTRIES = 512
MAX_XLSX_ENTRY_UNCOMPRESSED_BYTES = 20 * 1024 * 1024
MAX_XLSX_TOTAL_UNCOMPRESSED_BYTES = 50 * 1024 * 1024
MAX_XLSX_COMPRESSION_RATIO = 100
METRICS_MANIFEST_REL = Path(".paperflow") / "results_manifest.json"
ALLOWED_METRICS_EXTENSIONS = frozenset({".csv", ".xlsx", ".json"})

_NONFINITE_STRINGS = frozenset(
    {"nan", "+nan", "-nan", "inf", "+inf", "-inf", "infinity", "+infinity", "-infinity"}
)
_INT_STR_RE = re.compile(r"^[+-]?\d+$")
_FLOAT_STR_RE = re.compile(
    r"^[+-]?(?:\d+\.\d*|\.\d+|\d+[eE][+-]?\d+|\d+\.\d*[eE][+-]?\d+)$"
)
_NUMBER_TOKEN_RE = re.compile(
    r"[+-]?(?:(?:\d{1,3}(?:,\d{3})+(?!\d)|\d+)(?:\.\d+)?|\.\d+)(?:[eE][+-]?\d+)?"
)
_ANCHOR_LINE_RE = re.compile(r"^\s*<!--\s*pf:sec=([A-Za-z0-9_.:-]+)\s*-->\s*$")
_HEADING_RE = re.compile(r"^(#{1,6})\s+(.+?)\s*$")
_FENCE_RE = re.compile(r"^\s*(```|~~~)")
_CITE_GROUP_RE = re.compile(r"\[([^\[\]]*@[A-Za-z0-9_.:#$%&+?<>~/!{-]+[^\[\]]*)\]")
_CITE_KEY_RE = re.compile(
    r"(?<![A-Za-z0-9_\\])@(?:\{([^{}\s]+)\}|([A-Za-z0-9_](?:[A-Za-z0-9_.:#$%&+?<>~/!-]*[A-Za-z0-9_])?))"
)
_SENTENCE_SPLIT_RE = re.compile(
    r"(?<!\be\.g)(?<!\bi\.e)(?<!\bFig)(?<!\bTable)(?<!\bEq)(?<!\bDr)(?<!\bProf)"
    r"\.(?=\s|$)|[。!?！？]|[；;]|(?:\s+\b(?:but|whereas|while)\b\s+)|(?:而|但是)"
)

_METRICS_LOCKS: dict[Path, threading.RLock] = {}
_METRICS_LOCKS_GUARD = threading.Lock()
_logger = logging.getLogger("paperflow.metrics")


class MetricsError(PaperFlowError):
    """Structured error for M4 experiment metrics operations."""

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
class MetricsTableResult:
    table: MetricsTable
    manifest_sha256: str
    projection_pending: bool
    affected_references: list[AffectedReference]
    readiness: MetricsTableReadiness | None = None


_OBJECT_COLUMN_RE = re.compile(
    r"(?:model|method|experiment|approach|algorithm|variant|system|arm|group|treatment|"
    r"object|entity|sample|run|condition|configuration|config|name|模型|方法|实验|算法|"
    r"方案|对象|组别|样本|分组|实验组|实验对象)(?:[_ -]?(?:name|id|名称|名|编号))?",
    re.IGNORECASE,
)
DIMENSIONLESS_UNITS = frozenset({"dimensionless", "无量纲", "unitless"})
PERCENTAGE_UNITS = frozenset({"%", "％", "percent", "百分比"})
DECIMAL_UNITS = frozenset({"decimal", "小数", "proportion", "0-1"})


def classify_metric_unit(unit: str) -> MetricsUnitKind:
    stripped = unit.strip()
    if not stripped:
        return "missing_unit"
    lowered = stripped.lower()
    if lowered in DIMENSIONLESS_UNITS:
        return "dimensionless"
    if stripped in PERCENTAGE_UNITS or lowered in PERCENTAGE_UNITS:
        return "percentage"
    if lowered in DECIMAL_UNITS:
        return "decimal"
    return "physical_unit"


def compute_table_readiness(table: MetricsTable) -> MetricsTableReadiness:
    """Compute explainable column & cell readiness diagnostics without blocking writes."""

    col_readiness: list[MetricsColumnReadiness] = []
    has_explicit_obj = False
    total_metric_cols = 0
    verifiable_metric_cols = 0
    total_metric_cells = 0
    verifiable_cells = 0
    skipped_cells = 0
    all_skip_reasons: list[str] = []

    for col in table.columns:
        is_obj = bool(_OBJECT_COLUMN_RE.fullmatch(col.key.strip()))
        if is_obj:
            has_explicit_obj = True
        numeric_count = 0
        invalid_count = 0
        has_marker = False
        for row in table.rows:
            val = row.values.get(col.key)
            if _is_finite_number(val):
                numeric_count += 1
            else:
                invalid_count += 1
                has_marker |= str(val).strip().casefold() in {"na", "n/a", "nan", "null", "-"}

        if is_obj or (
            numeric_count == 0 and not has_marker and not col.unit and not col.stat_method
        ):
            col_readiness.append(
                MetricsColumnReadiness(
                    column_key=col.key,
                    role="identifier" if is_obj else "text",
                    unit=col.unit.strip(),
                    stat_method=col.stat_method.strip(),
                    unit_classification="not_applicable",
                    verifiable=False,
                    numeric_cells=0,
                    invalid_cells=0,
                    verifiable_cells=0,
                    skip_reasons=[],
                    detail="实验对象标识列（用于定位行）。" if is_obj else "文本说明列。",
                )
            )
            continue

        total_metric_cols += 1
        unit_str = col.unit.strip()
        method_str = col.stat_method.strip()
        unit_kind = classify_metric_unit(unit_str)
        reasons: list[str] = []
        if not unit_str:
            reasons.append("missing_unit")
        if not method_str:
            reasons.append("missing_stat_method")
        if invalid_count > 0:
            reasons.append("invalid_value")
        if numeric_count == 0:
            reasons.append("non_numeric_column")

        col_verifiable = bool(numeric_count > 0 and unit_str and method_str)
        cell_total_for_col = numeric_count + invalid_count
        total_metric_cells += cell_total_for_col
        col_verifiable_cells = numeric_count if col_verifiable else 0
        if col_verifiable:
            verifiable_metric_cols += 1
            verifiable_cells += col_verifiable_cells
            skipped_cells += invalid_count
        else:
            skipped_cells += cell_total_for_col

        for reason in reasons:
            if reason not in all_skip_reasons:
                all_skip_reasons.append(reason)

        detail_parts: list[str] = []
        if not unit_str:
            detail_parts.append("缺少单位声明（不会自动按无量纲核验）")
        elif unit_kind == "dimensionless":
            detail_parts.append("已明确为无量纲指标")
        elif unit_kind == "percentage":
            detail_parts.append("百分比指标 (%)")
        elif unit_kind == "decimal":
            detail_parts.append("显式小数比例")
        else:
            detail_parts.append(f"物理/领域单位 ({unit_str})")

        if not method_str:
            detail_parts.append("缺少统计口径（如 mean/median）")
        else:
            detail_parts.append(f"口径 {method_str}")
        if invalid_count > 0:
            detail_parts.append(f"{invalid_count} 个无效/非数值单元格将跳过核验")
        if col_verifiable and invalid_count == 0:
            detail_parts.append(f"可参与自动核验（{col_verifiable_cells}/{cell_total_for_col} 格）")
        elif col_verifiable:
            detail_parts.append(f"部分可核验（{col_verifiable_cells}/{cell_total_for_col} 格）")

        col_readiness.append(
            MetricsColumnReadiness(
                column_key=col.key,
                role="metric",
                unit=unit_str,
                stat_method=method_str,
                unit_classification=unit_kind,
                verifiable=col_verifiable,
                numeric_cells=numeric_count,
                invalid_cells=invalid_count,
                verifiable_cells=col_verifiable_cells,
                skip_reasons=reasons,
                detail="；".join(detail_parts),
            )
        )

    status: Literal["ready", "partial", "not_ready"]
    if verifiable_cells == 0:
        status = "not_ready"
    elif skipped_cells > 0 or verifiable_metric_cols < total_metric_cols:
        status = "partial"
    else:
        status = "ready"

    if status == "ready":
        summary = (
            f"全部 {verifiable_metric_cols} 个指标列（{verifiable_cells} 个数值）"
            "已具备单位与统计口径，可参与核验。"
        )
    elif status == "partial":
        summary = (
            f"仅 {verifiable_metric_cols}/{total_metric_cols} 个指标列"
            f"（{verifiable_cells}/{total_metric_cells} 格）可核验，"
            f"其余 {skipped_cells} 格因缺少单位/口径或无效值将被跳过。"
        )
    else:
        summary = (
            "当前表没有可核验的指标数值：请为指标列补充单位"
            "（如 %、ms 或明确标记为无量纲）与统计口径。"
            if total_metric_cols > 0
            else "未检测到可核验的数值指标列。"
        )

    return MetricsTableReadiness(
        status=status,
        has_explicit_object_column=has_explicit_obj,
        total_metric_columns=total_metric_cols,
        verifiable_metric_columns=verifiable_metric_cols,
        total_metric_cells=total_metric_cells,
        verifiable_cells=verifiable_cells,
        skipped_cells=skipped_cells,
        skip_reasons=all_skip_reasons,
        summary=summary,
        columns=col_readiness,
    )


@dataclass(frozen=True)
class _ParsedTableData:
    name: str
    columns: list[MetricsColumn]
    raw_rows: list[tuple[str | None, dict[str, int | float | str]]]


@dataclass(frozen=True)
class _DocumentBlock:
    block_id: str
    section_id: str | None
    text: str


@contextmanager
def _metrics_write_lock(workspace: Path) -> Iterator[None]:
    resolved = resolve_workspace(workspace)
    with _METRICS_LOCKS_GUARD:
        lock = _METRICS_LOCKS.get(resolved)
        if lock is None:
            lock = threading.RLock()
            _METRICS_LOCKS[resolved] = lock
    with lock:
        yield


def _now_iso() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds").replace("+00:00", "Z")


def encode_metric_asset_id(table_id: str, row_id: str) -> str:
    """Encode ``[table_id, row_id]`` as compact UTF-8 JSON in unpadded base64url."""

    raw = json.dumps([table_id, row_id], ensure_ascii=False, separators=(",", ":")).encode(
        "utf-8"
    )
    return base64.urlsafe_b64encode(raw).decode("ascii").rstrip("=")


def decode_metric_asset_id(asset_id: str) -> tuple[str, str] | None:
    """Decode an unpadded base64url ``[table_id, row_id]`` asset identifier."""

    stripped = asset_id.strip()
    if not stripped:
        return None
    padding = "=" * ((4 - len(stripped) % 4) % 4)
    try:
        raw = base64.urlsafe_b64decode(stripped + padding)
        parsed = json.loads(raw.decode("utf-8"))
    except Exception:
        return None
    if (
        isinstance(parsed, list)
        and len(parsed) == 2
        and isinstance(parsed[0], str)
        and isinstance(parsed[1], str)
        and parsed[0]
        and parsed[1]
    ):
        return parsed[0], parsed[1]
    return None


def canonical_manifest_json(tables: Sequence[MetricsTable]) -> tuple[str, str]:
    """Serialize ``{version: 2, tables: [...]}`` canonically (sorted keys, compact UTF-8)."""

    sorted_tables = sorted(tables, key=lambda t: t.table_id)
    manifest = MetricsManifestV2(version=2, tables=sorted_tables)
    payload = manifest.model_dump(mode="json")
    text = json.dumps(payload, ensure_ascii=False, separators=(",", ":"), sort_keys=True)
    digest = hashlib.sha256(text.encode("utf-8")).hexdigest()
    return text, digest


def _is_finite_number(value: object) -> bool:
    return (
        isinstance(value, (int, float))
        and not isinstance(value, bool)
        and math.isfinite(float(value))
    )


def _validate_cell_value(value: object) -> int | float | str:
    if isinstance(value, bool):
        raise MetricsError(
            "ERR_METRICS_CELL_INVALID",
            "实验表单元格不支持布尔值，请使用有限数字或文本。",
        )
    if isinstance(value, int):
        return value
    if isinstance(value, float):
        if not math.isfinite(value):
            raise MetricsError(
                "ERR_METRICS_CELL_INVALID",
                "实验表单元格数值必须为有限实数，拒绝 NaN 或 Infinity。",
            )
        return value
    if value is None:
        return ""
    if isinstance(value, str):
        if value.strip().lower() in _NONFINITE_STRINGS:
            raise MetricsError(
                "ERR_METRICS_CELL_INVALID",
                f"检测到非法非有限数值标记：{value!r}。",
                "请替换为有限实数或有效分类文本。",
            )
        return value
    raise MetricsError(
        "ERR_METRICS_CELL_INVALID",
        f"不支持的单元格数据类型：{type(value).__name__}。",
    )


def _parse_scalar_text(raw: str) -> int | float | str:
    stripped = raw.strip()
    if not stripped:
        return ""
    if stripped.lower() in _NONFINITE_STRINGS:
        raise MetricsError(
            "ERR_METRICS_CELL_INVALID",
            f"检测到非法非有限数值标记：{raw!r}。",
            "请替换为有限实数或有效分类文本。",
        )
    if _INT_STR_RE.fullmatch(stripped):
        digits = stripped.lstrip("+-")
        if len(digits) > 1 and digits.startswith("0"):
            return stripped
        return int(stripped)
    if _FLOAT_STR_RE.fullmatch(stripped):
        val = float(stripped)
        if not math.isfinite(val):
            raise MetricsError(
                "ERR_METRICS_CELL_INVALID",
                f"检测到超出范围或非有限的数值：{raw!r}。",
            )
        return val
    return stripped


def _normalize_column_metadata(
    raw: Mapping[str, Mapping[str, str]] | None,
) -> dict[str, tuple[str, str]]:
    if not raw:
        return {}
    if not isinstance(raw, Mapping):
        raise MetricsError(
            "ERR_METRICS_PARSE_FAILED",
            "column_metadata 必须为对象映射。",
        )
    normalized: dict[str, tuple[str, str]] = {}
    for col_key, meta in raw.items():
        if not isinstance(col_key, str) or not col_key.strip():
            raise MetricsError("ERR_METRICS_PARSE_FAILED", "column_metadata 列名不能为空。")
        if not isinstance(meta, Mapping):
            raise MetricsError(
                "ERR_METRICS_PARSE_FAILED",
                f"列 {col_key!r} 的元数据必须为对象。",
            )
        unit_raw = meta.get("unit", "")
        stat_raw = meta.get("stat_method", "")
        if unit_raw is None:
            unit_raw = ""
        if stat_raw is None:
            stat_raw = ""
        if not isinstance(unit_raw, str) or not isinstance(stat_raw, str):
            raise MetricsError(
                "ERR_METRICS_CELL_INVALID",
                f"列 {col_key!r} 的 unit 与 stat_method 必须为字符串。",
            )
        normalized[col_key.strip()] = (unit_raw.strip(), stat_raw.strip())
    return normalized


def _validate_header(raw_header: list[str]) -> list[str]:
    trimmed = [str(cell).strip() for cell in raw_header]
    while trimmed and trimmed[-1] == "":
        trimmed.pop()
    if not trimmed:
        raise MetricsError("ERR_METRICS_PARSE_FAILED", "实验表缺少有效的表头列。")
    seen: set[str] = set()
    for col in trimmed:
        if not col:
            raise MetricsError("ERR_METRICS_PARSE_FAILED", "实验表包含空白列名。")
        if col in seen:
            raise MetricsError("ERR_METRICS_PARSE_FAILED", f"实验表存在重复列名：{col!r}。")
        seen.add(col)
    return trimmed


def _parse_csv_bytes(
    content: bytes,
    table_name: str,
    col_meta: dict[str, tuple[str, str]],
) -> _ParsedTableData:
    try:
        text = content.decode("utf-8-sig")
    except UnicodeDecodeError as exc:
        raise MetricsError(
            "ERR_METRICS_PARSE_FAILED",
            "CSV 文件不是有效的 UTF-8 编码。",
            "请以 UTF-8 编码保存后重新导入。",
        ) from exc

    if not text.strip():
        raise MetricsError("ERR_METRICS_PARSE_FAILED", "导入的 CSV 文件为空。")

    rows_iter = csv.reader(io.StringIO(text, newline=""))
    non_empty_rows: list[list[str]] = []
    try:
        for raw_row in rows_iter:
            if any(cell.strip() for cell in raw_row):
                non_empty_rows.append(raw_row)
    except csv.Error as exc:
        raise MetricsError(
            "ERR_METRICS_PARSE_FAILED",
            f"CSV 解析失败：{exc}",
        ) from exc

    if len(non_empty_rows) < 2:
        raise MetricsError(
            "ERR_METRICS_PARSE_FAILED",
            "CSV 文件至少需要包含表头与一行数据。",
        )

    header = _validate_header(non_empty_rows[0])
    columns = [
        MetricsColumn(
            key=col,
            unit=col_meta.get(col, ("", ""))[0],
            stat_method=col_meta.get(col, ("", ""))[1],
        )
        for col in header
    ]

    parsed_rows: list[tuple[str | None, dict[str, int | float | str]]] = []
    for data_row in non_empty_rows[1:]:
        if len(data_row) > len(header) and any(c.strip() for c in data_row[len(header) :]):
            raise MetricsError(
                "ERR_METRICS_PARSE_FAILED",
                "CSV 数据行列数超出表头定义。",
            )
        values: dict[str, int | float | str] = {}
        for idx, col in enumerate(header):
            raw_cell = data_row[idx] if idx < len(data_row) else ""
            values[col] = _parse_scalar_text(raw_cell)
        parsed_rows.append((None, values))

    return _ParsedTableData(name=table_name, columns=columns, raw_rows=parsed_rows)


def _xml_local(tag: str) -> str:
    return tag.rsplit("}", 1)[-1]


def _col_letters_to_index(letters: str) -> int:
    idx = 0
    for ch in letters.upper():
        idx = idx * 26 + (ord(ch) - ord("A") + 1)
    return idx - 1


def _extract_xlsx_text(elem: ET.Element) -> str:
    return "".join(node.text or "" for node in elem.iter() if _xml_local(node.tag) == "t")


def _validate_xlsx_archive(zf: zipfile.ZipFile) -> None:
    infos = zf.infolist()
    if len(infos) > MAX_XLSX_ENTRIES:
        raise MetricsError(
            "ERR_METRICS_PARSE_FAILED",
            f"XLSX 压缩包条目数超出上限（>{MAX_XLSX_ENTRIES}）。",
        )
    total_size = 0
    for info in infos:
        if info.compress_type not in {zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED}:
            raise MetricsError(
                "ERR_METRICS_PARSE_FAILED",
                f"XLSX 部件 {info.filename!r} 使用不支持的压缩格式。",
            )
        if info.file_size < 0 or info.file_size > MAX_XLSX_ENTRY_UNCOMPRESSED_BYTES:
            raise MetricsError(
                "ERR_METRICS_PARSE_FAILED",
                f"XLSX 部件 {info.filename!r} 解压体积超出单文件上限。",
            )
        total_size += info.file_size
        if total_size > MAX_XLSX_TOTAL_UNCOMPRESSED_BYTES:
            raise MetricsError(
                "ERR_METRICS_PARSE_FAILED",
                "XLSX 压缩包总解压体积超出安全上限。",
            )
        if info.file_size > 64 * 1024 and (
            info.compress_size <= 0
            or (info.file_size / info.compress_size) > MAX_XLSX_COMPRESSION_RATIO
        ):
            raise MetricsError(
                "ERR_METRICS_PARSE_FAILED",
                f"XLSX 部件 {info.filename!r} 压缩比异常，已拒绝解压。",
            )


def _read_xlsx_member_bounded(
    zf: zipfile.ZipFile,
    member_name: str,
    *,
    remaining_budget: list[int],
) -> bytes:
    info = zf.getinfo(member_name)
    chunks: list[bytes] = []
    member_bytes = 0
    with zf.open(info, "r") as stream:
        while True:
            chunk = stream.read(65536)
            if not chunk:
                break
            member_bytes += len(chunk)
            remaining_budget[0] -= len(chunk)
            if member_bytes > MAX_XLSX_ENTRY_UNCOMPRESSED_BYTES or remaining_budget[0] < 0:
                raise MetricsError(
                    "ERR_METRICS_PARSE_FAILED",
                    f"XLSX 部件 {member_name!r} 实际解压体积超出安全上限。",
                )
            if member_bytes > 64 * 1024 and (
                info.compress_size <= 0
                or (member_bytes / info.compress_size) > MAX_XLSX_COMPRESSION_RATIO
            ):
                raise MetricsError(
                    "ERR_METRICS_PARSE_FAILED",
                    f"XLSX 部件 {member_name!r} 实际压缩比异常，已拒绝解压。",
                )
            chunks.append(chunk)
    return b"".join(chunks)


def _resolve_first_sheet_path(
    zf: zipfile.ZipFile,
    *,
    remaining_budget: list[int],
) -> str:
    default_sheet = "xl/worksheets/sheet1.xml"
    names = set(zf.namelist())
    if "xl/workbook.xml" not in names:
        if default_sheet in names:
            return default_sheet
        raise MetricsError("ERR_METRICS_PARSE_FAILED", "XLSX 缺少 xl/workbook.xml。")

    try:
        wb_bytes = _read_xlsx_member_bounded(
            zf, "xl/workbook.xml", remaining_budget=remaining_budget
        )
        wb_root = ET.fromstring(wb_bytes)
    except ET.ParseError as exc:
        raise MetricsError(
            "ERR_METRICS_PARSE_FAILED", f"XLSX workbook XML 解析失败：{exc}"
        ) from exc

    first_rid: str | None = None
    for elem in wb_root.iter():
        if _xml_local(elem.tag) == "sheet":
            for attr_key, attr_val in elem.attrib.items():
                if attr_key == "id" or attr_key.endswith("}id"):
                    first_rid = attr_val
                    break
            break

    rels_path = "xl/_rels/workbook.xml.rels"
    if first_rid and rels_path in names:
        try:
            rels_bytes = _read_xlsx_member_bounded(
                zf, rels_path, remaining_budget=remaining_budget
            )
            rels_root = ET.fromstring(rels_bytes)
        except ET.ParseError as exc:
            raise MetricsError(
                "ERR_METRICS_PARSE_FAILED", f"XLSX 关系文件解析失败：{exc}"
            ) from exc
        for rel in rels_root.iter():
            if _xml_local(rel.tag) == "Relationship" and rel.attrib.get("Id") == first_rid:
                target = rel.attrib.get("Target", "").strip()
                if target:
                    if target.startswith("/"):
                        candidate = target.lstrip("/")
                    else:
                        candidate = posixpath.normpath(posixpath.join("xl", target))
                    if candidate in names:
                        return candidate

    if default_sheet in names:
        return default_sheet
    sheet_candidates = sorted(
        name
        for name in names
        if name.startswith("xl/worksheets/") and name.endswith(".xml")
    )
    if sheet_candidates:
        return sheet_candidates[0]
    raise MetricsError("ERR_METRICS_PARSE_FAILED", "XLSX 未找到工作表数据。")


def _parse_xlsx_bytes(
    content: bytes,
    table_name: str,
    col_meta: dict[str, tuple[str, str]],
) -> _ParsedTableData:
    if not content:
        raise MetricsError("ERR_METRICS_PARSE_FAILED", "导入的 XLSX 文件为空。")
    try:
        with zipfile.ZipFile(io.BytesIO(content)) as zf:
            _validate_xlsx_archive(zf)
            remaining_budget = [MAX_XLSX_TOTAL_UNCOMPRESSED_BYTES]
            shared_strings: list[str] = []
            if "xl/sharedStrings.xml" in zf.namelist():
                try:
                    ss_bytes = _read_xlsx_member_bounded(
                        zf, "xl/sharedStrings.xml", remaining_budget=remaining_budget
                    )
                    ss_root = ET.fromstring(ss_bytes)
                except ET.ParseError as exc:
                    raise MetricsError(
                        "ERR_METRICS_PARSE_FAILED", f"XLSX sharedStrings 解析失败：{exc}"
                    ) from exc
                for si in ss_root:
                    if _xml_local(si.tag) == "si":
                        shared_strings.append(_extract_xlsx_text(si))

            sheet_path = _resolve_first_sheet_path(zf, remaining_budget=remaining_budget)
            try:
                sheet_bytes = _read_xlsx_member_bounded(
                    zf, sheet_path, remaining_budget=remaining_budget
                )
                sheet_root = ET.fromstring(sheet_bytes)
            except ET.ParseError as exc:
                raise MetricsError(
                    "ERR_METRICS_PARSE_FAILED", f"XLSX 工作表 XML 解析失败：{exc}"
                ) from exc
    except zipfile.BadZipFile as exc:
        raise MetricsError("ERR_METRICS_PARSE_FAILED", "无效的 XLSX 压缩包格式。") from exc
    except KeyError as exc:
        raise MetricsError("ERR_METRICS_PARSE_FAILED", f"XLSX 缺少必要部件：{exc}") from exc
    except (zlib.error, EOFError, RuntimeError) as exc:
        raise MetricsError("ERR_METRICS_PARSE_FAILED", f"XLSX 解压失败：{exc}") from exc

    raw_table_rows: list[list[int | float | str]] = []
    for elem in sheet_root.iter():
        if _xml_local(elem.tag) != "row":
            continue
        row_cells: dict[int, int | float | str] = {}
        next_col = 0
        for cell in elem:
            if _xml_local(cell.tag) != "c":
                continue
            ref = cell.attrib.get("r", "")
            col_match = re.match(r"([A-Za-z]+)", ref)
            col_idx = _col_letters_to_index(col_match.group(1)) if col_match else next_col
            next_col = col_idx + 1

            cell_type = cell.attrib.get("t", "")
            v_text: str | None = None
            is_elem: ET.Element | None = None
            for child in cell:
                local = _xml_local(child.tag)
                if local == "v":
                    v_text = child.text or ""
                elif local == "is":
                    is_elem = child

            if cell_type == "s":
                if v_text is None or not v_text.strip():
                    val: int | float | str = ""
                else:
                    try:
                        ss_idx = int(v_text.strip())
                        ss_val = shared_strings[ss_idx]
                    except (ValueError, IndexError) as exc:
                        raise MetricsError(
                            "ERR_METRICS_PARSE_FAILED",
                            f"XLSX sharedStrings 索引无效：{v_text!r}。",
                        ) from exc
                    if ss_val.strip().lower() in _NONFINITE_STRINGS:
                        raise MetricsError(
                            "ERR_METRICS_CELL_INVALID",
                            f"检测到非法非有限数值标记：{ss_val!r}。",
                        )
                    val = ss_val.strip() if ss_val.strip() else ""
            elif cell_type == "inlineStr":
                inline_text = _extract_xlsx_text(is_elem) if is_elem is not None else ""
                if inline_text.strip().lower() in _NONFINITE_STRINGS:
                    raise MetricsError(
                        "ERR_METRICS_CELL_INVALID",
                        f"检测到非法非有限数值标记：{inline_text!r}。",
                    )
                val = inline_text.strip() if inline_text.strip() else ""
            elif cell_type == "b":
                raise MetricsError(
                    "ERR_METRICS_CELL_INVALID",
                    "实验表单元格不支持布尔值，请使用有限数字或文本。",
                )
            elif cell_type in {"str", "e"}:
                raw_str = (v_text or "").strip()
                if raw_str.lower() in _NONFINITE_STRINGS:
                    raise MetricsError(
                        "ERR_METRICS_CELL_INVALID",
                        f"检测到非法非有限数值标记：{raw_str!r}。",
                    )
                val = raw_str
            else:
                # Numeric cell (t="n" or omitted)
                if v_text is None or not v_text.strip():
                    val = ""
                else:
                    val = _parse_scalar_text(v_text)
                    if isinstance(val, str):
                        raise MetricsError(
                            "ERR_METRICS_CELL_INVALID",
                            f"XLSX 数值单元格内容非法：{v_text!r}。",
                        )
            row_cells[col_idx] = val

        if not row_cells:
            continue
        max_idx = max(row_cells)
        dense = [row_cells.get(i, "") for i in range(max_idx + 1)]
        if any(c != "" for c in dense):
            raw_table_rows.append(dense)

    if len(raw_table_rows) < 2:
        raise MetricsError(
            "ERR_METRICS_PARSE_FAILED",
            "XLSX 工作表至少需要包含表头与一行数据。",
        )

    raw_header = [str(cell) if cell != "" else "" for cell in raw_table_rows[0]]
    header = _validate_header(raw_header)
    columns = [
        MetricsColumn(
            key=col,
            unit=col_meta.get(col, ("", ""))[0],
            stat_method=col_meta.get(col, ("", ""))[1],
        )
        for col in header
    ]

    parsed_rows: list[tuple[str | None, dict[str, int | float | str]]] = []
    for data_row in raw_table_rows[1:]:
        if len(data_row) > len(header) and any(c != "" for c in data_row[len(header) :]):
            raise MetricsError(
                "ERR_METRICS_PARSE_FAILED",
                "XLSX 数据行列数超出表头定义。",
            )
        values: dict[str, int | float | str] = {}
        for idx, col in enumerate(header):
            values[col] = data_row[idx] if idx < len(data_row) else ""
        parsed_rows.append((None, values))

    return _ParsedTableData(name=table_name, columns=columns, raw_rows=parsed_rows)


def _reject_nonfinite_json(token: str) -> Any:
    raise MetricsError(
        "ERR_METRICS_CELL_INVALID",
        f"JSON 实验表包含非有限数值标记：{token!r}。",
        "仅允许有限实数或字符串分类值。",
    )


def _parse_json_bytes(
    content: bytes,
    table_name: str,
    col_meta: dict[str, tuple[str, str]],
) -> _ParsedTableData:
    try:
        text = content.decode("utf-8-sig")
    except UnicodeDecodeError as exc:
        raise MetricsError(
            "ERR_METRICS_PARSE_FAILED",
            "JSON 文件不是有效的 UTF-8 编码。",
        ) from exc

    if not text.strip():
        raise MetricsError("ERR_METRICS_PARSE_FAILED", "导入的 JSON 文件为空。")

    try:
        raw = json.loads(text, parse_constant=_reject_nonfinite_json)
    except json.JSONDecodeError as exc:
        raise MetricsError(
            "ERR_METRICS_PARSE_FAILED",
            f"JSON 解析失败（第 {exc.lineno} 行第 {exc.colno} 列）：{exc.msg}",
        ) from exc

    resolved_name = table_name
    explicit_columns: list[MetricsColumn] = []
    raw_rows_list: list[Any]

    if isinstance(raw, list):
        raw_rows_list = raw
    elif isinstance(raw, dict):
        if isinstance(raw.get("name"), str) and raw["name"].strip():
            resolved_name = raw["name"].strip()
        if "columns" in raw:
            cols_raw = raw["columns"]
            if not isinstance(cols_raw, list) or not cols_raw:
                raise MetricsError("ERR_METRICS_PARSE_FAILED", "JSON columns 字段格式非法。")
            for col_item in cols_raw:
                if isinstance(col_item, str):
                    col_key = col_item.strip()
                    if not col_key:
                        raise MetricsError("ERR_METRICS_PARSE_FAILED", "JSON 列名不能为空。")
                    u, sm = col_meta.get(col_key, ("", ""))
                elif isinstance(col_item, dict) and isinstance(col_item.get("key"), str):
                    col_key = col_item["key"].strip()
                    if not col_key:
                        raise MetricsError("ERR_METRICS_PARSE_FAILED", "JSON 列名不能为空。")
                    raw_u = col_item.get("unit")
                    raw_sm = col_item.get("stat_method")
                    if (raw_u is not None and not isinstance(raw_u, str)) or (
                        raw_sm is not None and not isinstance(raw_sm, str)
                    ):
                        raise MetricsError(
                            "ERR_METRICS_PARSE_FAILED",
                            "JSON column unit/stat_method 必须为字符串。",
                        )
                    u_default = (raw_u or "").strip()
                    sm_default = (raw_sm or "").strip()
                    u, sm = col_meta.get(col_key, (u_default, sm_default))
                else:
                    raise MetricsError("ERR_METRICS_PARSE_FAILED", "JSON column 定义无效。")
                try:
                    explicit_columns.append(MetricsColumn(key=col_key, unit=u, stat_method=sm))
                except ValidationError as exc:
                    raise MetricsError(
                        "ERR_METRICS_PARSE_FAILED",
                        f"JSON 列定义无效：{exc}",
                    ) from exc
        rows_field = raw.get("rows")
        if not isinstance(rows_field, list):
            raise MetricsError("ERR_METRICS_PARSE_FAILED", "JSON 对象必须包含 rows 数组。")
        raw_rows_list = rows_field
    else:
        raise MetricsError("ERR_METRICS_PARSE_FAILED", "JSON 实验表顶层必须为数组或对象。")

    if not raw_rows_list:
        raise MetricsError("ERR_METRICS_PARSE_FAILED", "JSON 实验表不包含任何数据行。")

    inferred_col_keys: list[str] = [c.key for c in explicit_columns]
    seen_cols: set[str] = set(inferred_col_keys)
    parsed_rows: list[tuple[str | None, dict[str, int | float | str]]] = []

    for item in raw_rows_list:
        if not isinstance(item, dict):
            raise MetricsError("ERR_METRICS_PARSE_FAILED", "JSON 每行记录必须为对象。")
        explicit_row_id: str | None = None
        if isinstance(item.get("values"), dict) and set(item.keys()) <= {"row_id", "values"}:
            row_id_val = item.get("row_id")
            if row_id_val is not None:
                if not isinstance(row_id_val, str) or not row_id_val.strip():
                    raise MetricsError("ERR_METRICS_PARSE_FAILED", "JSON row_id 必须为非空字符串。")
                explicit_row_id = row_id_val.strip()
            cell_dict = item["values"]
        else:
            cell_dict = item

        cleaned_values: dict[str, int | float | str] = {}
        for k, v in cell_dict.items():
            if not isinstance(k, str) or not k.strip():
                raise MetricsError("ERR_METRICS_PARSE_FAILED", "JSON 列名必须为非空字符串。")
            col_key = k.strip()
            if col_key not in seen_cols:
                if explicit_columns:
                    raise MetricsError(
                        "ERR_METRICS_PARSE_FAILED",
                        f"JSON 数据行包含未声明的列：{col_key!r}。",
                    )
                seen_cols.add(col_key)
                inferred_col_keys.append(col_key)
            cleaned_values[col_key] = _validate_cell_value(v)
        parsed_rows.append((explicit_row_id, cleaned_values))

    header = _validate_header(inferred_col_keys)
    if explicit_columns:
        columns = explicit_columns
    else:
        columns = [
            MetricsColumn(
                key=col,
                unit=col_meta.get(col, ("", ""))[0],
                stat_method=col_meta.get(col, ("", ""))[1],
            )
            for col in header
        ]

    # Ensure every row has keys in column order (defaulting omitted columns to "")
    normalized_rows: list[tuple[str | None, dict[str, int | float | str]]] = []
    for row_id_opt, values in parsed_rows:
        ordered_values = {col: values.get(col, "") for col in header}
        normalized_rows.append((row_id_opt, ordered_values))

    return _ParsedTableData(name=resolved_name, columns=columns, raw_rows=normalized_rows)


def _slugify_table_id(filename: str) -> str:
    stem = Path(filename).stem.lower()
    slug = re.sub(r"[^a-z0-9_-]+", "_", stem).strip("_-")
    if slug:
        return slug[:64]
    digest = hashlib.sha256(filename.encode("utf-8")).hexdigest()[:8]
    return f"tbl_{digest}"


def _resolve_table_id(
    conn: sqlite3.Connection,
    filename: str,
    explicit_table_id: str | None,
) -> tuple[str, MetricsTable | None]:
    if explicit_table_id is not None and explicit_table_id.strip():
        tid = explicit_table_id.strip()
        if "/" in tid or "\\" in tid or ".." in tid or any(ord(c) < 32 for c in tid):
            raise MetricsError(
                "ERR_METRICS_PARSE_FAILED",
                f"非法的 table_id：{explicit_table_id!r}。",
            )
        existing = _load_table_row(conn, tid)
        return tid, existing

    basename = Path(filename).name
    row = conn.execute(
        "SELECT table_id FROM metrics_tables WHERE source_filename = ? ORDER BY created_at LIMIT 1",
        (basename,),
    ).fetchone()
    if row is not None:
        tid = str(row["table_id"])
        return tid, _load_table_row(conn, tid)

    slug = _slugify_table_id(basename)
    existing_slug = _load_table_row(conn, slug)
    if existing_slug is None:
        return slug, None
    if existing_slug.source_filename in {None, basename}:
        return slug, existing_slug

    # Disambiguate when a different source_filename collides on the slug
    suffix = hashlib.sha256(basename.encode("utf-8")).hexdigest()[:6]
    candidate = f"{slug}_{suffix}"
    return candidate, _load_table_row(conn, candidate)


def _assign_row_ids(
    parsed: _ParsedTableData,
    *,
    primary_key_column: str | None,
    existing_table: MetricsTable | None,
) -> list[MetricsRow]:
    col_keys = [col.key for col in parsed.columns]

    # 1. Explicit primary_key_column
    if primary_key_column is not None and primary_key_column.strip():
        pk_col = primary_key_column.strip()
        if pk_col not in col_keys:
            raise MetricsError(
                "ERR_METRICS_PARSE_FAILED",
                f"指定的主键列 {pk_col!r} 不存在于导入表中。",
            )
        seen_ids: set[str] = set()
        rows: list[MetricsRow] = []
        for _, values in parsed.raw_rows:
            raw_pk = values.get(pk_col, "")
            pk_str = str(raw_pk).strip() if not isinstance(raw_pk, float) else str(raw_pk)
            if not pk_str:
                raise MetricsError(
                    "ERR_METRICS_PARSE_FAILED",
                    f"主键列 {pk_col!r} 存在空值。",
                )
            if pk_str in seen_ids:
                raise MetricsError(
                    "ERR_METRICS_PARSE_FAILED",
                    f"主键列 {pk_col!r} 存在重复值 {pk_str!r}，无法保证唯一行标识。",
                )
            seen_ids.add(pk_str)
            rows.append(MetricsRow(row_id=pk_str, values=values))
        return rows

    # 2. Explicit row_id in JSON objects or a "row_id" column in CSV/XLSX/JSON
    if all(rid is not None for rid, _ in parsed.raw_rows):
        seen_ids = set()
        rows = []
        for rid, values in parsed.raw_rows:
            assert rid is not None
            if rid in seen_ids:
                raise MetricsError(
                    "ERR_METRICS_PARSE_FAILED",
                    f"导入数据存在重复的 row_id：{rid!r}。",
                )
            seen_ids.add(rid)
            rows.append(MetricsRow(row_id=rid, values=values))
        return rows

    if "row_id" in col_keys:
        seen_ids = set()
        rows = []
        for _, values in parsed.raw_rows:
            rid_val = values.get("row_id", "")
            rid_str = str(rid_val).strip()
            if not rid_str:
                raise MetricsError("ERR_METRICS_PARSE_FAILED", "row_id 列存在空值。")
            if rid_str in seen_ids:
                raise MetricsError(
                    "ERR_METRICS_PARSE_FAILED",
                    f"row_id 列存在重复值：{rid_str!r}。",
                )
            seen_ids.add(rid_str)
            rows.append(MetricsRow(row_id=rid_str, values=values))
        return rows

    # 3. Initial import without primary key -> assign immutable UUIDs
    if existing_table is None or not existing_table.rows:
        return [
            MetricsRow(row_id=uuid4().hex, values=values)
            for _, values in parsed.raw_rows
        ]

    # 4. Re-import without explicit row_id / primary_key_column: require unique mapping
    old_rows = existing_table.rows
    old_col_keys = {c.key for c in existing_table.columns}
    shared_cols = [c for c in col_keys if c in old_col_keys]

    candidate_mappings: list[dict[int, str]] = []
    for col in shared_cols:
        # Must be a string-key column in old & new (not pure numeric measurements)
        old_vals: list[str] = []
        old_valid = True
        for r in old_rows:
            v = r.values.get(col, "")
            if not isinstance(v, str) or not v.strip():
                old_valid = False
                break
            old_vals.append(v.strip())
        if not old_valid or len(set(old_vals)) != len(old_vals):
            continue

        new_vals: list[str] = []
        new_valid = True
        for _, values in parsed.raw_rows:
            v = values.get(col, "")
            if not isinstance(v, str) or not v.strip():
                new_valid = False
                break
            new_vals.append(v.strip())
        if not new_valid or len(set(new_vals)) != len(new_vals):
            continue

        old_lookup = {val: old_rows[i].row_id for i, val in enumerate(old_vals)}
        if not any(nv in old_lookup for nv in new_vals):
            continue

        mapping: dict[int, str] = {}
        for idx, nv in enumerate(new_vals):
            if nv in old_lookup:
                mapping[idx] = old_lookup[nv]
        candidate_mappings.append(mapping)

    if not candidate_mappings:
        raise MetricsError(
            "ERR_METRICS_PARSE_FAILED",
            "重新导入时无法唯一匹配已有行，请携带 row_id 列或指定 primary_key_column。",
            "已保留原有实验数据表不变。",
        )

    # Ensure all candidate unique-key columns agree on every mapped row
    merged_mapping: dict[int, str] = {}
    for idx in range(len(parsed.raw_rows)):
        matched_ids = {m[idx] for m in candidate_mappings if idx in m}
        if len(matched_ids) > 1:
            raise MetricsError(
                "ERR_METRICS_PARSE_FAILED",
                "重新导入存在行映射歧义（多个候选键列指向不同旧行），已拒绝覆盖并保留旧表。",
                "请明确指定 primary_key_column 或在文件中保留 row_id 列。",
            )
        if len(matched_ids) == 1:
            merged_mapping[idx] = next(iter(matched_ids))

    if len(set(merged_mapping.values())) != len(merged_mapping):
        raise MetricsError(
            "ERR_METRICS_PARSE_FAILED",
            "重新导入出现多行映射到同一旧 row_id 的冲突，已保留旧表。",
        )

    return [
        MetricsRow(
            row_id=merged_mapping.get(idx) or uuid4().hex,
            values=values,
        )
        for idx, (_, values) in enumerate(parsed.raw_rows)
    ]


def _row_to_metrics_table(row: sqlite3.Row) -> MetricsTable:
    columns_raw = json.loads(str(row["columns_json"]))
    rows_raw = json.loads(str(row["rows_json"]))
    return MetricsTable(
        table_id=str(row["table_id"]),
        name=str(row["name"]),
        source_filename=str(row["source_filename"]) if row["source_filename"] is not None else None,
        columns=[MetricsColumn.model_validate(item) for item in columns_raw],
        rows=[MetricsRow.model_validate(item) for item in rows_raw],
        created_at=str(row["created_at"]) if row["created_at"] else None,
        updated_at=str(row["updated_at"]) if row["updated_at"] else None,
    )


def _load_table_row(conn: sqlite3.Connection, table_id: str) -> MetricsTable | None:
    row = conn.execute(
        "SELECT * FROM metrics_tables WHERE table_id = ?",
        (table_id,),
    ).fetchone()
    if row is None:
        return None
    return _row_to_metrics_table(row)


def _load_all_tables(conn: sqlite3.Connection) -> list[MetricsTable]:
    rows = conn.execute("SELECT * FROM metrics_tables ORDER BY table_id ASC").fetchall()
    return [_row_to_metrics_table(r) for r in rows]


def _read_manifest_state_row(conn: sqlite3.Connection) -> sqlite3.Row | None:
    has_tbl = conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'metrics_manifest_state'"
    ).fetchone()
    if has_tbl is None:
        return None
    row = conn.execute(
        "SELECT id, manifest_json, manifest_sha256, revision, pending_publish, updated_at "
        "FROM metrics_manifest_state WHERE id = 1"
    ).fetchone()
    return row if isinstance(row, sqlite3.Row) else None


def _write_manifest_file_atomic(
    target_path: Path, payload_bytes: bytes, expected_sha256: str
) -> None:
    target_path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = target_path.with_name(f".{target_path.name}.{os.getpid()}.{uuid4().hex[:8]}.tmp")
    try:
        with tmp_path.open("wb") as handle:
            handle.write(payload_bytes)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp_path, target_path)
        disk_bytes = target_path.read_bytes()
        disk_sha = hashlib.sha256(disk_bytes).hexdigest()
        if disk_sha != expected_sha256:
            raise OSError(
                f"Disk manifest sha256 mismatch after replace: {disk_sha} != {expected_sha256}"
            )
    finally:
        tmp_path.unlink(missing_ok=True)


def _publish_projection_step_b(
    root: Path,
    *,
    before_step_b_hook: Callable[[], None] | None = None,
) -> tuple[str | None, bool]:
    """Step B: read latest committed SQLite manifest under a new BEGIN IMMEDIATE and publish."""

    if before_step_b_hook is not None:
        before_step_b_hook()

    db_file = database_path(root)
    if not db_file.is_file():
        return None, False

    with _metrics_write_lock(root), closing(
        connect_database(db_file, load_vector=False, must_exist=True)
    ) as conn:
        conn.execute("BEGIN IMMEDIATE")
        try:
            state_row = _read_manifest_state_row(conn)
            if state_row is None:
                conn.execute("COMMIT")
                return None, False
            revision = int(state_row["revision"])
            manifest_json = str(state_row["manifest_json"])
            manifest_sha256 = str(state_row["manifest_sha256"])
            payload_bytes = manifest_json.encode("utf-8")

            try:
                _write_manifest_file_atomic(
                    root / METRICS_MANIFEST_REL,
                    payload_bytes,
                    manifest_sha256,
                )
            except OSError:
                _logger.exception("Step B metrics projection write failed for %s", root)
                conn.execute(
                    "UPDATE metrics_manifest_state SET pending_publish = 1 "
                    "WHERE id = 1 AND revision = ?",
                    (revision,),
                )
                conn.execute("COMMIT")
                return manifest_sha256, True

            conn.execute(
                "UPDATE metrics_manifest_state SET pending_publish = 0 "
                "WHERE id = 1 AND revision = ?",
                (revision,),
            )
            conn.execute("COMMIT")
            return manifest_sha256, False
        except BaseException:
            if conn.in_transaction:
                conn.execute("ROLLBACK")
            raise


def recover_metrics_projection(workspace: str | Path | None) -> bool:
    """Self-heal ``.paperflow/results_manifest.json`` from committed SQLite truth when needed.

    Returns ``True`` if a stale/missing/pending disk projection was repaired and
    committed; ``False`` if no v2 metrics state exists, disk already matches, or
    disk projection failed I/O (keeping ``pending_publish=1``).
    """

    root = resolve_workspace(workspace)
    db_file = database_path(root)
    if not db_file.is_file():
        return False

    with _metrics_write_lock(root):
        with closing(connect_database(db_file, load_vector=False, must_exist=True)) as conn:
            state_row = _read_manifest_state_row(conn)
            if state_row is None:
                return False
            pending = int(state_row["pending_publish"]) == 1
            sqlite_sha = str(state_row["manifest_sha256"])

        disk_path = root / METRICS_MANIFEST_REL
        needs_heal = pending or not disk_path.is_file()
        if not needs_heal:
            try:
                disk_sha = hashlib.sha256(disk_path.read_bytes()).hexdigest()
                if disk_sha != sqlite_sha:
                    needs_heal = True
            except OSError:
                needs_heal = True

        if not needs_heal:
            return False

        _, still_pending = _publish_projection_step_b(root)
        return not still_pending


def _parse_doc_blocks(
    file_path: str,
    content: str,
    sections: list[DocumentSection],
) -> list[_DocumentBlock]:
    lines = normalize_lf(content).split("\n")
    in_fence = False
    fence_marker = ""
    current_sec = next((sec.section_id for sec in sections if sec.file_path == file_path), None)
    blocks: list[_DocumentBlock] = []
    para_lines: list[str] = []
    sec_block_idx: dict[str, int] = {}

    def flush_para() -> None:
        if not para_lines:
            return
        text = "\n".join(para_lines).strip()
        para_lines.clear()
        if not text:
            return
        sec_key = current_sec or "root"
        idx = sec_block_idx.get(sec_key, 0)
        sec_block_idx[sec_key] = idx + 1
        blocks.append(
            _DocumentBlock(
                block_id=f"{file_path}:{sec_key}:b{idx}",
                section_id=current_sec,
                text=text,
            )
        )

    for line_no, raw_line in enumerate(lines, start=1):
        fence_match = _FENCE_RE.match(raw_line)
        if fence_match:
            marker = fence_match.group(1)
            if not in_fence:
                flush_para()
                in_fence = True
                fence_marker = marker
            elif marker == fence_marker:
                in_fence = False
                fence_marker = ""
            continue
        if in_fence:
            continue

        anchor = _ANCHOR_LINE_RE.match(raw_line)
        if anchor:
            flush_para()
            current_sec = anchor.group(1)
            continue

        heading = _HEADING_RE.match(raw_line)
        if heading:
            flush_para()
            for sec in sections:
                if sec.file_path == file_path and sec.start_line <= line_no <= sec.end_line:
                    current_sec = sec.section_id
                    break
            continue

        if not raw_line.strip():
            flush_para()
            continue

        para_lines.append(raw_line)

    flush_para()
    return blocks


def _split_claim_texts(block_text: str) -> list[str]:
    prose = _CITE_GROUP_RE.sub(lambda m: " " * len(m[0]), block_text)
    boundaries = list(_SENTENCE_SPLIT_RE.finditer(prose))
    starts = [0, *(m.end() for m in boundaries)]
    ends = [*(m.start() for m in boundaries), len(block_text)]
    claims: list[str] = []
    for s, e in zip(starts, ends, strict=True):
        seg = block_text[s:e].strip()
        if seg:
            claims.append(seg)
    return claims or ([block_text.strip()] if block_text.strip() else [])


def _metric_key_regex(metric_key: str) -> re.Pattern[str]:
    parts = [re.escape(part) for part in re.split(r"[_\s-]+", metric_key) if part]
    pattern = r"[_\s-]+".join(parts) if parts else re.escape(metric_key)
    return re.compile(rf"(?<![A-Za-z0-9_]){pattern}(?![A-Za-z0-9_])", re.IGNORECASE)


def _row_matches_text(row: MetricsRow, table_id: str, text: str) -> bool:
    asset_id = encode_metric_asset_id(table_id, row.row_id)
    if asset_id in text:
        return True
    edge = r"[A-Za-z0-9_+/\u2010-\u2015\u2212-]"
    id_pat = rf"(?<!{edge})(?<!\w\.){re.escape(row.row_id)}(?!{edge}|\.[A-Za-z0-9_])"
    if re.search(id_pat, text, re.IGNORECASE):
        return True
    for val in row.values.values():
        if isinstance(val, str):
            label = val.strip()
            lbl_pat = rf"(?<!{edge})(?<!\w\.){re.escape(label)}(?!{edge}|\.[A-Za-z0-9_])"
            if len(label) >= 2 and re.search(lbl_pat, text, re.IGNORECASE):
                return True
    return False


def compute_affected_references(
    workspace: str | Path | None,
    table: MetricsTable,
) -> list[AffectedReference]:
    """Scan ``manuscript/`` blocks for metric claims referencing ``table``."""

    root = resolve_workspace(workspace)
    try:
        doc_state = load_document(root)
    except DocumentError:
        return []
    if doc_state.read_only:
        return []

    numeric_cols = [
        col.key
        for col in table.columns
        if any(_is_finite_number(r.values.get(col.key)) for r in table.rows)
    ]
    if not numeric_cols or not table.rows:
        return []

    col_regexes = {col_key: _metric_key_regex(col_key) for col_key in numeric_cols}
    affected: list[AffectedReference] = []
    seen: set[tuple[str, str, str, str, str]] = set()

    for rel in doc_state.files:
        content = doc_state.file_contents[rel]
        blocks = _parse_doc_blocks(rel, content, doc_state.sections)
        for block in blocks:
            claims = _split_claim_texts(block.text)
            for claim_text in claims:
                cleaned = _CITE_KEY_RE.sub(" ", _CITE_GROUP_RE.sub(" ", claim_text))
                has_number = _NUMBER_TOKEN_RE.search(cleaned) is not None
                matched_rows_in_claim = [
                    r for r in table.rows if _row_matches_text(r, table.table_id, claim_text)
                ]
                matched_rows_in_block = (
                    matched_rows_in_claim
                    if matched_rows_in_claim
                    else [r for r in table.rows if _row_matches_text(r, table.table_id, block.text)]
                )
                for col_key in numeric_cols:
                    explicit_asset = False
                    for r in table.rows:
                        aid = encode_metric_asset_id(table.table_id, r.row_id)
                        if aid in claim_text and col_regexes[col_key].search(cleaned):
                            explicit_asset = True
                            key = (rel, block.block_id, table.table_id, r.row_id, col_key)
                            if key not in seen:
                                seen.add(key)
                                affected.append(
                                    AffectedReference(
                                        file_path=rel,
                                        block_id=block.block_id,
                                        table_id=table.table_id,
                                        row_id=r.row_id,
                                        metric_key=col_key,
                                        doc_sha256=doc_state.doc_sha256,
                                    )
                                )
                    if explicit_asset:
                        continue

                    if not has_number or col_regexes[col_key].search(cleaned) is None:
                        continue

                    candidate_rows = [
                        r
                        for r in (matched_rows_in_block or table.rows)
                        if _is_finite_number(r.values.get(col_key))
                    ]
                    for r in candidate_rows:
                        key = (rel, block.block_id, table.table_id, r.row_id, col_key)
                        if key not in seen:
                            seen.add(key)
                            affected.append(
                                AffectedReference(
                                    file_path=rel,
                                    block_id=block.block_id,
                                    table_id=table.table_id,
                                    row_id=r.row_id,
                                    metric_key=col_key,
                                    doc_sha256=doc_state.doc_sha256,
                                )
                            )
    return affected


def find_affected_references(
    workspace: str | Path | None,
    table_id: str,
) -> list[AffectedReference]:
    """Return manuscript ``AffectedReference`` entries for ``table_id`` (or ``[]`` if absent)."""

    root = resolve_workspace(workspace)
    db_file = database_path(root)
    if not db_file.is_file():
        return []
    with closing(connect_database(db_file, load_vector=False, must_exist=True)) as conn:
        has_tbl = conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'metrics_tables'"
        ).fetchone()
        if has_tbl is None:
            return []
        table = _load_table_row(conn, table_id)
        if table is None:
            return []
    return compute_affected_references(root, table)


def _projection_pending_flag(root: Path, conn: sqlite3.Connection) -> bool:
    row = _read_manifest_state_row(conn)
    if row is None:
        return False
    if int(row["pending_publish"]) == 1:
        return True
    disk_path = root / METRICS_MANIFEST_REL
    if not disk_path.is_file():
        return True
    try:
        disk_sha = hashlib.sha256(disk_path.read_bytes()).hexdigest()
    except OSError:
        return True
    return disk_sha != str(row["manifest_sha256"])


def list_metrics_tables(
    workspace: str | Path | None,
) -> tuple[list[MetricsTableSummary], str | None]:
    """Self-heal projection if pending and return table summaries + current ``manifest_sha256``."""

    root = resolve_workspace(workspace)
    db_file = database_path(root)
    if not db_file.is_file():
        return [], None

    recover_metrics_projection(root)

    with closing(connect_database(db_file, load_vector=False, must_exist=True)) as conn:
        has_tbl = conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'metrics_tables'"
        ).fetchone()
        if has_tbl is None:
            return [], None

        rows = conn.execute(
            "SELECT * FROM metrics_tables ORDER BY table_id ASC"
        ).fetchall()
        summaries: list[MetricsTableSummary] = []
        for row in rows:
            tbl = _row_to_metrics_table(row)
            ready = compute_table_readiness(tbl)
            summaries.append(
                MetricsTableSummary(
                    table_id=tbl.table_id,
                    name=tbl.name,
                    row_count=len(tbl.rows),
                    source_filename=tbl.source_filename,
                    updated_at=tbl.updated_at,
                    readiness_status=ready.status,
                    verifiable_metric_columns=ready.verifiable_metric_columns,
                    total_metric_columns=ready.total_metric_columns,
                    verifiable_cells=ready.verifiable_cells,
                    total_metric_cells=ready.total_metric_cells,
                )
            )
        state_row = _read_manifest_state_row(conn)
        manifest_sha = str(state_row["manifest_sha256"]) if state_row is not None else None
        return summaries, manifest_sha


def get_metrics_table(
    workspace: str | Path | None,
    table_id: str,
) -> MetricsTableResult:
    """Self-heal projection if pending and return a full table with affected references."""

    root = resolve_workspace(workspace)
    db_file = database_path(root)
    if not db_file.is_file():
        raise MetricsError(
            "ERR_METRICS_TABLE_NOT_FOUND",
            f"未找到实验数据表：{table_id}",
        )

    recover_metrics_projection(root)

    with closing(connect_database(db_file, load_vector=False, must_exist=True)) as conn:
        has_tbl = conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'metrics_tables'"
        ).fetchone()
        if has_tbl is None:
            raise MetricsError(
                "ERR_METRICS_TABLE_NOT_FOUND",
                f"未找到实验数据表：{table_id}",
            )
        table = _load_table_row(conn, table_id)
        if table is None:
            raise MetricsError(
                "ERR_METRICS_TABLE_NOT_FOUND",
                f"未找到实验数据表：{table_id}",
            )
        state_row = _read_manifest_state_row(conn)
        if state_row is None:
            _, manifest_sha = canonical_manifest_json(_load_all_tables(conn))
            pending = True
        else:
            manifest_sha = str(state_row["manifest_sha256"])
            pending = _projection_pending_flag(root, conn)

    affected = compute_affected_references(root, table)
    return MetricsTableResult(
        table=table,
        manifest_sha256=manifest_sha,
        projection_pending=pending,
        affected_references=affected,
        readiness=compute_table_readiness(table),
    )


def _emit_metrics_sse(
    event_bus: WorkspaceEventBus | None,
    *,
    table_id: str,
    manifest_sha256: str,
    affected_references: list[AffectedReference],
) -> None:
    if event_bus is None:
        return
    with event_bus.barrier():
        if affected_references:
            event_bus.publish(
                "metrics.drift_detected",
                {
                    "table_id": table_id,
                    "manifest_sha256": manifest_sha256,
                    "affected_count": len(affected_references),
                },
                task_id=None,
            )
        event_bus.publish_invalidated(
            [
                "/api/metrics/tables",
                f"/api/metrics/tables/{table_id}",
                "/api/audit/annotations",
            ]
        )


def import_metrics_file(
    workspace: str | Path | None,
    *,
    filename: str,
    content: bytes,
    table_id: str | None = None,
    primary_key_column: str | None = None,
    expected_manifest_sha256: str | None = None,
    column_metadata: Mapping[str, Mapping[str, str]] | None = None,
    event_bus: WorkspaceEventBus | None = None,
    before_step_b_hook: Callable[[], None] | None = None,
) -> MetricsTableResult:
    """Parse, validate, commit (Step A), and materialize (Step B) a CSV/XLSX/JSON metrics table."""

    if len(content) > MAX_METRICS_FILE_BYTES:
        raise MetricsError(
            "ERR_METRICS_FILE_TOO_LARGE",
            f"导入文件超过 20MB 上限（{len(content)} 字节）。",
            "请精简表格数据后重试。",
        )

    clean_name = Path(filename or "").name
    ext = Path(clean_name).suffix.lower()
    if not clean_name or ext not in ALLOWED_METRICS_EXTENSIONS:
        raise MetricsError(
            "ERR_METRICS_PARSE_FAILED",
            f"仅支持 .csv、.xlsx、.json 格式的实验数据表（收到 {filename!r}）。",
        )

    col_meta = _normalize_column_metadata(column_metadata)
    default_name = Path(clean_name).stem or "metrics_table"
    if ext == ".csv":
        parsed = _parse_csv_bytes(content, default_name, col_meta)
    elif ext == ".xlsx":
        parsed = _parse_xlsx_bytes(content, default_name, col_meta)
    else:
        parsed = _parse_json_bytes(content, default_name, col_meta)

    root = resolve_workspace(workspace)
    ensure_v2_m4_schema(root)
    db_file = database_path(root)

    expected_sha = expected_manifest_sha256.strip() if expected_manifest_sha256 else None

    with (
        _metrics_write_lock(root),
        closing(connect_database(db_file, load_vector=False, must_exist=True)) as conn,
    ):
        conn.execute("BEGIN IMMEDIATE")
        try:
            state_row = _read_manifest_state_row(conn)
            current_sha = str(state_row["manifest_sha256"]) if state_row is not None else None
            current_rev = int(state_row["revision"]) if state_row is not None else None

            if expected_sha is not None and expected_sha != current_sha:
                conn.execute("ROLLBACK")
                raise MetricsError(
                    "ERR_METRICS_VERSION_CONFLICT",
                    "实验数据表已被其他操作更新，当前版本已过期。",
                    "请刷新实验数据表后重新导入。",
                    details={"current_manifest_sha256": current_sha},
                )

            resolved_tid, existing_table = _resolve_table_id(conn, clean_name, table_id)
            rows = _assign_row_ids(
                parsed,
                primary_key_column=primary_key_column,
                existing_table=existing_table,
            )
            now = _now_iso()
            created_at = (
                existing_table.created_at
                if existing_table is not None and existing_table.created_at
                else now
            )
            table = MetricsTable(
                table_id=resolved_tid,
                name=parsed.name if existing_table is None else existing_table.name,
                source_filename=clean_name,
                columns=parsed.columns,
                rows=rows,
                created_at=created_at,
                updated_at=now,
            )

            cols_json = json.dumps(
                [c.model_dump(mode="json") for c in table.columns],
                ensure_ascii=False,
                separators=(",", ":"),
                sort_keys=True,
            )
            rows_json = json.dumps(
                [r.model_dump(mode="json") for r in table.rows],
                ensure_ascii=False,
                separators=(",", ":"),
                sort_keys=True,
            )
            conn.execute(
                """
                INSERT INTO metrics_tables(
                    table_id, name, source_filename, columns_json, rows_json,
                    created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(table_id) DO UPDATE SET
                    name = excluded.name,
                    source_filename = excluded.source_filename,
                    columns_json = excluded.columns_json,
                    rows_json = excluded.rows_json,
                    updated_at = excluded.updated_at
                """,
                (
                    table.table_id,
                    table.name,
                    table.source_filename,
                    cols_json,
                    rows_json,
                    created_at,
                    now,
                ),
            )

            all_tables = _load_all_tables(conn)
            manifest_json, new_sha = canonical_manifest_json(all_tables)
            next_rev = (current_rev + 1) if current_rev is not None else 1
            conn.execute(
                """
                INSERT INTO metrics_manifest_state(
                    id, manifest_json, manifest_sha256, revision,
                    pending_publish, updated_at
                ) VALUES (1, ?, ?, ?, 1, ?)
                ON CONFLICT(id) DO UPDATE SET
                    manifest_json = excluded.manifest_json,
                    manifest_sha256 = excluded.manifest_sha256,
                    revision = excluded.revision,
                    pending_publish = 1,
                    updated_at = excluded.updated_at
                """,
                (manifest_json, new_sha, next_rev, now),
            )
            conn.execute("COMMIT")
        except BaseException:
            if conn.in_transaction:
                conn.execute("ROLLBACK")
            raise

    # Step B: release write lock across Step A -> Step B boundary, then re-acquire
    # inside _publish_projection_step_b so any delayed writer publishes latest state.
    published_sha, pending = _publish_projection_step_b(
        root,
        before_step_b_hook=before_step_b_hook,
    )
    final_sha = published_sha or new_sha
    affected = compute_affected_references(root, table)
    _emit_metrics_sse(
        event_bus,
        table_id=table.table_id,
        manifest_sha256=final_sha,
        affected_references=affected,
    )
    return MetricsTableResult(
        table=table,
        manifest_sha256=final_sha,
        projection_pending=pending,
        affected_references=affected,
        readiness=compute_table_readiness(table),
    )


def patch_metrics_table(
    workspace: str | Path | None,
    table_id: str,
    *,
    expected_manifest_sha256: str,
    updates: Sequence[MetricsCellUpdate],
    event_bus: WorkspaceEventBus | None = None,
    before_step_b_hook: Callable[[], None] | None = None,
) -> MetricsTableResult:
    """Apply optimistic-locked cell and column metadata updates to ``table_id``."""

    if not updates:
        raise MetricsError("ERR_METRICS_CELL_INVALID", "至少需要提供一条单元格更新。")

    # Validate column metadata consistency across the entire PATCH batch before touching DB
    batch_units: dict[str, str] = {}
    batch_methods: dict[str, str] = {}
    for upd in updates:
        val = _validate_cell_value(upd.value)
        if isinstance(val, str) and val.strip().lower() in _NONFINITE_STRINGS:
            raise MetricsError(
                "ERR_METRICS_CELL_INVALID",
                f"检测到非法非有限数值标记：{val!r}。",
            )
        col_name = upd.column.strip()
        if not col_name:
            raise MetricsError("ERR_METRICS_CELL_INVALID", "列名不能为空。")
        if upd.unit is not None:
            clean_unit = upd.unit.strip()
            if col_name in batch_units and batch_units[col_name] != clean_unit:
                raise MetricsError(
                    "ERR_METRICS_CELL_INVALID",
                    f"同一请求对列 {col_name!r} 声明了冲突的单位"
                    f"（{batch_units[col_name]!r} vs {clean_unit!r}）。",
                    "请统一同一列的单位元数据后整批重试。",
                )
            batch_units[col_name] = clean_unit
        if upd.stat_method is not None:
            clean_method = upd.stat_method.strip()
            if col_name in batch_methods and batch_methods[col_name] != clean_method:
                raise MetricsError(
                    "ERR_METRICS_CELL_INVALID",
                    f"同一请求对列 {col_name!r} 声明了冲突的统计口径"
                    f"（{batch_methods[col_name]!r} vs {clean_method!r}）。",
                    "请统一同一列的统计口径后整批重试。",
                )
            batch_methods[col_name] = clean_method

    root = resolve_workspace(workspace)
    db_file = database_path(root)
    if not db_file.is_file():
        raise MetricsError("ERR_METRICS_TABLE_NOT_FOUND", f"未找到实验数据表：{table_id}")
    ensure_v2_m4_schema(root)

    with (
        _metrics_write_lock(root),
        closing(connect_database(db_file, load_vector=False, must_exist=True)) as conn,
    ):
        conn.execute("BEGIN IMMEDIATE")
        try:
            state_row = _read_manifest_state_row(conn)
            current_sha = str(state_row["manifest_sha256"]) if state_row is not None else None
            current_rev = int(state_row["revision"]) if state_row is not None else None

            existing_table = _load_table_row(conn, table_id)
            if existing_table is None:
                conn.execute("ROLLBACK")
                raise MetricsError(
                    "ERR_METRICS_TABLE_NOT_FOUND",
                    f"未找到实验数据表：{table_id}",
                )

            if expected_manifest_sha256 != current_sha:
                conn.execute("ROLLBACK")
                raise MetricsError(
                    "ERR_METRICS_VERSION_CONFLICT",
                    "实验数据表已被其他操作更新，当前版本已过期。",
                    "请刷新实验数据表后重试修改。",
                    details={"current_manifest_sha256": current_sha},
                )

            col_map = {col.key: col for col in existing_table.columns}
            row_map = {row.row_id: row for row in existing_table.rows}

            for upd in updates:
                col_name = upd.column.strip()
                if col_name not in col_map:
                    conn.execute("ROLLBACK")
                    raise MetricsError(
                        "ERR_METRICS_CELL_INVALID",
                        f"列 {col_name!r} 不存在于表 {table_id!r} 中。",
                    )
                if upd.row_id not in row_map:
                    conn.execute("ROLLBACK")
                    raise MetricsError(
                        "ERR_METRICS_CELL_INVALID",
                        f"行 {upd.row_id!r} 不存在于表 {table_id!r} 中。",
                    )

            new_columns: list[MetricsColumn] = []
            for col in existing_table.columns:
                new_unit = batch_units.get(col.key, col.unit)
                new_method = batch_methods.get(col.key, col.stat_method)
                new_columns.append(
                    MetricsColumn(key=col.key, unit=new_unit, stat_method=new_method)
                )

            updated_values_by_row: dict[str, dict[str, int | float | str]] = {
                r.row_id: dict(r.values) for r in existing_table.rows
            }
            for upd in updates:
                updated_values_by_row[upd.row_id][upd.column.strip()] = _validate_cell_value(
                    upd.value
                )

            new_rows = [
                MetricsRow(row_id=r.row_id, values=updated_values_by_row[r.row_id])
                for r in existing_table.rows
            ]
            now = _now_iso()
            updated_table = MetricsTable(
                table_id=existing_table.table_id,
                name=existing_table.name,
                source_filename=existing_table.source_filename,
                columns=new_columns,
                rows=new_rows,
                created_at=existing_table.created_at or now,
                updated_at=now,
            )

            cols_json = json.dumps(
                [c.model_dump(mode="json") for c in updated_table.columns],
                ensure_ascii=False,
                separators=(",", ":"),
                sort_keys=True,
            )
            rows_json = json.dumps(
                [r.model_dump(mode="json") for r in updated_table.rows],
                ensure_ascii=False,
                separators=(",", ":"),
                sort_keys=True,
            )
            conn.execute(
                "UPDATE metrics_tables SET columns_json = ?, rows_json = ?, updated_at = ? "
                "WHERE table_id = ?",
                (cols_json, rows_json, now, table_id),
            )

            all_tables = _load_all_tables(conn)
            manifest_json, new_sha = canonical_manifest_json(all_tables)
            next_rev = (current_rev + 1) if current_rev is not None else 1
            conn.execute(
                """
                INSERT INTO metrics_manifest_state(
                    id, manifest_json, manifest_sha256, revision,
                    pending_publish, updated_at
                ) VALUES (1, ?, ?, ?, 1, ?)
                ON CONFLICT(id) DO UPDATE SET
                    manifest_json = excluded.manifest_json,
                    manifest_sha256 = excluded.manifest_sha256,
                    revision = excluded.revision,
                    pending_publish = 1,
                    updated_at = excluded.updated_at
                """,
                (manifest_json, new_sha, next_rev, now),
            )
            conn.execute("COMMIT")
        except BaseException:
            if conn.in_transaction:
                conn.execute("ROLLBACK")
            raise

    published_sha, pending = _publish_projection_step_b(
        root,
        before_step_b_hook=before_step_b_hook,
    )
    final_sha = published_sha or new_sha
    affected = compute_affected_references(root, updated_table)
    _emit_metrics_sse(
        event_bus,
        table_id=updated_table.table_id,
        manifest_sha256=final_sha,
        affected_references=affected,
    )
    return MetricsTableResult(
        table=updated_table,
        manifest_sha256=final_sha,
        projection_pending=pending,
        affected_references=affected,
        readiness=compute_table_readiness(updated_table),
    )


def trigger_metrics_sync_diff(
    workspace: str | Path | None,
    task_manager: TaskManager,
    request: DispatchPreview,
    *,
    table_id: str,
    runner: AgentRunnerKind | None = None,
    model: str | None = None,
) -> AgentTask | dict[str, Any]:
    """Create a Worktree ``sync-metrics`` task scoped to affected manuscript files/blocks."""

    result = get_metrics_table(workspace, table_id)
    if not result.affected_references:
        raise MetricsError(
            "ERR_METRICS_NO_AFFECTED_REFS",
            f"实验表 {table_id!r} 在当前文稿中没有命中需要同步的数值引用。",
            "仅当正文引用了该实验表的指标时，才需要生成同步 Diff。",
        )

    table = result.table
    affected_files = sorted({ref.file_path for ref in result.affected_references})
    scope = AgentTaskScope(
        file_path=affected_files[0] if len(affected_files) == 1 else None,
    )

    col_lookup = {col.key: col for col in table.columns}
    row_lookup = {row.row_id: row for row in table.rows}
    lines = [
        f"Synchronize manuscript experimental metrics from table '{table.table_id}' "
        f"({table.name}, manifest_sha256={result.manifest_sha256}).",
        "Affected manuscript locations and authoritative table values:",
    ]
    for ref in result.affected_references:
        col = col_lookup.get(ref.metric_key)
        row = row_lookup.get(ref.row_id)
        val = row.values.get(ref.metric_key, "") if row is not None else ""
        unit = col.unit if col is not None else ""
        stat_method = col.stat_method if col is not None else ""
        lines.append(
            f"- {ref.file_path} (block {ref.block_id}, doc_sha256={ref.doc_sha256[:12]}): "
            f"row_id={ref.row_id}, metric_key={ref.metric_key}, "
            f"value={val!r}, unit={unit!r}, stat_method={stat_method!r}"
        )
    lines.append(
        "Update only the affected numeric claims, units, and statistical methods in the target "
        "file(s) to match the authoritative values above while preserving surrounding prose and "
        "<!-- pf:sec=... --> anchors."
    )
    instruction = "\n".join(lines)

    return task_manager.dispatch(
        request,
        skill=AgentSkill.SYNC_METRICS,
        instruction=instruction,
        scope=scope,
        runner=runner,
        model=model,
        metric_table_ids=[table.table_id],
    )


def _query_terms(query: str | None) -> list[str]:
    if not isinstance(query, str):
        return []
    return [
        term
        for term in re.split(r"[\s,;\uff0c\uff1b\u3001]+", query.casefold())
        if term
    ]


def get_asset_fact_for_mcp(
    workspace: str | Path | None,
    asset_id: str | None = None,
    query: str | None = None,
) -> dict[str, Any]:
    """Read v2 metrics truth from a fresh SQLite ``?mode=ro`` snapshot, or fall back to v1.

    Never inspects ``.paperflow/results_manifest.json`` on disk.  Mode detection
    relies strictly on whether SQLite ``metrics_manifest_state`` has a committed
    row (``id = 1``).  When absent, delegates to locked v1 ``get_asset_facts``.
    """

    root = resolve_workspace(workspace)
    db_file = database_path(root)
    if not db_file.is_file():
        return get_asset_facts(root, asset_id=asset_id, query=query).to_dict()

    conn = sqlite3.connect(
        f"{db_file.resolve().as_uri()}?mode=ro",
        uri=True,
        timeout=5.0,
        isolation_level=None,
    )
    with closing(conn):
        conn.row_factory = sqlite3.Row
        conn.execute("BEGIN")
        try:
            state_row = _read_manifest_state_row(conn)
            if state_row is None:
                conn.execute("COMMIT")
                use_v2 = False
                manifest_json = ""
                manifest_sha256 = ""
                revision = 0
            else:
                use_v2 = True
                manifest_json = str(state_row["manifest_json"])
                manifest_sha256 = str(state_row["manifest_sha256"])
                revision = int(state_row["revision"])
                conn.execute("COMMIT")
        except BaseException:
            if conn.in_transaction:
                conn.execute("ROLLBACK")
            raise

    if not use_v2:
        return get_asset_facts(root, asset_id=asset_id, query=query).to_dict()

    manifest = MetricsManifestV2.model_validate_json(manifest_json)
    assets: list[dict[str, Any]] = []
    for table in manifest.tables:
        for row in table.rows:
            row_asset_id = encode_metric_asset_id(table.table_id, row.row_id)
            metrics_list: list[dict[str, Any]] = []
            for col in table.columns:
                val = row.values.get(col.key, "")
                is_finite = _is_finite_number(val)
                verifiable = is_finite and bool(col.unit.strip()) and bool(col.stat_method.strip())
                metrics_list.append(
                    {
                        "metric_key": col.key,
                        "value": val,
                        "unit": col.unit,
                        "stat_method": col.stat_method,
                        "verifiable": verifiable,
                        "table_id": table.table_id,
                        "row_id": row.row_id,
                    }
                )
            assets.append(
                {
                    "asset_id": row_asset_id,
                    "table_id": table.table_id,
                    "table_name": table.name,
                    "row_id": row.row_id,
                    "source_file": table.source_filename or f"metrics:{table.table_id}",
                    "description": f"{table.name} ({row.row_id})",
                    "values": dict(row.values),
                    "metrics": metrics_list,
                }
            )

    normalized_id = asset_id.strip() if isinstance(asset_id, str) else None
    if normalized_id:
        assets = [entry for entry in assets if entry["asset_id"] == normalized_id]
        if not assets:
            raise AssetError(
                "ERR_ASSET_NOT_FOUND",
                f"Asset {normalized_id!r} is not present in the v2 metrics manifest.",
                "Call get_asset_fact with a query to list available metric rows.",
            )

    terms = _query_terms(query)
    if terms:
        filtered: list[dict[str, Any]] = []
        for entry in assets:
            parts = [
                str(entry["asset_id"]),
                str(entry["table_id"]),
                str(entry["table_name"]),
                str(entry["row_id"]),
                str(entry["source_file"]),
            ]
            for metric in entry["metrics"]:
                parts.extend(
                    (
                        str(metric["metric_key"]),
                        str(metric["unit"]),
                        str(metric["stat_method"]),
                        str(metric["value"]),
                    )
                )
            haystack = " ".join(parts).casefold()
            if all(term in haystack for term in terms):
                filtered.append(entry)
        assets = filtered

    return {
        "ok": True,
        "manifest_locked": True,
        "manifest_version": 2,
        "manifest_sha256": manifest_sha256,
        "revision": revision,
        "assets": assets,
    }


__all__ = [
    "ALLOWED_METRICS_EXTENSIONS",
    "MAX_METRICS_FILE_BYTES",
    "METRICS_MANIFEST_REL",
    "MetricsError",
    "MetricsTableResult",
    "canonical_manifest_json",
    "compute_affected_references",
    "decode_metric_asset_id",
    "encode_metric_asset_id",
    "find_affected_references",
    "get_asset_fact_for_mcp",
    "get_metrics_table",
    "import_metrics_file",
    "list_metrics_tables",
    "patch_metrics_table",
    "recover_metrics_projection",
    "trigger_metrics_sync_diff",
]
