from __future__ import annotations

import shutil
import sys
from pathlib import Path

import pytest
import yaml

from paperflow.core.agent_runner import AgentRunError
from paperflow.core.db import init_workspace
from paperflow.engines.expand import ExpansionError, expand_slot
from paperflow.engines.outline import (
    compile_outline,
    read_slot_body,
    write_outline_baseline,
)

REPO = Path(__file__).resolve().parents[1]
E1_FIXTURE = REPO / "tests" / "fixtures" / "e1"
FAKE_AGENT = REPO / "tests" / "fixtures" / "e2" / "fake_agent.py"
BODY = "The measured effect remained stable across both basins [@alpha2020]."


def prepare(workspace: Path, *, baseline: bool = True) -> None:
    init_workspace(workspace)
    shutil.copytree(E1_FIXTURE, workspace, dirs_exist_ok=True)
    if baseline:
        write_outline_baseline(workspace)


def write_runtime(
    workspace: Path,
    command: list[str],
    **overrides: object,
) -> None:
    payload: dict[str, object] = {
        "version": 1,
        "command": command,
        "prompt_mode": "stdin",
        "output_mode": "stdout",
        "delivery_mode": "slot_body",
        "output_format": "markers",
        "timeout_seconds": 10,
        "working_directory": ".",
    }
    payload.update(overrides)
    (workspace / ".paperflow" / "runtime.yaml").write_text(
        yaml.safe_dump(payload, sort_keys=False, allow_unicode=True),
        encoding="utf-8",
        newline="\n",
    )


def body_command(mode: str = "body") -> list[str]:
    return [sys.executable, str(FAKE_AGENT), mode]


def draft_bytes(workspace: Path) -> bytes:
    return (workspace / "draft_md" / "draft.md").read_bytes()


def baseline_bytes(workspace: Path) -> bytes:
    return (workspace / ".paperflow" / "outline_baseline.json").read_bytes()


def test_expand_slot_body_publishes_only_after_e1_validation(workspace: Path) -> None:
    prepare(workspace)
    write_runtime(workspace, body_command())
    before_draft = draft_bytes(workspace)
    before_baseline = baseline_bytes(workspace)
    before_outline = (workspace / "prewrite" / "outline.yaml").read_bytes()
    chinese_before = read_slot_body(workspace, "chinese_slot").body

    result = expand_slot(workspace, "english_slot")

    assert result.published is True
    assert result.dry_run is False
    assert result.after.body.strip() == BODY
    assert result.candidate_path.is_file()
    assert result.run.exit_code == 0
    assert draft_bytes(workspace) != before_draft
    assert baseline_bytes(workspace) == before_baseline
    assert (workspace / "prewrite" / "outline.yaml").read_bytes() == before_outline
    assert "both basins" in (workspace / "draft_md" / "draft.md").read_text(
        encoding="utf-8"
    )
    assert read_slot_body(workspace, "chinese_slot").body == chinese_before
    compiled = compile_outline(workspace)
    assert next(
        slot for slot in compiled.slots if slot.slot_id == "english_slot"
    ).body.strip() == BODY


def test_dry_run_validates_but_preserves_draft(workspace: Path) -> None:
    prepare(workspace)
    write_runtime(workspace, body_command())
    before_draft = draft_bytes(workspace)
    before_baseline = baseline_bytes(workspace)

    result = expand_slot(workspace, "english_slot", dry_run=True)

    assert result.published is False
    assert result.dry_run is True
    assert result.candidate_path.is_file()
    assert BODY in result.candidate_path.read_text(encoding="utf-8")
    assert draft_bytes(workspace) == before_draft
    assert baseline_bytes(workspace) == before_baseline


def test_tampered_candidate_draft_is_rejected_and_preserves_originals(
    workspace: Path,
) -> None:
    prepare(workspace)
    write_runtime(
        workspace,
        [sys.executable, str(FAKE_AGENT), "tamper", "--workspace", "{workspace}"],
        delivery_mode="candidate_draft",
    )
    before_draft = draft_bytes(workspace)
    before_baseline = baseline_bytes(workspace)

    with pytest.raises(ExpansionError) as error:
        expand_slot(workspace, "english_slot")

    assert error.value.code == "ERR_PROTECTED_BASELINE_MISMATCH"
    assert draft_bytes(workspace) == before_draft
    assert baseline_bytes(workspace) == before_baseline
    candidate = Path(str(error.value.details["candidate_path"]))
    assert candidate.is_file()
    assert "Tampered protected sentence" in candidate.read_text(encoding="utf-8")


def test_candidate_draft_cannot_change_other_slots(workspace: Path) -> None:
    prepare(workspace)
    write_runtime(
        workspace,
        [sys.executable, str(FAKE_AGENT), "other-slot", "--workspace", "{workspace}"],
        delivery_mode="candidate_draft",
    )
    before_draft = draft_bytes(workspace)
    before_baseline = baseline_bytes(workspace)
    chinese_before = read_slot_body(workspace, "chinese_slot").body

    with pytest.raises(ExpansionError) as error:
        expand_slot(workspace, "english_slot")

    assert error.value.code == "ERR_CANDIDATE_SCOPE"
    assert error.value.details["changed_slots"] == ["chinese_slot"]
    assert draft_bytes(workspace) == before_draft
    assert baseline_bytes(workspace) == before_baseline
    assert read_slot_body(workspace, "chinese_slot").body == chinese_before


def test_valid_candidate_draft_can_be_published(workspace: Path) -> None:
    prepare(workspace)
    write_runtime(
        workspace,
        [sys.executable, str(FAKE_AGENT), "candidate-draft"],
        delivery_mode="candidate_draft",
    )
    before_baseline = baseline_bytes(workspace)

    result = expand_slot(workspace, "english_slot")

    assert result.published is True
    assert read_slot_body(workspace, "english_slot").body.strip() == BODY
    assert baseline_bytes(workspace) == before_baseline


def test_agent_body_with_fence_is_rejected(workspace: Path) -> None:
    prepare(workspace)
    write_runtime(workspace, body_command("fence"))
    before_draft = draft_bytes(workspace)
    before_baseline = baseline_bytes(workspace)

    with pytest.raises(ExpansionError) as error:
        expand_slot(workspace, "english_slot")

    assert error.value.code == "ERR_AGENT_OUTPUT_INVALID"
    assert draft_bytes(workspace) == before_draft
    assert baseline_bytes(workspace) == before_baseline


def test_unauthorized_citation_from_agent_is_rejected(workspace: Path) -> None:
    prepare(workspace)
    write_runtime(workspace, body_command("unauthorized"))
    before_draft = draft_bytes(workspace)
    before_baseline = baseline_bytes(workspace)

    with pytest.raises(ExpansionError) as error:
        expand_slot(workspace, "english_slot")

    assert error.value.code == "ERR_REF_NOT_WHITELISTED"
    assert "beta2021" in str(error.value.details)
    assert draft_bytes(workspace) == before_draft
    assert baseline_bytes(workspace) == before_baseline


def test_publish_preserves_crlf_line_endings(workspace: Path) -> None:
    prepare(workspace)
    draft = workspace / "draft_md" / "draft.md"
    draft.write_bytes(draft.read_text(encoding="utf-8").replace("\n", "\r\n").encode("utf-8"))
    write_runtime(workspace, body_command())

    result = expand_slot(workspace, "english_slot")

    assert result.published is True
    data = draft.read_bytes()
    assert b"\r\n" in data
    assert b"\n" not in data.replace(b"\r\n", b"")
    assert compile_outline(workspace).protected_text_sha256 == result.protected_text_sha256


def test_raw_mode_strips_optional_markers(workspace: Path) -> None:
    prepare(workspace)
    write_runtime(workspace, body_command("body"), output_format="raw")

    result = expand_slot(workspace, "english_slot")

    assert result.published is True
    assert result.after.body.strip() == BODY
    assert "<<<PAPERFLOW_BODY>>>" not in (workspace / "draft_md" / "draft.md").read_text(
        encoding="utf-8"
    )


def test_raw_mode_accepts_unmarked_body(workspace: Path) -> None:
    prepare(workspace)
    write_runtime(workspace, body_command("raw"), output_format="raw")

    result = expand_slot(workspace, "english_slot")

    assert result.published is True
    assert result.after.body.strip() == BODY


def test_timeout_preserves_draft_and_baseline(workspace: Path) -> None:
    prepare(workspace)
    write_runtime(
        workspace,
        body_command("sleep"),
        timeout_seconds=1,
    )
    before_draft = draft_bytes(workspace)
    before_baseline = baseline_bytes(workspace)

    with pytest.raises(AgentRunError) as error:
        expand_slot(workspace, "english_slot")

    assert error.value.code == "ERR_AGENT_TIMEOUT"
    assert draft_bytes(workspace) == before_draft
    assert baseline_bytes(workspace) == before_baseline


def test_nonzero_exit_preserves_draft_and_baseline(workspace: Path) -> None:
    prepare(workspace)
    write_runtime(workspace, body_command("fail"))
    before_draft = draft_bytes(workspace)
    before_baseline = baseline_bytes(workspace)

    with pytest.raises(AgentRunError) as error:
        expand_slot(workspace, "english_slot")

    assert error.value.code == "ERR_AGENT_EXIT"
    assert error.value.details["exit_code"] == 7
    assert draft_bytes(workspace) == before_draft
    assert baseline_bytes(workspace) == before_baseline


def test_prompt_contains_budget_locks_and_allowed_refs(workspace: Path) -> None:
    prepare(workspace)
    write_runtime(
        workspace,
        [
            sys.executable,
            str(FAKE_AGENT),
            "body-file",
            "--prompt-file",
            "{prompt_file}",
            "--output",
            "{output_file}",
        ],
        prompt_mode="file",
        output_mode="file",
    )

    result = expand_slot(workspace, "english_slot")

    assert result.run.prompt_path is not None
    prompt = result.run.prompt_path.read_text(encoding="utf-8")
    assert "Slot id: english_slot" in prompt
    assert "Allowed citation keys: alpha2020" in prompt
    assert "Locked topic sentence" in prompt
    assert "Budget:" in prompt
    assert result.published is True


def test_unknown_slot_is_rejected_without_running_agent(workspace: Path) -> None:
    prepare(workspace)
    write_runtime(workspace, body_command())
    before_draft = draft_bytes(workspace)

    with pytest.raises(ExpansionError) as error:
        expand_slot(workspace, "missing_slot")

    assert error.value.code == "ERR_SLOT_CONTEXT"
    assert draft_bytes(workspace) == before_draft


def test_missing_baseline_is_rejected_before_agent(workspace: Path) -> None:
    prepare(workspace, baseline=False)
    write_runtime(workspace, body_command())
    before_draft = draft_bytes(workspace)

    with pytest.raises(ExpansionError) as error:
        expand_slot(workspace, "english_slot")

    assert error.value.code == "ERR_OUTLINE_BASELINE_MISSING"
    assert draft_bytes(workspace) == before_draft
    assert not (workspace / ".paperflow" / "cache" / "agent").exists()


def test_publish_preserves_mixed_newlines_outside_target(workspace: Path) -> None:
    prepare(workspace)
    write_runtime(workspace, [sys.executable, str(FAKE_AGENT), "body"])
    draft = workspace / "draft_md" / "draft.md"
    before = draft.read_bytes().replace(b"\r\n", b"\n").replace(b"# Results\n", b"# Results\r\n")
    draft.write_bytes(before)
    expand_slot(workspace, "english_slot")
    expected = before.replace(
        b"The measured effect was stable across the primary window [@alpha2020].",
        b"The measured effect remained stable across both basins [@alpha2020].",
    )
    assert draft.read_bytes() == expected
