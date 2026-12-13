"""E2 slot expansion: prompt a local Agent CLI, validate, then publish.

The agent never receives write permission from PaperFlow itself.  Its answer is
turned into a candidate draft in ``.paperflow/cache/agent/<run>/candidate.md`` and
must pass the full E1 ``compile_outline`` gate (fences, protected baseline,
budget and citation whitelist) before the real draft is atomically replaced.
Any failure leaves the draft and baseline untouched.
"""

from __future__ import annotations

import json
import re
import uuid
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from threading import Event

from paperflow.core.agent_runner import (
    AgentPermissionHandler,
    AgentRunResult,
    _select_runner_kind,
    load_runtime_config,
    run_agent,
)
from paperflow.core.db import PaperFlowError, resolve_workspace
from paperflow.core.models import (
    AgentDeliveryMode,
    AgentOutputFormat,
    AgentRuntimeConfig,
)
from paperflow.engines.outline import (
    CompiledSlot,
    OutlineCompileError,
    OutlineError,
    compile_outline,
    load_outline,
    normalize_newlines,
    read_slot_spans,
    sha256_text,
)

BODY_MARKER_START = "<<<PAPERFLOW_BODY>>>"
BODY_MARKER_END = "<<<END_PAPERFLOW_BODY>>>"
DRAFT_MARKER_START = "<<<PAPERFLOW_DRAFT>>>"
DRAFT_MARKER_END = "<<<END_PAPERFLOW_DRAFT>>>"
_FENCE_LINE = re.compile(
    r"(?m)^[ \t]*(?:<!--[ \t]*SLOT_(?:START|END)\b|%[ \t]*SLOT_(?:START|END)\b)"
)


class ExpansionError(PaperFlowError):
    """A local expansion attempt failed with a stable error code."""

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
        self.run: AgentRunResult | None = None

    def to_dict(self) -> dict[str, object]:
        payload: dict[str, object] = {
            "ok": False,
            "error_code": self.code,
            "message": self.message,
            "hint": self.hint,
        }
        if self.details:
            payload["details"] = self.details
        return payload


@dataclass(frozen=True)
class ExpansionResult:
    """One validated (and optionally published) slot expansion."""

    slot_id: str
    draft_path: Path
    candidate_path: Path
    before_content_hash: str
    after_content_hash: str
    protected_text_sha256: str
    after: CompiledSlot
    run: AgentRunResult
    published: bool
    dry_run: bool
    approval: ExpansionApproval | None = None

    def to_dict(self) -> dict[str, object]:
        return {
            "ok": True,
            "slot_id": self.slot_id,
            "draft_path": str(self.draft_path),
            "candidate_path": str(self.candidate_path),
            "before_content_hash": self.before_content_hash,
            "after_content_hash": self.after_content_hash,
            "content_changed": self.before_content_hash != self.after_content_hash,
            "protected_text_sha256": self.protected_text_sha256,
            "count": self.after.count,
            "budget": self.after.budget,
            "unit": self.after.unit,
            "citations": list(self.after.citations),
            "published": self.published,
            "dry_run": self.dry_run,
            "agent": self.run.to_dict(),
        }


@dataclass(frozen=True)
class ExpansionApproval:
    draft: bytes
    outline_path: Path
    outline: bytes
    baseline_path: Path
    baseline: bytes
    replacement: bytes


def confirm_expansion(result: ExpansionResult) -> None:
    approval = result.approval
    if approval is None:
        raise ExpansionError("ERR_AGENT_CANDIDATE", "No candidate is available for confirmation.")
    def recheck() -> None:
        _recheck_input(result.draft_path, approval.draft, "DRAFT", result.candidate_path)
        _recheck_input(approval.outline_path, approval.outline, "OUTLINE", result.candidate_path)
        _recheck_input(approval.baseline_path, approval.baseline, "BASELINE", result.candidate_path)

    _publish_draft(
        result.draft_path, approval.replacement, candidate_path=result.candidate_path,
        before_replace=recheck,
    )


def _expansion_input(
    before_slot: CompiledSlot, config: AgentRuntimeConfig, original_text: str
) -> str:
    prompt = build_expansion_prompt(
        before_slot,
        delivery_mode=config.delivery_mode,
        draft_text=(
            original_text
            if config.delivery_mode is AgentDeliveryMode.CANDIDATE_DRAFT
            else None
        ),
    )
    if config.protocol is not None:
        prompt += (
            "\nFor supporting material, use the slot-bound paperflow_candidate MCP lookups. "
            "Write the candidate in your final answer and leave local files alone.\n"
        )
    return prompt


def _expansion_report(
    root: Path, config: AgentRuntimeConfig, prompt: str, source: str, dry_run: bool
) -> dict[str, object]:
    from paperflow.core.agent_programs import configured, mode, template_model
    from paperflow.core.agent_status import discover, fingerprint
    from paperflow.core.models import AgentRunnerKind

    kind = _select_runner_kind(config, None)
    model = config.runner_models.get(kind.value)
    if not model and config.default_runner == kind:
        model = config.default_model
    if not model and config.protocol and config.protocol.agent.value == kind.value:
        model = config.protocol.model
    if mode(kind, config) == "template":
        fixed = template_model(config)
        if model and model != fixed:
            raise ExpansionError("ERR_AGENT_MODEL", "命令模板不支持覆盖模型。请检查模型配置。")
        model = fixed
    receiver = configured(kind, config) or kind.value
    if kind == AgentRunnerKind.OPENAI_COMPAT and config.openai_compat:
        receiver = config.openai_compat.base_url + "/chat/completions"
        model = model or config.openai_compat.model
    elif mode(kind, config) != "template":
        receiver = discover(root, [kind], config)[0].get("executable") or "unavailable"
    report: dict[str, object] = {
        "runner": kind.value, "model": model, "prompt": prompt, "receiver": receiver,
        "doc_sha256": source, "dry_run": dry_run or config.protocol is not None,
        "boundary": "http_body" if kind == AgentRunnerKind.OPENAI_COMPAT else "cli_input",
    }
    report["preview_sha256"] = sha256_text(
        json.dumps(report, sort_keys=True) + fingerprint(root, kind, config)
    )
    return report


def preview_expansion(
    root: Path, slot_id: str, config: AgentRuntimeConfig, dry_run: bool
) -> dict[str, object]:
    compiled = compile_outline(root)
    slot = next((item for item in compiled.slots if item.slot_id == slot_id), None)
    if slot is None:
        raise ExpansionError("ERR_SLOT_CONTEXT", "未找到当前章节。")
    text = normalize_newlines(compiled.draft_file.read_text(encoding="utf-8"))
    if sha256_text(text) != compiled.source_sha256:
        raise ExpansionError("ERR_TASK_PREVIEW_CHANGED", "旧稿已变化。请重新预览。")
    return _expansion_report(
        root, config, _expansion_input(slot, config, text), compiled.source_sha256, dry_run
    )


def expand_slot(
    workspace: str | Path | None,
    slot_id: str,
    *,
    runtime_path: str | Path | None = None,
    baseline_path: str | Path | None = None,
    outline_path: str | Path | None = None,
    dry_run: bool = False,
    runtime_config: tuple[Path, AgentRuntimeConfig] | None = None,
    cancellation: Event | None = None,
    progress: Callable[[str], None] | None = None,
    permission: AgentPermissionHandler | None = None,
    preview_sha256: str | None = None,
) -> ExpansionResult:
    """Ask the configured local Agent to expand one slot and deliver if valid."""

    root = resolve_workspace(workspace)
    try:
        before = compile_outline(
            root,
            outline_path=outline_path,
            baseline_path=baseline_path,
        )
    except OutlineCompileError as exc:
        raise ExpansionError(
            exc.code,
            str(exc),
            exc.hint,
            details=dict(exc.details),
        ) from exc

    before_slot = next(
        (slot for slot in before.slots if slot.slot_id == slot_id),
        None,
    )
    if before_slot is None:
        raise ExpansionError(
            "ERR_SLOT_CONTEXT",
            f"Slot not found in outline: {slot_id}",
            "Use a slot id declared in prewrite/outline.yaml.",
            details={"slot_id": slot_id},
        )

    try:
        outline = load_outline(root, outline_path=outline_path)
        draft_path = before.draft_file
        if outline.path != before.outline_path or outline.draft_file != draft_path:
            raise OutlineError("The outline changed while preparing the Agent run.")
        original_outline = before.outline_path.read_bytes()
        original_baseline = before.baseline_path.read_bytes()
        original_bytes = draft_path.read_bytes()
        original_text = normalize_newlines(original_bytes.decode("utf-8"))
    except (OutlineError, OSError, UnicodeDecodeError) as exc:
        raise ExpansionError(
            "ERR_OUTLINE_DRAFT_NOT_FOUND",
            f"Could not read the outline or draft: {exc}",
            "Fix prewrite/outline.yaml and the UTF-8 draft, then retry.",
        ) from exc
    if sha256_text(original_text) != before.source_sha256:
        raise ExpansionError(
            "ERR_DRAFT_CHANGED",
            "The draft changed while PaperFlow was validating it.",
            "Re-run the expansion after the current draft is stable.",
            details={"draft_file": str(draft_path)},
        )
    try:
        spans = read_slot_spans(original_text, outline)
    except OutlineError as exc:
        raise ExpansionError(
            "ERR_SLOT_FENCE",
            str(exc),
            "Fix the slot fences and retry.",
        ) from exc
    span = spans[slot_id]

    runtime = runtime_config or load_runtime_config(root, runtime_path=runtime_path)
    _, config = runtime
    dry_run = dry_run or config.protocol is not None
    prompt = _expansion_input(before_slot, config, original_text)
    if preview_sha256:
        _, current_config = load_runtime_config(root, runtime_path=runtime_path)
        report = _expansion_report(root, current_config, prompt, before.source_sha256, dry_run)
        if report["preview_sha256"] != preview_sha256:
            raise ExpansionError("ERR_TASK_PREVIEW_CHANGED", "旧稿或接收方已变化。请重新预览。")
    run = run_agent(
        root,
        prompt,
        runtime_path=runtime_path,
        runtime_config=runtime,
        slot_id=slot_id,
        cancellation=cancellation,
        progress=progress,
        permission=permission,
    )
    with _capture_run(run):
        if cancellation is not None and cancellation.is_set():
            raise ExpansionError("ERR_AGENT_CANCELLED", "The Agent task was cancelled.")
        answer = _extract_answer(run.output_text, config)
        candidate_text = _build_candidate(
            original_text,
            span.body_start,
            span.body_end,
            answer,
            delivery_mode=config.delivery_mode,
            slot_id=slot_id,
        )
        candidate_path = run.run_dir / "candidate.md"
        _write_candidate(candidate_path, candidate_text)

        try:
            after = compile_outline(
                root,
                outline_path=outline_path,
                baseline_path=before.baseline_path,
                draft_text=candidate_text,
            )
        except OutlineCompileError as exc:
            raise ExpansionError(
                exc.code,
                str(exc),
                exc.hint,
                details={
                    **exc.details,
                    "slot_id": slot_id,
                    "candidate_path": str(candidate_path),
                    "run_dir": str(run.run_dir),
                    "agent_exit_code": run.exit_code,
                },
            ) from exc

        after_slot = next(
            (slot for slot in after.slots if slot.slot_id == slot_id),
            None,
        )
        if after_slot is None:
            raise ExpansionError(
                "ERR_SLOT_CONTEXT",
                f"Candidate draft lost slot {slot_id!r}.",
                "Fix the Agent output and retry.",
                details={"candidate_path": str(candidate_path)},
            )
        before_hashes = {slot.slot_id: slot.content_hash for slot in before.slots}
        changed_other_slots = sorted(
            slot.slot_id
            for slot in after.slots
            if slot.slot_id != slot_id
            and before_hashes.get(slot.slot_id) != slot.content_hash
        )
        if changed_other_slots:
            raise ExpansionError(
                "ERR_CANDIDATE_SCOPE",
                "Candidate draft changed other slots: " + ", ".join(changed_other_slots),
                "Expand one slot per run; restore all other slot bodies exactly.",
                details={
                    "slot_id": slot_id,
                    "changed_slots": changed_other_slots,
                    "candidate_path": str(candidate_path),
                    "run_dir": str(run.run_dir),
                },
            )

        _recheck_input(draft_path, original_bytes, "DRAFT", candidate_path)
        _recheck_input(before.outline_path, original_outline, "OUTLINE", candidate_path)
        _recheck_input(before.baseline_path, original_baseline, "BASELINE", candidate_path)

        result = ExpansionResult(
            slot_id=slot_id,
            draft_path=draft_path,
            candidate_path=candidate_path,
            before_content_hash=before_slot.content_hash,
            after_content_hash=after_slot.content_hash,
            protected_text_sha256=after.protected_text_sha256,
            after=after_slot,
            run=run,
            published=not dry_run,
            dry_run=dry_run,
            approval=ExpansionApproval(
                original_bytes, before.outline_path, original_outline,
                before.baseline_path, original_baseline,
                _with_original_surroundings(
                    original_bytes, span.body_start, span.body_end, after_slot.body,
                ),
            ),
        )
        if not dry_run:
            confirm_expansion(result)
        return result


@contextmanager
def _capture_run(run: AgentRunResult) -> Iterator[None]:
    try:
        yield
    except ExpansionError as exc:
        exc.run = run
        raise


def build_expansion_prompt(
    slot: CompiledSlot,
    *,
    delivery_mode: AgentDeliveryMode,
    draft_text: str | None = None,
) -> str:
    """Build a self-contained prompt for one slot; no secrets or API keys."""

    language = "English" if slot.language.value == "en" else "Chinese"
    allowed = ", ".join(slot.allowed_refs) if slot.allowed_refs else "(none)"
    topic = slot.topic_sentence.strip() or "(not declared)"
    closing = slot.closing_bridge.strip() or "(not declared)"
    current = slot.body.strip("\n")
    if delivery_mode is AgentDeliveryMode.SLOT_BODY:
        task = (
            "Rewrite only the fenced slot body. Return the replacement body, not "
            "the SLOT_START/SLOT_END fence lines.\n"
            "Do not repeat or modify the locked topic sentence or closing bridge.\n"
            "Use only the allowed citation keys below; use Pandoc [@key] syntax.\n"
            "Keep the body within the stated budget and do not invent facts.\n"
            f"Return exactly this shape:\n{BODY_MARKER_START}\n"
            "<replacement body>\n"
            f"{BODY_MARKER_END}\n"
            "Do not add any text outside the two markers. Do not wrap the answer "
            "in a Markdown code fence."
        )
    else:
        task = (
            "Return the complete revised Markdown draft between the markers.\n"
            "Change only the requested slot body. Preserve every character outside "
            "the slot fences, including the locked topic sentence, closing bridge and "
            "all other slots.\n"
            "Use only the allowed citation keys below and keep the body within budget.\n"
            f"Return exactly this shape:\n{DRAFT_MARKER_START}\n"
            "<complete draft>\n"
            f"{DRAFT_MARKER_END}\n"
            "Do not add any text outside the two markers. Do not wrap the answer "
            "in a Markdown code fence."
        )
    parts = [
        "You are a local writing agent expanding exactly one PaperFlow slot.",
        f"Slot id: {slot.slot_id}",
        f"Primary language: {language} ({slot.language.value})",
        f"Budget: {slot.count} currently used; budget {slot.budget} {slot.unit}.",
        f"Allowed citation keys: {allowed}",
        f"Locked topic sentence (outside the fence): {topic}",
        f"Locked closing bridge (outside the fence): {closing}",
        "Current slot body:",
        current,
        "",
        task,
    ]
    if draft_text is not None:
        parts.extend(
            [
                "",
                "Current complete draft:",
                draft_text,
            ]
        )
    return "\n".join(parts).rstrip() + "\n"


def _extract_answer(output: str, config: AgentRuntimeConfig) -> str:
    text = normalize_newlines(output).lstrip("\ufeff").strip()
    start_marker, end_marker, label = (
        (BODY_MARKER_START, BODY_MARKER_END, "slot body")
        if config.delivery_mode is AgentDeliveryMode.SLOT_BODY
        else (DRAFT_MARKER_START, DRAFT_MARKER_END, "candidate draft")
    )
    extracted = _extract_markers(text, start_marker, end_marker, label)
    if extracted is None:
        if config.output_format is AgentOutputFormat.MARKERS:
            raise ExpansionError(
                "ERR_AGENT_OUTPUT_INVALID",
                f"Agent output is missing the {label} markers.",
                f"Return the answer between {start_marker} and {end_marker}.",
                details={"output_preview": text[:2000]},
            )
        text = _strip_outer_code_fence(text)
    else:
        content, outside = extracted
        if outside:
            raise ExpansionError(
                "ERR_AGENT_OUTPUT_INVALID",
                f"Agent output contains text outside the {label} markers.",
                "Move explanations before/after the run, not into the final answer.",
                details={"output_preview": text[:2000]},
            )
        text = content
    if config.delivery_mode is AgentDeliveryMode.SLOT_BODY:
        text = text.strip()
    if not text.strip():
        raise ExpansionError(
            "ERR_AGENT_OUTPUT_INVALID",
            "Agent returned an empty answer.",
            "Ask the Agent for a non-empty slot body.",
        )
    if config.delivery_mode is AgentDeliveryMode.SLOT_BODY and _FENCE_LINE.search(text):
        raise ExpansionError(
            "ERR_AGENT_OUTPUT_INVALID",
            "Agent returned slot fence lines instead of a bare slot body.",
            "Return only the paragraph text between the fences.",
            details={"output_preview": text[:2000]},
        )
    if config.delivery_mode is AgentDeliveryMode.SLOT_BODY and re.search(
        r"<<<\s*(?:END_)?PAPERFLOW_[A-Z_]+\s*>>>", text
    ):
        raise ExpansionError(
            "ERR_AGENT_OUTPUT_INVALID",
            "Agent returned PaperFlow marker text inside the slot body.",
            "Return the bare body without PaperFlow markers.",
            details={"output_preview": text[:2000]},
        )
    return text


def _extract_markers(
    text: str,
    start_marker: str,
    end_marker: str,
    label: str,
) -> tuple[str, str] | None:
    starts = text.count(start_marker)
    ends = text.count(end_marker)
    if starts == 0 and ends == 0:
        return None
    if starts != 1 or ends != 1:
        raise ExpansionError(
            "ERR_AGENT_OUTPUT_INVALID",
            f"Agent output must contain exactly one {label} marker pair.",
            "Return exactly one start marker and one end marker.",
            details={"output_preview": text[:2000]},
        )
    start = text.find(start_marker)
    end = text.find(end_marker, start + len(start_marker))
    if end < 0:
        raise ExpansionError(
            "ERR_AGENT_OUTPUT_INVALID",
            f"Agent output has no closing {label} marker after the start marker.",
            f"End the answer with {end_marker}.",
            details={"output_preview": text[:2000]},
        )
    content = text[start + len(start_marker) : end]
    if content.startswith("\n"):
        content = content[1:]
    if content.endswith("\n"):
        content = content[:-1]
    outside = (text[:start] + text[end + len(end_marker) :]).strip()
    return content, outside


def _build_candidate(
    text: str,
    body_start: int,
    body_end: int,
    answer: str,
    *,
    delivery_mode: AgentDeliveryMode,
    slot_id: str,
) -> str:
    if delivery_mode is AgentDeliveryMode.CANDIDATE_DRAFT:
        candidate = normalize_newlines(answer)
        if text.endswith("\n") and not candidate.endswith("\n"):
            candidate += "\n"
        return candidate

    body = normalize_newlines(answer).strip("\n")
    if not body.strip():
        raise ExpansionError(
            "ERR_AGENT_OUTPUT_INVALID",
            f"Agent returned an empty body for slot {slot_id!r}.",
            "Return at least one paragraph.",
            details={"slot_id": slot_id},
        )
    return text[:body_start] + body + "\n" + text[body_end:]


def _strip_outer_code_fence(text: str) -> str:
    lines = text.splitlines()
    if len(lines) >= 2 and lines[0].strip().startswith("```") and lines[-1].strip() == "```":
        return "\n".join(lines[1:-1]).strip()
    return text


def _recheck_input(path: Path, expected: bytes, kind: str, candidate_path: Path) -> None:
    try:
        current = path.read_bytes()
    except OSError as exc:
        raise ExpansionError(
            f"ERR_{kind}_CHANGED",
            f"Could not re-read the {kind.lower()} before delivery: {exc}",
            "Keep the workspace files readable and retry.",
            details={"path": str(path), "candidate_path": str(candidate_path)},
        ) from exc
    if current != expected:
        raise ExpansionError(
            f"ERR_{kind}_CHANGED",
            f"The {kind.lower()} changed during the Agent run.",
            "Re-run the expansion after the workspace is stable.",
            details={"path": str(path), "candidate_path": str(candidate_path)},
        )


def _with_original_surroundings(
    original: bytes, body_start: int, body_end: int, body: str,
) -> bytes:
    raw = original.decode("utf-8")
    start_shift = end_shift = 0
    for match in re.finditer(r"\r\n", raw):
        if match.start() - end_shift >= body_end:
            break
        if match.start() - start_shift < body_start:
            start_shift += 1
        end_shift += 1
    start = body_start + start_shift
    end = body_end + end_shift
    preceding = raw[:start]
    newline = "\r\n" if preceding.endswith("\r\n") else preceding[-1:]
    return (preceding + body.replace("\n", newline) + raw[end:]).encode("utf-8")


def _write_candidate(path: Path, text: str) -> None:
    try:
        path.write_text(text, encoding="utf-8", newline="\n")
    except OSError as exc:
        raise ExpansionError(
            "ERR_EXPANSION_WRITE_FAILED",
            f"Could not save the candidate draft {path}: {exc}",
            "Check workspace permissions and retry.",
            details={"candidate_path": str(path)},
        ) from exc


def _publish_draft(
    draft_path: Path,
    payload: bytes,
    *,
    candidate_path: Path,
    before_replace: Callable[[], None],
) -> None:
    temporary = draft_path.with_name(
        f".{draft_path.name}.{uuid.uuid4().hex}.tmp"
    )
    try:
        temporary.write_bytes(payload)
        before_replace()
        temporary.replace(draft_path)
    except OSError as exc:
        raise ExpansionError(
            "ERR_EXPANSION_WRITE_FAILED",
            f"Could not deliver the candidate to {draft_path}: {exc}",
            "The original draft and baseline were left untouched.",
            details={
                "draft_file": str(draft_path),
                "candidate_path": str(candidate_path),
            },
        ) from exc
    finally:
        temporary.unlink(missing_ok=True)


__all__ = [
    "BODY_MARKER_END",
    "BODY_MARKER_START",
    "DRAFT_MARKER_END",
    "DRAFT_MARKER_START",
    "ExpansionError",
    "ExpansionResult",
    "build_expansion_prompt",
    "expand_slot",
]
