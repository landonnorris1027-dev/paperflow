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
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any, Literal, cast
from uuid import UUID, uuid4

from paperflow.annotations import release_bundled_annotations
from paperflow.audit_async import AuditManager, annotation_bookkeeping
from paperflow.core.agent_runner import (
    DEFAULT_RUNTIME_PATH,
    MAX_MULTIMODAL_IMAGE_BYTES,
    RASTER_IMAGE_MIMES,
    AgentImageAttachment,
    AgentRunError,
    AgentRunResult,
    infer_command_runner,
    load_runtime_config,
    probe_runner,
    redact_base64_images,
    run_agent,
)
from paperflow.core.agent_status import fingerprint
from paperflow.core.db import (
    PaperFlowError,
    connect_database,
    database_path,
    init_workspace,
    resolve_workspace,
)
from paperflow.core.db_migrate import ensure_v2_m2_schema
from paperflow.core.events import WorkspaceEventBus
from paperflow.core.models import (
    AgentPermissionChoice,
    AgentPermissionPrompt,
    AgentRunnerKind,
    AgentRuntimeConfig,
    AgentSelectionRange,
    AgentSkill,
    AgentTask,
    AgentTaskFigureRecord,
    AgentTaskImageProvenance,
    AgentTaskPermissionPrompt,
    AgentTaskScope,
    AgentTaskStatus,
    DispatchPreview,
    RebuttalItemRecord,
    TaskErrorDetail,
    WorktreeStatus,
)
from paperflow.drafting import (
    CandidateCoverageError,
    DocumentError,
    DocumentState,
    FullDocPlan,
    apply_eol_text,
    assemble_segmented_files,
    atomic_write_bytes,
    build_drafting_prompt,
    build_full_document_plan,
    build_segment_prompt,
    detect_eol_bytes,
    get_document_section,
    list_manuscript_paths,
    load_document,
    normalize_lf,
    sha256_lf,
    validate_candidate_coverage,
    validate_manuscript_rel_path,
)
from paperflow.engines import rebuttal as rebuttal_engine
from paperflow.selection import (
    MarkdownSelection,
    SelectionRelocationError,
    capture_selection_context,
    prepare_markdown_selection,
    resolve_selection_anchor,
)
from paperflow.worktree import (
    WorktreeError,
    _is_pid_alive,
    cleanup_worktree,
    create_worktree_task,
    finalize_worktree_diff,
    get_worktree_task,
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
_MAX_RESULT_PREVIEW_CHARS = 8000
_DEFAULT_LEASE_TTL_SECONDS = 10.0
_DEFAULT_HEARTBEAT_INTERVAL_SECONDS = 2.0
# Match the same keys in structured errors, JSON log strings and plain diagnostics.
_SECRET_KEY = (
    r"authorization|api[-_ ]?key|(?:access|refresh|auth|api|id|session)[-_ ]?token|"
    r"password|credential|(?:client[-_ ]?)?secret|(?:device|auth|user)[-_ ]?code"
)
_SECRET_FIELD = re.compile(rf"(?:{_SECRET_KEY}|token)", re.I)
_CREDENTIAL_LINE_RE = re.compile(
    rf"(?im)^.*(?:bearer\s+|(?:{_SECRET_KEY}|[\x22']token)\s*[\x22']?\s*[:=]"
    r"|\btoken\s*[:=]\s*[\x22']).*$"
)
_TOKEN_RE = re.compile(r"\b(?:sk-[A-Za-z0-9_-]{12,}|gh[pousr]_[A-Za-z0-9]{20,})\b")
_QUERY_SECRET_RE = re.compile(
    r"(?i)((?:[?&](?:api_key|access_token|code|secret|password)=|"
    r"\btoken[\x22']?\s*[:=]\s*[\x22']?))[^&\s\x22']+"
)
_SEGMENT_RETRYABLE_ERRORS = frozenset(
    {"ERR_AGENT_TIMEOUT", "ERR_AGENT_EXIT", "ERR_AGENT_START", "ERR_AGENT_OUTPUT_MISSING"}
)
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
    attempt_token: str = ""
    cancel_event: threading.Event = field(default_factory=threading.Event)
    done_event: threading.Event = field(default_factory=threading.Event)
    future: Future[None] | None = None
    perm_event: threading.Event | None = None
    perm_request_id: str | None = None
    perm_decision: AgentPermissionChoice | None = None
    perm_deadline: float = 0.0


def _now_iso() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds").replace("+00:00", "Z")


def _configured_lease_ttl() -> float:
    raw = os.environ.get("PAPERFLOW_TASK_LEASE_TTL", "").strip()
    if raw:
        with suppress(ValueError):
            val = float(raw)
            if val >= 0.4:
                return val
    return _DEFAULT_LEASE_TTL_SECONDS


def _configured_heartbeat_interval(lease_ttl: float) -> float:
    raw = os.environ.get("PAPERFLOW_TASK_HEARTBEAT_INTERVAL", "").strip()
    if raw:
        with suppress(ValueError):
            val = float(raw)
            if val >= 0.05:
                return min(val, lease_ttl / 2.0)
    return min(_DEFAULT_HEARTBEAT_INTERVAL_SECONDS, lease_ttl / 3.0)


def _redact_line(line: str, config: AgentRuntimeConfig | None) -> str:
    cleaned = redact_base64_images(line)
    cleaned = _CREDENTIAL_LINE_RE.sub("[redacted]", cleaned)
    cleaned = _TOKEN_RE.sub("[redacted]", cleaned)
    cleaned = _QUERY_SECRET_RE.sub(r"\1[redacted]", cleaned)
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
        return {
            str(k): "[redacted]" if _SECRET_FIELD.fullmatch(str(k)) else _redact_value(v, config)
            for k, v in val.items()
        }
    if isinstance(val, (list, tuple)):
        return [_redact_value(v, config) for v in val]
    return val


def _redact_details(
    details: dict[str, object] | None,
    config: AgentRuntimeConfig | None,
) -> dict[str, object] | None:
    if not details:
        return None
    return cast(dict[str, object], _redact_value(details, config))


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
    if a.rebuttal_item_id and b.rebuttal_item_id and a.rebuttal_item_id == b.rebuttal_item_id:
        return True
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
) -> set[str]:
    if not output_text.strip():
        raise AgentRunError("ERR_AGENT_OUTPUT_INVALID", "写作引擎返回了空候选。")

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
        written: set[str] = set()
        for rel, content_lf in multi_files.items():
            dst = worktree_abs / rel
            eol = detect_eol_bytes(dst.read_bytes()) if dst.is_file() else "\n"
            staged.append((dst, apply_eol_text(content_lf, eol).encode("utf-8")))
            written.add(rel)
        for dst, payload in staged:
            atomic_write_bytes(dst, payload)
        return written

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
        return {rel}

    if scope.section_id is not None:
        section, _, _ = get_document_section(worktree_abs, scope.section_id)
        target = worktree_abs / section.file_path
        if target.is_file():
            orig_bytes = target.read_bytes()
            eol = detect_eol_bytes(orig_bytes)
            lines = normalize_lf(orig_bytes.decode("utf-8")).split("\n")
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
            atomic_write_bytes(target, apply_eol_text("\n".join(new_lines), eol).encode("utf-8"))
            return {section.file_path}

    if target_files:
        rel = target_files[0]
        target = worktree_abs / rel
        eol = detect_eol_bytes(target.read_bytes()) if target.is_file() else "\n"
        atomic_write_bytes(
            target, apply_eol_text(candidate + "\n", eol).encode("utf-8")
        )
        return {rel}
    return set()


def _write_selection(target: Path, selection: MarkdownSelection, candidate: str) -> None:
    try:
        text = selection.replace(candidate)
    except ValueError as exc:
        raise AgentRunError("ERR_AGENT_OUTPUT_INVALID", "候选没有保留选区内的章节锚点。") from exc
    eol = detect_eol_bytes(target.read_bytes()) if target.is_file() else "\n"
    atomic_write_bytes(target, apply_eol_text(text, eol).encode("utf-8"))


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


def _initial_image_provenance(outgoing: dict[str, Any]) -> AgentTaskImageProvenance | None:
    figs_raw = outgoing.get("figures")
    if not isinstance(figs_raw, list) or not figs_raw:
        return None
    cap_raw = outgoing.get("image_capability")
    cap = cap_raw if isinstance(cap_raw, dict) else {}
    records: list[AgentTaskFigureRecord] = []
    meta_only: list[str] = []
    for item in figs_raw:
        if not isinstance(item, dict) or not item.get("key"):
            continue
        delivery = str(item.get("delivery") or "metadata_only")
        if delivery not in {"multimodal_image", "readonly_tool", "metadata_only", "unavailable"}:
            delivery = "metadata_only"
        key = str(item["key"])
        if delivery == "metadata_only":
            meta_only.append(key)
        records.append(
            AgentTaskFigureRecord(
                fig_key=key,
                fig_number=int(item.get("fig_number") or (len(records) + 1)),
                mime_type=str(item.get("mime_type") or ""),
                sha256=str(item.get("sha256") or ""),
                byte_size=int(item.get("byte_size") or 0),
                delivery=cast(
                    Literal["multimodal_image", "readonly_tool", "metadata_only", "unavailable"],
                    delivery,
                ),
                fallback_reason=str(item.get("fallback_reason") or ""),
            )
        )
    if not records:
        return None
    delivery_mode = str(cap.get("delivery_mode") or "none")
    if delivery_mode not in {
        "none",
        "multimodal_image",
        "readonly_tool",
        "metadata_only",
        "mixed",
        "unavailable",
    }:
        delivery_mode = "metadata_only"
    return AgentTaskImageProvenance(
        image_input_mode=cast(
            Literal[
                "none",
                "multimodal_image",
                "readonly_tool",
                "metadata_only",
                "mixed",
                "unavailable",
            ],
            delivery_mode,
        ),
        selected_figures=records,
        transmitted_figures=[],
        tool_authorized=False,
        tool_authorized_figures=[],
        tool_invoked=False,
        tool_read_figures=[],
        metadata_only_figures=meta_only,
        model_returned=False,
        warning_message=str(cap.get("warning_message") or ""),
    )


def _as_str_list(raw: object) -> list[str]:
    if not isinstance(raw, (list, tuple, set)):
        return []
    return [str(k) for k in raw if str(k).strip()]


def _finalize_image_provenance(
    initial: AgentTaskImageProvenance | None,
    result: AgentRunResult | None,
    *,
    model_returned: bool,
) -> AgentTaskImageProvenance | None:
    if initial is None:
        return None
    ident = result.identity if result is not None else {}
    transmitted = _as_str_list(ident.get("transmitted_figures"))
    tool_authorized = bool(ident.get("tool_authorized")) or initial.tool_authorized
    raw_auth = ident.get("tool_authorized_figures")
    tool_authorized_figs = (
        _as_str_list(raw_auth) if raw_auth is not None else list(initial.tool_authorized_figures)
    )
    tool_read = _as_str_list(ident.get("tool_read_figures"))
    tool_invoked = bool(ident.get("tool_invoked")) or bool(tool_read)
    return initial.model_copy(
        update={
            "transmitted_figures": transmitted,
            "tool_authorized": tool_authorized,
            "tool_authorized_figures": tool_authorized_figs,
            "tool_invoked": tool_invoked,
            "tool_read_figures": tool_read,
            "model_returned": model_returned,
        }
    )


def _figure_delivery_for_runner(
    *,
    runner: AgentRunnerKind | None,
    transport_mode: str | None,
    mime_type: str,
    file_exists: bool,
    byte_size: int,
) -> tuple[Literal["multimodal_image", "readonly_tool", "metadata_only", "unavailable"], str]:
    if not file_exists:
        return "unavailable", "原图文件在工作区 figures/ 中缺失或无法读取。"
    if byte_size > MAX_MULTIMODAL_IMAGE_BYTES:
        return "metadata_only", "图片超过 10 MiB 传输上限，已降级为仅传递图题与文字元信息。"
    if mime_type.lower() not in RASTER_IMAGE_MIMES:
        return (
            "metadata_only",
            f"格式 {mime_type} 不支持直接视觉读取，仅传递图题、尺寸与文字元信息。",
        )
    if runner == AgentRunnerKind.OPENAI_COMPAT and (transport_mode in {None, "http"}):
        return "multimodal_image", ""
    if runner == AgentRunnerKind.CODEX and transport_mode in {"exec", "app_server"}:
        return "multimodal_image", ""
    if (
        runner in (AgentRunnerKind.OPENCODE, AgentRunnerKind.ANTIGRAVITY)
        and transport_mode == "acp"
    ):
        return "readonly_tool", ""
    if transport_mode == "template":
        return (
            "metadata_only",
            "自定义命令模板无法确认读图通道，仅传递图题与文字元信息。",
        )
    return (
        "metadata_only",
        "所选引擎当前运行模式不支持直接读图，仅传递图题、尺寸与文字元信息。",
    )


def _collect_figure_context(
    workspace: Path,
    *,
    scope: AgentTaskScope,
    report: dict[str, Any],
    runner: AgentRunnerKind | None = None,
    transport_mode: str | None = None,
    attachments_out: list[AgentImageAttachment] | None = None,
) -> list[str]:
    db_file = database_path(workspace)
    requested = list(dict.fromkeys(scope.figure_keys))
    if not requested:
        report.setdefault(
            "image_capability",
            {
                "delivery_mode": "none",
                "selected_count": 0,
                "transmitted_count": 0,
                "tool_authorized_count": 0,
                "metadata_only_count": 0,
                "unavailable_count": 0,
                "can_read_image": False,
                "warning_message": "",
            },
        )
        return []
    if not db_file.is_file():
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

    figures_root = (workspace / "figures").resolve()
    transmitted_count = 0
    tool_authorized_count = 0
    metadata_only_count = 0
    unavailable_count = 0
    warnings: list[str] = []

    for key in requested:
        entry = by_key.get(key)
        if entry is None:
            unavailable_count += 1
            report["omitted"].append("missing_figure:" + key)
            continue
        fig_num, row = entry
        rel_path = str(row["file_path"] or "")
        mime_type = str(row["mime_type"] or "").strip() or "application/octet-stream"
        abs_path = (workspace / rel_path).resolve() if rel_path else Path()
        file_exists = bool(
            rel_path
            and abs_path.is_relative_to(workspace.resolve())
            and abs_path.is_relative_to(figures_root)
            and not abs_path.is_symlink()
            and abs_path.is_file()
        )
        byte_size = 0
        file_sha = "missing"
        if file_exists:
            byte_size = abs_path.stat().st_size
            with abs_path.open("rb") as stream:
                file_sha = hashlib.file_digest(stream, "sha256").hexdigest()

        delivery, fallback_reason = _figure_delivery_for_runner(
            runner=runner,
            transport_mode=transport_mode,
            mime_type=mime_type,
            file_exists=file_exists,
            byte_size=byte_size,
        )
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
            f"- [Fig:{key}] (Fig. {fig_num}, path: {rel_path}, "
            f"type: {mime_type}, {dims}, {dpi}): caption={caption!r}"
        )
        if summary:
            line += f", ai_summary={summary!r}"
        if delivery == "multimodal_image":
            line += " [delivery=multimodal_image]"
            transmitted_count += 1
            if attachments_out is not None and file_exists:
                attachments_out.append(
                    AgentImageAttachment(
                        fig_key=key,
                        fig_number=fig_num,
                        file_path=abs_path,
                        rel_path=rel_path,
                        mime_type=mime_type,
                        byte_size=byte_size,
                        sha256=file_sha,
                        caption=caption,
                    )
                )
        elif delivery == "readonly_tool":
            line += " [delivery=readonly_tool; call read_figure_image(fig_key) to inspect pixels]"
            tool_authorized_count += 1
            if attachments_out is not None and file_exists:
                attachments_out.append(
                    AgentImageAttachment(
                        fig_key=key,
                        fig_number=fig_num,
                        file_path=abs_path,
                        rel_path=rel_path,
                        mime_type=mime_type,
                        byte_size=byte_size,
                        sha256=file_sha,
                        caption=caption,
                    )
                )
        elif delivery == "metadata_only":
            line += " [delivery=metadata_only]"
            metadata_only_count += 1
            if fallback_reason and fallback_reason not in warnings:
                warnings.append(fallback_reason)
        else:
            line += " [delivery=unavailable]"
            unavailable_count += 1
            if fallback_reason and fallback_reason not in warnings:
                warnings.append(fallback_reason)

        lines.append(line)
        report["figures"].append(
            {
                "key": key,
                "fig_number": fig_num,
                "delivery": delivery,
                "content": line,
                "sha256": file_sha,
                "mime_type": mime_type,
                "byte_size": byte_size,
                "caption": caption,
                "fallback_reason": fallback_reason,
            }
        )

    modes_present = {
        str(item["delivery"])
        for item in report.get("figures", [])
        if isinstance(item, dict) and item.get("delivery")
    }
    if not modes_present:
        overall_mode = "none" if unavailable_count == 0 else "unavailable"
    elif len(modes_present) == 1:
        overall_mode = next(iter(modes_present))
    else:
        overall_mode = "mixed"
    report["image_capability"] = {
        "delivery_mode": overall_mode,
        "selected_count": len(requested),
        "transmitted_count": transmitted_count,
        "tool_authorized_count": tool_authorized_count,
        "metadata_only_count": metadata_only_count,
        "unavailable_count": unavailable_count,
        "can_read_image": (transmitted_count > 0 or tool_authorized_count > 0),
        "warning_message": " ".join(warnings),
    }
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


def _collect_rebuttal_context(
    workspace: Path,
    instruction: str,
    all_reviews: bool,
    *,
    round_id: str | None = None,
) -> list[str]:
    from paperflow.engines.rebuttal import RebuttalError, list_items, list_rounds

    try:
        rounds = list_rounds(workspace)
        if round_id is not None:
            rounds = [r for r in rounds if str(r.round_id) == round_id]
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


def _resolve_rebuttal_target(
    workspace: Path,
    skill: AgentSkill,
    scope: AgentTaskScope,
    *,
    require_explicit: bool,
    confirming: bool = False,
) -> tuple[AgentTaskScope, RebuttalItemRecord | None, dict[str, Any] | None]:
    if skill is not AgentSkill.REBUTTAL_DRAFT:
        if (
            scope.rebuttal_item_id
            or scope.rebuttal_round_id
            or scope.rebuttal_mode is not None
            or scope.rebuttal_expected_version is not None
        ):
            raise TaskError("ERR_REQUEST_INVALID", "仅审稿回复任务可关联审稿轮次或审稿意见。")
        return scope, None, None

    if scope.rebuttal_item_id:
        if scope.rebuttal_mode == "standalone":
            raise TaskError("ERR_REQUEST_INVALID", "独立草稿不能同时指定写回条目。")
        try:
            item_uuid = UUID(scope.rebuttal_item_id)
            item = rebuttal_engine.show_item(workspace, item_uuid)
            round_rec = rebuttal_engine.show_round(workspace, item.round_id)
        except (ValueError, rebuttal_engine.RebuttalError) as exc:
            if confirming:
                raise TaskError(
                    "ERR_TASK_PREVIEW_CHANGED",
                    "目标审稿条目或轮次已变化或被删除，请重新确认后再派发。",
                ) from exc
            raise TaskError("ERR_REQUEST_INVALID", "当前工作区没有有效的目标审稿条目。") from exc

        if scope.rebuttal_round_id and str(item.round_id) != scope.rebuttal_round_id:
            if confirming:
                raise TaskError(
                    "ERR_TASK_PREVIEW_CHANGED",
                    "所选审稿条目不属于指定审稿轮次，请重新确认。",
                )
            raise TaskError("ERR_REQUEST_INVALID", "所选审稿条目与审稿轮次不匹配。")

        if (
            scope.rebuttal_expected_version is not None
            and item.version != scope.rebuttal_expected_version
        ):
            if confirming:
                raise TaskError(
                    "ERR_TASK_PREVIEW_CHANGED",
                    "目标审稿条目已被修改，请重新预览并确认后再派发。",
                    details={"current_version": item.version},
                )
            raise TaskError(
                "ERR_REBUTTAL_VERSION_CONFLICT",
                "目标审稿条目已被作者或他人更新，请刷新当前版本后再试。",
                details={"current_version": item.version},
            )

        resolved = scope.model_copy(
            update={
                "rebuttal_round_id": str(item.round_id),
                "rebuttal_item_id": str(item.item_id),
                "rebuttal_mode": "item",
                "rebuttal_expected_version": item.version,
            }
        )
        target_info: dict[str, Any] = {
            "mode": "item",
            "round_id": str(item.round_id),
            "round_name": round_rec.display_name,
            "item_id": str(item.item_id),
            "reviewer": item.reviewer,
            "order": item.order,
            "comment": item.comment,
            "existing_reply": item.reply,
            "treatment": item.treatment.value,
            "expected_version": item.version,
        }
        return resolved, item, target_info

    if scope.rebuttal_mode == "item":
        raise TaskError(
            "ERR_REBUTTAL_TARGET_REQUIRED",
            "已选择写回审稿条目模式，但尚未选择具体审稿条目。",
            "请选择具体审稿条目，或切换为独立回复草稿模式。",
        )

    if scope.rebuttal_mode != "standalone" and require_explicit:
        raise TaskError(
            "ERR_REBUTTAL_TARGET_REQUIRED",
            "发起审稿回复前必须先选择目标审稿轮次与条目，或明确选择生成独立草稿。",
            "不能在未指定目标的情况下成功执行写回。",
        )

    standalone_round: Any | None = None
    if scope.rebuttal_round_id:
        try:
            standalone_round = rebuttal_engine.show_round(workspace, UUID(scope.rebuttal_round_id))
        except (ValueError, rebuttal_engine.RebuttalError) as exc:
            if confirming:
                raise TaskError(
                    "ERR_TASK_PREVIEW_CHANGED",
                    "所选审稿轮次已失效，请重新确认目标。",
                ) from exc
            raise TaskError("ERR_REQUEST_INVALID", "所选审稿轮次不存在。") from exc

    resolved_standalone = scope.model_copy(
        update={
            "rebuttal_round_id": str(standalone_round.round_id) if standalone_round else None,
            "rebuttal_item_id": None,
            "rebuttal_mode": "standalone",
            "rebuttal_expected_version": None,
        }
    )
    standalone_name = (
        standalone_round.display_name if standalone_round else "独立草稿（未绑定轮次）"
    )
    standalone_info: dict[str, Any] = {
        "mode": "standalone",
        "round_id": str(standalone_round.round_id) if standalone_round else None,
        "round_name": standalone_name,
        "item_id": None,
        "reviewer": None,
        "order": None,
        "comment": None,
        "existing_reply": None,
        "treatment": None,
        "expected_version": None,
    }
    return resolved_standalone, None, standalone_info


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
    runner: AgentRunnerKind | None = None,
    transport_mode: str | None = None,
    attachments_out: list[AgentImageAttachment] | None = None,
) -> str:
    extra: list[str] = []
    extra.extend(_skill_guidance(skill, instruction))

    fig_lines = _collect_figure_context(
        workspace,
        scope=scope,
        report=report,
        runner=runner,
        transport_mode=transport_mode,
        attachments_out=attachments_out,
    )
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
            workspace,
            instruction,
            scope.materials.include_reviews,
            round_id=scope.rebuttal_round_id,
        )
        if reb_lines:
            report["automatic"].append("review_comments")
        if scope.rebuttal_mode == "standalone":
            extra.extend(
                [
                    "",
                    "## Standalone Rebuttal Draft Mode",
                    "Generate an independent rebuttal reply draft inside the reply markers only "
                    "(without overwriting any specific review item unless assigned later).",
                ]
            )
        if reb_lines:
            extra.extend(["", "## Rebuttal Rounds & Reviewer Comments", *reb_lines])

    if not extra:
        return base_prompt
    return base_prompt.rstrip() + "\n\n" + "\n".join(extra).strip() + "\n"


def _future_iso(seconds: float) -> str:
    return (
        (datetime.now(UTC) + timedelta(seconds=seconds))
        .isoformat(timespec="seconds")
        .replace("+00:00", "Z")
    )


def _is_pure_text_runner(runner: AgentRunnerKind, runtime: AgentRuntimeConfig | None) -> bool:
    """Return True when the runner has no local worktree filesystem access."""

    if runner in (AgentRunnerKind.OPENAI_COMPAT, AgentRunnerKind.GROK):
        return True
    if runtime is not None and runtime.command:
        # Custom shell/command templates may edit files directly OR emit stdout markers.
        # Full-document prompts always include complete content unless segmented is requested.
        return False
    return False


_TASK_EXTRA_COLUMNS: tuple[tuple[str, str], ...] = (
    ("owner_instance_id", "TEXT"),
    ("attempt_token", "TEXT"),
    ("lease_expires_at", "TEXT"),
    ("recovery_state", "TEXT NOT NULL DEFAULT 'none'"),
    ("cancel_requested", "INTEGER NOT NULL DEFAULT 0"),
    ("warnings_json", "TEXT NOT NULL DEFAULT '[]'"),
    ("result_preview", "TEXT NOT NULL DEFAULT ''"),
    ("image_provenance_json", "TEXT"),
    ("confirmed_model", "TEXT"),
)


def _ensure_task_runtime_schema(conn: sqlite3.Connection) -> None:
    """Idempotently add Batch 3 runtime columns and task_instances table to a v2 DB."""

    cols = {
        str(row["name"])
        for row in conn.execute("PRAGMA table_info(agent_tasks)").fetchall()
    }
    has_inst = (
        conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='task_instances'"
        ).fetchone()
        is not None
    )
    missing_cols = [(name, ddl) for name, ddl in _TASK_EXTRA_COLUMNS if name not in cols]
    if not missing_cols and has_inst:
        return
    conn.execute("BEGIN IMMEDIATE")
    try:
        cols_now = {
            str(row["name"])
            for row in conn.execute("PRAGMA table_info(agent_tasks)").fetchall()
        }
        for name, ddl in _TASK_EXTRA_COLUMNS:
            if name not in cols_now:
                conn.execute(f"ALTER TABLE agent_tasks ADD COLUMN {name} {ddl}")
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS task_instances (
                instance_id TEXT PRIMARY KEY,
                pid INTEGER NOT NULL,
                mode TEXT NOT NULL DEFAULT 'web',
                started_at TEXT NOT NULL,
                heartbeat_at TEXT NOT NULL,
                lease_expires_at TEXT NOT NULL,
                status TEXT NOT NULL DEFAULT 'active'
            )
            """
        )
        conn.execute("COMMIT")
    except BaseException:
        if conn.in_transaction:
            conn.execute("ROLLBACK")
        raise


def _resolve_scope_selection(
    document: DocumentState,
    scope: AgentTaskScope,
) -> tuple[AgentTaskScope, dict[str, Any]]:
    """Resolve and verify selection anchors against ``document``, re-anchoring when shifted."""

    sel = scope.selection
    if sel is None:
        return scope, {"reanchored": False, "relocation_status": "none"}

    # A section id from a previous version must not override the selected file.
    scope = scope.model_copy(update={"section_id": None})
    if not scope.file_path and len(document.files) > 1:
        raise TaskError(
            "ERR_SELECTION_RELOCATE_REQUIRED",
            "多文件文稿缺少选区所属文件，请重新选区。",
            details={"relocation_status": "ambiguous_file", "can_reselect": True},
        )
    rel_path = scope.file_path or (document.files[0] if document.files else None)
    if not rel_path or rel_path not in document.file_contents:
        raise TaskError(
            "ERR_SELECTION_RELOCATE_REQUIRED",
            f"原选区所在文稿（{rel_path or '未知'}）已不存在或已被删除，请在当前文稿中重新选区。",
            "请在编辑器中重新选择目标文本后再试。",
            details={
                "relocation_status": "file_missing",
                "file_path": rel_path,
                "original_selected_text": sel.selected_text or "",
                "original_range": {"start": sel.start, "end": sel.end},
            },
        )

    current_text = normalize_lf(document.file_contents[rel_path])
    current_file_sha = sha256_lf(current_text)

    if sel.selected_text is None and sel.file_sha256 is None and sel.doc_sha256 is None:
        if sel.start < 0 or sel.end <= sel.start or sel.end > len(current_text):
            raise TaskError(
                "ERR_SELECTION_RELOCATE_REQUIRED",
                "所选范围超出当前文稿长度，请重新选区。",
                "请在编辑器中重新选择目标文本后再试。",
                details={
                    "relocation_status": "out_of_bounds",
                    "file_path": rel_path,
                    "original_range": {"start": sel.start, "end": sel.end},
                },
            )
        selected_text, ctx_before, ctx_after = capture_selection_context(
            current_text, sel.start, sel.end
        )
        updated_sel = sel.model_copy(
            update={
                "doc_sha256": document.doc_sha256,
                "file_sha256": current_file_sha,
                "selected_text": selected_text,
                "occurrence_count": current_text.count(selected_text),
                "context_before": ctx_before,
                "context_after": ctx_after,
            }
        )
        updated_scope = scope.model_copy(
            update={"file_path": rel_path, "selection": updated_sel}
        )
        return updated_scope, {"reanchored": False, "relocation_status": "captured"}

    try:
        resolved = resolve_selection_anchor(
            current_text=current_text,
            current_doc_sha256=document.doc_sha256,
            current_file_sha256=current_file_sha,
            file_path=rel_path,
            start=sel.start,
            end=sel.end,
            expected_doc_sha256=sel.doc_sha256,
            selected_text=sel.selected_text,
            occurrence_count=sel.occurrence_count,
            context_before=sel.context_before,
            context_after=sel.context_after,
        )
    except SelectionRelocationError as exc:
        raise TaskError(
            "ERR_SELECTION_RELOCATE_REQUIRED",
            str(exc),
            "请在编辑器中重新选择目标文本后重试。",
            details={
                "relocation_status": exc.reason,
                "file_path": rel_path,
                "original_selected_text": sel.selected_text or "",
                "original_range": {"start": sel.start, "end": sel.end},
                **exc.details,
            },
        ) from exc

    updated_sel = sel.model_copy(
        update={
            "start": resolved.start,
            "end": resolved.end,
            "doc_sha256": document.doc_sha256,
            "file_sha256": current_file_sha,
            "selected_text": resolved.selected_text,
            "occurrence_count": current_text.count(resolved.selected_text),
            "context_before": resolved.context_before,
            "context_after": resolved.context_after,
        }
    )
    updated_scope = scope.model_copy(update={"file_path": rel_path, "selection": updated_sel})
    return updated_scope, {
        "reanchored": resolved.reanchored,
        "relocation_status": resolved.status,
        "old_range": {"start": sel.start, "end": sel.end},
        "new_range": {"start": resolved.start, "end": resolved.end},
    }


def _redact_stored_logs(
    raw_logs: list[dict[str, object]],
    runtime: AgentRuntimeConfig | None,
) -> list[dict[str, object]]:
    redacted: list[dict[str, object]] = []
    for item in raw_logs:
        if not isinstance(item, dict):
            continue
        copy_item = dict(item)
        if "line" in copy_item and isinstance(copy_item["line"], str):
            copy_item["line"] = _redact_line(copy_item["line"], runtime)
        redacted.append(copy_item)
    return redacted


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
    rebuttal_target: dict[str, Any] | None = None,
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

    resolved_scope, relocation_info = _resolve_scope_selection(document, scope)
    if resolved_scope.effort is not None:
        from paperflow.core.model_catalog import validate_effort

        if mode(runner, runtime) == "template" or not validate_effort(
            root, runner, model, resolved_scope.effort
        ):
            raise TaskError(
                "ERR_TASK_PREVIEW_CHANGED" if confirming else "ERR_AGENT_MODEL",
                "当前模型或接入方式不支持此思考强度，请刷新目录后重选。",
            )
    policy = resolved_scope.materials
    explicit_refs = [k for k in dict.fromkeys(refs) if k not in policy.excluded_refs]
    explicit_tables = [k for k in dict.fromkeys(tables) if k not in policy.excluded_tables]
    figures = [
        k for k in dict.fromkeys(resolved_scope.figure_keys) if k not in policy.excluded_figures
    ]
    filtered = resolved_scope.model_copy(update={"figure_keys": figures})
    sel = resolved_scope.selection
    pure_text = (
        _is_pure_text_runner(runner, runtime)
        and skill not in _NON_WORKTREE_SKILLS
        and skill is not AgentSkill.REBUTTAL_DRAFT
    )
    report: dict[str, Any] = {
        "automatic": [],
        "selected": {"refs": explicit_refs, "tables": explicit_tables, "figures": figures},
        "policy": policy.model_dump(mode="json"),
    }
    image_attachments: list[AgentImageAttachment] = []
    runner_mode = mode(runner, runtime)
    base, files = build_drafting_prompt(
        root,
        skill=skill.value,
        instruction=instruction,
        file_path=resolved_scope.file_path,
        section_id=None if sel else resolved_scope.section_id,
        selection_start=sel.start if sel else None,
        selection_end=sel.end if sel else None,
        ref_keys=explicit_refs,
        metric_table_ids=explicit_tables,
        document=document,
        include_context=policy.include_context,
        selection_sources=tuple(policy.context_sources),
        report=report,
        pure_text_mode=pure_text,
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
        runner=runner,
        transport_mode=runner_mode,
        attachments_out=image_attachments,
    )
    full_doc_plan: FullDocPlan | None = None
    if (
        skill not in _NON_WORKTREE_SKILLS
        and resolved_scope.section_id is None
        and sel is None
        and files
    ):
        try:
            full_doc_plan = build_full_document_plan(document, files, pure_text_mode=pure_text)
        except DocumentError:
            full_doc_plan = None
    if full_doc_plan is not None and pure_text and len(full_doc_plan.segments) > 1:
        segment_prompts: list[str] = []
        prior_tail = ""
        for seg in full_doc_plan.segments:
            seg_base = build_segment_prompt(
                root,
                skill=skill.value,
                instruction=instruction,
                segment=seg,
                state=document,
                prior_tail_text=prior_tail,
                ref_keys=explicit_refs,
                metric_table_ids=explicit_tables,
                include_context=policy.include_context and sel is None,
            )
            seg_full = _enrich_prompt(
                root,
                skill=skill,
                instruction=instruction,
                scope=filtered,
                metric_table_ids=explicit_tables,
                report={
                    "automatic": [],
                    "selected": dict(report["selected"]),
                    "policy": dict(report["policy"]),
                    "figures": [],
                    "tables": [],
                    "omitted": [],
                },
                base_prompt=seg_base,
                rebuttal_item=review,
            )
            segment_prompts.append(seg_full)
            prior_tail = seg.original_text
        report["full_doc_strategy"] = "segmented"
        report["segment_digests"] = [sha256_lf(part) for part in segment_prompts]
        full_doc_plan = replace(full_doc_plan, prompts=tuple(segment_prompts))
        prompt = "\n\n".join(segment_prompts)
    elif full_doc_plan is not None:
        report.setdefault("full_doc_strategy", "single_pass")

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
        scope=resolved_scope.model_dump(mode="json"),
        rebuttal_target=rebuttal_target,
        boundary="http_body" if runner == AgentRunnerKind.OPENAI_COMPAT else "cli_input",
        reanchored=bool(relocation_info.get("reanchored", False)),
        relocation_status=str(relocation_info.get("relocation_status", "none")),
        relocation=relocation_info,
    )
    report["receiver_revision"] = hashlib.sha256(
        json.dumps(report["binding"], sort_keys=True).encode("utf-8")
    ).hexdigest()
    report["preview_sha256"] = hashlib.sha256(
        json.dumps(report, sort_keys=True, ensure_ascii=False).encode("utf-8")
    ).hexdigest()
    report["resolved_scope"] = resolved_scope
    report["full_doc_plan"] = full_doc_plan
    report["image_attachments"] = image_attachments
    return report


def _row_to_agent_task(row: sqlite3.Row, runtime: AgentRuntimeConfig | None = None) -> AgentTask:
    keys = set(row.keys())
    perm_raw = row["permission_prompt_json"]
    err_raw = row["error_json"]
    error = None
    if err_raw:
        saved = TaskErrorDetail.model_validate_json(str(err_raw))
        error = TaskErrorDetail(
            error_code=_redact_line(saved.error_code, runtime),
            message=_redact_line(saved.message, runtime),
            hint=_redact_line(saved.hint, runtime),
            details=_redact_details(saved.details, runtime),
        )
    warnings_raw = row["warnings_json"] if "warnings_json" in keys else "[]"
    warnings_list: list[str] = []
    if warnings_raw:
        with suppress(json.JSONDecodeError, TypeError):
            parsed = json.loads(str(warnings_raw))
            if isinstance(parsed, list):
                warnings_list = [_redact_line(str(item), runtime) for item in parsed]
    summary_val = (
        _redact_line(str(row["summary"]), runtime)
        if "summary" in keys and row["summary"]
        else ""
    )
    owner_inst = (
        str(row["owner_instance_id"])
        if "owner_instance_id" in keys and row["owner_instance_id"]
        else None
    )
    raw_rec = (
        str(row["recovery_state"])
        if "recovery_state" in keys and row["recovery_state"]
        else "none"
    )
    recovery_state: Literal["none", "recovering", "recovered"] = (
        cast(Literal["none", "recovering", "recovered"], raw_rec)
        if raw_rec in {"none", "recovering", "recovered"}
        else "none"
    )
    img_prov: AgentTaskImageProvenance | None = None
    if "image_provenance_json" in keys and row["image_provenance_json"]:
        with suppress(Exception):
            img_prov = AgentTaskImageProvenance.model_validate_json(
                str(row["image_provenance_json"])
            )
    return AgentTask(
        task_id=str(row["task_id"]),
        skill=AgentSkill(str(row["skill"])),
        instruction=_redact_line(str(row["instruction"]), runtime),
        runner=AgentRunnerKind(str(row["runner"])),
        model=str(row["model"]) if row["model"] else None,
        confirmed_model=row["confirmed_model"] if "confirmed_model" in set(row.keys()) else None,
        status=AgentTaskStatus(str(row["status"])),
        summary=summary_val,
        warnings=warnings_list,
        image_provenance=img_prov,
        permission_prompt=(
            AgentTaskPermissionPrompt.model_validate_json(str(perm_raw)) if perm_raw else None
        ),
        scope=AgentTaskScope.model_validate_json(str(row["scope_json"])),
        ref_keys=list(json.loads(str(row["ref_keys_json"]))),
        metric_table_ids=list(json.loads(str(row["metric_table_ids_json"]))),
        worktree_task_id=str(row["worktree_task_id"]) if row["worktree_task_id"] else None,
        parent_task_id=str(row["parent_task_id"]) if row["parent_task_id"] else None,
        owner_instance_id=owner_inst,
        recovery_state=recovery_state,
        error=error,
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
        instance_id: str | None = None,
        instance_mode: str = "web",
        lease_ttl_seconds: float | None = None,
    ) -> None:
        self.workspace = resolve_workspace(workspace)
        self.event_bus = event_bus
        self.instance_id = instance_id or f"inst_{uuid4().hex[:12]}"
        self.instance_mode = instance_mode
        self.lease_ttl_seconds = (
            float(lease_ttl_seconds)
            if lease_ttl_seconds is not None and lease_ttl_seconds >= 0.4
            else _configured_lease_ttl()
        )
        self.heartbeat_interval_seconds = _configured_heartbeat_interval(self.lease_ttl_seconds)
        self._executor = ThreadPoolExecutor(max_workers=2, thread_name_prefix="pf-v2-task")
        self._lock = threading.RLock()
        self._live: dict[str, _LiveExecution] = {}
        self._shutdown = False
        self._on_diff_ready = on_diff_ready
        self._hb_stop = threading.Event()
        self._hb_thread: threading.Thread | None = None
        self._last_recovery_stats: dict[str, int] = {
            "recovered_count": 0,
            "skipped_live_count": 0,
        }

    def _open_db(self) -> sqlite3.Connection:
        ensure_v2_m2_schema(self.workspace)
        conn = connect_database(
            database_path(self.workspace),
            load_vector=False,
            must_exist=True,
        )
        _ensure_task_runtime_schema(conn)
        return conn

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
        with suppress(sqlite3.Error):
            _ensure_task_runtime_schema(conn)
        return conn

    def _register_instance_heartbeat(self, conn: sqlite3.Connection | None = None) -> None:
        now = _now_iso()
        lease_exp = _future_iso(self.lease_ttl_seconds)
        pid = os.getpid()
        with self._lock:
            live_tokens = [
                (tid, live.attempt_token)
                for tid, live in self._live.items()
                if live.attempt_token
            ]

        def _write(c: sqlite3.Connection) -> None:
            c.execute("BEGIN IMMEDIATE")
            try:
                c.execute(
                    """
                    INSERT INTO task_instances (
                        instance_id, pid, mode, started_at, heartbeat_at, lease_expires_at, status
                    ) VALUES (?, ?, ?, ?, ?, ?, 'active')
                    ON CONFLICT(instance_id) DO UPDATE SET
                        pid = excluded.pid,
                        mode = excluded.mode,
                        heartbeat_at = excluded.heartbeat_at,
                        lease_expires_at = excluded.lease_expires_at,
                        status = 'active'
                    """,
                    (self.instance_id, pid, self.instance_mode, now, now, lease_exp),
                )
                for tid, token in live_tokens:
                    c.execute(
                        "UPDATE agent_tasks SET lease_expires_at = ? "
                        "WHERE task_id = ? AND owner_instance_id = ? AND attempt_token = ? "
                        "AND status IN ('queued', 'running', 'waiting_permission')",
                        (lease_exp, tid, self.instance_id, token),
                    )
                c.execute("COMMIT")
            except BaseException:
                if c.in_transaction:
                    c.execute("ROLLBACK")
                raise

        if conn is not None:
            _write(conn)
            return
        for attempt in range(5):
            try:
                db_conn = self._open_existing_v2_db()
                if (
                    db_conn is None
                    and (self.workspace / "manuscript").is_dir()
                    and database_path(self.workspace).is_file()
                ):
                    db_conn = self._open_db()
                if db_conn is None:
                    return
                with closing(db_conn):
                    _write(db_conn)
                return
            except sqlite3.OperationalError as exc:
                if attempt < 4 and ("locked" in str(exc).lower() or "busy" in str(exc).lower()):
                    time.sleep(0.03 * (attempt + 1))
                    continue
                raise

    def _poll_cross_instance_cancellations(self) -> None:
        with self._lock:
            live_items = list(self._live.items())
        if not live_items:
            return
        db_conn = self._open_existing_v2_db()
        if db_conn is None:
            return
        with closing(db_conn):
            ids = [tid for tid, _ in live_items]
            placeholders = ",".join("?" for _ in ids)
            rows = db_conn.execute(
                f"SELECT task_id, status, cancel_requested FROM agent_tasks "
                f"WHERE task_id IN ({placeholders})",
                tuple(ids),
            ).fetchall()
        cancelled_ids: set[str] = set()
        for row in rows:
            if int(row["cancel_requested"] or 0) == 1 or str(row["status"]) == "aborted":
                cancelled_ids.add(str(row["task_id"]))
        if not cancelled_ids:
            return
        for tid, live in live_items:
            if tid in cancelled_ids:
                live.cancel_event.set()
                if live.perm_event is not None:
                    live.perm_decision = AgentPermissionChoice.DENY
                    live.perm_event.set()

    def _heartbeat_loop(self) -> None:
        while not self._hb_stop.wait(self.heartbeat_interval_seconds):
            if self._shutdown:
                break
            with suppress(sqlite3.Error, PaperFlowError, OSError):
                self._register_instance_heartbeat()
                self._poll_cross_instance_cancellations()

    def start_instance(self) -> None:
        """Register this instance in SQLite and start the lease/cancel heartbeat loop."""

        with self._lock:
            if self._shutdown:
                return
            with suppress(sqlite3.Error, PaperFlowError, OSError):
                db = database_path(self.workspace)
                if (not db.exists() and db.resolve().is_relative_to(self.workspace)
                        and list_manuscript_paths(self.workspace)):
                    init_workspace(self.workspace)
                self._register_instance_heartbeat()
            if self._hb_thread is None or not self._hb_thread.is_alive():
                self._hb_stop.clear()
                self._hb_thread = threading.Thread(
                    target=self._heartbeat_loop,
                    name=f"pf-hb-{self.instance_id[-6:]}",
                    daemon=True,
                )
                self._hb_thread.start()

    def _ensure_started(self, conn: sqlite3.Connection | None = None) -> None:
        with self._lock:
            if self._shutdown:
                return
            if conn is not None:
                self._register_instance_heartbeat(conn)
            else:
                with suppress(sqlite3.Error, PaperFlowError):
                    self._register_instance_heartbeat()
            if self._hb_thread is None or not self._hb_thread.is_alive():
                self._hb_stop.clear()
                self._hb_thread = threading.Thread(
                    target=self._heartbeat_loop,
                    name=f"pf-hb-{self.instance_id[-6:]}",
                    daemon=True,
                )
                self._hb_thread.start()

    def instance_status_summary(self) -> list[dict[str, object]]:
        """Return currently active non-expired instances for this workspace."""

        conn = self._open_existing_v2_db()
        if conn is None:
            return []
        with closing(conn):
            rows = conn.execute(
                "SELECT instance_id, pid, mode, started_at, heartbeat_at, lease_expires_at, status "
                "FROM task_instances WHERE status = 'active' ORDER BY started_at ASC"
            ).fetchall()
        active: list[dict[str, object]] = []
        for row in rows:
            inst_id = str(row["instance_id"])
            pid = int(row["pid"])
            lease_exp = str(row["lease_expires_at"])
            alive = (
                inst_id == self.instance_id
                or _is_pid_alive(pid)
            )
            if alive:
                active.append(
                    {
                        "instance_id": inst_id,
                        "pid": pid,
                        "mode": str(row["mode"]),
                        "started_at": str(row["started_at"]),
                        "heartbeat_at": str(row["heartbeat_at"]),
                        "lease_expires_at": lease_exp,
                        "is_current": inst_id == self.instance_id,
                    }
                )
        return active

    def recover_stale_tasks(self) -> dict[str, int]:
        """Recover only genuinely dead/orphaned tasks, leaving live instances untouched."""

        conn = self._open_existing_v2_db()
        if conn is None:
            return {"recovered_count": 0, "skipped_live_count": 0}
        recovered = 0
        skipped_live = 0
        with closing(conn):
            self._register_instance_heartbeat(conn)
            now = _now_iso()
            rows = conn.execute(
                "SELECT task_id, worktree_task_id, owner_instance_id, attempt_token, "
                "lease_expires_at, logs_json, recovery_state "
                "FROM agent_tasks WHERE status IN ('queued', 'running', 'waiting_permission')"
            ).fetchall()
            if not rows:
                self._last_recovery_stats = {"recovered_count": 0, "skipped_live_count": 0}
                return dict(self._last_recovery_stats)

            inst_rows = conn.execute(
                "SELECT instance_id, pid, status, lease_expires_at FROM task_instances"
            ).fetchall()
            inst_map = {str(r["instance_id"]): r for r in inst_rows}

            with self._lock:
                local_live_ids = set(self._live.keys())

            stale_instances: set[str] = set()
            recovered_ids: list[str] = []
            released_total = 0

            for row in rows:
                tid = str(row["task_id"])
                wt_id = str(row["worktree_task_id"]) if row["worktree_task_id"] else None
                owner_id = str(row["owner_instance_id"]) if row["owner_instance_id"] else None
                attempt_tok = str(row["attempt_token"] or "")
                task_lease = str(row["lease_expires_at"] or "")
                rec_state = str(row["recovery_state"] or "none")
                if rec_state != "none":
                    continue

                is_live_owner = False
                if owner_id is not None:
                    if owner_id == self.instance_id:
                        is_live_owner = tid in local_live_ids
                    else:
                        inst = inst_map.get(owner_id)
                        if inst is not None and str(inst["status"]) == "active":
                            inst_pid = int(inst["pid"])
                            # Suspend, sleep and SQLite contention can delay a live heartbeat.
                            if _is_pid_alive(inst_pid):
                                is_live_owner = True
                            else:
                                stale_instances.add(owner_id)
                        elif task_lease and task_lease > now and inst is None:
                            # Unknown instance without row: still wait for lease expiry
                            is_live_owner = True
                        else:
                            stale_instances.add(owner_id)

                if is_live_owner:
                    skipped_live += 1
                    continue

                try:
                    existing_logs = json.loads(str(row["logs_json"] or "[]"))
                    if not isinstance(existing_logs, list):
                        existing_logs = []
                except json.JSONDecodeError:
                    existing_logs = []
                recovery_note = {
                    "stream": "system",
                    "line": (
                        f"原运行实例（{owner_id or 'unknown'}）已退出或租约过期，"
                        f"由实例 {self.instance_id} 原子恢复并中止任务。"
                    ),
                    "truncated": False,
                    "timestamp": now,
                }
                next_logs = [*existing_logs[- (_MAX_PERSISTED_LOGS - 1) :], recovery_note]

                conn.execute("BEGIN IMMEDIATE")
                try:
                    cur = conn.execute(
                        """
                        UPDATE agent_tasks
                        SET recovery_state = 'recovering',
                            status = 'aborted',
                            permission_prompt_json = NULL,
                            finished_at = ?,
                            summary = CASE
                                WHEN summary = '' THEN '原服务实例已停止，任务已安全恢复并中止'
                                ELSE summary
                            END,
                            logs_json = ?
                        WHERE task_id = ?
                          AND status IN ('queued', 'running', 'waiting_permission')
                          AND recovery_state = 'none'
                          AND COALESCE(attempt_token, '') = ?
                        """,
                        (now, json.dumps(next_logs, ensure_ascii=False), tid, attempt_tok),
                    )
                    won_claim = cur.rowcount == 1
                    conn.execute("COMMIT")
                except BaseException:
                    if conn.in_transaction:
                        conn.execute("ROLLBACK")
                    raise

                if not won_claim:
                    continue

                if wt_id is not None:
                    cleanup_worktree(self.workspace, wt_id, status=WorktreeStatus.ABORTED)
                    released_total += release_bundled_annotations(self.workspace, tid)
                conn.execute("BEGIN IMMEDIATE")
                try:
                    conn.execute(
                        "UPDATE agent_tasks SET recovery_state = 'recovered' "
                        "WHERE task_id = ? AND recovery_state = 'recovering'",
                        (tid,),
                    )
                    conn.execute("COMMIT")
                except BaseException:
                    if conn.in_transaction:
                        conn.execute("ROLLBACK")
                    raise
                recovered += 1
                recovered_ids.append(tid)

            if stale_instances:
                conn.execute("BEGIN IMMEDIATE")
                try:
                    placeholders = ",".join("?" for _ in stale_instances)
                    conn.execute(
                        f"UPDATE task_instances SET status = 'stopped' "
                        f"WHERE instance_id IN ({placeholders}) AND status = 'active'",
                        tuple(stale_instances),
                    )
                    conn.execute("COMMIT")
                except BaseException:
                    if conn.in_transaction:
                        conn.execute("ROLLBACK")
                    raise

        if recovered_ids:
            with self.event_bus.barrier():
                for tid in recovered_ids:
                    self.event_bus.publish(
                        "task.aborted",
                        {
                            "task_id": tid,
                            "reason": "instance_recovered",
                            "recovered_by": self.instance_id,
                            "cleaned_worktree": True,
                        },
                        task_id=tid,
                    )
                invalidated = ["/api/tasks", "/api/worktrees"]
                if released_total:
                    invalidated.append("/api/annotations")
                self.event_bus.publish_invalidated(invalidated)

        self._last_recovery_stats = {
            "recovered_count": recovered,
            "skipped_live_count": skipped_live,
        }
        return dict(self._last_recovery_stats)

    def _build_task_filter_sql(
        self,
        *,
        runner: AgentRunnerKind | None = None,
        status: AgentTaskStatus | None = None,
        q: str | None = None,
    ) -> tuple[str, list[object]]:
        clauses: list[str] = []
        params: list[object] = []
        if runner is not None:
            clauses.append("runner = ?")
            params.append(runner.value)
        if status is not None:
            clauses.append("status = ?")
            params.append(status.value)
        search = (q or "").strip().lower()
        if search:
            escaped = search.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
            like = f"%{escaped}%"
            clauses.append(
                "("
                "LOWER(task_id) LIKE ? ESCAPE '\\' OR "
                "LOWER(skill) LIKE ? ESCAPE '\\' OR "
                "LOWER(runner) LIKE ? ESCAPE '\\' OR "
                "LOWER(COALESCE(model, '')) LIKE ? ESCAPE '\\' OR "
                "LOWER(history_text(instruction)) LIKE ? ESCAPE '\\' OR "
                "LOWER(history_text(COALESCE(summary, ''))) LIKE ? ESCAPE '\\' OR "
                "LOWER(history_text(COALESCE(result_preview, ''))) LIKE ? ESCAPE '\\' OR "
                "LOWER(scope_json) LIKE ? ESCAPE '\\' OR "
                "LOWER(ref_keys_json) LIKE ? ESCAPE '\\'"
                ")"
            )
            params.extend([like] * 9)
        where_sql = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        return where_sql, params

    def _attach_worktree_statuses(
        self, conn: sqlite3.Connection, tasks: list[AgentTask]
    ) -> list[AgentTask]:
        wt_ids = [t.worktree_task_id for t in tasks if t.worktree_task_id]
        if not wt_ids:
            return tasks
        placeholders = ",".join("?" for _ in wt_ids)
        rows = conn.execute(
            f"SELECT task_id, status, worktree_path, cleaned_at FROM worktree_tasks "
            f"WHERE task_id IN ({placeholders})",
            tuple(wt_ids),
        ).fetchall()
        status_map: dict[str, str] = {}
        for row in rows:
            status = str(row["status"])
            if status in {"diff_ready", "partial"} and (
                row["cleaned_at"] or not (self.workspace / row["worktree_path"]).is_dir()
            ):
                status = "cleaned"
            status_map[str(row["task_id"])] = status
        allowed_wt = {
            "running",
            "diff_ready",
            "merged",
            "partial",
            "rejected",
            "aborted",
            "failed",
            "cleaned",
        }
        return [
            (
                t.model_copy(
                    update={
                        "worktree_status": cast(
                            Any,
                            st
                            if (st := status_map.get(t.worktree_task_id, "cleaned"))
                            in allowed_wt
                            else "cleaned",
                        )
                    }
                )
                if t.worktree_task_id
                else t
            )
            for t in tasks
        ]

    def list_tasks(
        self,
        *,
        offset: int = 0,
        limit: int = 50,
        runner: AgentRunnerKind | None = None,
        status: AgentTaskStatus | None = None,
        q: str | None = None,
        before_created_at: str | None = None,
        before_task_id: str | None = None,
    ) -> tuple[list[AgentTask], int]:
        page = self.list_tasks_page(
            offset=offset,
            limit=limit,
            runner=runner,
            status=status,
            q=q,
            before_created_at=before_created_at,
            before_task_id=before_task_id,
        )
        return page["tasks"], page["total"]

    def list_tasks_page(
        self,
        *,
        offset: int = 0,
        limit: int = 50,
        runner: AgentRunnerKind | None = None,
        status: AgentTaskStatus | None = None,
        q: str | None = None,
        before_created_at: str | None = None,
        before_task_id: str | None = None,
    ) -> dict[str, Any]:
        conn = self._open_existing_v2_db()
        if conn is None:
            return {
                "tasks": [],
                "total": 0,
                "has_more": False,
                "next_cursor": None,
            }
        with closing(conn):
            runtime = _load_optional_runtime(self.workspace)
            if q and q.strip():
                # Searching a masked historical field must not reveal it through match counts.
                conn.create_function("history_text", 1, lambda text: _redact_line(text, runtime))
            where_sql, params = self._build_task_filter_sql(
                runner=runner, status=status, q=q
            )
            total = int(
                conn.execute(
                    f"SELECT count(*) FROM agent_tasks {where_sql}",
                    tuple(params),
                ).fetchone()[0]
            )
            page_clauses: list[str] = []
            page_params = list(params)
            if where_sql:
                page_clauses.append(where_sql[len("WHERE ") :])
            use_keyset = bool(before_created_at and before_task_id)
            if use_keyset:
                page_clauses.append(
                    "(created_at < ? OR (created_at = ? AND task_id < ?))"
                )
                page_params.extend([before_created_at, before_created_at, before_task_id])
            page_where = f"WHERE {' AND '.join(page_clauses)}" if page_clauses else ""
            if use_keyset:
                rows = conn.execute(
                    f"SELECT * FROM agent_tasks {page_where} "
                    f"ORDER BY created_at DESC, task_id DESC LIMIT ?",
                    (*page_params, limit + 1),
                ).fetchall()
            else:
                rows = conn.execute(
                    f"SELECT * FROM agent_tasks {page_where} "
                    f"ORDER BY created_at DESC, task_id DESC LIMIT ? OFFSET ?",
                    (*page_params, limit + 1, offset),
                ).fetchall()
            has_more = len(rows) > limit
            sliced = rows[:limit]
            tasks = self._attach_worktree_statuses(
                conn, [_row_to_agent_task(r, runtime) for r in sliced]
            )
            next_cursor = (
                {
                    "before_created_at": tasks[-1].created_at,
                    "before_task_id": tasks[-1].task_id,
                }
                if has_more and tasks
                else None
            )
            return {
                "tasks": tasks,
                "total": total,
                "has_more": has_more,
                "next_cursor": next_cursor,
            }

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
            task = _row_to_agent_task(row, _load_optional_runtime(self.workspace))
            return self._attach_worktree_statuses(conn, [task])[0]

    def get_task_detail(self, task_id: str) -> dict[str, Any]:
        """Return rich task detail including persisted redacted logs, lineage, and diff state."""

        conn = self._open_existing_v2_db()
        if conn is None:
            raise TaskError("ERR_TASK_NOT_FOUND", f"未找到任务：{task_id}")
        runtime = _load_optional_runtime(self.workspace)
        with closing(conn):
            row = conn.execute(
                "SELECT * FROM agent_tasks WHERE task_id = ?",
                (task_id,),
            ).fetchone()
            if row is None:
                raise TaskError("ERR_TASK_NOT_FOUND", f"未找到任务：{task_id}")
            task = self._attach_worktree_statuses(conn, [_row_to_agent_task(row, runtime)])[0]
            try:
                raw_logs = json.loads(str(row["logs_json"] or "[]"))
                logs = _redact_stored_logs(
                    list(raw_logs) if isinstance(raw_logs, list) else [], runtime
                )
            except json.JSONDecodeError:
                logs = []
            keys = set(row.keys())
            raw_preview = (
                str(row["result_preview"] or "") if "result_preview" in keys else ""
            )
            result_preview = _redact_line(raw_preview, runtime) if raw_preview else ""

            parent_task: dict[str, object] | None = None
            if task.parent_task_id:
                p_row = conn.execute(
                    "SELECT * FROM agent_tasks WHERE task_id = ?",
                    (task.parent_task_id,),
                ).fetchone()
                if p_row is not None:
                    parent_task = _row_to_agent_task(p_row, runtime).model_dump(mode="json")

            child_rows = conn.execute(
                "SELECT * FROM agent_tasks WHERE parent_task_id = ? "
                "ORDER BY created_at DESC, task_id DESC LIMIT 20",
                (task_id,),
            ).fetchall()
            child_tasks = [
                _row_to_agent_task(c, runtime).model_dump(mode="json") for c in child_rows
            ]

        worktree_data: dict[str, object] | None = None
        diff_available = False
        if task.worktree_task_id:
            try:
                wt_rec = get_worktree_task(self.workspace, task.worktree_task_id)
                worktree_data = wt_rec.model_dump(mode="json")
                diff_available = (
                    task.worktree_status in {"diff_ready", "partial"}
                    and wt_rec.status in {WorktreeStatus.DIFF_READY, WorktreeStatus.PARTIAL}
                    and not wt_rec.cleaned_at
                )
            except WorktreeError:
                worktree_data = None
                diff_available = False
                task = task.model_copy(update={"worktree_status": "cleaned"})

        rebuttal_draft_data: dict[str, object] | None = None
        full_reply = ""
        if task.skill is AgentSkill.REBUTTAL_DRAFT:
            try:
                draft_rec = rebuttal_engine.get_rebuttal_draft_by_task(self.workspace, task_id)
            except rebuttal_engine.RebuttalError:
                draft_rec = None
            if draft_rec is not None:
                full_reply = _redact_line(draft_rec.content, runtime)
                dumped_draft = draft_rec.model_dump(mode="json")
                dumped_draft["content"] = full_reply
                rebuttal_draft_data = dumped_draft
            elif result_preview:
                full_reply = result_preview

        return {
            "task": task.model_dump(mode="json"),
            "logs": logs,
            "worktree": worktree_data,
            "diff_available": diff_available,
            "result_preview": result_preview,
            "full_reply": full_reply,
            "rebuttal_draft": rebuttal_draft_data,
            "parent_task": parent_task,
            "child_tasks": child_tasks,
        }

    def get_task_logs(self, task_id: str) -> list[dict[str, object]]:
        """Return persisted redacted log records for ``task_id``."""

        conn = self._open_existing_v2_db()
        if conn is None:
            raise TaskError("ERR_TASK_NOT_FOUND", f"未找到任务：{task_id}")
        runtime = _load_optional_runtime(self.workspace)
        with closing(conn):
            row = conn.execute(
                "SELECT logs_json FROM agent_tasks WHERE task_id = ?",
                (task_id,),
            ).fetchone()
        if row is None:
            raise TaskError("ERR_TASK_NOT_FOUND", f"未找到任务：{task_id}")
        raw = json.loads(str(row["logs_json"]))
        return _redact_stored_logs(list(raw) if isinstance(raw, list) else [], runtime)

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
        scoped, item, rebuttal_target = _resolve_rebuttal_target(
            self.workspace,
            skill,
            scoped,
            require_explicit=True,
            confirming=False,
        )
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
            rebuttal_target=rebuttal_target,
        )
        result.pop("binding", None)
        result.pop("resolved_scope", None)
        result.pop("full_doc_plan", None)
        result.pop("image_attachments", None)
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
        browser_request: bool = False,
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

        resolved_scope, rebuttal_item, rebuttal_target = _resolve_rebuttal_target(
            self.workspace,
            skill,
            scope or AgentTaskScope(),
            require_explicit=browser_request or (preview_sha256 is not None),
            confirming=preview_sha256 is not None,
        )
        rebuttal_version = rebuttal_item.version if rebuttal_item is not None else None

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
                        "SELECT task_id, scope_json, owner_instance_id FROM agent_tasks "
                        "WHERE worktree_task_id IS NOT NULL "
                        "AND status IN ('queued', 'running', 'waiting_permission')"
                    ).fetchall()
                    for row in active_rows:
                        active_scope = AgentTaskScope.model_validate_json(str(row["scope_json"]))
                        if _scopes_conflict(resolved_scope, active_scope):
                            blocker_inst = (
                                str(row["owner_instance_id"])
                                if row["owner_instance_id"]
                                else ""
                            )
                            suffix = (
                                f"（由实例 {blocker_inst} 持有）"
                                if blocker_inst and blocker_inst != self.instance_id
                                else ""
                            )
                            raise TaskError(
                                "ERR_TASK_BUSY",
                                f"当前作用范围内已有正在执行的写作任务{suffix}，请等待完成或中止后再试。",
                                details={
                                    "blocking_task_id": str(row["task_id"]),
                                    "owner_instance_id": blocker_inst or None,
                                },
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
                rebuttal_target=rebuttal_target,
            )
            if preview_sha256 is not None and preview_sha256 != outgoing["preview_sha256"]:
                raise TaskError(
                    "ERR_TASK_PREVIEW_CHANGED", "资料、文稿或接收方已变化，请重新预览。"
                )
            resolved_scope = outgoing["resolved_scope"]
            full_doc_plan: FullDocPlan | None = outgoing["full_doc_plan"]
            image_attachments: list[AgentImageAttachment] = list(
                outgoing.get("image_attachments") or []
            )
            initial_provenance = _initial_image_provenance(outgoing)
            chosen_runner = AgentRunnerKind(outgoing["runner"])
            chosen_model = outgoing["model"]
            target_files = outgoing["target_files"]
            prompt = outgoing["prompt"]
            task_id = uuid4().hex
            attempt_token = uuid4().hex
            created_at = _now_iso()
            lease_exp = _future_iso(self.lease_ttl_seconds)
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
                summary="",
                warnings=[],
                image_provenance=initial_provenance,
                permission_prompt=None,
                scope=resolved_scope,
                ref_keys=list(ref_keys or []),
                metric_table_ids=list(metric_table_ids or []),
                worktree_task_id=wt_task.task_id if wt_task is not None else None,
                parent_task_id=parent_task_id,
                owner_instance_id=self.instance_id,
                recovery_state="none",
                worktree_status=WorktreeStatus.RUNNING.value if wt_task is not None else None,
                error=None,
                created_at=created_at,
                finished_at=None,
            )

            try:
                with closing(self._open_db()) as conn:
                    self._ensure_started(conn)
                    conn.execute("BEGIN IMMEDIATE")
                    try:
                        conn.execute(
                            """
                            INSERT INTO agent_tasks(
                                task_id, skill, instruction, runner, model, status,
                                permission_prompt_json, scope_json, ref_keys_json,
                                metric_table_ids_json, worktree_task_id, parent_task_id,
                                error_json, logs_json, summary, created_at, finished_at,
                                owner_instance_id, attempt_token, lease_expires_at,
                                recovery_state, cancel_requested, warnings_json, result_preview,
                                image_provenance_json
                            ) VALUES (
                                ?, ?, ?, ?, ?, ?, NULL, ?, ?, ?, ?, ?, NULL, '[]', '', ?, NULL,
                                ?, ?, ?, 'none', 0, '[]', '', ?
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
                                self.instance_id,
                                attempt_token,
                                lease_exp,
                                initial_provenance.model_dump_json()
                                if initial_provenance is not None
                                else None,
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

            live = _LiveExecution(task_id=task_id, attempt_token=attempt_token)
            self._live[task_id] = live

            with self.event_bus.barrier():
                self.event_bus.publish(
                    "task.queued",
                    {
                        "task_id": task.task_id,
                        "skill": task.skill.value,
                        "runner": task.runner.value,
                        "owner_instance_id": self.instance_id,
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
                full_doc_plan,
                image_attachments,
                initial_provenance,
            )
            return task.model_copy(update={
                "instruction": _redact_line(
                    task.instruction, _load_optional_runtime(self.workspace)
                )
            })

    def retry_task(
        self,
        task_id: str,
        *,
        runner: AgentRunnerKind | None = None,
        model: str | None = None,
        model_provided: bool = False,
        effort: str | None = None,
        effort_provided: bool = False,
        instruction: str | None = None,
        file_path: str | None = None,
        selection: AgentSelectionRange | None = None,
        preview_sha256: str | None = None,
        browser_request: bool = False,
    ) -> AgentTask:
        """Create a new task inheriting ``task_id`` context with optional overrides."""

        original = self.get_task(task_id)
        if original.status.value in _ACTIVE_TASK_STATUSES:
            raise TaskError(
                "ERR_TASK_BUSY",
                "原任务仍在运行中，请等待完成或中止后再试。",
                details={"task_id": task_id},
            )

        previous = original.scope.selection
        if previous is not None:
            legacy = not previous.selected_text or not previous.doc_sha256
            moved_file = file_path is not None and file_path != original.scope.file_path
            replacing = selection is not None and selection != previous
            if legacy or replacing or moved_file:
                # A replay of bare offsets cannot establish a new human selection.
                if not (
                    file_path and selection and selection.selected_text and selection.doc_sha256
                ):
                    raise TaskError(
                        "ERR_SELECTION_RELOCATE_REQUIRED",
                        "请回到当前文稿重新划选，并确认选区原文与版本。",
                        details={"relocation_status": "missing_snapshot", "can_reselect": True},
                    )
                current = load_document(self.workspace)
                if selection.doc_sha256 != current.doc_sha256:
                    raise TaskError(
                        "ERR_TASK_PREVIEW_CHANGED" if preview_sha256
                        else "ERR_SELECTION_RELOCATE_REQUIRED",
                        "新选区的文稿版本已变化，请重新划选并预览。",
                    )
                _resolve_scope_selection(
                    current, AgentTaskScope(file_path=file_path, selection=selection)
                )
        next_runner = runner if runner is not None else original.runner
        next_model = (
            model if model_provided else original.model if next_runner == original.runner else None
        )
        next_instruction = instruction if instruction is not None else original.instruction
        next_scope = original.scope
        if effort_provided or next_runner != original.runner or next_model != original.model:
            next_scope = next_scope.model_copy(
                update={"effort": effort if effort_provided else None}
            )
        if file_path is not None or selection is not None:
            updates: dict[str, Any] = {}
            if file_path is not None:
                updates["file_path"] = file_path
            if selection is not None:
                updates["selection"] = selection
                if selection != original.scope.selection or file_path != original.scope.file_path:
                    updates["section_id"] = None
            next_scope = next_scope.model_copy(update=updates)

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
            scope=next_scope,
            runner=next_runner,
            model=next_model,
            ref_keys=list(original.ref_keys),
            metric_table_ids=list(original.metric_table_ids),
            parent_task_id=original.task_id,
            check_runner=False,
            preview_sha256=preview_sha256,
            browser_request=browser_request,
        )

    def _update_task_row(
        self,
        task_id: str,
        *,
        status: AgentTaskStatus,
        error: TaskErrorDetail | None = None,
        finished_at: str | None = None,
        summary: str | None = None,
        warnings: list[str] | None = None,
        result_preview: str | None = None,
        image_provenance: AgentTaskImageProvenance | None = None,
        permission_prompt: AgentTaskPermissionPrompt | None = None,
        clear_permission_prompt: bool = False,
        clear_worktree: bool = False,
        logs_json: str | None = None,
        expected_attempt_token: str | None = None,
        expected_owner: str | None = None,
        require_active: bool = True,
    ) -> bool:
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
                if status == AgentTaskStatus.SUCCEEDED:
                    from paperflow.core.model_catalog import confirmed_model

                    set_clauses.append("confirmed_model = ?")
                    params.append(confirmed_model.get())
                if warnings is not None:
                    set_clauses.append("warnings_json = ?")
                    params.append(json.dumps(warnings, ensure_ascii=False))
                if result_preview is not None:
                    set_clauses.append("result_preview = ?")
                    params.append(result_preview[:_MAX_RESULT_PREVIEW_CHARS])
                if image_provenance is not None:
                    set_clauses.append("image_provenance_json = ?")
                    params.append(image_provenance.model_dump_json())
                if clear_permission_prompt:
                    set_clauses.append("permission_prompt_json = NULL")
                elif permission_prompt is not None:
                    set_clauses.append("permission_prompt_json = ?")
                    params.append(permission_prompt.model_dump_json())
                if clear_worktree:
                    set_clauses.append("worktree_task_id = NULL")
                where_clauses = ["task_id = ?"]
                params.append(task_id)
                if require_active:
                    where_clauses.append(
                        "status IN ('queued', 'running', 'waiting_permission')"
                    )
                if expected_attempt_token is not None:
                    where_clauses.append("COALESCE(attempt_token, '') = ?")
                    params.append(expected_attempt_token)
                if expected_owner is not None:
                    where_clauses.append("COALESCE(owner_instance_id, '') = ?")
                    params.append(expected_owner)
                cur = conn.execute(
                    f"UPDATE agent_tasks SET {', '.join(set_clauses)} "
                    f"WHERE {' AND '.join(where_clauses)}",
                    tuple(params),
                )
                updated = cur.rowcount == 1
                conn.execute("COMMIT")
                return updated
            except BaseException:
                if conn.in_transaction:
                    conn.execute("ROLLBACK")
                raise

    def _flush_logs(self, task_id: str, logs_json: str) -> None:
        with suppress(sqlite3.Error, PaperFlowError), closing(self._open_db()) as conn:
            conn.execute("BEGIN IMMEDIATE")
            try:
                conn.execute(
                    "UPDATE agent_tasks SET logs_json = ? WHERE task_id = ? "
                    "AND owner_instance_id=? AND status IN "
                    "('queued','running','waiting_permission')",
                    (logs_json, task_id, self.instance_id),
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

    def _run_segmented_pure_text(
        self,
        task: AgentTask,
        *,
        wt_abs: Path,
        full_doc_plan: FullDocPlan,
        runtime_path: Path,
        runtime_config: AgentRuntimeConfig,
        live: _LiveExecution,
        emit_log: Callable[[str, str], None],
        emit_token: Callable[[str], None],
        handle_permission: Callable[
            [AgentPermissionPrompt, float], AgentPermissionChoice | None
        ],
        images: list[AgentImageAttachment] | None = None,
        seg_result_out: list[AgentRunResult] | None = None,
    ) -> set[str]:
        emit_log(
            "system",
            f"检测到长文档全文任务（{full_doc_plan.total_chars} 字符），"
            f"启用可追踪分段模式（共 {len(full_doc_plan.segments)} 段）",
        )
        outputs_by_index: dict[int, str] = {}
        # Reuse the confirmed payloads. Worker-time edits must never enter a later request.
        for seg, seg_prompt in zip(full_doc_plan.segments, full_doc_plan.prompts, strict=True):
            if live.cancel_event.is_set():
                raise AgentRunError("ERR_AGENT_CANCELLED", "任务已中止。")
            emit_log(
                "system",
                f"正在处理第 {seg.segment_index + 1}/{seg.total_segments} 段"
                f"（{seg.file_path}，第 {seg.start_line}-{seg.end_line} 行，"
                f"含章节 {', '.join(seg.section_ids) or '全文片段'}）",
            )
            seg_body = ""
            last_exc: Exception | None = None
            for attempt in (1, 2):
                if live.cancel_event.is_set():
                    raise AgentRunError("ERR_AGENT_CANCELLED", "任务已中止。")
                try:
                    seg_res = run_agent(
                        self.workspace,
                        seg_prompt,
                        runtime_config=(runtime_path, runtime_config),
                        slot_id=None,
                        cancellation=live.cancel_event,
                        progress=lambda msg: emit_log("system", msg),
                        permission=handle_permission,
                        working_dir_override=wt_abs,
                        stream_callback=emit_log,
                        runner=task.runner,
                        model=task.model,
                        token_callback=emit_token,
                        images=images,
                        task_id=task.task_id,
                    )
                    if seg_result_out is not None:
                        seg_result_out.append(seg_res)
                    cleaned_raw = _REBUTTAL_REPLY_RE.sub("", normalize_lf(seg_res.output_text))
                    candidate = _extract_candidate_markdown(cleaned_raw)
                    if not candidate:
                        raise CandidateCoverageError(
                            f"第 {seg.segment_index + 1}/{seg.total_segments} 段返回空结果。",
                            "请重试该任务。",
                            details={
                                "reason": "segment_empty",
                                "segment_index": seg.segment_index,
                                "file_path": seg.file_path,
                            },
                        )
                    validate_candidate_coverage(
                        baseline_files={seg.file_path: seg.original_text},
                        candidate_files={seg.file_path: candidate},
                        instruction=task.instruction,
                    )
                    seg_body = candidate
                    last_exc = None
                    break
                except AgentRunError as exc:
                    last_exc = exc
                    if (
                        exc.code == "ERR_AGENT_CANCELLED"
                        or live.cancel_event.is_set()
                        or attempt >= 2
                        or exc.code not in _SEGMENT_RETRYABLE_ERRORS
                    ):
                        break
                    emit_log(
                        "system",
                        f"第 {seg.segment_index + 1} 段执行失败（{exc.code}），正在自动重试一次...",
                    )
                except CandidateCoverageError as exc:
                    last_exc = exc
                    if attempt >= 2:
                        break
                    emit_log(
                        "system",
                        f"第 {seg.segment_index + 1} 段返回内容不完整，正在自动重试一次...",
                    )
            if last_exc is not None:
                if isinstance(last_exc, CandidateCoverageError):
                    raise last_exc
                if isinstance(last_exc, AgentRunError):
                    if last_exc.code == "ERR_AGENT_CANCELLED":
                        raise last_exc
                    raise CandidateCoverageError(
                        f"分段任务在第 {seg.segment_index + 1}/{seg.total_segments} 段"
                        f"（{seg.file_path}）失败：{last_exc.message}",
                        "已完成的前序分段不会被部分写入主稿，请检查引擎配置后重试。",
                        details={
                            "reason": "segment_failed",
                            "segment_index": seg.segment_index,
                            "total_segments": seg.total_segments,
                            "completed_segments": sorted(outputs_by_index.keys()),
                            "file_path": seg.file_path,
                            "runner_error_code": last_exc.code,
                        },
                    ) from last_exc
                raise last_exc
            outputs_by_index[seg.segment_index] = seg_body

        assembled = assemble_segmented_files(full_doc_plan, outputs_by_index)
        written: set[str] = set()
        for rel, content_lf in assembled.items():
            dst = wt_abs / rel
            eol = detect_eol_bytes(dst.read_bytes()) if dst.is_file() else "\n"
            atomic_write_bytes(dst, apply_eol_text(content_lf, eol).encode("utf-8"))
            written.add(rel)
        return written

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
        full_doc_plan: FullDocPlan | None = None,
        image_attachments: list[AgentImageAttachment] | None = None,
        initial_image_provenance: AgentTaskImageProvenance | None = None,
    ) -> None:
        task_id = task.task_id
        from paperflow.core.model_catalog import confirmed_model, requested_effort

        requested_effort.set(task.scope.effort)
        confirmed_model.set(None)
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

        terminal_emitted = False
        try:
            if live.cancel_event.is_set():
                raise AgentRunError("ERR_AGENT_CANCELLED", "任务已中止。")

            started_ok = self._update_task_row(
                task_id,
                status=AgentTaskStatus.RUNNING,
                expected_attempt_token=live.attempt_token,
                expected_owner=self.instance_id,
                require_active=True,
            )
            if not started_ok:
                if wt_abs is not None:
                    cleanup_worktree(self.workspace, task_id, status=WorktreeStatus.ABORTED)
                return
            with self.event_bus.barrier():
                self.event_bus.publish(
                    "task.started",
                    {
                        "task_id": task_id,
                        "worktree_path": worktree_rel,
                        "base_commit": base_commit,
                        "owner_instance_id": self.instance_id,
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
                    image_attachments=image_attachments,
                    initial_image_provenance=initial_image_provenance,
                )
                terminal_emitted = True
                return

            assert wt_abs is not None
            assert base_commit is not None
            emit_log(
                "system",
                f"已在隔离工作区启动 {task.runner.value}"
                f"（实例 {self.instance_id}）执行 {task.skill.value}",
            )

            def handle_permission(
                prompt_req: AgentPermissionPrompt, deadline: float
            ) -> AgentPermissionChoice | None:
                if task.scope.deny_extra_reads:
                    return AgentPermissionChoice.DENY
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
                    expected_attempt_token=live.attempt_token,
                    expected_owner=self.instance_id,
                    require_active=True,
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
                        expected_attempt_token=live.attempt_token,
                        expected_owner=self.instance_id,
                        require_active=True,
                    )
                    with self.event_bus.barrier():
                        self.event_bus.publish_invalidated(["/api/tasks"])
                return choice if choice is not None else AgentPermissionChoice.DENY

            from paperflow.worktree import _git_blob_text, _run_git

            rebuttal_text_only = False
            rebuttal_reply_written = False
            pure_text_written: set[str] | None = None
            raw_output_text = ""
            final_run_result: AgentRunResult | None = None

            if (
                _is_pure_text_runner(task.runner, runtime_config_obj)
                and full_doc_plan is not None
                and len(full_doc_plan.segments) > 1
                and task.skill is not AgentSkill.REBUTTAL_DRAFT
            ):
                seg_results: list[AgentRunResult] = []
                pure_text_written = self._run_segmented_pure_text(
                    task,
                    wt_abs=wt_abs,
                    full_doc_plan=full_doc_plan,
                    runtime_path=runtime_path,
                    runtime_config=runtime_config_obj,
                    live=live,
                    emit_log=emit_log,
                    emit_token=emit_token,
                    handle_permission=handle_permission,
                    images=image_attachments,
                    seg_result_out=seg_results,
                )
                if seg_results:
                    final_run_result = seg_results[-1]
                reply_marker = None
            else:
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
                    images=image_attachments,
                    task_id=task_id,
                )
                final_run_result = result
                if live.cancel_event.is_set():
                    raise AgentRunError("ERR_AGENT_CANCELLED", "任务已中止。")
                raw_output_text = result.output_text
                reply_marker = _REBUTTAL_REPLY_RE.search(raw_output_text)
                manuscript_output = _REBUTTAL_REPLY_RE.sub("", raw_output_text)

                wt_dirty = _run_git(
                    ["status", "--porcelain", "--", *target_files],
                    cwd=wt_abs,
                    check=False,
                )
                if wt_dirty.returncode == 0 and not wt_dirty.stdout.strip():
                    if (
                        task.skill is AgentSkill.REBUTTAL_DRAFT
                        and not _extract_candidate_markdown(manuscript_output)
                        and not _has_file_candidate_protocol(raw_output_text)
                        and raw_output_text.strip()
                    ):
                        rebuttal_text_only = True
                    else:
                        pure_text_written = _apply_output_to_worktree(
                            wt_abs,
                            scope=task.scope,
                            target_files=target_files,
                            output_text=raw_output_text,
                        )
                elif task.scope.selection is not None:
                    rel = target_files[0]
                    exists, original = _git_blob_text(wt_abs, base_commit, rel)
                    if not exists:
                        raise AgentRunError(
                            "ERR_AGENT_OUTPUT_INVALID", "找不到选区对应的基准文稿。"
                        )
                    _validate_direct_selection(
                        wt_abs / rel,
                        original,
                        task.scope.selection.start,
                        task.scope.selection.end,
                    )

            coverage_warnings: list[str] = []
            if not rebuttal_text_only and task.scope.selection is None and target_files:
                baseline_files: dict[str, str] = {}
                candidate_files: dict[str, str] = {}
                for rel in target_files:
                    exists, base_txt = _git_blob_text(wt_abs, base_commit, rel)
                    if exists:
                        baseline_files[rel] = base_txt
                    cand_path = wt_abs / rel
                    candidate_files[rel] = (
                        cand_path.read_text(encoding="utf-8") if cand_path.is_file() else ""
                    )
                coverage_warnings = validate_candidate_coverage(
                    baseline_files=baseline_files,
                    candidate_files=candidate_files,
                    instruction=task.instruction,
                    section_id=task.scope.section_id,
                    selection_active=False,
                    skill=task.skill.value,
                    pure_text_files_written=pure_text_written,
                )
                for w in coverage_warnings:
                    emit_log("system", w)

            reply_text = ""
            item_id = task.scope.rebuttal_item_id
            is_standalone_rebuttal = (
                task.skill is AgentSkill.REBUTTAL_DRAFT and not item_id
            )
            if item_id and rebuttal_version is not None:
                if reply_marker or rebuttal_text_only or raw_output_text.strip():
                    reply_text = _extract_rebuttal_reply_text(raw_output_text)
                if not reply_text:
                    raise AgentRunError(
                        "ERR_AGENT_OUTPUT_INVALID",
                        "写作引擎没有交付可识别的回复草稿。",
                        "请按任务中的回复边界标记重新生成。",
                    )
            elif is_standalone_rebuttal:
                if reply_marker or rebuttal_text_only or raw_output_text.strip():
                    reply_text = _extract_rebuttal_reply_text(raw_output_text)
                if not reply_text:
                    raise AgentRunError(
                        "ERR_AGENT_OUTPUT_INVALID",
                        "独立审稿回复草稿生成结果为空。",
                        "请确认指令与参考材料后重试。",
                    )

            hunks: list[Any] = []
            wt_done = None
            if not rebuttal_text_only:
                wt_done, hunks = finalize_worktree_diff(
                    self.workspace,
                    task_id,
                    warnings=coverage_warnings,
                )

            if live.cancel_event.is_set():
                raise AgentRunError("ERR_AGENT_CANCELLED", "任务已中止。")
            draft_record = None
            rebuttal_invalidated = False
            if reply_text and item_id and rebuttal_version is not None:
                # Persist first. A failed file write must never alter the author's reply.
                draft_record = rebuttal_engine.save_rebuttal_draft(
                    self.workspace,
                    task_id=task_id,
                    content=reply_text,
                    round_id=task.scope.rebuttal_round_id,
                    item_id=item_id,
                    mode="item",
                    status="conflict_preserved",
                )
                if live.cancel_event.is_set():
                    raise AgentRunError("ERR_AGENT_CANCELLED", "任务已中止。")
                try:
                    draft_record, _ = rebuttal_engine.assign_rebuttal_draft(
                        self.workspace,
                        draft_record.draft_id,
                        item_id=UUID(item_id),
                        expected_version=rebuttal_version,
                    )
                    rebuttal_reply_written = True
                    rebuttal_invalidated = True
                except rebuttal_engine.RebuttalError as exc:
                    self.event_bus.publish_invalidated(["/api/rebuttal"])
                    if exc.code not in {
                        "ERR_REBUTTAL_VERSION_CONFLICT", "ERR_REBUTTAL_ITEM_NOT_FOUND",
                    }:
                        raise
                    raise AgentRunError(
                        exc.code,
                        "审稿意见在生成期间已发生变化或已移除，已保留新版本并另存本次草稿。",
                        "请查看当前审稿条目或未写回草稿记录，再决定是否手动应用。",
                    ) from exc
            elif reply_text and is_standalone_rebuttal:
                draft_record = rebuttal_engine.save_rebuttal_draft(
                    self.workspace,
                    task_id=task_id,
                    content=reply_text,
                    round_id=task.scope.rebuttal_round_id,
                    item_id=None,
                    mode="standalone",
                    status="unlinked",
                )
                rebuttal_invalidated = True

            if rebuttal_text_only:
                cleanup_worktree(self.workspace, task_id, status=WorktreeStatus.REJECTED)
                finished_at = _now_iso()
                clean_reply = _redact_line(
                    reply_text or raw_output_text.strip(), runtime_config_obj
                )
                if is_standalone_rebuttal and draft_record is not None:
                    summary = (
                        f"已生成独立审稿回复草稿（未写回审稿条目），"
                        f"保存位置：{draft_record.draft_path}"
                    )
                elif item_id and draft_record is not None:
                    summary = (
                        f"已写回目标审稿条目，完整草稿已保存至：{draft_record.draft_path}"
                    )
                else:
                    summary = clean_reply[:1000]
                preview_text = clean_reply
                final_provenance = _finalize_image_provenance(
                    initial_image_provenance, None, model_returned=True
                )
                won_terminal = self._update_task_row(
                    task_id,
                    status=AgentTaskStatus.SUCCEEDED,
                    finished_at=finished_at,
                    summary=summary,
                    warnings=coverage_warnings,
                    result_preview=preview_text,
                    image_provenance=final_provenance,
                    clear_worktree=True,
                    logs_json=snapshot_logs_json(),
                    expected_attempt_token=live.attempt_token,
                    expected_owner=self.instance_id,
                    require_active=True,
                )
                if not won_terminal:
                    return
                invalidated = ["/api/tasks", "/api/worktrees"]
                if rebuttal_reply_written or rebuttal_invalidated:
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
                            "rebuttal_mode": task.scope.rebuttal_mode,
                            "rebuttal_draft_path": (
                                draft_record.draft_path if draft_record is not None else None
                            ),
                        },
                        task_id=task_id,
                    )
                    self.event_bus.publish_invalidated(invalidated)
                terminal_emitted = True
                return

            if rebuttal_reply_written or rebuttal_invalidated:
                self.event_bus.publish_invalidated(["/api/rebuttal"])
            finished_at = _now_iso()
            files_changed = sorted({h.file_path for h in hunks})
            summary = f"生成 {len(hunks)} 处块级修订候选"
            if coverage_warnings:
                summary += f"（含 {len(coverage_warnings)} 项删改提醒）"
            preview_snippets = [
                f"[{h.file_path}] {h.after_markdown or '(deleted)'}" for h in hunks[:8]
            ]
            if not preview_snippets and raw_output_text.strip():
                preview_snippets.append(raw_output_text.strip())
            result_preview = _redact_line(
                "\n\n".join(preview_snippets),
                runtime_config_obj,
            )
            final_provenance = _finalize_image_provenance(
                initial_image_provenance, final_run_result, model_returned=True
            )
            won_terminal = self._update_task_row(
                task_id,
                status=AgentTaskStatus.SUCCEEDED,
                finished_at=finished_at,
                summary=summary,
                warnings=coverage_warnings,
                result_preview=result_preview,
                image_provenance=final_provenance,
                logs_json=snapshot_logs_json(),
                expected_attempt_token=live.attempt_token,
                expected_owner=self.instance_id,
                require_active=True,
            )
            if not won_terminal:
                cleanup_worktree(self.workspace, task_id, status=WorktreeStatus.ABORTED)
                release_bundled_annotations(self.workspace, task_id)
                return
            assert wt_done is not None
            with self.event_bus.barrier():
                self.event_bus.publish(
                    "worktree.diff_ready",
                    {
                        "task_id": task_id,
                        "worktree_task_id": wt_done.task_id,
                        "base_commit": wt_done.base_commit,
                        "hunk_count": len(hunks),
                        "files_changed": files_changed,
                        "warnings": coverage_warnings,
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
                        "warnings": coverage_warnings,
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
                won_terminal = self._update_task_row(
                    task_id,
                    status=AgentTaskStatus.ABORTED,
                    finished_at=finished_at,
                    clear_permission_prompt=True,
                    logs_json=snapshot_logs_json(),
                    expected_attempt_token=live.attempt_token,
                    expected_owner=self.instance_id,
                    require_active=True,
                )
                if won_terminal:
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
                    error_code=(
                        "ERR_AGENT_OUTPUT_INVALID"
                        if wt_abs is not None and exc.code == "ERR_AGENT_OUTPUT_MISSING"
                        else exc.code
                    ),
                    message=_redact_line(str(exc.message), runtime_config_obj),
                    hint=_redact_line(str(exc.hint), runtime_config_obj),
                    details=_redact_details(raw_details, runtime_config_obj),
                )
                won_terminal = self._update_task_row(
                    task_id,
                    status=AgentTaskStatus.FAILED,
                    error=err,
                    finished_at=finished_at,
                    clear_permission_prompt=True,
                    logs_json=snapshot_logs_json(),
                    expected_attempt_token=live.attempt_token,
                    expected_owner=self.instance_id,
                    require_active=True,
                )
                if won_terminal:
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
            raw_details = getattr(exc, "details", None)
            err = TaskErrorDetail(
                error_code=getattr(exc, "code", "ERR_ENGINE"),
                message=_redact_line(str(exc), runtime_config_obj),
                hint=_redact_line(str(getattr(exc, "hint", "")), runtime_config_obj),
                details=(
                    _redact_details(dict(raw_details), runtime_config_obj)
                    if isinstance(raw_details, dict)
                    else None
                ),
            )
            won_terminal = self._update_task_row(
                task_id,
                status=AgentTaskStatus.FAILED,
                error=err,
                finished_at=finished_at,
                clear_permission_prompt=True,
                logs_json=snapshot_logs_json(),
                expected_attempt_token=live.attempt_token,
                expected_owner=self.instance_id,
                require_active=True,
            )
            if won_terminal:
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
                message=_redact_line(f"Unexpected task failure: {exc}", runtime_config_obj),
                hint="Inspect local run artifacts and retry.",
            )
            won_terminal = self._update_task_row(
                task_id,
                status=AgentTaskStatus.FAILED,
                error=err,
                finished_at=finished_at,
                clear_permission_prompt=True,
                logs_json=snapshot_logs_json(),
                expected_attempt_token=live.attempt_token,
                expected_owner=self.instance_id,
                require_active=True,
            )
            if won_terminal:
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
        image_attachments: list[AgentImageAttachment] | None = None,
        initial_image_provenance: AgentTaskImageProvenance | None = None,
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
        result_preview = summary
        audit_run_result: AgentRunResult | None = None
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
                    images=image_attachments,
                    task_id=task_id,
                )
                audit_run_result = result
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
                summary = _redact_line(result.output_text.strip(), runtime_config)[:1000]
                result_preview = _redact_line(
                    result.output_text.strip(), runtime_config
                )

        finished_at = _now_iso()
        final_provenance = _finalize_image_provenance(
            initial_image_provenance,
            audit_run_result,
            model_returned=(audit_run_result is not None),
        )
        won_terminal = self._update_task_row(
            task_id,
            status=AgentTaskStatus.SUCCEEDED,
            finished_at=finished_at,
            summary=summary,
            result_preview=result_preview,
            image_provenance=final_provenance,
            logs_json=snapshot_logs_json(),
            expected_attempt_token=live.attempt_token,
            expected_owner=self.instance_id,
            require_active=True,
        )
        if not won_terminal:
            return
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
        """Abort an active task (locally or via cross-instance signal) and return updated state."""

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

        owner_alive = False
        if current.owner_instance_id and current.owner_instance_id != self.instance_id:
            conn = self._open_existing_v2_db()
            if conn is not None:
                with closing(conn):
                    inst = conn.execute(
                        "SELECT pid, status, lease_expires_at FROM task_instances "
                        "WHERE instance_id = ?",
                        (current.owner_instance_id,),
                    ).fetchone()
                    if (
                        inst is not None
                        and str(inst["status"]) == "active"
                        and _is_pid_alive(int(inst["pid"]))
                    ):
                        owner_alive = True
                        conn.execute("BEGIN IMMEDIATE")
                        try:
                            conn.execute(
                                "UPDATE agent_tasks SET cancel_requested = 1 "
                                "WHERE task_id = ? "
                                "AND status IN ('queued', 'running', 'waiting_permission')",
                                (task_id,),
                            )
                            conn.execute("COMMIT")
                        except BaseException:
                            if conn.in_transaction:
                                conn.execute("ROLLBACK")
                            raise
            if owner_alive:
                deadline = time.monotonic() + min(3.0, self.heartbeat_interval_seconds * 2.5)
                while time.monotonic() < deadline:
                    latest = self.get_task(task_id)
                    if latest.status.value not in _ACTIVE_TASK_STATUSES:
                        return latest
                    time.sleep(0.05)
                raise TaskError(
                    "ERR_TASK_OWNED_BY_OTHER_INSTANCE",
                    f"已向持有实例（{current.owner_instance_id}）发送中止信号，任务正在清理中。",
                    "请稍候刷新查看中止状态。",
                    details={
                        "owner_instance_id": current.owner_instance_id,
                        "task_id": task_id,
                    },
                )

        with self.event_bus.barrier():
            current = self.get_task(task_id)
            if current.status.value not in _ACTIVE_TASK_STATUSES:
                raise TaskError("ERR_TASK_NOT_ABORTABLE", "任务已结束，无法中止。")
            released = 0
            cleaned = True
            if current.worktree_task_id is not None:
                released = release_bundled_annotations(self.workspace, task_id)
                cleaned = cleanup_worktree(self.workspace, task_id, status=WorktreeStatus.ABORTED)
            won = self._update_task_row(
                task_id,
                status=AgentTaskStatus.ABORTED,
                finished_at=_now_iso(),
                clear_permission_prompt=True,
                require_active=True,
            )
            if not won:
                return self.get_task(task_id)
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
            self._hb_stop.set()
            lives = list(self._live.values())
            hb_thread = self._hb_thread
        for live in lives:
            live.cancel_event.set()
            if live.perm_event is not None:
                live.perm_decision = AgentPermissionChoice.DENY
                live.perm_event.set()
        self._executor.shutdown(wait=True, cancel_futures=True)
        if hb_thread is not None and hb_thread.is_alive():
            hb_thread.join(timeout=2.0)
        with suppress(sqlite3.Error, OSError, PaperFlowError):
            db_conn = self._open_existing_v2_db()
            if db_conn is not None:
                with closing(db_conn):
                    db_conn.execute("BEGIN IMMEDIATE")
                    try:
                        db_conn.execute(
                            "UPDATE task_instances SET status = 'stopped', lease_expires_at = ? "
                            "WHERE instance_id = ?",
                            (_now_iso(), self.instance_id),
                        )
                        db_conn.execute("COMMIT")
                    except BaseException:
                        if db_conn.in_transaction:
                            db_conn.execute("ROLLBACK")
                        raise


__all__ = ["TaskError", "TaskManager"]
