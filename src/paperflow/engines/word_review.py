"""Import real Word comments/revisions as pending PaperFlow proposals.

D2 is deliberately read-only at import time: the Markdown source and the D1
baseline are never rewritten.  Proposals are mapped to slots by current
bookmarks first, then by the baseline text with a conservative fuzzy fallback;
ambiguous items remain ``unmapped`` and keep their original OOXML content.
Only an explicit human approval changes the draft, outline or protected
baseline.
"""

from __future__ import annotations

import hashlib
import json
import re
import sqlite3
import zipfile
from collections.abc import Iterator, Sequence
from contextlib import closing, contextmanager
from dataclasses import dataclass
from dataclasses import field as dataclass_field
from datetime import UTC, datetime
from difflib import SequenceMatcher
from pathlib import Path
from typing import Any
from uuid import UUID, uuid4

import yaml  # type: ignore[import-untyped]
from lxml import etree  # type: ignore[import-untyped]
from pydantic import ValidationError
from rapidfuzz import fuzz

from paperflow.core.db import (
    SCHEMA_VERSION,
    connect_database,
    database_path,
    ensure_word_schema,
    resolve_workspace,
)
from paperflow.core.db_migrate import ensure_v2_m3_schema
from paperflow.core.models import (
    OutlineInput,
    WordExportBaseline,
    WordExportV2Anchor,
    WordMappingStatus,
    WordProposalComment,
    WordProposalKind,
    WordProposalRecord,
    WordProposalStatus,
    WordProposalTargetBlock,
    WorktreeStatus,
)
from paperflow.drafting import (
    atomic_write_text,
    compute_files_sha256,
    load_document,
    normalize_lf,
    workspace_publish_lock,
)
from paperflow.engines.export_text import markdown_review_structure
from paperflow.engines.outline import (
    Outline,
    OutlineError,
    extract_protected_text,
    load_outline,
    normalize_newlines,
    protected_text_sha256,
    read_slot_spans,
)
from paperflow.engines.word_bridge import V2_BOOKMARK_PREFIX, WordBridgeError
from paperflow.worktree import (
    _publish_log_path,
    _recover_pending_publish,
    accept_worktree_diff,
    cleanup_worktree,
    create_worktree_task,
    ensure_git_workspace,
    finalize_worktree_diff,
)

_W_NS = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
_W = f"{{{_W_NS}}}"
BOOKMARK_PREFIX = "pf_slot_"
MIN_EXACT_TEXT = 20
FUZZY_MIN_SCORE = 85.0
FUZZY_MARGIN = 10.0
CONTEXT_CHARS = 160
_MAX_REVIEW_PACKAGE_BYTES = 128 * 1024 * 1024
_MAX_REVIEW_XML_BYTES = 16 * 1024 * 1024


@dataclass(frozen=True)
class _BookmarkRange:
    slot_id: str
    name: str
    start: int
    end: int


@dataclass(frozen=True)
class _CommentBody:
    comment_id: str
    author: str | None
    occurred_at: datetime | None
    text: str


@dataclass(frozen=True)
class _Comment:
    comment_id: str
    author: str | None
    occurred_at: datetime | None
    text: str
    anchor_text: str
    start: int
    end: int
    context_before: str
    context_after: str


@dataclass(frozen=True)
class _Revision:
    revision_id: str
    kind: str
    author: str | None
    occurred_at: datetime | None
    text: str
    start: int
    end: int
    bookmark_names: tuple[str, ...] = ()
    source_start: int = 0
    source_end: int = 0


@dataclass(frozen=True)
class _Edit:
    kind: str
    author: str | None
    occurred_at: datetime | None
    anchor_text: str
    original_text: str
    proposed_text: str
    start: int
    end: int
    context_before: str
    context_after: str
    raw_payload: dict[str, Any]


@dataclass(frozen=True)
class _Mapping:
    status: WordMappingStatus
    affected_slots: tuple[str, ...]
    reason: str
    raw: dict[str, Any]


@dataclass(frozen=True)
class _ReviewDocument:
    visible_text: str
    comments: tuple[_Comment, ...]
    revisions: tuple[_Revision, ...]
    bookmarks: dict[str, _BookmarkRange]
    v2_bookmarks: dict[str, _BookmarkRange] = dataclass_field(default_factory=dict)
    deleted_paragraph_breaks: tuple[_Revision, ...] = ()
    source_text: str = ""


@dataclass(frozen=True)
class WordImportReport:
    import_id: UUID
    docx_path: Path
    baseline_path: Path
    proposals: tuple[WordProposalRecord, ...]
    inserted: int
    skipped: int
    warnings: tuple[str, ...] = ()

    def to_dict(self) -> dict[str, Any]:
        return {
            "ok": True,
            "import_id": str(self.import_id),
            "docx_path": str(self.docx_path),
            "baseline_path": str(self.baseline_path),
            "inserted": self.inserted,
            "skipped": self.skipped,
            "mapped": self._count(WordMappingStatus.MAPPED),
            "partial": self._count(WordMappingStatus.PARTIAL),
            "protected": self._count(WordMappingStatus.PROTECTED),
            "unmapped": self._count(WordMappingStatus.UNMAPPED),
            "warnings": list(self.warnings),
            "proposals": [proposal.model_dump(mode="json") for proposal in self.proposals],
        }

    def _count(self, status: WordMappingStatus) -> int:
        return sum(1 for proposal in self.proposals if proposal.mapping_status is status)


@dataclass(frozen=True)
class WordApprovalResult:
    proposal: WordProposalRecord
    draft_changed: bool
    outline_changed: bool
    baseline_refreshed: bool
    message: str

    def to_dict(self) -> dict[str, Any]:
        return {
            "ok": True,
            "proposal_id": str(self.proposal.proposal_id),
            "status": self.proposal.status.value,
            "kind": self.proposal.kind.value,
            "mapping_status": self.proposal.mapping_status.value,
            "affected_slots": list(self.proposal.affected_slots),
            "draft_changed": self.draft_changed,
            "outline_changed": self.outline_changed,
            "baseline_refreshed": self.baseline_refreshed,
            "message": self.message,
        }


def import_word_proposals(
    workspace: str | Path | None,
    docx: str | Path,
    *,
    baseline: str | Path | None = None,
) -> WordImportReport:
    """Parse a Word-saved reviewed DOCX and persist pending proposals."""

    root = resolve_workspace(workspace)
    docx_path = _resolve_inside(root, docx, "Reviewed DOCX")
    if not docx_path.is_file():
        raise WordBridgeError(
            "ERR_WORD_REVIEW_DOCX_NOT_FOUND",
            f"Reviewed DOCX not found: {docx_path}",
            "Pass a Word-saved .docx file inside the workspace.",
        )
    baseline_path = _resolve_baseline(root, docx_path, baseline)
    baseline_model = _load_baseline(baseline_path)
    docx_sha256 = _sha256_file(docx_path)
    warnings: list[str] = []

    if baseline_model.mode == "v2_manuscript":
        for rel_path, expected_sha in baseline_model.file_snapshots.items():
            candidate = _resolve_inside(root, rel_path, "source manuscript")
            if not candidate.is_file():
                warnings.append(f"Baseline source file is missing: {rel_path}")
                continue
            current_sha = _sha256_text(_read_text(candidate))
            if current_sha != expected_sha:
                warnings.append(
                    f"Current manuscript file {rel_path} differs from baseline snapshot; "
                    "accepting revisions will use three-way merge."
                )
        review = _parse_review_docx(docx_path)
        import_id = uuid4()
        records = _build_v2_records(
            root=root,
            import_id=import_id,
            docx_path=docx_path,
            baseline_path=baseline_path,
            docx_sha256=docx_sha256,
            baseline=baseline_model,
            review=review,
        )
    else:
        draft_path = _resolve_inside(root, baseline_model.source_draft, "source draft")
        outline_path = _resolve_inside(root, baseline_model.outline_path, "outline")
        outline: Outline | None = None
        protected_text: str | None = None
        try:
            if not draft_path.is_file():
                raise WordBridgeError(
                    "ERR_WORD_DRAFT_NOT_FOUND",
                    f"Baseline source draft is missing: {draft_path}",
                    "Restore the draft or export a fresh baseline.",
                )
            outline = load_outline(root, outline_path=outline_path)
            draft_text = _read_text(draft_path)
            spans = read_slot_spans(draft_text, outline)
            protected_text = extract_protected_text(draft_text, spans.values())
            if _sha256_text(draft_text) != baseline_model.source_sha256:
                warnings.append(
                    "Current draft differs from the baseline source hash; "
                    "bookmark-less fallback used the current draft text."
                )
        except (OutlineError, OSError, WordBridgeError) as exc:
            warnings.append(f"Protected-text fallback unavailable: {exc}")

        review = _parse_review_docx(docx_path)
        import_id = uuid4()
        records = _build_records(
            root=root,
            import_id=import_id,
            docx_path=docx_path,
            baseline_path=baseline_path,
            docx_sha256=docx_sha256,
            baseline=baseline_model,
            review=review,
            outline=outline,
            protected_text=protected_text,
        )

    inserted: list[WordProposalRecord] = []
    skipped = 0
    with _open_db(root) as connection:
        connection.execute("BEGIN IMMEDIATE")
        try:
            for record in records:
                cursor = connection.execute(
                    "INSERT OR IGNORE INTO word_proposals"
                    "(proposal_id, fingerprint, import_id, docx_path, baseline_path, "
                    "kind, author, occurred_at, anchor_text, original_text, proposed_text, "
                    "context_before, context_after, affected_slots_json, mapping_status, "
                    "mapping_reason, status, raw_payload_json, created_at, decided_at) "
                    "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                    (
                        str(record.proposal_id),
                        record.fingerprint,
                        str(record.import_id),
                        record.docx_path,
                        record.baseline_path,
                        record.kind.value,
                        record.author,
                        _datetime_text(record.occurred_at),
                        record.anchor_text,
                        record.original_text,
                        record.proposed_text,
                        record.context_before,
                        record.context_after,
                        json.dumps(record.affected_slots, ensure_ascii=False),
                        record.mapping_status.value,
                        record.mapping_reason,
                        record.status.value,
                        json.dumps(record.raw_payload, ensure_ascii=False),
                        _datetime_text(record.created_at),
                        None,
                    ),
                )
                if cursor.rowcount:
                    inserted.append(record)
                else:
                    skipped += 1
            connection.execute("COMMIT")
        except BaseException:
            if connection.in_transaction:
                connection.execute("ROLLBACK")
            raise

    return WordImportReport(
        import_id=import_id,
        docx_path=docx_path,
        baseline_path=baseline_path,
        proposals=tuple(inserted),
        inserted=len(inserted),
        skipped=skipped,
        warnings=tuple(warnings),
    )


def list_word_proposals(
    workspace: str | Path | None,
    *,
    status: str | None = None,
) -> list[WordProposalRecord]:
    """List proposals, newest first, optionally filtered by status."""

    if status is not None and status not in {
        item.value for item in WordProposalStatus
    }:
        raise WordBridgeError(
            "ERR_WORD_PROPOSAL_STATUS",
            f"Unknown proposal status: {status!r}",
            "Use pending, accepted or rejected.",
        )
    root = resolve_workspace(workspace)
    with _open_db(root, read_only=True) as connection:
        if not _proposal_table_exists(connection):
            return []
        if status is None:
            rows = connection.execute(
                "SELECT * FROM word_proposals ORDER BY created_at DESC, proposal_id"
            ).fetchall()
        else:
            rows = connection.execute(
                "SELECT * FROM word_proposals WHERE status = ? "
                "ORDER BY created_at DESC, proposal_id",
                (status,),
            ).fetchall()
    return [_row_to_record(row) for row in rows]


def get_word_proposal(
    workspace: str | Path | None,
    proposal_id: str,
) -> WordProposalRecord:
    """Return one proposal or raise a structured not-found error."""

    root = resolve_workspace(workspace)
    with _open_db(root, read_only=True) as connection:
        return _get_proposal(connection, proposal_id)


def _get_proposal(connection: sqlite3.Connection, proposal_id: str) -> WordProposalRecord:
    row = None
    if _proposal_table_exists(connection):
        row = connection.execute(
            "SELECT * FROM word_proposals WHERE proposal_id = ?",
            (proposal_id,),
        ).fetchone()
    if row is None:
        raise WordBridgeError(
            "ERR_WORD_PROPOSAL_NOT_FOUND",
            f"Proposal not found: {proposal_id}",
            "Run `pf word proposals` to list pending proposals.",
        )
    return _row_to_record(row)


def _proposal_table_exists(connection: sqlite3.Connection) -> bool:
    return connection.execute(
        "SELECT 1 FROM sqlite_schema WHERE type = 'table' AND name = 'word_proposals'"
    ).fetchone() is not None


def reject_word_proposal(
    workspace: str | Path | None,
    proposal_id: str,
) -> WordProposalRecord:
    """Reject a pending proposal without touching the draft or baseline."""

    root = resolve_workspace(workspace)
    with workspace_publish_lock(root), _open_db(root) as connection, connection:
        _recover_pending_publish(root)
        connection.execute("BEGIN IMMEDIATE")
        record = _pending_proposal(connection, proposal_id)
        return _decide_record(connection, record, WordProposalStatus.REJECTED)


def _pending_proposal(connection: sqlite3.Connection, proposal_id: str) -> WordProposalRecord:
    record = _get_proposal(connection, proposal_id)
    if record.status is not WordProposalStatus.PENDING:
        raise WordBridgeError(
            "ERR_WORD_PROPOSAL_NOT_PENDING",
            f"Proposal is already {record.status.value}: {proposal_id}",
            "Only pending proposals can be decided.",
        )
    return record


def approve_word_proposal(
    workspace: str | Path | None,
    proposal_id: str,
    *,
    replacement: str | None = None,
    refresh_baseline: bool = False,
    acknowledge: bool = False,
    expected_doc_sha256: str | None = None,
    target_block_id: str | None = None,
    after_markdown: str | None = None,
) -> WordApprovalResult:
    """Apply one pending proposal after explicit human approval."""

    root = resolve_workspace(workspace)
    with workspace_publish_lock(root):
        _recover_pending_publish(root)
        with _open_db(root, read_only=True) as reader:
            record = _pending_proposal(reader, proposal_id)
        if record.mode == "v2_manuscript" and not acknowledge:
            # Prepare both the worktree and the post-approval audit tables before
            # opening the proposal writer, while a fresh database can be migrated.
            ensure_v2_m3_schema(root)
        with _open_db(root) as connection, connection:
            if record.mode == "v2_manuscript":
                return _approve_v2(
                    root=root,
                    connection=connection,
                    record=record,
                    replacement=replacement,
                    acknowledge=acknowledge,
                    expected_doc_sha256=expected_doc_sha256,
                    target_block_id=target_block_id,
                    after_markdown=after_markdown,
                )
            connection.execute("BEGIN IMMEDIATE")
            return _approve(
                root,
                connection,
                record,
                replacement=replacement,
                refresh_baseline=refresh_baseline,
                acknowledge=acknowledge,
            )


def comment_word_proposal(
    workspace: str | Path | None,
    proposal_id: str,
    *,
    comment: str,
    followup_task_id: str | None = None,
    transaction: sqlite3.Connection | None = None,
) -> WordProposalRecord:
    """Append an author review comment to a pending proposal without touching draft files."""

    cleaned = comment.strip()
    if not cleaned:
        raise WordBridgeError(
            "ERR_REQUEST_INVALID",
            "Comment text cannot be empty.",
            "Provide a non-empty comment.",
        )
    root = resolve_workspace(workspace)
    def append(connection: sqlite3.Connection) -> WordProposalRecord:
        record = _pending_proposal(connection, proposal_id)
        entry = WordProposalComment(
            comment_id=str(uuid4()),
            comment=cleaned,
            followup_task_id=followup_task_id,
            created_at=datetime.now(UTC).isoformat(),
        )
        raw_payload = dict(record.raw_payload)
        v2_meta = dict(raw_payload.get("v2") or {})
        comments_list = list(v2_meta.get("comments") or [])
        comments_list.append(entry.model_dump(mode="json"))
        v2_meta["comments"] = comments_list
        if "mode" not in v2_meta:
            v2_meta["mode"] = record.mode
        raw_payload["v2"] = v2_meta
        connection.execute(
            "UPDATE word_proposals SET raw_payload_json = ? WHERE proposal_id = ?",
            (json.dumps(raw_payload, ensure_ascii=False), str(record.proposal_id)),
        )
        return _get_proposal(connection, str(record.proposal_id))

    if transaction is not None:
        return append(transaction)
    with workspace_publish_lock(root), _open_db(root) as connection, connection:
        _recover_pending_publish(root)
        connection.execute("BEGIN IMMEDIATE")
        return append(connection)


def _approve(
    root: Path,
    connection: sqlite3.Connection,
    record: WordProposalRecord,
    *,
    replacement: str | None,
    refresh_baseline: bool,
    acknowledge: bool,
) -> WordApprovalResult:
    if replacement is not None and acknowledge:
        raise WordBridgeError(
            "ERR_WORD_INVALID_APPROVAL",
            "Do not combine --replacement with --acknowledge.",
            "Use a replacement to edit, or acknowledge to close a review item.",
        )
    if replacement is not None and record.kind is not WordProposalKind.COMMENT:
        raise WordBridgeError(
            "ERR_WORD_INVALID_APPROVAL",
            "Only comment proposals accept a replacement.",
            "Approve insert/delete/replace proposals as recorded, or edit manually.",
        )

    if acknowledge:
        accepted = _decide_record(connection, record, WordProposalStatus.ACCEPTED)
        return WordApprovalResult(
            proposal=accepted,
            draft_changed=False,
            outline_changed=False,
            baseline_refreshed=False,
            message="Proposal acknowledged; draft and baseline unchanged.",
        )

    if record.mapping_status is WordMappingStatus.UNMAPPED:
        raise WordBridgeError(
            "ERR_WORD_PROPOSAL_UNMAPPED",
            "This proposal has no reliable slot mapping.",
            "Preserve it for manual review, reject it, or acknowledge it explicitly.",
        )
    if record.kind is WordProposalKind.COMMENT and replacement is None:
        raise WordBridgeError(
            "ERR_WORD_COMMENT_REPLACEMENT_REQUIRED",
            "A Word comment is advisory; provide the human-approved replacement text.",
            "Pass --replacement '<approved text>' or --acknowledge to close the item.",
        )
    if (
        record.mapping_status is WordMappingStatus.PROTECTED
        and not refresh_baseline
    ):
        raise WordBridgeError(
            "ERR_WORD_BASELINE_REFRESH_REQUIRED",
            "This proposal changes protected text outside the slot fences.",
            "Re-run approve with --refresh-baseline after reviewing the protected sentence.",
        )

    baseline_path = _resolve_inside(root, record.baseline_path, "baseline")
    baseline = _load_baseline(baseline_path)
    draft_path = _resolve_inside(root, baseline.source_draft, "source draft")
    outline_path = _resolve_inside(root, baseline.outline_path, "outline")
    raw_draft = _read_text(draft_path, preserve_newlines=True)
    old_draft = normalize_newlines(raw_draft)
    outline = load_outline(root, outline_path=outline_path)
    spans = read_slot_spans(old_draft, outline)
    old_protected = extract_protected_text(old_draft, spans.values())
    if (
        refresh_baseline
        and protected_text_sha256(old_draft, spans.values())
        != baseline.protected_text_sha256
    ):
        raise WordBridgeError(
            "ERR_WORD_BASELINE_STALE",
            "Protected draft text already differs from the approved baseline.",
            "Review the existing protected changes separately before refreshing the baseline.",
        )
    regions = _target_regions(
        old_draft,
        spans,
        record,
    )
    new_draft, edit_start, edit_end = _apply_edit(
        old_draft,
        regions,
        record,
        replacement=replacement,
    )
    try:
        new_spans = read_slot_spans(new_draft, outline)
    except OutlineError as exc:
        raise WordBridgeError(
            "ERR_WORD_ANCHOR_NOT_FOUND",
            f"The proposed edit would break the slot fences: {exc}",
            "Review the proposal manually; the draft was not modified.",
        ) from exc

    new_protected = extract_protected_text(new_draft, new_spans.values())
    if record.mapping_status is not WordMappingStatus.PROTECTED and new_protected != old_protected:
        raise WordBridgeError(
            "ERR_WORD_BASELINE_REFRESH_REQUIRED",
            "A mapped proposal cannot change text outside its slots.",
            "Apply the protected edit separately after reviewing its scope.",
        )
    old_outline = _read_text(outline_path, preserve_newlines=True)
    new_outline = old_outline
    if record.mapping_status is WordMappingStatus.PROTECTED:
        inserted_end = edit_end + len(new_draft) - len(old_draft)
        new_outline = _update_locked_sentences(
            old_outline, outline, old_draft, edit_start, edit_end,
            new_draft[edit_start:inserted_end],
        )

    files = {}
    if new_draft != old_draft:
        inserted_end = edit_end + len(new_draft) - len(old_draft)
        files[draft_path] = _preserve_draft_newlines(
            raw_draft, edit_start, edit_end, new_draft[edit_start:inserted_end]
        ).encode("utf-8")
    if new_outline != old_outline:
        files[outline_path] = new_outline.encode("utf-8")
    if refresh_baseline:
        files[baseline_path] = _refreshed_baseline_bytes(
            baseline, new_draft, outline, reason=f"approved proposal {record.proposal_id}",
        )
    with _write_files_atomic(files):
        accepted = _decide_record(connection, record, WordProposalStatus.ACCEPTED)
        connection.commit()

    return WordApprovalResult(
        proposal=accepted,
        draft_changed=new_draft != old_draft,
        outline_changed=new_outline != old_outline,
        baseline_refreshed=refresh_baseline,
        message=(
            f"Approved {record.kind.value} proposal for "
            f"{', '.join(record.affected_slots) if record.affected_slots else 'protected text'}."
        ),
    )


def _parse_review_docx(path: Path) -> _ReviewDocument:
    def read_part(archive: zipfile.ZipFile, name: str) -> bytes:
        info = archive.getinfo(name)
        if info.file_size <= _MAX_REVIEW_XML_BYTES:
            with archive.open(info) as stream:
                data = stream.read(_MAX_REVIEW_XML_BYTES + 1)
            if len(data) <= _MAX_REVIEW_XML_BYTES:
                return data
        raise WordBridgeError("ERR_WORD_REVIEW_INVALID", f"Word review XML is too large: {name}.")

    try:
        if path.stat().st_size > _MAX_REVIEW_PACKAGE_BYTES:
            raise WordBridgeError("ERR_WORD_REVIEW_INVALID", "The Word review exceeds 128 MiB.")
        with zipfile.ZipFile(path) as archive:
            names = set(archive.namelist())
            if "word/document.xml" not in names:
                raise WordBridgeError(
                    "ERR_WORD_REVIEW_INVALID",
                    "The reviewed DOCX has no word/document.xml.",
                    "Save a normal Word .docx file and retry.",
                )
            document_xml = read_part(archive, "word/document.xml")
            comments_xml = (
                read_part(archive, "word/comments.xml")
                if "word/comments.xml" in names
                else None
            )
    except zipfile.BadZipFile as exc:
        raise WordBridgeError(
            "ERR_WORD_REVIEW_INVALID",
            f"Reviewed DOCX is not a valid OOXML package: {exc}",
            "Save the review as .docx from Word and retry.",
        ) from exc
    except OSError as exc:
        raise WordBridgeError(
            "ERR_WORD_REVIEW_INVALID",
            f"Could not read reviewed DOCX: {exc}",
            "Check the file permissions and retry.",
        ) from exc

    root = _parse_review_xml(document_xml, "word/document.xml")
    body = root.find(_W + "body")
    if body is None:
        raise WordBridgeError(
            "ERR_WORD_REVIEW_INVALID",
            "The reviewed DOCX has no body.",
            "Save a normal Word .docx file and retry.",
        )

    parts: list[str] = []
    offset = 0
    source_parts: list[str] = []
    source_offset = 0

    def append_text(value: str) -> None:
        nonlocal offset
        if value:
            parts.append(value)
            offset += len(value)

    def append_source(value: str) -> None:
        nonlocal source_offset
        if value:
            source_parts.append(value)
            source_offset += len(value)

    bookmark_starts: dict[str, tuple[str, int]] = {}
    bookmark_ends: dict[str, int] = {}
    open_v2_bookmarks: dict[str, str] = {}
    comment_starts: dict[str, int] = {}
    comment_ends: dict[str, int] = {}
    comment_refs: dict[str, int] = {}
    revisions: list[_Revision] = []
    active_revisions: list[dict[str, Any]] = []
    deleted_paragraph_breaks: list[_Revision] = []
    paragraph_deletion: Any = None
    paragraph_bookmarks: tuple[str, ...] = ()

    for event, element in etree.iterwalk(body, events=("start", "end")):
        tag = _local_name(element.tag)
        if event == "start":
            if tag == "p":
                if parts and parts[-1] != "\n":
                    if paragraph_deletion is not None and paragraph_bookmarks:
                        deleted_paragraph_breaks.append(_Revision(
                            revision_id=paragraph_deletion.get(f"{_W}id") or "",
                            kind="del",
                            author=paragraph_deletion.get(f"{_W}author"),
                            occurred_at=_parse_datetime(paragraph_deletion.get(f"{_W}date")),
                            text="\n\n",
                            start=offset,
                            end=offset + 1,
                            bookmark_names=(*paragraph_bookmarks, *open_v2_bookmarks.values()),
                            source_start=source_offset,
                            source_end=source_offset + 1,
                        ))
                    append_text("\n")
                if source_parts and source_parts[-1] != "\n":
                    append_source("\n")
                paragraph_deletion = element.find(f"{_W}pPr/{_W}rPr/{_W}del")
                paragraph_bookmarks = tuple(open_v2_bookmarks.values())
            elif tag in {"t", "delText", "tab", "br", "cr"}:
                value = {"tab": "\t", "br": "\n", "cr": "\n"}.get(tag, element.text or "")
                if tag != "delText" and not any(r["tag"] == "del" for r in active_revisions):
                    append_text(value)
                if not any(r["tag"] == "ins" for r in active_revisions):
                    append_source(value)
            elif tag == "bookmarkStart":
                name = element.get(f"{_W}name")
                bookmark_id = element.get(f"{_W}id")
                if name and bookmark_id:
                    bookmark_starts[bookmark_id] = (name, offset)
                    if name.startswith(V2_BOOKMARK_PREFIX):
                        open_v2_bookmarks[bookmark_id] = name
            elif tag == "bookmarkEnd":
                bookmark_id = element.get(f"{_W}id")
                if bookmark_id:
                    bookmark_ends[bookmark_id] = offset
                    open_v2_bookmarks.pop(bookmark_id, None)
            elif tag == "commentRangeStart":
                comment_id = element.get(f"{_W}id")
                if comment_id:
                    comment_starts[comment_id] = offset
            elif tag == "commentRangeEnd":
                comment_id = element.get(f"{_W}id")
                if comment_id:
                    comment_ends[comment_id] = offset
            elif tag == "commentReference":
                comment_id = element.get(f"{_W}id")
                if comment_id:
                    comment_refs[comment_id] = offset
            elif tag in {"ins", "del"}:
                active_revisions.append(
                    {
                        "tag": tag,
                        "element": element,
                        "start": offset,
                        "source_start": source_offset,
                        "author": element.get(f"{_W}author"),
                        "date": _parse_datetime(element.get(f"{_W}date")),
                        "id": element.get(f"{_W}id") or "",
                        "bookmark_names": tuple(open_v2_bookmarks.values()),
                    }
                )
        else:
            if tag in {"ins", "del"} and active_revisions:
                revision = active_revisions.pop()
                text = _revision_text(element, deleted=tag == "del")
                if text:
                    revisions.append(
                        _Revision(
                            revision_id=str(revision["id"]),
                            kind=str(revision["tag"]),
                            author=revision["author"],
                            occurred_at=revision["date"],
                            text=text,
                            start=int(revision["start"]),
                            end=offset,
                            bookmark_names=revision["bookmark_names"],
                            source_start=revision["source_start"],
                            source_end=source_offset,
                        )
                    )

    visible_text = "".join(parts)
    bookmarks: dict[str, _BookmarkRange] = {}
    v2_bookmarks: dict[str, _BookmarkRange] = {}
    for bookmark_id, (name, start) in bookmark_starts.items():
        end = bookmark_ends.get(bookmark_id)
        if end is None or end < start:
            continue
        if name.startswith(BOOKMARK_PREFIX):
            slot_id = name[len(BOOKMARK_PREFIX) :]
            if slot_id and end > start:
                bookmarks[slot_id] = _BookmarkRange(
                    slot_id=slot_id,
                    name=name,
                    start=start,
                    end=end,
                )
        elif name.startswith(V2_BOOKMARK_PREFIX):
            v2_bookmarks[name] = _BookmarkRange(
                slot_id=name,
                name=name,
                start=start,
                end=end,
            )

    comment_bodies = _parse_comment_bodies(comments_xml)
    comments: list[_Comment] = []
    for comment_id, body_comment in comment_bodies.items():
        comment_start = comment_starts.get(comment_id)
        comment_end = comment_ends.get(comment_id)
        reference = comment_refs.get(comment_id)
        if comment_start is None and comment_end is None:
            comment_start = comment_end = reference
        elif comment_start is None:
            comment_start = comment_end
        elif comment_end is None:
            comment_end = comment_start
        if comment_start is None:
            comment_start = 0
        if comment_end is None:
            comment_end = comment_start
        if comment_start > comment_end:
            comment_start, comment_end = comment_end, comment_start
        anchor = visible_text[comment_start:comment_end]
        comments.append(
            _Comment(
                comment_id=comment_id,
                author=body_comment.author,
                occurred_at=body_comment.occurred_at,
                text=body_comment.text,
                anchor_text=anchor,
                start=comment_start,
                end=comment_end,
                context_before=visible_text[
                    max(0, comment_start - CONTEXT_CHARS) : comment_start
                ],
                context_after=visible_text[comment_end : comment_end + CONTEXT_CHARS],
            )
        )
    comments.sort(key=lambda item: (item.start, item.end, item.comment_id))
    revisions.sort(key=lambda item: (item.start, item.end, item.revision_id))
    return _ReviewDocument(
        visible_text=visible_text,
        comments=tuple(comments),
        revisions=tuple(revisions),
        bookmarks=bookmarks,
        v2_bookmarks=v2_bookmarks,
        deleted_paragraph_breaks=tuple(deleted_paragraph_breaks),
        source_text="".join(source_parts),
    )


def _parse_review_xml(xml: bytes, part: str) -> etree._Element:
    try:
        return etree.fromstring(xml)
    except etree.XMLSyntaxError as exc:
        raise WordBridgeError(
            "ERR_WORD_REVIEW_INVALID",
            f"The reviewed DOCX contains invalid XML in {part}.",
            "Re-save the review as .docx in Word and retry.",
        ) from exc


def _parse_comment_bodies(xml: bytes | None) -> dict[str, _CommentBody]:
    if xml is None:
        return {}
    root = _parse_review_xml(xml, "word/comments.xml")
    bodies: dict[str, _CommentBody] = {}
    for comment in root.iter(_W + "comment"):
        comment_id = comment.get(f"{_W}id")
        if not comment_id:
            continue
        paragraphs: list[str] = []
        for paragraph in comment.iter(_W + "p"):
            text = "".join(
                child.text or "" for child in paragraph.iter(_W + "t")
            ).strip()
            if text:
                paragraphs.append(text)
        text = "\n".join(paragraphs).strip()
        bodies[comment_id] = _CommentBody(
            comment_id=comment_id,
            author=comment.get(f"{_W}author"),
            occurred_at=_parse_datetime(comment.get(f"{_W}date")),
            text=text,
        )
    return bodies


def _revision_text(element: Any, *, deleted: bool) -> str:
    pieces: list[str] = []
    for child in element.iter():
        tag = _local_name(child.tag)
        if tag == ("delText" if deleted else "t"):
            pieces.append(child.text or "")
        elif tag == "tab":
            pieces.append("\t")
        elif tag in {"br", "cr"}:
            pieces.append("\n")
    return "".join(pieces)


def _build_records(
    *,
    root: Path,
    import_id: UUID,
    docx_path: Path,
    baseline_path: Path,
    docx_sha256: str,
    baseline: WordExportBaseline,
    review: _ReviewDocument,
    outline: Outline | None,
    protected_text: str | None,
) -> list[WordProposalRecord]:
    records: list[WordProposalRecord] = []
    for comment in review.comments:
        edit = _Edit(
            kind=WordProposalKind.COMMENT.value,
            author=comment.author,
            occurred_at=comment.occurred_at,
            anchor_text=comment.anchor_text or comment.text,
            original_text=comment.anchor_text,
            proposed_text=comment.text,
            start=comment.start,
            end=comment.end,
            context_before=comment.context_before,
            context_after=comment.context_after,
            raw_payload={
                "comment_id": comment.comment_id,
                "range_start": comment.start,
                "range_end": comment.end,
            },
        )
        records.append(
            _record_for_edit(
                root=root,
                import_id=import_id,
                docx_path=docx_path,
                baseline_path=baseline_path,
                docx_sha256=docx_sha256,
                baseline=baseline,
                outline=outline,
                protected_text=protected_text,
                visible_text=review.visible_text,
                bookmarks=review.bookmarks,
                edit=edit,
            )
        )
    for edit in _group_revisions(review):
        records.append(
            _record_for_edit(
                root=root,
                import_id=import_id,
                docx_path=docx_path,
                baseline_path=baseline_path,
                docx_sha256=docx_sha256,
                baseline=baseline,
                outline=outline,
                protected_text=protected_text,
                visible_text=review.visible_text,
                bookmarks=review.bookmarks,
                edit=edit,
            )
        )
    records.sort(key=lambda item: (item.raw_payload.get("range_start", 0), item.proposal_id.int))
    return records


def _group_revisions(review: _ReviewDocument, *, document_first: bool = False) -> list[_Edit]:
    # In Document-First, joining deletions across a paragraph break requires a
    # tracked OOXML deletion of that break. Adjacent text deletions are independent.
    raw_revs = list(review.revisions)
    revisions: list[_Revision] = []
    breaks = {item.start: item for item in review.deleted_paragraph_breaks}
    merged_breaks: set[int] = set()
    for rev in raw_revs:
        if (
            revisions
            and rev.kind == "del"
            and revisions[-1].kind == "del"
            and _same_revision_author(revisions[-1], rev)
            and revisions[-1].end < rev.start
            and set(review.visible_text[revisions[-1].end : rev.start]) <= {"\n"}
            and (not document_first or all(
                pos in breaks
                for pos in range(revisions[-1].end, rev.start)
            ))
        ):
            prev = revisions[-1]
            sep = review.visible_text[prev.end : rev.start]
            merged_breaks.update(range(prev.end, rev.start))
            revisions[-1] = _Revision(
                revision_id=f"{prev.revision_id},{rev.revision_id}",
                kind="del",
                author=prev.author or rev.author,
                occurred_at=prev.occurred_at or rev.occurred_at,
                text=prev.text + sep + rev.text,
                start=prev.start,
                end=rev.end,
                bookmark_names=(*prev.bookmark_names, *rev.bookmark_names),
                source_start=prev.source_start,
                source_end=rev.source_end,
            )
            continue
        revisions.append(rev)

    used: set[int] = set()
    edits: list[_Edit] = []

    def context(revision: _Revision, start: int, end: int) -> tuple[str, str]:
        if document_first:
            source = review.source_text
            start, end = revision.source_start, revision.source_end
        else:
            source = review.visible_text
        return source[max(0, start - CONTEXT_CHARS):start], source[end:end + CONTEXT_CHARS]

    for index, revision in enumerate(revisions):
        if index in used:
            continue
        partner_index = None
        for candidate_index, candidate in enumerate(revisions):
            if candidate_index in used or candidate.kind == revision.kind:
                continue
            if not _same_revision_author(revision, candidate):
                continue
            if _revision_pair_overlaps(revision, candidate):
                partner_index = candidate_index
                break
        if partner_index is not None:
            used.update({index, partner_index})
            partner = revisions[partner_index]
            deletion = revision if revision.kind == "del" else partner
            insertion = revision if revision.kind == "ins" else partner
            start = min(deletion.start, insertion.start)
            end = max(deletion.end, insertion.end)
            before, after = context(deletion, start, end)
            edits.append(
                _Edit(
                    kind=WordProposalKind.REPLACE.value,
                    author=deletion.author or insertion.author,
                    occurred_at=deletion.occurred_at or insertion.occurred_at,
                    anchor_text=review.visible_text[start:end] or insertion.text,
                    original_text=deletion.text,
                    proposed_text=insertion.text,
                    start=start,
                    end=end,
                    context_before=before,
                    context_after=after,
                    raw_payload={
                        "revision_ids": [deletion.revision_id, insertion.revision_id],
                        **({"v2_bookmarks": [*deletion.bookmark_names, *insertion.bookmark_names]}
                           if document_first else {}),
                        "range_start": start,
                        "range_end": end,
                    },
                )
            )
            continue
        used.add(index)
        start, end = revision.start, revision.end
        before, after = context(revision, start, end)
        edits.append(
            _Edit(
                kind=(
                    WordProposalKind.DELETE.value
                    if revision.kind == "del"
                    else WordProposalKind.INSERT.value
                ),
                author=revision.author,
                occurred_at=revision.occurred_at,
                anchor_text=revision.text,
                original_text=revision.text if revision.kind == "del" else "",
                proposed_text=revision.text if revision.kind == "ins" else "",
                start=start,
                end=end,
                context_before=before,
                context_after=after,
                raw_payload={
                    "revision_ids": [revision.revision_id],
                    **({"v2_bookmarks": list(revision.bookmark_names)} if document_first else {}),
                    "range_start": start,
                    "range_end": end,
                },
            )
        )
    if document_first:
        for pos, deletion in breaks.items():
            if pos in merged_breaks:
                continue
            edits.append(_Edit(
                kind=WordProposalKind.DELETE.value,
                author=deletion.author,
                occurred_at=deletion.occurred_at,
                anchor_text="¶",
                original_text="¶",
                proposed_text="",
                start=deletion.start,
                end=deletion.end,
                context_before=review.visible_text[max(0, pos - CONTEXT_CHARS):pos],
                context_after=review.visible_text[deletion.end:deletion.end + CONTEXT_CHARS],
                raw_payload={
                    "revision_ids": [deletion.revision_id],
                    "v2_bookmarks": list(deletion.bookmark_names),
                    "range_start": deletion.start,
                    "range_end": deletion.end,
                    "paragraph_break_deleted": True,
                },
            ))
    edits.sort(key=lambda item: (item.start, item.end))
    return edits


def _record_for_edit(
    *,
    root: Path,
    import_id: UUID,
    docx_path: Path,
    baseline_path: Path,
    docx_sha256: str,
    baseline: WordExportBaseline,
    outline: Outline | None,
    protected_text: str | None,
    visible_text: str,
    bookmarks: dict[str, _BookmarkRange],
    edit: _Edit,
) -> WordProposalRecord:
    mapping = _map_edit(
        edit,
        baseline=baseline,
        bookmarks=bookmarks,
        visible_text=visible_text,
        protected_text=protected_text,
        outline=outline,
    )
    raw_payload = {
        **edit.raw_payload,
        "mapping": mapping.raw,
        "context_before": edit.context_before,
        "context_after": edit.context_after,
    }
    fingerprint_payload = {
        "docx_sha256": docx_sha256,
        "kind": edit.kind,
        "author": edit.author,
        "occurred_at": _datetime_text(edit.occurred_at),
        "anchor": edit.anchor_text,
        "original": edit.original_text,
        "proposed": edit.proposed_text,
        "start": edit.start,
        "end": edit.end,
        "ids": edit.raw_payload.get("revision_ids")
        or edit.raw_payload.get("comment_id"),
    }
    fingerprint = hashlib.sha256(
        json.dumps(
            fingerprint_payload,
            ensure_ascii=False,
            sort_keys=True,
        ).encode("utf-8")
    ).hexdigest()
    try:
        return WordProposalRecord(
            proposal_id=uuid4(),
            fingerprint=fingerprint,
            import_id=import_id,
            docx_path=_relative_path(root, docx_path),
            baseline_path=_relative_path(root, baseline_path),
            kind=WordProposalKind(edit.kind),
            author=edit.author,
            occurred_at=edit.occurred_at,
            anchor_text=edit.anchor_text,
            original_text=edit.original_text,
            proposed_text=edit.proposed_text,
            context_before=edit.context_before,
            context_after=edit.context_after,
            affected_slots=list(mapping.affected_slots),
            mapping_status=mapping.status,
            mapping_reason=mapping.reason,
            status=WordProposalStatus.PENDING,
            raw_payload=raw_payload,
            created_at=datetime.now(UTC),
        )
    except ValidationError as exc:
        raise WordBridgeError(
            "ERR_WORD_REVIEW_INVALID",
            f"Could not record a Word proposal: {exc}",
            "Check the reviewed DOCX and re-import.",
        ) from exc


def _map_edit(
    edit: _Edit,
    *,
    baseline: WordExportBaseline,
    bookmarks: dict[str, _BookmarkRange],
    visible_text: str,
    protected_text: str | None,
    outline: Outline | None,
) -> _Mapping:
    overlaps = [
        slot.slot_id
        for slot in baseline.slots
        if slot.slot_id in bookmarks
        and _ranges_overlap(edit.start, edit.end, bookmarks[slot.slot_id])
    ]
    if overlaps:
        return _Mapping(
            status=WordMappingStatus.MAPPED,
            affected_slots=tuple(overlaps),
            reason=(
                "cross-slot bookmark overlap"
                if len(overlaps) > 1
                else "bookmark overlap"
            ),
            raw={
                "bookmarks": {
                    slot_id: {
                        "start": bookmarks[slot_id].start,
                        "end": bookmarks[slot_id].end,
                    }
                    for slot_id in overlaps
                }
            },
        )

    missing = [
        slot.slot_id for slot in baseline.slots if slot.slot_id not in bookmarks
    ]
    if not missing:
        return _Mapping(
            status=WordMappingStatus.PROTECTED,
            affected_slots=(),
            reason="range lies outside all slot bookmarks",
            raw={"missing_slots": []},
        )

    unique_slot = _unique_token_slot(edit, baseline)
    if unique_slot is not None:
        return _Mapping(
            status=WordMappingStatus.MAPPED,
            affected_slots=(unique_slot,),
            reason="bookmark-less fallback: unique changed text",
            raw={"candidates": [unique_slot], "mode": "unique_changed_text"},
        )
    protected_anchor = _normalise(_protected_anchor(edit))
    protected_norm = _normalise(protected_text) if protected_text else ""
    if (
        protected_norm
        and len(protected_anchor) >= 8
        and protected_anchor in protected_norm
    ):
        return _Mapping(
            status=WordMappingStatus.PROTECTED,
            affected_slots=(),
            reason="bookmark-less fallback: changed text is in protected text",
            raw={"mode": "protected_anchor"},
        )

    slot_locator = _slot_locator(edit)
    protected_locator = _protected_locator(edit)
    return _fuzzy_map(
        slot_locator=slot_locator,
        protected_locator=protected_locator,
        anchor_text=edit.anchor_text,
        baseline=baseline,
        protected_text=protected_text,
        missing_slots=missing,
        outline=outline,
        visible_text=visible_text,
    )


def _fuzzy_map(
    *,
    slot_locator: str,
    protected_locator: str,
    anchor_text: str,
    baseline: WordExportBaseline,
    protected_text: str | None,
    missing_slots: Sequence[str],
    outline: Outline | None,
    visible_text: str,
) -> _Mapping:
    locator = _normalise(slot_locator)
    protected = _normalise(protected_locator)
    anchor = _normalise(anchor_text)
    slot_text = {
        slot.slot_id: _normalise(slot.visible_text) for slot in baseline.slots
    }
    slot_scores = [
        (slot.slot_id, float(fuzz.partial_ratio(locator, slot_text[slot.slot_id])))
        for slot in baseline.slots
        if slot_text[slot.slot_id]
    ]
    slot_scores.sort(key=lambda item: item[1], reverse=True)
    high_slots = [
        slot_id for slot_id, score in slot_scores if score >= FUZZY_MIN_SCORE
    ]
    raw_scores = {
        "slot_scores": {slot_id: round(score, 2) for slot_id, score in slot_scores},
        "missing_slots": list(missing_slots),
        "outline_slots": list(outline.slots) if outline is not None else [],
        "visible_length": len(visible_text),
        "anchor_length": len(anchor),
    }

    def multi_span() -> _Mapping | None:
        if len(high_slots) < 2:
            return None
        total = sum(len(slot_text[slot_id]) for slot_id in high_slots)
        if total <= 0 or len(anchor) < 0.7 * total:
            return None
        return _Mapping(
            status=WordMappingStatus.MAPPED,
            affected_slots=tuple(high_slots),
            reason="bookmark-less fallback: anchor spans multiple slot texts",
            raw={**raw_scores, "candidates": high_slots, "mode": "multi_span"},
        )

    contained = [
        slot.slot_id
        for slot in baseline.slots
        if len(slot_text[slot.slot_id]) >= MIN_EXACT_TEXT
        and slot_text[slot.slot_id] in locator
    ]
    if len(contained) >= 2:
        return _Mapping(
            status=WordMappingStatus.MAPPED,
            affected_slots=tuple(contained),
            reason="bookmark-less fallback: locator contains multiple slot texts",
            raw={**raw_scores, "candidates": contained, "mode": "contained"},
        )
    if len(contained) == 1:
        spanning = multi_span()
        if spanning is not None:
            return spanning
        return _Mapping(
            status=WordMappingStatus.MAPPED,
            affected_slots=(contained[0],),
            reason="bookmark-less fallback: locator contains slot text",
            raw={**raw_scores, "candidates": contained, "mode": "contained"},
        )

    containing = [
        slot.slot_id
        for slot in baseline.slots
        if len(locator) >= MIN_EXACT_TEXT and locator in slot_text[slot.slot_id]
    ]
    if len(containing) > 1:
        spanning = multi_span()
        if spanning is not None:
            return spanning
        return _Mapping(
            status=WordMappingStatus.UNMAPPED,
            affected_slots=(),
            reason="bookmark-less fallback: locator matches multiple slot texts",
            raw={**raw_scores, "candidates": containing, "mode": "containing"},
        )
    if len(containing) == 1:
        spanning = multi_span()
        if spanning is not None:
            return spanning
        return _Mapping(
            status=WordMappingStatus.MAPPED,
            affected_slots=(containing[0],),
            reason="bookmark-less fallback: locator is contained in slot text",
            raw={**raw_scores, "candidates": containing, "mode": "containing"},
        )

    protected_norm = _normalise(protected_text) if protected_text else ""
    if (
        protected_norm
        and len(protected) >= MIN_EXACT_TEXT
        and (protected in protected_norm or protected_norm in protected)
    ):
        return _Mapping(
            status=WordMappingStatus.PROTECTED,
            affected_slots=(),
            reason="bookmark-less fallback: locator matches protected text",
            raw={**raw_scores, "mode": "protected_exact"},
        )

    protected_score = (
        max(
            float(fuzz.partial_ratio(protected, protected_norm)),
            float(fuzz.partial_ratio(locator, protected_norm)),
        )
        if protected_norm
        else 0.0
    )
    raw_scores["protected_score"] = round(protected_score, 2)
    spanning = multi_span()
    if spanning is not None:
        return spanning
    best_slot, best_score = slot_scores[0] if slot_scores else ("", 0.0)
    second_score = slot_scores[1][1] if len(slot_scores) > 1 else 0.0
    if (
        protected_score >= FUZZY_MIN_SCORE
        and protected_score >= best_score + FUZZY_MARGIN
    ):
        return _Mapping(
            status=WordMappingStatus.PROTECTED,
            affected_slots=(),
            reason="bookmark-less fallback: protected text is the best match",
            raw={**raw_scores, "mode": "protected_fuzzy"},
        )
    if best_score >= FUZZY_MIN_SCORE and best_score - second_score >= FUZZY_MARGIN:
        return _Mapping(
            status=WordMappingStatus.MAPPED,
            affected_slots=(best_slot,),
            reason="bookmark-less fallback: unique fuzzy match",
            raw={**raw_scores, "mode": "fuzzy"},
        )
    if best_score >= FUZZY_MIN_SCORE:
        return _Mapping(
            status=WordMappingStatus.UNMAPPED,
            affected_slots=(),
            reason="bookmark-less fallback: ambiguous fuzzy candidates",
            raw={**raw_scores, "mode": "ambiguous"},
        )
    return _Mapping(
        status=WordMappingStatus.UNMAPPED,
        affected_slots=(),
        reason="bookmark-less fallback: no reliable slot or protected match",
        raw={**raw_scores, "mode": "none"},
    )


def _unique_token_slot(
    edit: _Edit,
    baseline: WordExportBaseline,
) -> str | None:
    if edit.kind in {
        WordProposalKind.REPLACE.value,
        WordProposalKind.INSERT.value,
    }:
        token = edit.proposed_text
    elif edit.kind == WordProposalKind.DELETE.value:
        token = edit.original_text
    else:
        return None
    normalized = _normalise(token)
    if len(normalized) < 2:
        return None
    matches = [
        slot.slot_id
        for slot in baseline.slots
        if normalized in _normalise(slot.visible_text)
    ]
    return matches[0] if len(matches) == 1 else None


def _protected_anchor(edit: _Edit) -> str:
    if edit.kind == WordProposalKind.INSERT.value:
        return edit.proposed_text
    if edit.kind == WordProposalKind.COMMENT.value:
        return edit.anchor_text or edit.proposed_text
    return edit.original_text


def _slot_locator(edit: _Edit) -> str:
    if edit.kind == WordProposalKind.COMMENT.value:
        anchor = _normalise(edit.anchor_text)
        if len(anchor) >= MIN_EXACT_TEXT:
            return edit.anchor_text
        return f"{edit.context_before[-100:]} {edit.anchor_text} {edit.context_after[:100]}"
    if edit.kind in {WordProposalKind.REPLACE.value, WordProposalKind.INSERT.value}:
        value = edit.proposed_text or edit.anchor_text
        return f"{edit.context_before[-100:]} {value} {edit.context_after[:100]}"
    return f"{edit.original_text} {edit.context_before[-100:]} {edit.context_after[:100]}"


def _protected_locator(edit: _Edit) -> str:
    if edit.kind == WordProposalKind.INSERT.value:
        value = edit.proposed_text
    elif edit.kind == WordProposalKind.COMMENT.value:
        value = edit.anchor_text or edit.proposed_text
    else:
        value = edit.original_text
    return f"{edit.context_before[-100:]} {value} {edit.context_after[:100]}"


def _target_regions(
    draft_text: str,
    spans: dict[str, Any],
    record: WordProposalRecord,
) -> list[tuple[int, int]]:
    if record.mapping_status is WordMappingStatus.PROTECTED:
        regions: list[tuple[int, int]] = []
        cursor = 0
        for span in sorted(spans.values(), key=lambda item: item.body_start):
            if cursor < span.body_start:
                regions.append((cursor, span.body_start))
            cursor = max(cursor, span.body_end)
        if cursor < len(draft_text):
            regions.append((cursor, len(draft_text)))
        return regions
    slot_spans = [
        spans[slot_id]
        for slot_id in record.affected_slots
        if slot_id in spans
    ]
    if not slot_spans:
        raise WordBridgeError(
            "ERR_WORD_PROPOSAL_UNMAPPED",
            "Proposal references slots that are no longer in the draft.",
            "Re-export the draft and re-import the Word review.",
        )
    return [(span.body_start, span.body_end) for span in slot_spans]


def _apply_edit(
    text: str,
    regions: Sequence[tuple[int, int]],
    record: WordProposalRecord,
    *,
    replacement: str | None,
) -> tuple[str, int, int]:
    if record.kind is WordProposalKind.INSERT:
        insert_text = normalize_newlines(record.proposed_text)
        if not insert_text:
            raise WordBridgeError(
                "ERR_WORD_ANCHOR_NOT_FOUND",
                "The insertion proposal has no text to insert.",
                "Review the Word revision manually.",
            )
        position = _locate_insertion(text, regions, record)
        return text[:position] + insert_text + text[position:], position, position

    if record.kind is WordProposalKind.COMMENT:
        if replacement is None:
            raise WordBridgeError(
                "ERR_WORD_COMMENT_REPLACEMENT_REQUIRED",
                "A replacement is required for a Word comment.",
                "Pass the human-approved replacement text.",
            )
        original = record.anchor_text
        new_text = replacement
    elif record.kind is WordProposalKind.DELETE:
        original = record.original_text
        new_text = ""
    elif record.kind is WordProposalKind.REPLACE:
        original = record.original_text
        new_text = record.proposed_text
    else:
        raise WordBridgeError(
            "ERR_WORD_INVALID_APPROVAL",
            f"Unsupported proposal kind: {record.kind.value}",
            "Review the proposal manually.",
        )

    if not original:
        raise WordBridgeError(
            "ERR_WORD_ANCHOR_NOT_FOUND",
            "The proposal has no source text to locate.",
            "Review the Word revision manually.",
        )
    position = _locate_replacement(text, regions, original, record)
    end = position + len(original)
    return text[:position] + normalize_newlines(new_text) + text[end:], position, end


def _locate_replacement(
    text: str,
    regions: Sequence[tuple[int, int]],
    original: str,
    record: WordProposalRecord,
) -> int:
    candidates: list[tuple[int, float]] = []
    for region_start, region_end in regions:
        region = text[region_start:region_end]
        start = 0
        while True:
            found = region.find(original, start)
            if found < 0:
                break
            absolute = region_start + found
            candidates.append(
                (absolute, _context_score(text, absolute, absolute + len(original), record))
            )
            start = found + 1
    if not candidates:
        raise WordBridgeError(
            "ERR_WORD_ANCHOR_NOT_FOUND",
            f"Could not find the approved source text in the draft: {original[:80]!r}",
            "Review the proposal manually; the draft and baseline were not modified.",
        )
    candidates.sort(key=lambda item: item[1], reverse=True)
    if len(candidates) > 1 and candidates[0][1] - candidates[1][1] < 10.0:
        raise WordBridgeError(
            "ERR_WORD_ANCHOR_AMBIGUOUS",
            f"Multiple draft locations match the approved text: {original[:80]!r}",
            "Review the proposal manually; no file was modified.",
        )
    return candidates[0][0]


def _locate_insertion(
    text: str,
    regions: Sequence[tuple[int, int]],
    record: WordProposalRecord,
) -> int:
    context_after = record.context_after.split("\n", 1)[0][:80]
    context_before = record.context_before.rsplit("\n", 1)[-1][-80:]
    candidates: list[int] = []
    for region_start, region_end in regions:
        region = text[region_start:region_end]
        if context_after:
            start = 0
            while True:
                found = region.find(context_after, start)
                if found < 0:
                    break
                candidates.append(region_start + found)
                start = found + 1
        if context_before:
            start = 0
            while True:
                found = region.find(context_before, start)
                if found < 0:
                    break
                candidates.append(region_start + found + len(context_before))
                start = found + 1
    candidates = sorted(set(candidates))
    if not candidates:
        raise WordBridgeError(
            "ERR_WORD_ANCHOR_NOT_FOUND",
            "Could not locate the insertion point in the draft.",
            "Review the proposal manually; the draft and baseline were not modified.",
        )
    if len(candidates) > 1 and context_before and context_after:
        matching_both = [
            pos for pos in candidates
            if text[:pos].endswith(context_before) and text.startswith(context_after, pos)
        ]
        if len(matching_both) == 1:
            return matching_both[0]
    if len(candidates) > 1:
        raise WordBridgeError(
            "ERR_WORD_ANCHOR_AMBIGUOUS",
            "Multiple draft locations match the insertion context.",
            "Review the proposal manually; no file was modified.",
        )
    return candidates[0]


def _update_locked_sentences(
    outline_text: str,
    outline: Outline,
    draft: str,
    start: int,
    end: int,
    replacement: str,
) -> str:
    updated = outline_text
    expected: list[tuple[str, str, str]] = []
    for slot in outline.slots.values():
        for field, sentence in (
            ("topic_sentence", slot.topic_sentence),
            ("closing_bridge", slot.closing_bridge),
        ):
            if not sentence:
                continue
            for match in re.finditer(re.escape(sentence), draft):
                if end < match.start() or start > match.end():
                    continue
                if start != end and (end == match.start() or start == match.end()):
                    continue
                if (
                    start < match.start() or end > match.end()
                    or draft.count(sentence) != 1 or updated.count(sentence) != 1
                ):
                    raise WordBridgeError(
                        "ERR_WORD_ANCHOR_AMBIGUOUS",
                        f"Locked sentence cannot be updated unambiguously: {sentence!r}",
                        "Review the sentence and outline manually.",
                    )
                offset = start - match.start()
                new_sentence = sentence[:offset] + replacement + sentence[end - match.start():]
                updated = updated.replace(sentence, new_sentence, 1)
                expected.append((slot.slot_id, field, new_sentence))

    if expected:
        try:
            model = OutlineInput.model_validate(yaml.safe_load(updated))
            entries = (model.slots.items() if isinstance(model.slots, dict)
                       else ((None, item) for item in model.slots))
            by_id = {(item.id or item.slot_id or key or '').strip(): item
                     for key, item in entries}
            if any(getattr(by_id[key], field) != value for key, field, value in expected):
                raise ValueError("Locked sentence did not round-trip through YAML.")
        except (ValidationError, yaml.YAMLError, ValueError, KeyError) as exc:
            raise WordBridgeError(
                "ERR_WORD_SLOT_CONTEXT",
                f"Could not write the approved sentence to outline.yaml: {exc}",
                "Update complex YAML scalars manually.",
            ) from exc
    return updated


def _refreshed_baseline_bytes(
    baseline: WordExportBaseline,
    draft_text: str,
    outline: Outline,
    *,
    reason: str,
) -> bytes:
    spans = read_slot_spans(draft_text, outline)
    slot_models = []
    for slot in baseline.slots:
        span = spans.get(slot.slot_id)
        if span is None:
            raise WordBridgeError(
                "ERR_WORD_SLOT_CONTEXT",
                f"Slot {slot.slot_id!r} is missing while refreshing the baseline.",
                "Restore the slot fences before approving protected text.",
            )
        body = draft_text[span.body_start : span.body_end]
        slot_models.append(
            slot.model_copy(
                update={
                    "body": body,
                    "body_sha256": _sha256_text(body),
                }
            )
        )
    refreshed = baseline.model_copy(
        update={
            "source_sha256": _sha256_text(draft_text),
            "protected_text_sha256": protected_text_sha256(
                draft_text, spans.values()
            ),
            "slots": slot_models,
            "refreshed_at": datetime.now(UTC),
            "refresh_reason": reason,
        }
    )
    return (
        json.dumps(
            refreshed.model_dump(mode="json"),
            ensure_ascii=False,
            indent=2,
        )
        + "\n"
    ).encode("utf-8")


def _decide_record(
    connection: sqlite3.Connection,
    record: WordProposalRecord,
    status: WordProposalStatus,
) -> WordProposalRecord:
    decided_at = datetime.now(UTC)
    connection.execute(
        "UPDATE word_proposals SET status = ?, decided_at = ? WHERE proposal_id = ?",
        (status.value, _datetime_text(decided_at), str(record.proposal_id)),
    )
    return record.model_copy(update={"status": status, "decided_at": decided_at})


@contextmanager
def _write_files_atomic(files: dict[Path, bytes]) -> Iterator[None]:
    staged: list[tuple[Path, Path, Path | None]] = []
    published: list[tuple[Path, Path | None]] = []
    try:
        for target, content in files.items():
            target.parent.mkdir(parents=True, exist_ok=True)
            temporary = target.with_name(f".{target.name}.{uuid4().hex}.tmp")
            backup = (
                target.with_name(f".{target.name}.{uuid4().hex}.bak") if target.exists() else None
            )
            staged.append((temporary, target, backup))
            temporary.write_bytes(content)
            if backup is not None:
                backup.write_bytes(target.read_bytes())
        for temporary, target, backup in staged:
            temporary.replace(target)
            published.append((target, backup))
        yield
    except BaseException as exc:
        for target, backup in reversed(published):
            if backup is None:
                target.unlink(missing_ok=True)
            else:
                backup.replace(target)
        if not isinstance(exc, OSError):
            raise
        raise WordBridgeError(
            "ERR_WORD_WRITE_FAILED",
            f"Could not update the draft, outline or baseline: {exc}",
            "Close the files in Word/editor, check permissions, and retry.",
        ) from exc
    finally:
        for temporary, _, backup in staged:
            temporary.unlink(missing_ok=True)
            if backup is not None:
                backup.unlink(missing_ok=True)


@contextmanager
def _open_db(root: Path, *, read_only: bool = False) -> Iterator[sqlite3.Connection]:
    path = database_path(root)
    if not path.is_file():
        raise WordBridgeError(
            "ERR_WORKSPACE_NOT_INITIALIZED",
            f"Workspace is not initialized: {root}",
            "Run `pf init --workspace <workspace>` first.",
        )
    connection = (
        sqlite3.connect(f"{path.as_uri()}?mode=ro", uri=True)
        if read_only else connect_database(path)
    )
    with closing(connection):
        connection.row_factory = sqlite3.Row
        row = connection.execute(
            "SELECT value FROM system_meta WHERE key = 'schema_version'"
        ).fetchone()
        if row is None or str(row[0]) != SCHEMA_VERSION:
            raise WordBridgeError(
                "ERR_WORKSPACE_NOT_INITIALIZED",
                "Workspace schema is not initialized.",
                "Run `pf init --workspace <workspace>` first.",
            )
        if not read_only:
            ensure_word_schema(connection)
        yield connection


def _load_baseline(path: Path) -> WordExportBaseline:
    if not path.is_file():
        raise WordBridgeError(
            "ERR_WORD_BASELINE_NOT_FOUND",
            f"Word baseline not found: {path}",
            "Pass --baseline or export the advisor DOCX with `pf word export` first.",
        )
    try:
        return WordExportBaseline.model_validate_json(
            path.read_text(encoding="utf-8")
        )
    except (OSError, UnicodeDecodeError, ValidationError) as exc:
        raise WordBridgeError(
            "ERR_WORD_BASELINE_INVALID",
            f"Could not read the Word baseline {path}: {exc}",
            "Re-export the DOCX and baseline, then retry.",
        ) from exc


def _resolve_baseline(
    root: Path,
    docx_path: Path,
    baseline: str | Path | None,
) -> Path:
    if baseline is None:
        candidate = (
            root
            / ".paperflow"
            / "word_baselines"
            / f"{docx_path.stem}.json"
        )
        if not candidate.is_file():
            candidates = sorted(
                (root / ".paperflow" / "word_baselines").glob("*.json")
            )
            if len(candidates) == 1:
                candidate = candidates[0]
    else:
        candidate = Path(baseline)
    candidate = _resolve_inside(root, candidate, "baseline")
    if not candidate.is_file():
        raise WordBridgeError(
            "ERR_WORD_BASELINE_NOT_FOUND",
            f"Word baseline not found for {docx_path.name}: {candidate}",
            "Pass --baseline with the JSON written by `pf word export`.",
        )
    return candidate


def _row_to_record(row: sqlite3.Row) -> WordProposalRecord:
    try:
        raw_payload = json.loads(row["raw_payload_json"] or "{}")
        v2_meta = raw_payload.get("v2") if isinstance(raw_payload, dict) else None
        v2_dict = v2_meta if isinstance(v2_meta, dict) else {}
        return WordProposalRecord(
            proposal_id=row["proposal_id"],
            fingerprint=row["fingerprint"],
            import_id=row["import_id"],
            docx_path=row["docx_path"],
            baseline_path=row["baseline_path"],
            kind=row["kind"],
            author=row["author"],
            occurred_at=_parse_datetime(row["occurred_at"]),
            anchor_text=row["anchor_text"],
            original_text=row["original_text"],
            proposed_text=row["proposed_text"],
            context_before=row["context_before"],
            context_after=row["context_after"],
            affected_slots=json.loads(row["affected_slots_json"] or "[]"),
            mapping_status=row["mapping_status"],
            mapping_reason=row["mapping_reason"],
            status=row["status"],
            raw_payload=raw_payload,
            created_at=_parse_datetime(row["created_at"]) or datetime.now(UTC),
            decided_at=_parse_datetime(row["decided_at"]),
            mode=v2_dict.get("mode", "v1_slot"),
            file_path=v2_dict.get("file_path"),
            section_id=v2_dict.get("section_id"),
            block_id=v2_dict.get("block_id"),
            target_blocks=v2_dict.get("target_blocks") or [],
            before_markdown=str(v2_dict.get("before_markdown") or ""),
            after_markdown=str(v2_dict.get("after_markdown") or ""),
            comments=v2_dict.get("comments") or [],
        )
    except (ValidationError, ValueError, TypeError) as exc:
        raise WordBridgeError(
            "ERR_WORD_REVIEW_INVALID",
            f"Stored word proposal is invalid: {exc}",
            "Re-import the review or repair the workspace database.",
        ) from exc


def _resolve_inside(root: Path, value: str | Path, label: str) -> Path:
    candidate = Path(value).expanduser()
    path = candidate if candidate.is_absolute() else root / candidate
    path = path.resolve()
    try:
        path.relative_to(root)
    except ValueError as exc:
        raise WordBridgeError(
            "ERR_WORD_PATH_OUTSIDE",
            f"{label.capitalize()} path must be inside the workspace: {path}",
            "Use a path under the current PaperFlow workspace.",
        ) from exc
    return path


def _preserve_draft_newlines(raw: str, start: int, end: int, replacement: str) -> str:
    """Translate the normalized edit span without rewriting unaffected bytes."""
    def raw_offset(offset: int) -> int:
        for match in re.finditer(r"\r\n", raw):
            if match.start() >= offset:
                break
            offset += 1
        return offset

    newline = re.search(r"\r\n|\r|\n", raw)
    insertion = replacement.replace("\n", newline.group() if newline else "\n")
    return raw[:raw_offset(start)] + insertion + raw[raw_offset(end):]


def _read_text(path: Path, *, preserve_newlines: bool = False) -> str:
    try:
        with path.open(encoding="utf-8", newline="" if preserve_newlines else None) as source:
            return source.read()
    except (OSError, UnicodeDecodeError) as exc:
        raise WordBridgeError(
            "ERR_WORD_DRAFT_NOT_FOUND",
            f"Could not read {path}: {exc}",
            "Save the file as UTF-8 and retry.",
        ) from exc


def _sha256_text(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _relative_path(root: Path, path: Path) -> str:
    return path.relative_to(root).as_posix()


def _datetime_text(value: datetime | None) -> str | None:
    return value.isoformat() if value is not None else None


def _parse_datetime(value: str | None) -> datetime | None:
    if not value:
        return None
    try:
        return datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None


def _normalise(text: str) -> str:
    return " ".join(text.split())


def _local_name(tag: str) -> str:
    return tag.rsplit("}", 1)[-1] if "}" in tag else tag


def _ranges_overlap(start: int, end: int, bookmark: _BookmarkRange) -> bool:
    if start == end:
        return bookmark.start <= start <= bookmark.end
    return start < bookmark.end and end > bookmark.start


def _revision_pair_overlaps(left: _Revision, right: _Revision) -> bool:
    return (
        left.start == right.start
        or left.end == right.start
        or right.end == left.start
        or (left.start < right.end and right.start < left.end)
    )


def _same_revision_author(left: _Revision, right: _Revision) -> bool:
    if left.author and right.author and left.author != right.author:
        return False
    if left.occurred_at and right.occurred_at:
        return abs((left.occurred_at - right.occurred_at).total_seconds()) <= 300
    return True


def _context_score(text: str, start: int, end: int, record: WordProposalRecord) -> float:
    before = text[max(0, start - len(record.context_before)) : start]
    after = text[end : end + len(record.context_after)]
    return float(
        fuzz.ratio(before, record.context_before[-len(before) :])
        + fuzz.ratio(after, record.context_after[: len(after)])
    ) / 2.0


def _v2_find_span_in_markdown(
    md_text: str,
    needle: str,
    context_before: str = "",
    context_after: str = "",
) -> tuple[int, int] | None:
    """Locate visible Word text inside Markdown (exact, whitespace-tolerant, or markup-stripped)."""

    if not needle:
        return None

    def occurrences(pattern: str, text: str) -> list[tuple[int, int]]:
        return [match.span(1) for match in re.finditer(f"(?=({pattern}))", text)]

    matches = set(occurrences(re.escape(needle), md_text))
    tokens = needle.split()
    markers = "*_`"
    strip_markers = str.maketrans("", "", markers)
    if tokens and (not matches or needle == needle.strip()):
        # Consider formatted matches even if the same words occur once without markup.
        pattern = r"\s+".join(re.escape(token) for token in tokens)
        matches.update(occurrences(pattern, md_text))
        raw_indices = [index for index, char in enumerate(md_text) if char not in markers]
        visible = md_text.translate(strip_markers)
        matches.update(
            (raw_indices[start], raw_indices[end - 1] + 1)
            for start, end in occurrences(pattern, visible)
        )
    if not matches:
        return None

    def visible_context(value: str) -> str:
        # Figures carry stable keys in Markdown and generated numbers in Word.
        value = re.sub(r"\[Fig:fig:[a-z0-9_-]+\]|\bFig\.\s+\d+\b", "<figure>", value)
        value = re.sub(r"^[ \t]*#{1,6}[ \t]+", "", value)
        return _normalise(value.translate(strip_markers))

    if not context_before and not context_after:
        return next(iter(matches)) if len(matches) == 1 else None
    before = visible_context(context_before.rsplit("\n", 1)[-1])
    after = visible_context(context_after.split("\n", 1)[0])

    def agrees(span: tuple[int, int]) -> bool:
        start, end = span
        left = visible_context(re.split(r"\n[ \t]*\n", md_text[:start])[-1])
        right = visible_context(re.split(r"\n[ \t]*\n", md_text[end:], maxsplit=1)[0])
        if not left or not before:
            left_matches = left == before
        else:
            left_matches = left.endswith(before) or before.endswith(left)
        if not right or not after:
            right_matches = right == after
        else:
            right_matches = right.startswith(after) or after.startswith(right)
        return left_matches and right_matches

    credible = [span for span in matches if agrees(span)]
    return credible[0] if len(credible) == 1 else None


def _derive_v2_after_markdown(
    before_md: str, edit: _Edit, *, replacement: str | None = None
) -> str:
    """Compute the proposed After-Markdown for a v2 block or span from a Word edit."""

    if edit.raw_payload.get("paragraph_break_deleted"):
        if before_md.count("\n\n") == 1:
            return before_md.replace("\n\n", " ", 1)
        return before_md

    if edit.kind == WordProposalKind.COMMENT.value:
        if replacement is None:
            return before_md
        span = _v2_find_span_in_markdown(
            before_md, edit.anchor_text, edit.context_before, edit.context_after
        )
        if span is not None:
            s, e = span
            return before_md[:s] + normalize_lf(replacement) + before_md[e:]
        return before_md

    if edit.kind in {WordProposalKind.DELETE.value, WordProposalKind.REPLACE.value}:
        proposed = (
            normalize_lf(edit.proposed_text)
            if edit.kind == WordProposalKind.REPLACE.value
            else ""
        )
        span = _v2_find_span_in_markdown(
            before_md, edit.original_text, edit.context_before, edit.context_after
        )
        if span is not None:
            s, e = span
            left, right = before_md[:s], before_md[e:]
            if not proposed and left.endswith(" ") and right.startswith(" "):
                right = right[1:]
            return left + proposed + right
        return before_md

    if edit.kind == WordProposalKind.INSERT.value:
        before = edit.context_before.rsplit("\n", 1)[-1][-80:]
        after = edit.context_after.split("\n", 1)[0][:80]
        # Word's strings include the spaces at the insertion point. Do not guess
        # an offset from a fuzzy context or append an unlocated insertion.
        points = [
            match.start() + len(before)
            for match in re.finditer(f"(?={re.escape(before + after)})", before_md)
        ] if (before + after).strip() else []
        if len(points) == 1:
            at = points[0]
            return before_md[:at] + normalize_lf(edit.proposed_text) + before_md[at:]

    return before_md


def _map_v2_edit(
    edit: _Edit,
    *,
    baseline: WordExportBaseline,
    v2_bookmarks: dict[str, _BookmarkRange],
    visible_text: str,
) -> tuple[WordMappingStatus, list[WordExportV2Anchor], str, dict[str, Any]]:
    tracked = set(edit.raw_payload.get("v2_bookmarks", ())) & v2_bookmarks.keys()
    overlaps = [
        anchor
        for anchor in baseline.anchors
        if (bookmark := v2_bookmarks.get(anchor.bookmark_name)) is not None
        and (anchor.bookmark_name in tracked if tracked else (
            bookmark.start < bookmark.end and _ranges_overlap(edit.start, edit.end, bookmark)
        ))
    ]
    if overlaps:
        reason = "cross-block bookmark overlap" if len(overlaps) > 1 else "bookmark overlap"
        raw: dict[str, Any] = {
            "bookmarks": {
                a.bookmark_name: {
                    "block_id": a.block_id,
                    "start": v2_bookmarks[a.bookmark_name].start,
                    "end": v2_bookmarks[a.bookmark_name].end,
                }
                for a in overlaps
            }
        }
        return WordMappingStatus.MAPPED, overlaps, reason, raw

    missing_anchors = [
        anchor for anchor in baseline.anchors if anchor.bookmark_name not in v2_bookmarks
    ]
    if not missing_anchors and baseline.anchors:
        # Bookmarks intact yet range fell outside (e.g. inside injected figure caption area)
        return (
            WordMappingStatus.UNMAPPED,
            [],
            "range lies outside manuscript block bookmarks",
            {"mode": "outside_bookmarks", "visible_length": len(visible_text)},
        )

    # Bookmark-less fallback
    needle = _normalise(edit.original_text or edit.anchor_text)
    if len(needle) >= MIN_EXACT_TEXT:
        exact_matches = [
            a for a in baseline.anchors if needle in _normalise(a.visible_text)
        ]
        if len(exact_matches) == 1:
            return (
                WordMappingStatus.MAPPED,
                exact_matches,
                "bookmark-less fallback: unique exact anchor text",
                {"mode": "v2_unique_exact", "candidates": [exact_matches[0].block_id]},
            )

    locator_norm = _normalise(_slot_locator(edit))
    anchor_norm = _normalise(edit.anchor_text)
    scored: list[tuple[WordExportV2Anchor, float]] = []
    for a in baseline.anchors:
        vis = _normalise(a.visible_text)
        if not vis:
            continue
        score = float(fuzz.partial_ratio(locator_norm, vis))
        scored.append((a, score))
    scored.sort(key=lambda item: item[1], reverse=True)
    raw_meta = {
        "mode": "v2_fuzzy_fallback",
        "scores": {a.block_id: round(sc, 2) for a, sc in scored[:6]},
        "missing_bookmarks": [a.bookmark_name for a in missing_anchors],
    }

    if scored and scored[0][1] >= FUZZY_MIN_SCORE:
        if len(scored) == 1 or scored[0][1] - scored[1][1] >= FUZZY_MARGIN:
            return (
                WordMappingStatus.MAPPED,
                [scored[0][0]],
                "bookmark-less fallback: fuzzy match",
                {**raw_meta, "candidates": [scored[0][0].block_id]},
            )
        # Check contiguous multi-block span if anchor spans multiple blocks cleanly
        high_ids = {a.block_id for a, sc in scored if sc >= FUZZY_MIN_SCORE}
        contiguous = [a for a in baseline.anchors if a.block_id in high_ids]
        total_len = sum(len(_normalise(a.visible_text)) for a in contiguous)
        if len(contiguous) >= 2 and total_len > 0 and len(anchor_norm) >= 0.7 * total_len:
            return (
                WordMappingStatus.MAPPED,
                contiguous,
                "bookmark-less fallback: anchor spans multiple blocks",
                {**raw_meta, "candidates": [a.block_id for a in contiguous]},
            )
        return (
            WordMappingStatus.UNMAPPED,
            [],
            "bookmark-less fallback ambiguous across multiple blocks",
            {
                **raw_meta,
                "candidates": [a.block_id for a, sc in scored if sc >= FUZZY_MIN_SCORE - 5],
            },
        )

    return (
        WordMappingStatus.UNMAPPED,
        [],
        "could not reliably map revision without bookmarks",
        {**raw_meta, "candidates": [a.block_id for a, _ in scored[:3]]},
    )


def _build_v2_records(
    *,
    root: Path,
    import_id: UUID,
    docx_path: Path,
    baseline_path: Path,
    docx_sha256: str,
    baseline: WordExportBaseline,
    review: _ReviewDocument,
) -> list[WordProposalRecord]:
    raw_edits: list[_Edit] = []
    for comment in review.comments:
        raw_edits.append(
            _Edit(
                kind=WordProposalKind.COMMENT.value,
                author=comment.author,
                occurred_at=comment.occurred_at,
                anchor_text=comment.anchor_text or comment.text,
                original_text=comment.anchor_text,
                proposed_text=comment.text,
                start=comment.start,
                end=comment.end,
                context_before=comment.context_before,
                context_after=comment.context_after,
                raw_payload={
                    "comment_id": comment.comment_id,
                    "range_start": comment.start,
                    "range_end": comment.end,
                },
            )
        )
    raw_edits.extend(_group_revisions(review, document_first=True))

    records: list[WordProposalRecord] = []
    for edit in raw_edits:
        status, matched_anchors, reason, mapping_raw = _map_v2_edit(
            edit,
            baseline=baseline,
            v2_bookmarks=review.v2_bookmarks,
            visible_text=review.visible_text,
        )

        target_blocks: list[WordProposalTargetBlock] = []
        file_path: str | None = None
        section_id: str | None = None
        block_id: str | None = None
        if matched_anchors:
            file_path = matched_anchors[0].file_path
            section_id = matched_anchors[0].section_id
            block_id = matched_anchors[0].block_id
            before_md = "\n\n".join(a.body for a in matched_anchors)
            after_md = _derive_v2_after_markdown(before_md, edit)
            if after_md != before_md and markdown_review_structure(
                after_md
            ) != markdown_review_structure(before_md):
                after_md = before_md
                reason += "; an explicit Markdown edit is required to preserve formatting"
            target_blocks = [
                WordProposalTargetBlock(
                    file_path=a.file_path,
                    section_id=a.section_id,
                    block_id=a.block_id,
                    anchor_id=a.anchor_id,
                    start_line=a.start_line,
                    end_line=a.end_line,
                )
                for a in matched_anchors
            ]
        else:
            before_md = edit.original_text or edit.anchor_text
            after_md = edit.proposed_text

        v2_meta = {
            "mode": "v2_manuscript",
            "baseline_id": str(baseline.baseline_id),
            "file_path": file_path,
            "section_id": section_id,
            "block_id": block_id,
            "target_blocks": [tb.model_dump(mode="json") for tb in target_blocks],
            "before_markdown": before_md,
            "after_markdown": after_md,
            "comments": [],
        }
        raw_payload = {
            **edit.raw_payload,
            "mapping": mapping_raw,
            "context_before": edit.context_before,
            "context_after": edit.context_after,
            "v2": v2_meta,
        }
        fingerprint_payload = {
            "docx_sha256": docx_sha256,
            "kind": edit.kind,
            "author": edit.author,
            "occurred_at": _datetime_text(edit.occurred_at),
            "anchor": edit.anchor_text,
            "original": edit.original_text,
            "proposed": edit.proposed_text,
            "start": edit.start,
            "end": edit.end,
            "ids": edit.raw_payload.get("revision_ids") or edit.raw_payload.get("comment_id"),
        }
        fingerprint = hashlib.sha256(
            json.dumps(fingerprint_payload, ensure_ascii=False, sort_keys=True).encode("utf-8")
        ).hexdigest()
        records.append(
            WordProposalRecord(
                proposal_id=uuid4(),
                fingerprint=fingerprint,
                import_id=import_id,
                docx_path=_relative_path(root, docx_path),
                baseline_path=_relative_path(root, baseline_path),
                kind=WordProposalKind(edit.kind),
                author=edit.author,
                occurred_at=edit.occurred_at,
                anchor_text=edit.anchor_text,
                original_text=edit.original_text,
                proposed_text=edit.proposed_text,
                context_before=edit.context_before,
                context_after=edit.context_after,
                affected_slots=[],
                mapping_status=status,
                mapping_reason=reason,
                status=WordProposalStatus.PENDING,
                raw_payload=raw_payload,
                created_at=datetime.now(UTC),
                mode="v2_manuscript",
                file_path=file_path,
                section_id=section_id,
                block_id=block_id,
                target_blocks=target_blocks,
                before_markdown=before_md,
                after_markdown=after_md,
                comments=[],
            )
        )
    records.sort(key=lambda item: (item.raw_payload.get("range_start", 0), item.proposal_id.int))
    return records


def _edit_from_proposal(record: WordProposalRecord) -> _Edit:
    return _Edit(
        kind=record.kind.value,
        author=record.author,
        occurred_at=record.occurred_at,
        anchor_text=record.anchor_text,
        original_text=record.original_text,
        proposed_text=record.proposed_text,
        start=0,
        end=0,
        context_before=record.context_before,
        context_after=record.context_after,
        raw_payload=record.raw_payload,
    )


def _word_candidate_files(
    current_files: dict[str, str],
    baseline: WordExportBaseline,
    snapshots: dict[str, str],
    blocks: list[WordProposalTargetBlock],
    before: str,
    after: str,
) -> tuple[dict[str, str], dict[str, str]]:
    """Apply a Word revision to verified export coordinates in each chapter."""
    paths = {block.file_path for block in blocks}
    anchors = {anchor.block_id: anchor for anchor in baseline.anchors}
    bases: dict[str, str] = {}
    offsets: dict[str, list[int]] = {}
    for rel in paths:
        if rel not in current_files:
            raise WordBridgeError("ERR_WORD_DRAFT_NOT_FOUND", f"Chapter is missing: {rel}.")
        base = snapshots.get(rel)
        if base is None or _sha256_text(base) != baseline.file_snapshots.get(rel):
            raise WordBridgeError("ERR_WORD_BASELINE_STALE", f"Export snapshot is invalid: {rel}.")
        bases[rel] = base
        offsets[rel] = [0, *(m.end() for m in re.finditer("\n", base)), len(base)]

    def span(block: WordProposalTargetBlock) -> tuple[int, int]:
        anchor = anchors.get(block.block_id)
        lines = offsets[block.file_path]
        if (anchor is not None and anchor.file_path == block.file_path
                and anchor.end_line < len(lines)):
            left, right = lines[anchor.start_line - 1], lines[anchor.end_line]
            body = bases[block.file_path][left:right].removesuffix("\n")
            if body == anchor.body:
                return left, left + len(body)
        raise WordBridgeError("ERR_WORD_BASELINE_STALE", "An exported Word bookmark is invalid.")

    ranges = [span(block) for block in blocks]
    if len(paths) == 1:
        rel = blocks[0].file_path
        left, right = ranges[0][0], ranges[-1][1]
        base = bases[rel]
        if base[left:right] == before:
            return bases, {rel: base[:left] + after + base[right:]}

    # When a Word review spans chapters or hidden section anchors, replace only the
    # corresponding original blocks. The merged text must still have one part per block.
    parts = after.split("\n\n")
    if len(parts) != len(blocks) or any("\n\n" in anchors[b.block_id].body for b in blocks):
        raise WordBridgeError(
            "ERR_WORD_PROPOSAL_UNMAPPED",
            "The revision does not identify distinct replacements for the exported blocks.",
            "Review the affected passages separately or acknowledge after editing the manuscript.",
        )
    candidates = bases.copy()
    for block, (left, right), part in reversed(list(zip(blocks, ranges, parts, strict=True))):
        rel = block.file_path
        candidates[rel] = candidates[rel][:left] + part + candidates[rel][right:]
    changed = {rel: text for rel, text in candidates.items() if text != bases[rel]}
    return {rel: bases[rel] for rel in changed}, changed


def _review_text_patch(before: str, after: str) -> tuple[int, int, str] | None:
    limit = min(len(before), len(after))
    start = next((i for i in range(limit) if before[i] != after[i]), limit)
    suffix = next(
        (i for i in range(limit) if before[-i - 1] != after[-i - 1]), limit,
    )
    if start + suffix > limit:
        # Repeated text can make the same resulting string correspond to different edits.
        return None
    return start, len(before) - suffix, after[start:len(after) - suffix]


_HAN_CHARACTER = r"[\u3400-\u4dbf\u4e00-\u9fff\uf900-\ufaff\U00020000-\U000323af]"
_REVIEW_TOKEN = re.compile(rf"{_HAN_CHARACTER}|(?:(?!{_HAN_CHARACTER})\w)+|\s+|[^\w\s]")


def _combine_review_patches(
    original: str, patches: list[tuple[int, int, str]]
) -> str | None:
    result = original
    previous_start = previous_end = len(original) + 1
    for start, end, replacement in sorted(patches, reverse=True):
        if end > previous_start or (
            end == previous_start and (start == end or previous_start == previous_end)
        ):
            return None
        result = result[:start] + replacement + result[end:]
        previous_start, previous_end = start, end
    return result


def _merge_disjoint_review_edits(before: str, after: str, word: str) -> str | None:
    """Merge distinct edits only when both token alignments produce the same result."""
    before_runs = list(_REVIEW_TOKEN.finditer(before))
    after_runs = list(_REVIEW_TOKEN.finditer(after))
    left = [run[0] for run in before_runs]
    right = [run[0] for run in after_runs]
    common = min(len(left), len(right))
    first = next((i for i in range(common) if left[i] != right[i]), common)
    last = next((i for i in range(common) if left[-i - 1] != right[-i - 1]), common)
    if first + last > common:
        return None
    # A short suffix can be repeated punctuation in a newly appended passage.
    if last < 8:
        last = 0
    left_end, right_end = len(left) - last, len(right) - last
    # Bound word-level matching on large rewrites. The Git merge remains available.
    if max(left_end, right_end) - first > 4096:
        return None
    left_part, right_part = left[first:left_end], right[first:right_end]
    forward = SequenceMatcher(None, left_part, right_part, autojunk=False).get_opcodes()
    reverse = SequenceMatcher(None, left_part[::-1], right_part[::-1], autojunk=False).get_opcodes()
    edits = [(a, b, c, d) for op, a, b, c, d in forward if op != "equal"]
    reverse_edits = [
        (len(left_part) - b, len(left_part) - a, len(right_part) - d, len(right_part) - c)
        for op, a, b, c, d in reversed(reverse) if op != "equal"
    ]
    offsets = [run.start() for run in before_runs] + [len(before)]
    word_patch = _review_text_patch(before, word)
    if word_patch is None:
        return None

    def combine(changes: list[tuple[int, int, int, int]]) -> str | None:
        patches = [
            (offsets[first + a], offsets[first + b], "".join(right_part[c:d]))
            for a, b, c, d in changes
        ]
        return _combine_review_patches(before, [*patches, word_patch])

    merged = combine(edits)
    return merged if edits == reverse_edits or merged == combine(reverse_edits) else None


def _rebase_known_word_revisions(
    connection: sqlite3.Connection,
    record: WordProposalRecord,
    current: dict[str, str],
    baseline: WordExportBaseline,
    snapshots: dict[str, str],
    bases: dict[str, str],
    candidates: dict[str, str],
) -> None:
    """Include known sibling Word changes in both sides of the next Git merge."""
    if all(current[rel] == base for rel, base in bases.items()):
        return
    patches: dict[str, list[tuple[int, int, str]]] = {rel: [] for rel in candidates}
    rows = connection.execute(
        "SELECT * FROM word_proposals WHERE import_id = ? AND status = ?",
        (str(record.import_id), WordProposalStatus.ACCEPTED.value),
    )
    for row in rows:
        sibling = _row_to_record(row)
        if not (sibling.raw_payload.get("v2") or {}).get("applied"):
            continue
        if sibling.before_markdown is None or sibling.after_markdown is None:
            continue
        if not any(block.file_path in patches for block in sibling.target_blocks):
            continue
        try:
            previous_bases, previous_candidates = _word_candidate_files(
                current, baseline, snapshots, sibling.target_blocks,
                sibling.before_markdown, sibling.after_markdown,
            )
        except WordBridgeError:
            return
        for rel, candidate in previous_candidates.items():
            if rel in patches and candidate != previous_bases[rel]:
                patch = _review_text_patch(previous_bases[rel], candidate)
                if patch is None:
                    return
                patches[rel].append(patch)

    for rel, previous in patches.items():
        base = bases[rel]
        if not previous or current[rel] == base:
            continue
        reviewed_base = _combine_review_patches(base, previous)
        proposed_patch = _review_text_patch(base, candidates[rel])
        if proposed_patch is None:
            continue
        merged = _combine_review_patches(base, [*previous, proposed_patch])
        if reviewed_base is not None and merged is not None:
            bases[rel], candidates[rel] = reviewed_base, merged

    # Git merges whole lines. Distinct source spans can still commute when an
    # author adds a section next to the changed closing line of a paragraph.
    for rel, base in bases.items():
        if current[rel] == base:
            continue
        combined = _merge_disjoint_review_edits(base, current[rel], candidates[rel])
        if combined is not None:
            bases[rel], candidates[rel] = current[rel], combined


def _approve_v2(
    *,
    root: Path,
    connection: sqlite3.Connection,
    record: WordProposalRecord,
    replacement: str | None,
    acknowledge: bool,
    expected_doc_sha256: str | None,
    target_block_id: str | None,
    after_markdown: str | None,
) -> WordApprovalResult:
    if replacement is not None and acknowledge:
        raise WordBridgeError(
            "ERR_WORD_INVALID_APPROVAL",
            "Do not combine replacement text with acknowledge.",
            "Provide replacement text or acknowledge to close the item.",
        )
    if replacement is not None and record.kind is not WordProposalKind.COMMENT:
        raise WordBridgeError(
            "ERR_WORD_INVALID_APPROVAL",
            "Only comment proposals accept a replacement snippet.",
            "Edit after_markdown or approve the recorded revision.",
        )

    if acknowledge:
        connection.execute("BEGIN IMMEDIATE")
        accepted = _decide_record(connection, record, WordProposalStatus.ACCEPTED)
        return WordApprovalResult(
            proposal=accepted,
            draft_changed=False,
            outline_changed=False,
            baseline_refreshed=False,
            message="Proposal acknowledged; manuscript unchanged.",
        )

    baseline_path = _resolve_inside(root, record.baseline_path, "baseline")
    baseline = _load_baseline(baseline_path)
    proposed_baseline = (record.raw_payload.get("v2") or {}).get("baseline_id")
    if proposed_baseline is not None and proposed_baseline != str(baseline.baseline_id):
        raise WordBridgeError(
            "ERR_WORD_BASELINE_STALE",
            "The Word export used by this proposal has been replaced.",
            "Import the review against its original export baseline.",
        )
    sources_snapshot_path = _resolve_inside(
        root, baseline_path.parent / "sources" / f"{baseline_path.stem}.json", "source snapshot"
    )
    base_sources: dict[str, str] = {}
    if sources_snapshot_path.is_file():
        try:
            loaded = json.loads(sources_snapshot_path.read_text(encoding="utf-8"))
            if isinstance(loaded, dict):
                base_sources = {str(k): normalize_lf(str(v)) for k, v in loaded.items()}
        except (OSError, ValueError):
            base_sources = {}

    anchor_by_block = {anchor.block_id: anchor for anchor in baseline.anchors}
    target_blocks = list(record.target_blocks)
    resolved_before = record.before_markdown
    resolved_after = record.after_markdown

    if record.mapping_status is WordMappingStatus.UNMAPPED:
        if not target_block_id:
            raise WordBridgeError(
                "ERR_WORD_PROPOSAL_UNMAPPED",
                "This proposal could not be mapped automatically.",
                "Select a target block to apply it, reject it, or acknowledge it.",
            )
        chosen = anchor_by_block.get(target_block_id)
        if chosen is None:
            raise WordBridgeError(
                "ERR_WORD_ANCHOR_NOT_FOUND",
                f"Target block not found in baseline: {target_block_id}",
                "Choose a valid block from the current manuscript.",
            )
        synth_edit = _edit_from_proposal(record)
        if (
            record.kind is WordProposalKind.COMMENT
            and replacement is None
            and after_markdown is None
        ):
            raise WordBridgeError(
                "ERR_WORD_COMMENT_REPLACEMENT_REQUIRED",
                "A Word comment requires replacement text before applying to the manuscript.",
                "Provide replacement text or acknowledge to resolve.",
            )
        resolved_before = chosen.body
        resolved_after = (
            normalize_lf(after_markdown)
            if after_markdown is not None
            else _derive_v2_after_markdown(chosen.body, synth_edit, replacement=replacement)
        )
        target_blocks = [
            WordProposalTargetBlock(
                file_path=chosen.file_path,
                section_id=chosen.section_id,
                block_id=chosen.block_id,
                anchor_id=chosen.anchor_id,
                start_line=chosen.start_line,
                end_line=chosen.end_line,
            )
        ]
    elif record.kind is WordProposalKind.COMMENT:
        if replacement is None and after_markdown is None:
            raise WordBridgeError(
                "ERR_WORD_COMMENT_REPLACEMENT_REQUIRED",
                "A Word comment is advisory; provide the human-approved replacement text.",
                "Provide replacement text, comment revision, or acknowledge to close.",
            )
        combined_before = record.before_markdown or "\n\n".join(
            anchor_by_block[tb.block_id].body
            for tb in target_blocks
            if tb.block_id in anchor_by_block
        )
        resolved_before = combined_before
        synth_edit = _edit_from_proposal(record)
        resolved_after = (
            normalize_lf(after_markdown)
            if after_markdown is not None
            else _derive_v2_after_markdown(combined_before, synth_edit, replacement=replacement)
        )
    elif after_markdown is not None and target_blocks:
        resolved_after = normalize_lf(after_markdown)
    elif resolved_before and resolved_after != resolved_before:
        recalculated = _derive_v2_after_markdown(resolved_before, _edit_from_proposal(record))
        if recalculated != resolved_after:
            raise WordBridgeError(
                "ERR_WORD_PROPOSAL_UNMAPPED",
                "The previously imported text edit no longer matches its Word context.",
                "Supply the edited Markdown explicitly or re-import the reviewed file.",
            )

    if not target_blocks:
        raise WordBridgeError(
            "ERR_WORD_PROPOSAL_UNMAPPED",
            "Proposal has no resolved manuscript target block.",
            "Select a target block before applying.",
        )

    before_seq = resolved_before or ""
    if resolved_after is None or resolved_after == before_seq:
        raise WordBridgeError(
            "ERR_WORD_ANCHOR_NOT_FOUND",
            "The Word change could not be located uniquely within the exported text.",
            "Supply the edited block text or acknowledge after editing the manuscript.",
        )
    if after_markdown is None and markdown_review_structure(
        resolved_after
    ) != markdown_review_structure(before_seq):
        raise WordBridgeError(
            "ERR_WORD_PROPOSAL_UNMAPPED",
            "Applying this Word change would alter manuscript formatting or references.",
            "Supply the edited Markdown explicitly or acknowledge after making the change.",
        )
    document = load_document(root)
    if (after_markdown is not None and expected_doc_sha256 is not None
            and expected_doc_sha256 != document.doc_sha256):
        raise WordBridgeError(
            "ERR_DOC_VERSION_CONFLICT", "The manuscript changed while editing this proposal.",
            "Refresh the manuscript and review the proposed change again.",
        )
    bases, candidates = _word_candidate_files(
        document.file_contents, baseline, base_sources, target_blocks, before_seq, resolved_after,
    )
    _rebase_known_word_revisions(
        connection, record, document.file_contents, baseline, base_sources, bases, candidates,
    )
    raw_payload = dict(record.raw_payload)
    raw_payload["v2"] = {
        **(raw_payload.get("v2") or {}),
        "mode": "v2_manuscript",
        "file_path": target_blocks[0].file_path,
        "section_id": target_blocks[0].section_id,
        "block_id": target_blocks[0].block_id,
        "target_blocks": [block.model_dump(mode="json") for block in target_blocks],
        "before_markdown": resolved_before,
        "after_markdown": resolved_after,
        "applied": True,
    }
    files = list(candidates)
    task_id = uuid4().hex
    current_head = ensure_git_workspace(root, snapshot_initial_files=False)
    current_hash = compute_files_sha256(root, files)
    worktree = create_worktree_task(root, task_id=task_id, target_files=files, source_files=bases)
    try:
        for rel_path, candidate in candidates.items():
            atomic_write_text(root / worktree.worktree_path / rel_path, candidate)
        finalize_worktree_diff(root, task_id)
        accept_worktree_diff(
            root,
            task_id,
            scope="task",
            expected_base_commit=worktree.base_commit,
            expected_head_commit=current_head,
            expected_doc_sha256=current_hash,
            commit_message="review(paperflow): apply Word revision",
            _word_proposal=(str(record.proposal_id), json.dumps(raw_payload, ensure_ascii=False)),
        )
    except BaseException:
        if not _publish_log_path(root).is_file():
            cleanup_worktree(root, task_id, status=WorktreeStatus.FAILED)
        raise

    return WordApprovalResult(
        proposal=_get_proposal(connection, str(record.proposal_id)),
        draft_changed=True,
        outline_changed=False,
        baseline_refreshed=False,
        message=f"Applied Word {record.kind.value} proposal to {', '.join(files)}.",
    )


__all__ = [
    "BOOKMARK_PREFIX",
    "V2_BOOKMARK_PREFIX",
    "WordApprovalResult",
    "WordImportReport",
    "approve_word_proposal",
    "comment_word_proposal",
    "get_word_proposal",
    "import_word_proposals",
    "list_word_proposals",
    "reject_word_proposal",
]
