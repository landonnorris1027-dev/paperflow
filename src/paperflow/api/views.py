"""Read-only snapshots composed from existing PaperFlow engines.

No business rule is reimplemented here: fences, counts, hashes, citations and
baseline comparison all come from ``paperflow.engines.outline``; database
inspection comes from ``paperflow.core.db``.
"""

# ruff: noqa: RUF001

from __future__ import annotations

from pathlib import Path

from paperflow.api.binding import WorkspaceBinding
from paperflow.api.errors import ApiError
from paperflow.api.models import (
    BaselineSnapshot,
    DatabaseSnapshot,
    ErrorDetail,
    OutlineSnapshot,
    SlotSnapshot,
    SlotsResponse,
    WorkspaceSnapshot,
)
from paperflow.core.db import (
    SCHEMA_VERSION,
    PaperFlowError,
    WorkspaceInfo,
    database_path,
    inspect_workspace,
)
from paperflow.core.models import WordExportBaseline
from paperflow.drafting import DocumentError, _discover_source_mode
from paperflow.engines.outline import (
    DEFAULT_OUTLINE_BASELINE_PATH,
    DEFAULT_OUTLINE_PATH,
    Outline,
    OutlineCompileError,
    OutlineError,
    count_slot_units,
    extract_citations,
    extract_protected_text,
    load_outline,
    normalize_newlines,
    read_outline_baseline,
    read_slot_body,
    read_slot_spans,
    sha256_text,
    slot_budget_limit,
    unauthorized_citation_keys,
)


def _relative(root: Path, path: Path) -> str:
    try:
        return path.resolve().relative_to(root.resolve()).as_posix()
    except ValueError:
        return str(path)


def _error(code: str, message: str, hint: str = "") -> ErrorDetail:
    return ErrorDetail(error_code=code, message=message, hint=hint)


def _database_snapshot(root: Path) -> DatabaseSnapshot:
    path = database_path(root)
    exists = path.is_file()
    relative = _relative(root, path)
    if not exists:
        return DatabaseSnapshot(status="missing", exists=False, path=relative)
    try:
        info: WorkspaceInfo = inspect_workspace(root)
    except (PaperFlowError, OSError) as exc:
        return DatabaseSnapshot(
            status="error",
            exists=True,
            path=relative,
            error=_error(
                "ERR_WORKSPACE_DB",
                str(exc),
                "Run `pf doctor --workspace <path>` and fix the database.",
            ),
        )
    return DatabaseSnapshot(
        status="ok",
        exists=True,
        path=relative,
        schema_version=info.schema_version,
        embedding_model=info.embedding_model,
        embedding_dim=info.embedding_dim,
        journal_mode=info.journal_mode,
        integrity=info.integrity,
        tables=list(info.tables),
    )


def _baseline_snapshot(root: Path, outline: Outline) -> BaselineSnapshot:
    default_path = root / DEFAULT_OUTLINE_BASELINE_PATH
    relative = _relative(root, default_path)
    exists = default_path.is_file()

    # The whole-draft protected hash needs every fence to parse.  Check that
    # first so a broken fence is always reported as "unavailable", even when no
    # baseline has been approved yet.
    try:
        text = normalize_newlines(outline.draft_file.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError) as exc:
        return BaselineSnapshot(
            status="unavailable",
            exists=exists,
            path=relative,
            reason=f"无法读取草稿：{exc}",
        )
    try:
        spans = read_slot_spans(text, outline)
    except OutlineError as exc:
        return BaselineSnapshot(
            status="unavailable",
            exists=exists,
            path=relative,
            reason=f"槽位围栏无法完整解析，全文保护区无法判定：{exc}",
        )
    current = sha256_text(extract_protected_text(text, spans.values()))

    try:
        path, baseline = read_outline_baseline(root)
    except OutlineCompileError as exc:
        if exc.code == "ERR_OUTLINE_BASELINE_MISSING":
            return BaselineSnapshot(
                status="missing",
                exists=False,
                path=relative,
                protected_text_sha256=current,
            )
        return BaselineSnapshot(
            status="unavailable",
            exists=exists,
            path=relative,
            protected_text_sha256=current,
            reason=exc.message,
        )
    except OutlineError as exc:
        return BaselineSnapshot(
            status="unavailable",
            exists=exists,
            path=relative,
            protected_text_sha256=current,
            reason=str(exc),
        )

    baseline_relative = _relative(root, path)
    approved = baseline.protected_text_sha256
    approved_draft = (
        baseline.source_draft
        if isinstance(baseline, WordExportBaseline)
        else baseline.draft_file
    )
    current_draft = _relative(root, outline.draft_file)
    current_outline = _relative(root, outline.path)
    if approved_draft != current_draft or baseline.outline_path != current_outline:
        return BaselineSnapshot(
            status="mismatch",
            exists=True,
            path=baseline_relative,
            protected_text_sha256=current,
            approved_protected_text_sha256=approved,
            reason="基线绑定的草稿或 outline 与当前文件不一致。",
        )

    if current == approved:
        return BaselineSnapshot(
            status="match",
            exists=True,
            path=baseline_relative,
            protected_text_sha256=current,
            approved_protected_text_sha256=approved,
        )
    return BaselineSnapshot(
        status="mismatch",
        exists=True,
        path=baseline_relative,
        protected_text_sha256=current,
        approved_protected_text_sha256=approved,
        reason="围栏外文本与已批准的保护区基线不一致。",
    )


def _outline_snapshot(root: Path) -> OutlineSnapshot:
    path = root / DEFAULT_OUTLINE_PATH
    relative = _relative(root, path)
    exists = path.is_file()
    baseline_relative = _relative(root, root / DEFAULT_OUTLINE_BASELINE_PATH)
    if not exists:
        return OutlineSnapshot(
            status="missing",
            exists=False,
            path=relative,
            baseline=BaselineSnapshot(
                status="missing", exists=False, path=baseline_relative
            ),
        )
    try:
        outline = load_outline(root)
    except OutlineError as exc:
        return OutlineSnapshot(
            status="error",
            exists=True,
            path=relative,
            baseline=BaselineSnapshot(
                status="unavailable",
                exists=(root / DEFAULT_OUTLINE_BASELINE_PATH).is_file(),
                path=baseline_relative,
                reason="outline 无法解析，全文保护区无法判定。",
            ),
            error=_error("ERR_OUTLINE_INVALID", str(exc), "修复 prewrite/outline.yaml。"),
        )
    return OutlineSnapshot(
        status="ok",
        exists=True,
        path=relative,
        draft_file=_relative(root, outline.draft_file),
        slot_count=len(outline.slots),
        baseline=_baseline_snapshot(root, outline),
    )


def workspace_snapshot(binding: WorkspaceBinding) -> WorkspaceSnapshot:
    root = binding.workspace
    database = _database_snapshot(root)
    outline = _outline_snapshot(root)
    warnings: list[str] = []
    if database.status == "missing":
        warnings.append("工作区尚未初始化，请运行 `pf init`。")
    elif database.status == "error":
        warnings.append("工作区数据库无法读取，请运行 `pf doctor`。")
    if outline.status == "missing":
        warnings.append("未找到 prewrite/outline.yaml。")
    elif outline.status == "error":
        warnings.append("outline 无法解析，槽位列表不可用。")
    if outline.status == "ok" and outline.baseline.status == "missing":
        warnings.append("尚未批准保护区基线，可从编译闸门预览后批准。")
    initialized = database.status == "ok" and database.schema_version == SCHEMA_VERSION
    try:
        _discover_source_mode(root)
        document_available = True
    except DocumentError:
        document_available = False
    return WorkspaceSnapshot(
        name=binding.name,
        path=str(root),
        initialized=initialized,
        document_available=document_available,
        database=database,
        outline=outline,
        warnings=warnings,
    )


def _slot_error_code(slot_draft: Path) -> str:
    return "ERR_DRAFT_MISSING" if not slot_draft.is_file() else "ERR_SLOT_FENCE"


def _slot_snapshot(root: Path, outline: Outline, slot_id: str) -> SlotSnapshot:
    slot = outline.slots[slot_id]
    limit, unit = slot_budget_limit(slot.language)
    budget = slot.word_budget if slot.word_budget is not None else limit
    try:
        body = read_slot_body(root, slot.slot_id, outline=outline)
    except OutlineError as exc:
        return SlotSnapshot(
            slot_id=slot.slot_id,
            language=slot.language.value,
            unit=unit,
            budget=budget,
            limit=limit,
            topic_sentence=slot.topic_sentence,
            closing_bridge=slot.closing_bridge,
            allowed_refs=list(slot.allowed_refs),
            fence_ok=False,
            error=_error(
                _slot_error_code(slot.draft_file),
                str(exc),
                "修复该槽位的一对有序围栏；其他槽位仍会独立展示。",
            ),
        )

    citations = extract_citations(
        body.body,
        latex=slot.draft_file.suffix.lower() == ".tex",
    )
    outside = unauthorized_citation_keys(citations, (), slot.allowed_refs)
    return SlotSnapshot(
        slot_id=slot.slot_id,
        language=slot.language.value,
        unit=unit,
        count=count_slot_units(body.body, slot.language),
        budget=budget,
        limit=limit,
        content_hash=body.content_hash,
        topic_sentence=slot.topic_sentence,
        closing_bridge=slot.closing_bridge,
        allowed_refs=list(slot.allowed_refs),
        citations=citations,
        citations_outside_allowed_refs=outside,
        body=body.body,
        fence_ok=True,
    )


def slots_snapshot(binding: WorkspaceBinding) -> SlotsResponse:
    root = binding.workspace
    try:
        outline = load_outline(root)
    except OutlineError as exc:
        exists = (root / DEFAULT_OUTLINE_PATH).is_file()
        code = "ERR_OUTLINE_INVALID" if exists else "ERR_OUTLINE_MISSING"
        return SlotsResponse(
            slots=[],
            outline_status="error" if exists else "missing",
            outline_error=_error(
                code,
                str(exc),
                "修复 prewrite/outline.yaml 后重新读取。",
            ),
        )
    slots = [_slot_snapshot(root, outline, slot_id) for slot_id in outline.slots]
    return SlotsResponse(slots=slots, outline_status="ok")


def slot_snapshot(binding: WorkspaceBinding, slot_id: str) -> SlotSnapshot:
    root = binding.workspace
    try:
        outline = load_outline(root)
    except OutlineError as exc:
        exists = (root / DEFAULT_OUTLINE_PATH).is_file()
        raise ApiError(
            "ERR_OUTLINE_INVALID" if exists else "ERR_OUTLINE_MISSING",
            str(exc),
            "修复 prewrite/outline.yaml 后重新读取。",
            status_code=422 if exists else 404,
        ) from exc
    if slot_id not in outline.slots:
        raise ApiError(
            "ERR_SLOT_NOT_FOUND",
            f"Slot {slot_id!r} is not declared in prewrite/outline.yaml.",
            "Use a slot id from GET /api/slots.",
            status_code=404,
            details={"slot_id": slot_id},
        )
    return _slot_snapshot(root, outline, slot_id)


__all__ = ["slot_snapshot", "slots_snapshot", "workspace_snapshot"]
