"""Persistent AgentTask execution engine for Milestone 2-4.

Supports all 6 core skills (``draft-section``, ``polish``, ``fact-check``,
``reviewer-attack``, ``sync-metrics``, ``rebuttal-draft``) plus ``custom``
(including ``/describe-figure``), executed via multi-runner adapters in
isolated Git worktrees or non-blocking audit tasks, with persisted task logs,
permission prompts, parent-task retry lineage, and process-tree + worktree
cleanup on failure, timeout, or ``Abort``.
"""

# ruff: noqa: RUF001

from __future__ import annotations

import base64
import hashlib
import json
import os
import re
import shutil
import sqlite3
import stat
import threading
import time
from collections.abc import Callable
from concurrent.futures import Future, ThreadPoolExecutor
from contextlib import closing, suppress
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from uuid import UUID, uuid4

from paperflow.annotations import release_bundled_annotations
from paperflow.audit_async import AuditManager, annotation_bookkeeping
from paperflow.core.agent_runner import (
    DEFAULT_RUNTIME_PATH,
    AgentRunError,
    infer_command_runner,
    load_runtime_config,
    probe_runner,
    run_agent,
)
from paperflow.core.agent_status import fingerprint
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
    DispatchPreview,
    RebuttalItemRecord,
    RebuttalItemUpdate,
    TaskErrorDetail,
    WorktreeStatus,
)
from paperflow.drafting import (
    DocumentError,
    DocumentState,
    apply_eol_text,
    atomic_write_bytes,
    atomic_write_text,
    build_drafting_prompt,
    detect_eol_bytes,
    get_document_section,
    load_document,
    normalize_lf,
    validate_manuscript_rel_path,
)
from paperflow.engines import rebuttal as rebuttal_engine
from paperflow.selection import MarkdownSelection, prepare_markdown_selection
from paperflow.worktree import (
    WorktreeError,
    cleanup_worktree,
    create_worktree_task,
    finalize_worktree_diff,
)

_NON_WORKTREE_SKILLS = frozenset({AgentSkill.FACT_CHECK, AgentSkill.REVIEWER_ATTACK})
_ACTIVE_TASK_STATUSES = frozenset(
    {
        AgentTaskStatus.QUEUED.value,
        AgentTaskStatus.RUNNING.value,
        AgentTaskStatus.WAITING_PERMISSION.value,
    }
)
_MAX_LOG_LINE_BYTES = 4096
_MAX_PERSISTED_LOGS = 500
_CREDENTIAL_LINE_RE = re.compile(
    r"(?im)^.*(?:authorization\s*[:=]|bearer\s+|"
    r"(?:api[-_ ]?key|access[-_ ]?token|password|credential|secret)\s*[\x22']?\s*[:=]).*$"
)
_TOKEN_RE = re.compile(r"\b(?:sk-[A-Za-z0-9_-]{12,}|gh[pousr]_[A-Za-z0-9]{20,})\b")
_MARKER_RE = re.compile(
    r"<<<PAPERFLOW_BODY>>>\s*\n(.*?)\n<<<END_PAPERFLOW_BODY>>>",
    re.S,
)
_MULTI_FILE_START_RE = re.compile(r"^\s*<<<PAPERFLOW_FILE:\s*(.+?)\s*>>>\s*$")
_MULTI_FILE_END_MARKER = "<<<PAPERFLOW_END_FILE>>>"
_REBUTTAL_REPLY_RE = re.compile(
    r"<<<PAPERFLOW_REBUTTAL_REPLY>>>\s*\n(.*?)\n<<<PAPERFLOW_END_REBUTTAL_REPLY>>>",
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
        if config.openai_compat is not None and config.openai_compat.api_key:
            api_key = config.openai_compat.api_key
            if len(api_key) >= 4:
                cleaned = cleaned.replace(api_key, "[redacted]")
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


def _load_optional_runtime(workspace: Path) -> AgentRuntimeConfig | None:
    try:
        _, config = load_runtime_config(workspace)
        return config
    except AgentRunError:
        return None


def _infer_runner_and_model(
    workspace: Path,
    requested_runner: AgentRunnerKind | None,
    requested_model: str | None,
) -> tuple[AgentRunnerKind, str | None]:
    config = _load_optional_runtime(workspace)
    if requested_runner is not None:
        if requested_model is not None:
            return requested_runner, requested_model
        if config is not None:
            mapped = config.runner_models.get(requested_runner.value)
            if mapped:
                return requested_runner, mapped
            if (
                requested_runner is AgentRunnerKind.OPENAI_COMPAT
                and config.openai_compat is not None
            ):
                return requested_runner, config.openai_compat.model
            if (
                config.protocol is not None
                and config.protocol.agent.value == requested_runner.value
            ):
                return requested_runner, config.protocol.model
            if config.default_runner is requested_runner and config.default_model:
                return requested_runner, config.default_model
        return requested_runner, None

    if config is None:
        return AgentRunnerKind.CODEX, requested_model

    if config.default_runner is not None:
        chosen = config.default_runner
        model = requested_model
        if model is None:
            model = config.runner_models.get(chosen.value) or config.default_model
        if (
            model is None
            and chosen is AgentRunnerKind.OPENAI_COMPAT
            and config.openai_compat is not None
        ):
            model = config.openai_compat.model
        if (
            model is None
            and config.protocol is not None
            and config.protocol.agent.value == chosen.value
        ):
            model = config.protocol.model
        return chosen, model

    if config.protocol is not None:
        return AgentRunnerKind(config.protocol.agent.value), (
            requested_model if requested_model is not None else config.protocol.model
        )
    if config.command:
        return infer_command_runner(config.command), requested_model
    if config.openai_compat is not None:
        return AgentRunnerKind.OPENAI_COMPAT, (
            requested_model if requested_model is not None else config.openai_compat.model
        )
    return AgentRunnerKind.CODEX, requested_model


def _is_runner_available(workspace: Path, runner: AgentRunnerKind) -> tuple[bool, str]:
    config = _load_optional_runtime(workspace)
    if runner is AgentRunnerKind.OPENAI_COMPAT:
        if config is None or config.openai_compat is None:
            return (
                False,
                "OpenAI-compatible runner is not configured (base_url and model required).",
            )
        return True, ""

    if (
        config
        and config.command
        and runner not in config.runner_paths
        and runner is not AgentRunnerKind.CURSOR
        and infer_command_runner(config.command) is runner
    ):
        return True, ""

    probe = probe_runner(workspace, runner, config)
    return probe.available, probe.detail or f"Runner {runner.value!r} is unavailable."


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


def _extract_rebuttal_reply_text(raw_output: str) -> str:
    text = normalize_lf(raw_output).strip()
    reply_match = _REBUTTAL_REPLY_RE.search(text)
    if reply_match:
        return reply_match.group(1).strip()
    fenced = _FENCED_MD_RE.match(text)
    if fenced:
        return fenced.group(1).strip()
    return text


def _has_file_candidate_protocol(raw_output: str) -> bool:
    for line in normalize_lf(raw_output).splitlines():
        if _MULTI_FILE_START_RE.match(line) or line.strip() == _MULTI_FILE_END_MARKER:
            return True
    return False


def _extract_multifile_candidates(
    raw_output: str,
    *,
    worktree_abs: Path,
    target_files: list[str],
) -> dict[str, str] | None:
    """Parse and strictly validate multi-file pure-text runner candidates before writing."""

    lines = normalize_lf(raw_output).splitlines()
    if not any(
        _MULTI_FILE_START_RE.match(ln) or ln.strip() == _MULTI_FILE_END_MARKER for ln in lines
    ):
        return None

    allowed = set(target_files)
    parsed: dict[str, str] = {}
    current_raw: str | None = None
    buf: list[str] = []

    for line in lines:
        start_match = _MULTI_FILE_START_RE.match(line)
        if start_match:
            if current_raw is not None:
                raise AgentRunError(
                    "ERR_AGENT_OUTPUT_INVALID",
                    f"多文件候选输出在 {current_raw} 处缺少闭合标记。",
                    "每个 <<<PAPERFLOW_FILE: ...>>> 块都必须先由 <<<PAPERFLOW_END_FILE>>> 结束。",
                )
            current_raw = start_match.group(1).strip()
            buf = []
            continue

        if line.strip() == _MULTI_FILE_END_MARKER:
            if current_raw is None:
                raise AgentRunError(
                    "ERR_AGENT_OUTPUT_INVALID",
                    "多文件候选输出包含未匹配的 <<<PAPERFLOW_END_FILE>>> 标记。",
                    "请检查候选输出的文件起止边界标记。",
                )
            try:
                rel = validate_manuscript_rel_path(worktree_abs, current_raw)
            except DocumentError as exc:
                raise AgentRunError(
                    "ERR_AGENT_OUTPUT_INVALID",
                    f"多文件候选路径越界或不合法：{current_raw}",
                    "仅允许输出工作区 manuscript/ 下的相对 .md 路径。",
                ) from exc

            if rel not in allowed:
                raise AgentRunError(
                    "ERR_AGENT_OUTPUT_INVALID",
                    f"多文件候选包含未授权的目标文件：{rel}",
                    "只能修改本次任务允许列表内的目标文件。",
                )
            if rel in parsed:
                raise AgentRunError(
                    "ERR_AGENT_OUTPUT_INVALID",
                    f"多文件候选包含重复目标路径：{rel}",
                    "每个目标文件只能输出一次。",
                )
            body = "\n".join(buf)
            if not body.strip():
                raise AgentRunError(
                    "ERR_AGENT_OUTPUT_INVALID",
                    f"多文件候选 {rel} 内容为空。",
                    "每个文件块必须包含完整的 Markdown 正文。",
                )
            parsed[rel] = body.rstrip("\n") + "\n"
            current_raw = None
            buf = []
            continue

        if current_raw is not None:
            buf.append(line)

    if current_raw is not None:
        raise AgentRunError(
            "ERR_AGENT_OUTPUT_INVALID",
            f"多文件候选输出在 {current_raw} 处被截断或未闭合。",
            "输出必须包含完整的 <<<PAPERFLOW_END_FILE>>> 闭合标记。",
        )
    if not parsed:
        raise AgentRunError(
            "ERR_AGENT_OUTPUT_INVALID",
            "多文件候选输出未解析到任何有效文件块。",
            "请按 <<<PAPERFLOW_FILE: path>>> 协议输出。",
        )
    return parsed


def _apply_output_to_worktree(
    worktree_abs: Path,
    *,
    scope: AgentTaskScope,
    target_files: list[str],
    output_text: str,
) -> None:
    if not output_text.strip():
        return

    # Exclude rebuttal reply block if combined with file outputs
    cleaned_for_files = _REBUTTAL_REPLY_RE.sub("", normalize_lf(output_text))
    multi_files = _extract_multifile_candidates(
        cleaned_for_files,
        worktree_abs=worktree_abs,
        target_files=target_files,
    )
    if multi_files is not None:
        if scope.selection is not None or scope.section_id is not None:
            raise AgentRunError(
                "ERR_AGENT_OUTPUT_INVALID",
                "整文件候选不能用于选区或章节任务。",
                "请返回符合任务范围的候选正文。",
            )
        staged: list[tuple[Path, bytes]] = []
        for rel, content_lf in multi_files.items():
            dst = worktree_abs / rel
            eol = detect_eol_bytes(dst.read_bytes()) if dst.is_file() else "\n"
            staged.append((dst, apply_eol_text(content_lf, eol).encode("utf-8")))
        for dst, payload in staged:
            atomic_write_bytes(dst, payload)
        return

    candidate = _extract_candidate_markdown(cleaned_for_files)
    if not candidate or len(target_files) != 1:
        raise AgentRunError(
            "ERR_AGENT_OUTPUT_INVALID",
            "写作引擎没有交付可识别的候选修订。",
            "请在隔离工作区中保存文稿修改，或按任务要求返回带完整边界的候选内容。",
        )

    if scope.selection is not None and target_files:
        rel = target_files[0]
        target = worktree_abs / rel
        if not target.is_file():
            raise AgentRunError("ERR_AGENT_OUTPUT_INVALID", "找不到选区对应的基准文稿。")
        original = normalize_lf(target.read_text(encoding="utf-8"))
        selection = prepare_markdown_selection(
            original,
            scope.selection.start,
            scope.selection.end,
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


def _encode_asset_id(table_id: str, row_id: str) -> str:
    raw = json.dumps([table_id, row_id], separators=(",", ":"), ensure_ascii=False).encode("utf-8")
    return base64.urlsafe_b64encode(raw).decode("ascii").rstrip("=")


def _collect_figure_context(
    workspace: Path,
    *,
    scope: AgentTaskScope,
    report: dict[str, Any],
) -> list[str]:
    db_file = database_path(workspace)
    if not db_file.is_file():
        return []
    requested = list(dict.fromkeys(scope.figure_keys))
    if not requested:
        return []
        return []

    lines: list[str] = []
    try:
        with closing(connect_database(db_file, load_vector=False, must_exist=True)) as conn:
            has_tbl = conn.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name='figures'"
            ).fetchone()
            if has_tbl is None:
                return []
            rows = conn.execute(
                "SELECT fig_key, file_path, original_filename, caption, mime_type, "
                "width, height, dpi_x, dpi_y, ai_summary "
                "FROM figures ORDER BY gallery_order ASC, created_at ASC"
            ).fetchall()
    except sqlite3.Error:
        return []

    by_key: dict[str, tuple[int, sqlite3.Row]] = {}
    for idx, row in enumerate(rows, start=1):
        by_key[str(row["fig_key"])] = (idx, row)

    keys_to_show = requested
    for key in keys_to_show:
        entry = by_key.get(key)
        if entry is None:
            report["omitted"].append("missing_figure:" + key)
            continue
        fig_num, row = entry
        dims = (
            f"{row['width']}x{row['height']} px"
            if row["width"] and row["height"]
            else "unknown dimensions"
        )
        dpi = (
            f"{row['dpi_x']}x{row['dpi_y']} DPI" if row["dpi_x"] and row["dpi_y"] else "unknown DPI"
        )
        caption = str(row["caption"] or "").strip() or "(empty caption)"
        summary = str(row["ai_summary"] or "").strip()
        line = (
            f"- [Fig:{key}] (Fig. {fig_num}, path: {row['file_path']}, "
            f"type: {row['mime_type']}, {dims}, {dpi}): caption={caption!r}"
        )
        if summary:
            line += f", ai_summary={summary!r}"
        lines.append(line)
        report["figures"].append({"key": key, "delivery": "metadata_only", "content": line})
    return lines


def _collect_v2_metrics_context(
    workspace: Path,
    *,
    metric_table_ids: list[str],
    scope: AgentTaskScope,
    report: dict[str, Any],
) -> list[str]:
    db_file = database_path(workspace)
    if not db_file.is_file():
        return []
    if not metric_table_ids:
        return []

    lines: list[str] = []
    try:
        with closing(connect_database(db_file, load_vector=False, must_exist=True)) as conn:
            has_tbl = conn.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name='metrics_tables'"
            ).fetchone()
            if has_tbl is None:
                return []
            placeholders = ",".join("?" for _ in metric_table_ids)
            rows = conn.execute(
                f"SELECT table_id, name, columns_json, rows_json FROM metrics_tables "
                f"WHERE table_id IN ({placeholders}) ORDER BY table_id",
                tuple(metric_table_ids),
            ).fetchall()
    except sqlite3.Error:
        return []

    for tbl in rows:
        tid = str(tbl["table_id"])
        name = str(tbl["name"])
        cols = json.loads(str(tbl["columns_json"]))
        trows = json.loads(str(tbl["rows_json"]))
        wanted = scope.materials.rows.get(tid)
        keys = scope.materials.columns.get(tid)
        if keys is not None and (not keys or set(keys) - {c["key"] for c in cols}):
            raise TaskError("ERR_REQUEST_INVALID", "请选择有效的实验列。")
        cols = [c for c in cols if keys is None or c["key"] in keys]
        actual = [r for r in trows if wanted is None or r["row_id"] in wanted]
        if wanted is not None and (not wanted or set(wanted) - {r["row_id"] for r in actual}):
            raise TaskError("ERR_REQUEST_INVALID", "请选择有效的实验行。")
        if wanted is None and len(actual) > 20:
            actual = actual[:20]
            report["omitted"].append(f"table:{tid}:first_20_of_{len(trows)}")
        report["tables"].append(
            {
                "id": tid,
                "name": name,
                "total": len(trows),
                "columns": [c["key"] for c in cols],
                "rows": [r["row_id"] for r in actual],
                "truncated": wanted is None and len(trows) > 20,
            }
        )
        col_desc = ", ".join(
            f"{c['key']} (unit={c.get('unit') or '-'}, stat={c.get('stat_method') or '-'})"
            for c in cols
            if isinstance(c, dict) and "key" in c
        )
        lines.append(f"- Table {tid} ({name}): columns=[{col_desc}]")
        for r in actual:
            if not isinstance(r, dict):
                continue
            rid = str(r.get("row_id", ""))
            vals = r.get("values", {})
            asset_id = _encode_asset_id(tid, rid)
            val_desc = (
                ", ".join(f"{k}={v}" for k, v in vals.items() if keys is None or k in keys)
                if isinstance(vals, dict)
                else ""
            )
            lines.append(f"  - row_id={rid} (asset_id={asset_id}): {val_desc}")

    present = {item["id"] for item in report["tables"]}
    report["omitted"].extend(
        "missing_table:" + tid for tid in metric_table_ids if tid not in present
    )
    return lines


def _collect_rebuttal_context(workspace: Path, instruction: str, all_reviews: bool) -> list[str]:
    from paperflow.engines.rebuttal import RebuttalError, list_items, list_rounds

    try:
        rounds = list_rounds(workspace)
        lines: list[str] = []
        for rnd in rounds[:5]:
            items = list_items(workspace, rnd.round_id)
            for item in items[:20]:
                if not all_reviews and not re.search(
                    re.escape(item.reviewer) + r"\s*#" + str(item.order) + r"\b", instruction, re.I
                ):
                    continue
                lines.append(
                    f"- [{item.reviewer} #{item.order}] ({item.treatment.value}, "
                    f"status={item.status.value}, id={item.item_id}): {item.comment}"
                )
                if item.reply:
                    lines.append(f"  Current reply: {item.reply}")
        return lines
    except (RebuttalError, PaperFlowError, sqlite3.Error, OSError):
        return []


def _skill_guidance(skill: AgentSkill, instruction: str) -> list[str]:
    if skill is AgentSkill.POLISH:
        return [
            "## Skill Guidance (/polish)",
            "- Improve academic clarity, grammar, tone, and conciseness.",
            "- Strictly preserve all citation keys (`[@key]`), numerical values, units, "
            "statistical claims, figure references (`[Fig:fig:...]`), and "
            "`<!-- pf:sec=... -->` anchors.",
        ]
    if skill is AgentSkill.SYNC_METRICS:
        return [
            "## Skill Guidance (/sync-metrics)",
            "- Synchronize numerical values, units, and statistical methods in the affected "
            "manuscript passages to match the Experiment Data Tables below exactly.",
            "- Do not alter unrelated prose or fabricate metrics not present in the tables.",
        ]
    if skill is AgentSkill.FACT_CHECK:
        return [
            "## Skill Guidance (/fact-check)",
            "- Audit claims, citations (`[@key]`), and numerical figures against the workspace "
            "literature library and experiment tables.",
            "- Report discrepancies clearly without modifying manuscript files.",
        ]
    if skill is AgentSkill.REVIEWER_ATTACK:
        return [
            "## Skill Guidance (/reviewer-attack)",
            "- Perform an adversarial peer review identifying assumption mismatches, "
            "omitted limitations, logical leaps, and weak evidence.",
            "- Provide actionable reviewer questions and suggested manuscript revisions without "
            "modifying manuscript files.",
        ]
    if skill is AgentSkill.REBUTTAL_DRAFT:
        return [
            "## Skill Guidance (/rebuttal-draft)",
            "- Draft a point-by-point, evidence-grounded rebuttal response addressing the "
            "reviewer comments using the manuscript, references, and experimental tables.",
            "- Deliver the reply between <<<PAPERFLOW_REBUTTAL_REPLY>>> and "
            "<<<PAPERFLOW_END_REBUTTAL_REPLY>>> on separate lines, including when proposing "
            "manuscript edits. Put edits in the worktree or use the separate manuscript "
            "candidate format specified above. For a reply alone, leave the manuscript unchanged.",
        ]
    if skill is AgentSkill.CUSTOM and "/describe-figure" in instruction:
        return [
            "## Skill Guidance (/describe-figure)",
            "- Write an accurate academic description of the attached/referenced figure(s) using "
            "the figure metadata, caption, AI summary, and visual content.",
            "- Always reference figures with their immutable `[Fig:fig:<slug>]` token and never "
            "fabricate unmeasured DPI or experimental values.",
        ]
    return []


def _enrich_prompt(
    workspace: Path,
    *,
    skill: AgentSkill,
    instruction: str,
    scope: AgentTaskScope,
    metric_table_ids: list[str],
    report: dict[str, Any],
    base_prompt: str,
    rebuttal_item: RebuttalItemRecord | None = None,
) -> str:
    extra: list[str] = []
    extra.extend(_skill_guidance(skill, instruction))

    fig_lines = _collect_figure_context(workspace, scope=scope, report=report)
    if fig_lines:
        extra.extend(["", "## Attached & Referenced Figures", *fig_lines])

    metric_lines = _collect_v2_metrics_context(
        workspace,
        metric_table_ids=metric_table_ids,
        scope=scope,
        report=report,
    )
    if metric_lines:
        extra.extend(["", "## Experiment Data Tables (v2)", *metric_lines])

    if rebuttal_item is not None:
        extra.extend(
            [
                "",
                "## Target Reviewer Comment",
                "Draft the reply for this item only.",
                f"- [TARGET ITEM] {rebuttal_item.reviewer} #{rebuttal_item.order} "
                f"(round={rebuttal_item.round_id}, id={rebuttal_item.item_id}, "
                f"treatment={rebuttal_item.treatment.value}): {rebuttal_item.comment}",
            ]
        )
        if rebuttal_item.reply:
            extra.append(f"  Current reply: {rebuttal_item.reply}")
    elif skill is AgentSkill.REBUTTAL_DRAFT:
        reb_lines = _collect_rebuttal_context(
            workspace, instruction, scope.materials.include_reviews
        )
        if reb_lines:
            report["automatic"].append("review_comments")
        if reb_lines:
            extra.extend(["", "## Rebuttal Rounds & Reviewer Comments", *reb_lines])

    if not extra:
        return base_prompt
    return base_prompt.rstrip() + "\n\n" + "\n".join(extra).strip() + "\n"


def _outbound(
    root: Path,
    document: DocumentState,
    skill: AgentSkill,
    instruction: str,
    scope: AgentTaskScope,
    requested: AgentRunnerKind | None,
    model: str | None,
    refs: list[str],
    tables: list[str],
    review: RebuttalItemRecord | None,
    *,
    confirming: bool = False,
) -> dict[str, Any]:
    from paperflow.core.agent_programs import configured, mode, template_model
    from paperflow.core.agent_settings import validate_model

    runner, model = _infer_runner_and_model(root, requested, model)
    validate_model(model)
    runtime = _load_optional_runtime(root) or AgentRuntimeConfig(default_runner=runner)
    if mode(runner, runtime) == "template":
        fixed = template_model(runtime)
        if model and model != fixed:
            if confirming:
                raise TaskError("ERR_TASK_PREVIEW_CHANGED", "模型配置已变化，请重新预览。")
            raise TaskError("ERR_AGENT_MODEL", "命令模板不支持覆盖模型。请清空模型覆盖或切换引擎。")
        model = fixed
    policy = scope.materials
    explicit_refs = [k for k in dict.fromkeys(refs) if k not in policy.excluded_refs]
    explicit_tables = [k for k in dict.fromkeys(tables) if k not in policy.excluded_tables]
    figures = [k for k in dict.fromkeys(scope.figure_keys) if k not in policy.excluded_figures]
    filtered = scope.model_copy(update={"figure_keys": figures})
    sel = scope.selection
    report: dict[str, Any] = {
        "automatic": [],
        "selected": {"refs": explicit_refs, "tables": explicit_tables, "figures": figures},
        "policy": policy.model_dump(mode="json"),
    }
    base, files = build_drafting_prompt(
        root,
        skill=skill.value,
        instruction=instruction,
        file_path=scope.file_path,
        section_id=scope.section_id,
        selection_start=sel.start if sel else None,
        selection_end=sel.end if sel else None,
        ref_keys=explicit_refs,
        metric_table_ids=explicit_tables,
        document=document,
        include_context=policy.include_context,
        report=report,
    )
    report["recommendations"] = sorted(
        set(re.findall(r"@([\w:.-]+)", instruction + " " + base.split("## Rules")[-1]))
        - set(explicit_refs)
        - set(policy.excluded_refs)
    )
    prompt = _enrich_prompt(
        root,
        skill=skill,
        instruction=instruction,
        scope=filtered,
        metric_table_ids=explicit_tables,
        report=report,
        base_prompt=base,
        rebuttal_item=review,
    )
    receiver = configured(runner, runtime) or runner.value
    if runner == AgentRunnerKind.OPENAI_COMPAT:
        receiver = (
            runtime.openai_compat.base_url + "/chat/completions"
            if runtime.openai_compat
            else "unconfigured"
        )
    else:
        from paperflow.core.agent_status import discover

        if mode(runner, runtime) != "template":
            program = discover(root, [runner], runtime)[0]
            receiver = program.get("executable") or "unavailable"
            report["identity"] = program["identity"]
        else:
            report["identity"] = "legacy_template"
    for key in figures:
        if not any(f["key"] == key for f in report["figures"]):
            report["omitted"].append("missing_figure:" + key)
    for key in explicit_tables:
        if not any(t["id"] == key for t in report["tables"]):
            report["omitted"].append("missing_table:" + key)
    report["omitted"] = list(dict.fromkeys(report["omitted"]))
    report.update(
        runner=runner.value,
        model=model,
        receiver=receiver,
        mode=mode(runner, runtime),
        prompt=prompt,
        target_files=files,
        doc_sha256=document.doc_sha256,
        binding=fingerprint(root, runner, runtime),
        scope=scope.model_dump(mode="json"),
        boundary="http_body" if runner == AgentRunnerKind.OPENAI_COMPAT else "cli_input",
    )
    report["preview_sha256"] = hashlib.sha256(
        json.dumps(report, sort_keys=True, ensure_ascii=False).encode("utf-8")
    ).hexdigest()
    return report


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
            AgentTaskPermissionPrompt.model_validate_json(str(perm_raw)) if perm_raw else None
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


def _snapshot_audit_protected_files(workspace: Path) -> dict[Path, bytes]:
    snapshot: dict[Path, bytes] = {}
    manuscript_root = workspace / "manuscript"
    if manuscript_root.is_dir():
        for path in sorted(manuscript_root.rglob("*.md")):
            if path.is_file():
                snapshot[path] = hashlib.sha256(path.read_bytes()).digest()
    legacy_draft = workspace / "draft_md" / "draft.md"
    if legacy_draft.is_file():
        snapshot[legacy_draft] = hashlib.sha256(legacy_draft.read_bytes()).digest()
    for rel in (
        "prewrite/outline.yaml",
        "artifacts/results_manifest.json",
        ".paperflow/results_manifest.json",
    ):
        path = workspace / rel
        if path.is_file():
            snapshot[path] = hashlib.sha256(path.read_bytes()).digest()
    return snapshot


def _rmtree_readonly_safe(root_dir: Path) -> None:
    if not root_dir.exists():
        return
    for item in root_dir.rglob("*"):
        if not item.is_symlink() and not item.is_junction():
            with suppress(OSError):
                item.chmod(item.stat().st_mode | stat.S_IWUSR)
    with suppress(OSError):
        root_dir.chmod(root_dir.stat().st_mode | stat.S_IWUSR)
    shutil.rmtree(root_dir, ignore_errors=True)


def _prepare_readonly_audit_dir(workspace: Path, task_id: str) -> Path:
    ro_dir = workspace / ".paperflow" / "cache" / "audit_ro" / task_id
    _rmtree_readonly_safe(ro_dir)
    ro_dir.mkdir(parents=True, exist_ok=True)
    manuscript_root = workspace / "manuscript"
    if manuscript_root.is_dir():
        for src in sorted(manuscript_root.rglob("*.md")):
            if src.is_file():
                rel = src.relative_to(workspace)
                dst = ro_dir / rel
                dst.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(src, dst)
                with suppress(OSError):
                    os.chmod(dst, stat.S_IREAD)
    return ro_dir


def _deny_all_permissions(
    _prompt: AgentPermissionPrompt, _deadline: float
) -> AgentPermissionChoice:
    return AgentPermissionChoice.DENY


class TaskManager:
    """Manages persistent M2-M4 AgentTasks, background execution, retry, and abort cleanup."""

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
                wt_id = str(row["worktree_task_id"]) if row["worktree_task_id"] else None
                if wt_id is not None:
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
        runner: AgentRunnerKind | None = None,
    ) -> tuple[list[AgentTask], int]:
        conn = self._open_existing_v2_db()
        if conn is None:
            return [], 0
        with closing(conn):
            if runner is not None:
                total = int(
                    conn.execute(
                        "SELECT count(*) FROM agent_tasks WHERE runner = ?",
                        (runner.value,),
                    ).fetchone()[0]
                )
                rows = conn.execute(
                    "SELECT * FROM agent_tasks WHERE runner = ? "
                    "ORDER BY created_at DESC, rowid DESC LIMIT ? OFFSET ?",
                    (runner.value, limit, offset),
                ).fetchall()
            else:
                total = int(conn.execute("SELECT count(*) FROM agent_tasks").fetchone()[0])
                rows = conn.execute(
                    "SELECT * FROM agent_tasks "
                    "ORDER BY created_at DESC, rowid DESC LIMIT ? OFFSET ?",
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

    def get_task_logs(self, task_id: str) -> list[dict[str, object]]:
        """Return persisted redacted log records for ``task_id``."""

        conn = self._open_existing_v2_db()
        if conn is None:
            raise TaskError("ERR_TASK_NOT_FOUND", f"未找到任务：{task_id}")
        with closing(conn):
            row = conn.execute(
                "SELECT logs_json FROM agent_tasks WHERE task_id = ?",
                (task_id,),
            ).fetchone()
        if row is None:
            raise TaskError("ERR_TASK_NOT_FOUND", f"未找到任务：{task_id}")
        raw = json.loads(str(row["logs_json"]))
        return list(raw) if isinstance(raw, list) else []

    def preview(
        self,
        *,
        skill: AgentSkill,
        instruction: str = "",
        scope: AgentTaskScope | None = None,
        runner: AgentRunnerKind | None = None,
        model: str | None = None,
        ref_keys: list[str] | None = None,
        metric_table_ids: list[str] | None = None,
    ) -> dict[str, Any]:
        scoped = scope or AgentTaskScope()
        doc = load_document(self.workspace)
        if scoped.selection and not scoped.file_path and len(doc.files) > 1:
            scoped = scoped.model_copy(update={"file_path": doc.files[0]})
        item = None
        if scoped.rebuttal_item_id:
            try:
                item = rebuttal_engine.show_item(self.workspace, UUID(scoped.rebuttal_item_id))
            except (ValueError, rebuttal_engine.RebuttalError) as exc:
                raise TaskError("ERR_REQUEST_INVALID", "审稿意见不可用。") from exc
        result = _outbound(
            self.workspace,
            doc,
            skill,
            instruction,
            scoped,
            runner,
            model,
            ref_keys or [],
            metric_table_ids or [],
            item,
        )
        result.pop("binding")
        return result

    def dispatch(
        self,
        request: DispatchPreview,
        *,
        skill: AgentSkill,
        instruction: str,
        scope: AgentTaskScope,
        runner: AgentRunnerKind | None,
        model: str | None,
        metric_table_ids: list[str] | None = None,
        parent_task_id: str | None = None,
        expected_doc_sha256: str | None = None,
        on_persisted_tx: Callable[[sqlite3.Connection, AgentTask], None] | None = None,
    ) -> AgentTask | dict[str, Any]:
        """Use the same server-built instruction and scope for both phases."""
        scoped = scope.model_copy(update={"materials": request.materials})
        if request.preview_only:
            return self.preview(
                skill=skill, instruction=instruction, scope=scoped, runner=runner,
                model=model, metric_table_ids=metric_table_ids,
            )
        if not request.preview_sha256:
            raise TaskError("ERR_TASK_PREVIEW_CHANGED", "请先预览并确认外发内容。")
        return self.create_task(
            skill=skill, instruction=instruction, scope=scoped, runner=runner,
            model=model, metric_table_ids=metric_table_ids, parent_task_id=parent_task_id,
            expected_doc_sha256=expected_doc_sha256, on_persisted_tx=on_persisted_tx,
            preview_sha256=request.preview_sha256,
        )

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
        check_runner: bool = True,
        preview_sha256: str | None = None,
    ) -> AgentTask:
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
        rebuttal_item: RebuttalItemRecord | None = None
        rebuttal_version: int | None = None
        if resolved_scope.rebuttal_item_id:
            if skill is not AgentSkill.REBUTTAL_DRAFT:
                raise TaskError("ERR_REQUEST_INVALID", "仅审稿回复任务可关联审稿意见。")
            try:
                rebuttal_item = rebuttal_engine.show_item(
                    self.workspace, UUID(resolved_scope.rebuttal_item_id)
                )
            except (ValueError, rebuttal_engine.RebuttalError) as exc:
                raise TaskError("ERR_REQUEST_INVALID", "当前工作区没有有效的审稿意见。") from exc
            rebuttal_version = rebuttal_item.version
        if (
            resolved_scope.selection is not None
            and len(doc_state.files) > 1
            and not resolved_scope.file_path
        ):
            resolved_scope = resolved_scope.model_copy(update={"file_path": doc_state.files[0]})

        uses_worktree = skill not in _NON_WORKTREE_SKILLS

        if check_runner and runner is not None:
            ok_runner, detail = _is_runner_available(self.workspace, runner)
            if not ok_runner:
                raise TaskError(
                    "ERR_TASK_RUNNER_UNAVAILABLE",
                    f"所选 Runner {runner.value!r} 不可用：{detail}",
                    "请在设置中检查本地 CLI 或 OpenAI 兼容端点配置。",
                    details={"runner": runner.value},
                )

        with self._lock:
            if self._shutdown:
                raise TaskError("ERR_INTERNAL", "TaskManager is shutting down.")

            if uses_worktree:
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

            document = load_document(self.workspace)
            if expected_doc_sha256 is not None and document.doc_sha256 != expected_doc_sha256:
                if preview_sha256:
                    raise TaskError("ERR_TASK_PREVIEW_CHANGED", "文稿已变化，请重新预览。")
                raise TaskError(
                    "ERR_DOC_VERSION_CONFLICT",
                    "文稿已更新，重新核对批注位置后再派发。",
                    details={"current_doc_sha256": document.doc_sha256},
                )
            outgoing = _outbound(
                self.workspace,
                document,
                skill,
                instruction,
                resolved_scope,
                runner,
                model,
                ref_keys or [],
                metric_table_ids or [],
                rebuttal_item,
                confirming=preview_sha256 is not None,
            )
            if preview_sha256 is not None and preview_sha256 != outgoing["preview_sha256"]:
                raise TaskError(
                    "ERR_TASK_PREVIEW_CHANGED", "资料、文稿或接收方已变化，请重新预览。"
                )
            chosen_runner = AgentRunnerKind(outgoing["runner"])
            chosen_model = outgoing["model"]
            target_files = outgoing["target_files"]
            prompt = outgoing["prompt"]
            task_id = uuid4().hex
            created_at = _now_iso()
            wt_task = (
                create_worktree_task(
                    self.workspace,
                    task_id=task_id,
                    target_files=target_files,
                    source_files=document.file_contents,
                )
                if uses_worktree
                else None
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
                worktree_task_id=wt_task.task_id if wt_task is not None else None,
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
                if wt_task is not None:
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
                invalidated = ["/api/tasks"]
                if wt_task is not None:
                    invalidated.append("/api/worktrees")
                if task.scope.annotation_ids:
                    invalidated.append("/api/annotations")
                self.event_bus.publish_invalidated(invalidated)

            live.future = self._executor.submit(
                self._run_worker,
                task,
                wt_task.worktree_path if wt_task is not None else None,
                wt_task.base_commit if wt_task is not None else None,
                prompt,
                target_files,
                live,
                rebuttal_version,
                (outgoing["binding"], outgoing["receiver"]) if preview_sha256 else None,
            )
            return task

    def retry_task(
        self,
        task_id: str,
        *,
        runner: AgentRunnerKind | None = None,
        model: str | None = None,
        model_provided: bool = False,
        instruction: str | None = None,
        preview_sha256: str | None = None,
    ) -> AgentTask:
        """Create a new task inheriting ``task_id`` context with optional runner/model override."""

        original = self.get_task(task_id)
        if original.status.value in _ACTIVE_TASK_STATUSES:
            raise TaskError(
                "ERR_TASK_BUSY",
                "原任务仍在运行中，请等待完成或中止后再试。",
                details={"task_id": task_id},
            )

        next_runner = runner if runner is not None else original.runner
        next_model = (
            model if model_provided else original.model if next_runner == original.runner else None
        )
        next_instruction = instruction if instruction is not None else original.instruction

        ok_runner, detail = _is_runner_available(self.workspace, next_runner)
        if not ok_runner:
            raise TaskError(
                "ERR_TASK_RUNNER_UNAVAILABLE",
                f"所选 Runner {next_runner.value!r} 不可用：{detail}",
                "请切换至本机可用的 CLI 或先配置 OpenAI 兼容 API。",
                details={"runner": next_runner.value},
            )

        return self.create_task(
            skill=original.skill,
            instruction=next_instruction,
            scope=original.scope,
            runner=next_runner,
            model=next_model,
            ref_keys=list(original.ref_keys),
            metric_table_ids=list(original.metric_table_ids),
            parent_task_id=original.task_id,
            check_runner=False,
            preview_sha256=preview_sha256,
        )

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
        clear_worktree: bool = False,
        logs_json: str | None = None,
    ) -> None:
        with closing(self._open_db()) as conn:
            conn.execute("BEGIN IMMEDIATE")
            try:
                set_clauses = [
                    "status = ?",
                    "error_json = COALESCE(?, error_json)",
                    "finished_at = COALESCE(?, finished_at)",
                    "summary = COALESCE(?, summary)",
                    "logs_json = COALESCE(?, logs_json)",
                ]
                params: list[object] = [
                    status.value,
                    error.model_dump_json() if error is not None else None,
                    finished_at,
                    summary,
                    logs_json,
                ]
                if clear_permission_prompt:
                    set_clauses.append("permission_prompt_json = NULL")
                elif permission_prompt is not None:
                    set_clauses.append("permission_prompt_json = ?")
                    params.append(permission_prompt.model_dump_json())
                if clear_worktree:
                    set_clauses.append("worktree_task_id = NULL")
                params.append(task_id)
                conn.execute(
                    f"UPDATE agent_tasks SET {', '.join(set_clauses)} WHERE task_id = ?",
                    tuple(params),
                )
                conn.execute("COMMIT")
            except BaseException:
                if conn.in_transaction:
                    conn.execute("ROLLBACK")
                raise

    def _flush_logs(self, task_id: str, logs_json: str) -> None:
        with suppress(sqlite3.Error, PaperFlowError), closing(self._open_db()) as conn:
            conn.execute("BEGIN IMMEDIATE")
            try:
                conn.execute(
                    "UPDATE agent_tasks SET logs_json = ? WHERE task_id = ?",
                    (logs_json, task_id),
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
        worktree_rel: str | None,
        base_commit: str | None,
        prompt: str,
        target_files: list[str],
        live: _LiveExecution,
        rebuttal_version: int | None,
        binding: tuple[str, str] | None = None,
    ) -> None:
        task_id = task.task_id
        wt_abs = self.workspace / worktree_rel if worktree_rel is not None else None
        runtime_config_obj: AgentRuntimeConfig | None = None
        log_lock = threading.Lock()
        log_entries: list[dict[str, object]] = []
        last_flush = [time.monotonic()]
        pending_flush = [0]

        def snapshot_logs_json() -> str:
            with log_lock:
                return json.dumps(log_entries, ensure_ascii=False)

        def emit_log(stream: str, line: str) -> None:
            safe = _redact_line(line, runtime_config_obj)
            clipped, truncated = _truncate_utf8(safe)
            entry: dict[str, object] = {
                "stream": stream,
                "line": clipped,
                "truncated": truncated,
                "timestamp": _now_iso(),
            }
            should_flush = False
            with log_lock:
                log_entries.append(entry)
                if len(log_entries) > _MAX_PERSISTED_LOGS:
                    del log_entries[:-_MAX_PERSISTED_LOGS]
                pending_flush[0] += 1
                now_mono = time.monotonic()
                if pending_flush[0] >= 5 or (now_mono - last_flush[0]) >= 0.25:
                    should_flush = True
                    pending_flush[0] = 0
                    last_flush[0] = now_mono
                    payload_json = json.dumps(log_entries, ensure_ascii=False)
                else:
                    payload_json = ""
            if should_flush:
                self._flush_logs(task_id, payload_json)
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

        def emit_token(delta: str) -> None:
            if not delta:
                return
            safe_delta = _redact_line(delta, runtime_config_obj)
            self.event_bus.publish(
                "task.token",
                {
                    "task_id": task_id,
                    "delta": safe_delta,
                    "section_id": task.scope.section_id,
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
                invalidated = ["/api/tasks"]
                if worktree_rel is not None:
                    invalidated.append("/api/worktrees")
                self.event_bus.publish_invalidated(invalidated)

            try:
                runtime_path, runtime_config_obj = load_runtime_config(self.workspace)
            except AgentRunError as exc:
                if exc.code != "ERR_AGENT_CONFIG_MISSING":
                    raise
                runtime_path = self.workspace / DEFAULT_RUNTIME_PATH
                runtime_config_obj = AgentRuntimeConfig(default_runner=task.runner)
            if (
                binding
                and fingerprint(self.workspace, task.runner, runtime_config_obj) != binding[0]
            ):
                raise TaskError("ERR_TASK_PREVIEW_CHANGED", "发送前接收方变化，已取消。")

            if binding and task.runner != AgentRunnerKind.OPENAI_COMPAT:
                from paperflow.core.agent_programs import mode as transport_mode

                if transport_mode(task.runner, runtime_config_obj) != "template":
                    if binding[1] == "unavailable":
                        raise TaskError("ERR_TASK_RUNNER_UNAVAILABLE", "请重新选择接收程序。")
                    runtime_config_obj = runtime_config_obj.model_copy(deep=True)
                    runtime_config_obj._confirmed_call_key = binding[0]
                    runtime_config_obj.runner_paths[task.runner] = binding[1]

            if binding or task.scope.materials.model_fields_set:
                runtime_config_obj._restricted_materials = True

            # Non-blocking audit skills run deterministic/heuristic AuditManager pass
            if task.skill in _NON_WORKTREE_SKILLS:
                self._run_audit_skill(
                    task,
                    prompt=prompt,
                    runtime_path=runtime_path,
                    runtime_config=runtime_config_obj,
                    live=live,
                    emit_log=emit_log,
                    emit_token=emit_token,
                    snapshot_logs_json=snapshot_logs_json,
                )
                terminal_emitted = True
                return

            assert wt_abs is not None
            assert base_commit is not None
            emit_log("system", f"已在隔离工作区启动 {task.runner.value} 执行 {task.skill.value}")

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
                    logs_json=snapshot_logs_json(),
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
                        logs_json=snapshot_logs_json(),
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
                runner=task.runner,
                model=task.model,
                token_callback=emit_token,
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
            rebuttal_text_only = False
            rebuttal_reply_written = False
            reply_marker = _REBUTTAL_REPLY_RE.search(result.output_text)
            manuscript_output = _REBUTTAL_REPLY_RE.sub("", result.output_text)
            if wt_dirty.returncode == 0 and not wt_dirty.stdout.strip():
                if (
                    task.skill is AgentSkill.REBUTTAL_DRAFT
                    and not _extract_candidate_markdown(manuscript_output)
                    and not _has_file_candidate_protocol(result.output_text)
                    and result.output_text.strip()
                ):
                    rebuttal_text_only = True
                else:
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
                    wt_abs / rel,
                    original,
                    task.scope.selection.start,
                    task.scope.selection.end,
                )

            reply_text = ""
            item_id = task.scope.rebuttal_item_id
            if item_id and rebuttal_version is not None:
                if reply_marker or rebuttal_text_only:
                    reply_text = _extract_rebuttal_reply_text(result.output_text)
                if not reply_text:
                    raise AgentRunError(
                        "ERR_AGENT_OUTPUT_INVALID",
                        "写作引擎没有交付可识别的回复草稿。",
                        "请按任务中的回复边界标记重新生成。",
                    )

            if not rebuttal_text_only:
                wt_done, hunks = finalize_worktree_diff(self.workspace, task_id)

            if reply_text and item_id and rebuttal_version is not None:
                try:
                    rebuttal_engine.update_item(
                        self.workspace,
                        UUID(item_id),
                        RebuttalItemUpdate(expected_version=rebuttal_version, reply=reply_text),
                    )
                    rebuttal_reply_written = True
                except rebuttal_engine.RebuttalError as exc:
                    if exc.code != "ERR_REBUTTAL_NO_CHANGES":
                        raise AgentRunError(
                            exc.code,
                            "审稿意见已发生变化或无法保存回复草稿。",
                            "请查看当前意见和回复，再决定是否重新生成。",
                        ) from exc

            if rebuttal_text_only:
                cleanup_worktree(self.workspace, task_id, status=WorktreeStatus.REJECTED)
                finished_at = _now_iso()
                summary = _redact_line(result.output_text.strip()[:1000], runtime_config_obj)
                self._update_task_row(
                    task_id,
                    status=AgentTaskStatus.SUCCEEDED,
                    finished_at=finished_at,
                    summary=summary,
                    clear_worktree=True,
                    logs_json=snapshot_logs_json(),
                )
                invalidated = ["/api/tasks", "/api/worktrees"]
                if rebuttal_reply_written:
                    invalidated.append("/api/rebuttal")
                with self.event_bus.barrier():
                    self.event_bus.publish(
                        "task.completed",
                        {
                            "task_id": task_id,
                            "status": "succeeded",
                            "worktree_task_id": None,
                            "summary": summary,
                            "rebuttal_item_id": task.scope.rebuttal_item_id,
                        },
                        task_id=task_id,
                    )
                    self.event_bus.publish_invalidated(invalidated)
                terminal_emitted = True
                return

            if rebuttal_reply_written:
                self.event_bus.publish_invalidated(["/api/rebuttal"])
            finished_at = _now_iso()
            summary = f"生成 {len(hunks)} 处块级修订候选"
            self._update_task_row(
                task_id,
                status=AgentTaskStatus.SUCCEEDED,
                finished_at=finished_at,
                summary=summary,
                logs_json=snapshot_logs_json(),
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
                cleaned = (
                    cleanup_worktree(self.workspace, task_id, status=WorktreeStatus.ABORTED)
                    if wt_abs is not None
                    else True
                )
                self._update_task_row(
                    task_id,
                    status=AgentTaskStatus.ABORTED,
                    finished_at=finished_at,
                    clear_permission_prompt=True,
                    logs_json=snapshot_logs_json(),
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
                    invalidated = ["/api/tasks"]
                    if wt_abs is not None:
                        invalidated.append("/api/worktrees")
                    if released:
                        invalidated.append("/api/annotations")
                    self.event_bus.publish_invalidated(invalidated)
                terminal_emitted = True
            else:
                cleaned = (
                    cleanup_worktree(self.workspace, task_id, status=WorktreeStatus.FAILED)
                    if wt_abs is not None
                    else True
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
                    logs_json=snapshot_logs_json(),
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
                    invalidated = ["/api/tasks"]
                    if wt_abs is not None:
                        invalidated.append("/api/worktrees")
                    if released:
                        invalidated.append("/api/annotations")
                    self.event_bus.publish_invalidated(invalidated)
                terminal_emitted = True
        except (DocumentError, WorktreeError, PaperFlowError) as exc:
            finished_at = _now_iso()
            released = release_bundled_annotations(self.workspace, task_id)
            cleaned = (
                cleanup_worktree(self.workspace, task_id, status=WorktreeStatus.FAILED)
                if wt_abs is not None
                else True
            )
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
                logs_json=snapshot_logs_json(),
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
                invalidated = ["/api/tasks"]
                if wt_abs is not None:
                    invalidated.append("/api/worktrees")
                if released:
                    invalidated.append("/api/annotations")
                self.event_bus.publish_invalidated(invalidated)
            terminal_emitted = True
        except Exception as exc:  # pragma: no cover - defensive cleanup
            finished_at = _now_iso()
            released = release_bundled_annotations(self.workspace, task_id)
            cleaned = (
                cleanup_worktree(self.workspace, task_id, status=WorktreeStatus.FAILED)
                if wt_abs is not None
                else True
            )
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
                logs_json=snapshot_logs_json(),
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
                invalidated = ["/api/tasks"]
                if wt_abs is not None:
                    invalidated.append("/api/worktrees")
                if released:
                    invalidated.append("/api/annotations")
                self.event_bus.publish_invalidated(invalidated)
            terminal_emitted = True
        finally:
            if not terminal_emitted and live.cancel_event.is_set() and wt_abs is not None:
                cleanup_worktree(self.workspace, task_id, status=WorktreeStatus.ABORTED)
            live.done_event.set()
            with self._lock:
                self._live.pop(task_id, None)

    def _run_audit_skill(
        self,
        task: AgentTask,
        *,
        prompt: str,
        runtime_path: Path,
        runtime_config: AgentRuntimeConfig,
        live: _LiveExecution,
        emit_log: Callable[[str, str], None],
        emit_token: Callable[[str], None],
        snapshot_logs_json: Callable[[], str],
    ) -> None:
        task_id = task.task_id
        mode = "fact_check" if task.skill is AgentSkill.FACT_CHECK else "reviewer_attack"
        emit_log("system", f"正在执行非阻塞核验（{task.skill.value}）")

        audit_mgr = AuditManager(self.workspace, self.event_bus)
        try:
            with annotation_bookkeeping():
                audit_mgr._audit_current_document(
                    file_path=task.scope.file_path,
                    section_id=task.scope.section_id,
                    mode=mode,
                    task_id=None,
                    candidate_task_id=None,
                )
        finally:
            audit_mgr.shutdown()

        if live.cancel_event.is_set():
            raise AgentRunError("ERR_AGENT_CANCELLED", "任务已中止。")

        summary = f"已完成非阻塞核验（{task.skill.value}）"
        runner_available, _ = _is_runner_available(self.workspace, task.runner)
        if (
            runner_available
            and not runtime_config.command
            and task.runner != AgentRunnerKind.OPENAI_COMPAT
        ):
            from paperflow.core.agent_programs import identify
            from paperflow.core.agent_programs import mode as execution_mode

            runner_available = (
                execution_mode(task.runner, runtime_config) == "exec"
                and identify(task.runner, runtime_config).verified_readonly
            )
            if not runner_available:
                summary += "，未确认只读能力，已跳过外部补充分析"
        if runner_available:
            emit_log("system", f"正在调用 {task.runner.value} 生成补充核验分析")
            protected_before = _snapshot_audit_protected_files(self.workspace)
            ro_dir = _prepare_readonly_audit_dir(self.workspace, task_id)
            try:
                result = run_agent(
                    self.workspace,
                    prompt,
                    runtime_config=(runtime_path, runtime_config),
                    slot_id=None,
                    cancellation=live.cancel_event,
                    progress=lambda msg: emit_log("system", msg),
                    permission=_deny_all_permissions,
                    working_dir_override=ro_dir,
                    stream_callback=emit_log,
                    runner=task.runner,
                    model=task.model,
                    token_callback=emit_token,
                    read_only=True,
                )
            finally:
                _rmtree_readonly_safe(ro_dir)
                protected_after = _snapshot_audit_protected_files(self.workspace)
                if protected_before != protected_after:
                    raise AgentRunError(
                        "ERR_DOC_VERSION_CONFLICT",
                        "核验期间文稿版本发生变化，已丢弃原版本的补充分析。",
                        "请对当前文稿重新执行核验。",
                    )
            if result.output_text.strip():
                summary = _redact_line(result.output_text.strip()[:1000], runtime_config)

        finished_at = _now_iso()
        self._update_task_row(
            task_id,
            status=AgentTaskStatus.SUCCEEDED,
            finished_at=finished_at,
            summary=summary,
            logs_json=snapshot_logs_json(),
        )
        with self.event_bus.barrier():
            self.event_bus.publish(
                "task.completed",
                {
                    "task_id": task_id,
                    "status": "succeeded",
                    "worktree_task_id": None,
                    "summary": summary,
                },
                task_id=task_id,
            )
            self.event_bus.publish_invalidated(["/api/tasks", "/api/audit/annotations"])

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
