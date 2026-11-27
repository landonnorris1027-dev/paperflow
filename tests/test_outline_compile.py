from __future__ import annotations

import hashlib
import json
import re
import shutil
import sqlite3
from contextlib import closing
from pathlib import Path

import pytest

from paperflow.core.db import connect_database, init_workspace
from paperflow.engines.outline import (
    CHINESE_CHARACTER_LIMIT,
    ENGLISH_WORD_LIMIT,
    OutlineCompileError,
    compile_outline,
    load_outline,
    read_slot_body,
    write_outline_baseline,
)

FIXTURE = Path(__file__).resolve().parent / "fixtures" / "e1"
ENGLISH_BODY = "The measured effect was stable across the primary window [@alpha2020]."


def prepare(workspace: Path, *, approve: bool = True) -> None:
    init_workspace(workspace)
    shutil.copytree(FIXTURE, workspace, dirs_exist_ok=True)
    if approve:
        write_outline_baseline(workspace)


def draft_text(workspace: Path) -> str:
    return (workspace / "draft_md" / "draft.md").read_text(encoding="utf-8")


def write_draft(workspace: Path, text: str) -> None:
    (workspace / "draft_md" / "draft.md").write_text(
        text,
        encoding="utf-8",
        newline="\n",
    )


def replace_bodies(workspace: Path, english: str, chinese: str) -> None:
    text = draft_text(workspace)
    text = _replace_body(text, "english_slot", english)
    text = _replace_body(text, "chinese_slot", chinese)
    write_draft(workspace, text)


def _replace_body(text: str, slot_id: str, body: str) -> str:
    pattern = re.compile(
        rf"((?:<!--|%) SLOT_START: {re.escape(slot_id)}[^\n]*\n).*?"
        rf"(\n(?:<!--|%) SLOT_END: {re.escape(slot_id)}[^\n]*)",
        re.DOTALL,
    )
    replaced, count = pattern.subn(lambda match: match.group(1) + body + match.group(2), text)
    assert count == 1
    return replaced


def english_words(count: int) -> str:
    return " ".join(f"word{i}" for i in range(count))


def segment(compiled, slot_id: str):
    return next(slot for slot in compiled.slots if slot.slot_id == slot_id)


def test_compile_requires_an_explicit_baseline_and_never_writes_one(
    workspace: Path,
) -> None:
    prepare(workspace, approve=False)
    baseline = workspace / ".paperflow" / "outline_baseline.json"

    with pytest.raises(OutlineCompileError) as missing:
        compile_outline(workspace)
    assert missing.value.code == "ERR_OUTLINE_BASELINE_MISSING"
    assert not baseline.exists()

    path, model = write_outline_baseline(workspace)
    assert path == baseline
    assert model.protected_text_sha256
    before = baseline.read_bytes()
    draft_before = (workspace / "draft_md" / "draft.md").read_bytes()
    outline_before = (workspace / "prewrite" / "outline.yaml").read_bytes()

    compiled = compile_outline(workspace)
    assert compiled.protected_text_sha256 == model.protected_text_sha256
    assert baseline.read_bytes() == before
    assert (workspace / "draft_md" / "draft.md").read_bytes() == draft_before
    assert (workspace / "prewrite" / "outline.yaml").read_bytes() == outline_before
    assert {slot.slot_id for slot in compiled.slots} == {
        "english_slot",
        "chinese_slot",
    }


def test_english_budget_boundary_280_and_281(workspace: Path) -> None:
    prepare(workspace)
    replace_bodies(workspace, english_words(ENGLISH_WORD_LIMIT), "稳定。")

    compiled = compile_outline(workspace)
    english = segment(compiled, "english_slot")
    assert english.count == 280
    assert english.budget == ENGLISH_WORD_LIMIT
    assert english.unit == "words"

    replace_bodies(workspace, english_words(ENGLISH_WORD_LIMIT + 1), "稳定。")
    with pytest.raises(OutlineCompileError) as exceeded:
        compile_outline(workspace)
    assert exceeded.value.code == "ERR_SLOT_BUDGET_EXCEEDED"
    assert exceeded.value.details["slots"][0]["slot_id"] == "english_slot"
    assert exceeded.value.details["slots"][0]["count"] == 281


def test_chinese_budget_boundary_450_and_451(workspace: Path) -> None:
    prepare(workspace)
    replace_bodies(workspace, "short body", "研" * CHINESE_CHARACTER_LIMIT)

    compiled = compile_outline(workspace)
    chinese = segment(compiled, "chinese_slot")
    assert chinese.count == 450
    assert chinese.budget == CHINESE_CHARACTER_LIMIT
    assert chinese.unit == "characters"

    replace_bodies(workspace, "short body", "研" * (CHINESE_CHARACTER_LIMIT + 1))
    with pytest.raises(OutlineCompileError) as exceeded:
        compile_outline(workspace)
    assert exceeded.value.code == "ERR_SLOT_BUDGET_EXCEEDED"
    assert exceeded.value.details["slots"][0]["slot_id"] == "chinese_slot"
    assert exceeded.value.details["slots"][0]["count"] == 451


def test_chinese_count_removes_whitespace_but_keeps_punctuation(workspace: Path) -> None:
    prepare(workspace)
    body = "研 究\n" * 200 + "结 果。"
    replace_bodies(workspace, "short body", body)

    compiled = compile_outline(workspace)
    chinese = segment(compiled, "chinese_slot")
    assert chinese.count == len("研究" * 200 + "结果。")


def test_configured_budget_above_language_limit_is_rejected(workspace: Path) -> None:
    prepare(workspace, approve=False)
    outline = workspace / "prewrite" / "outline.yaml"
    text = outline.read_text(encoding="utf-8")
    outline.write_text(
        text.replace("    language: en\n", "    language: en\n    word_budget: 281\n"),
        encoding="utf-8",
        newline="\n",
    )
    write_outline_baseline(workspace)

    with pytest.raises(OutlineCompileError) as english:
        compile_outline(workspace)
    assert english.value.code == "ERR_SLOT_BUDGET_CONFIG"
    assert english.value.details["slots"][0]["configured_budget"] == 281

    outline.write_text(
        text.replace("    word_budget: 450\n", "    word_budget: 451\n"),
        encoding="utf-8",
        newline="\n",
    )
    with pytest.raises(OutlineCompileError) as chinese:
        compile_outline(workspace)
    assert chinese.value.code == "ERR_SLOT_BUDGET_CONFIG"
    assert chinese.value.details["slots"][0]["configured_budget"] == 451


def test_locked_sentences_outside_fences_do_not_count(workspace: Path) -> None:
    prepare(workspace, approve=False)
    topic = english_words(320)
    closing = english_words(310)
    outline = workspace / "prewrite" / "outline.yaml"
    outline.write_text(
        "version: 1\n"
        "draft_file: draft_md/draft.md\n"
        "slots:\n"
        "  english_slot:\n"
        "    allowed_refs: []\n"
        "    language: en\n"
        f"    topic_sentence: {json.dumps(topic)}\n"
        f"    closing_bridge: {json.dumps(closing)}\n"
        "  chinese_slot:\n"
        "    allowed_refs: []\n"
        "    language: zh\n"
        f"    topic_sentence: {json.dumps('中文首句在围栏外。', ensure_ascii=False)}\n"
        f"    closing_bridge: {json.dumps('中文尾句在围栏外。', ensure_ascii=False)}\n",
        encoding="utf-8",
        newline="\n",
    )
    write_draft(
        workspace,
        f"# Results\n\n{topic}\n\n"
        "<!-- SLOT_START: english_slot -->\n"
        f"{english_words(ENGLISH_WORD_LIMIT)}\n"
        "<!-- SLOT_END: english_slot -->\n\n"
        f"{closing}\n\n中文首句在围栏外。\n\n"
        "% SLOT_START: chinese_slot\n"
        f"{'研' * CHINESE_CHARACTER_LIMIT}\n"
        "% SLOT_END: chinese_slot\n\n中文尾句在围栏外。\n",
    )
    write_outline_baseline(workspace)

    compiled = compile_outline(workspace)
    assert segment(compiled, "english_slot").count == ENGLISH_WORD_LIMIT
    assert segment(compiled, "chinese_slot").count == CHINESE_CHARACTER_LIMIT

    write_draft(
        workspace,
        _replace_body(
            draft_text(workspace),
            "english_slot",
            english_words(ENGLISH_WORD_LIMIT + 1),
        ),
    )
    with pytest.raises(OutlineCompileError) as exceeded:
        compile_outline(workspace)
    assert exceeded.value.code == "ERR_SLOT_BUDGET_EXCEEDED"


def test_crlf_and_lf_are_equivalent_for_hashes_and_budgets(workspace: Path) -> None:
    prepare(workspace)
    lf = compile_outline(workspace)
    baseline = workspace / ".paperflow" / "outline_baseline.json"
    baseline_before = baseline.read_bytes()

    path = workspace / "draft_md" / "draft.md"
    path.write_bytes(draft_text(workspace).replace("\n", "\r\n").encode("utf-8"))
    crlf = compile_outline(workspace)

    assert crlf.source_sha256 == lf.source_sha256
    assert crlf.protected_text_sha256 == lf.protected_text_sha256
    assert [slot.content_hash for slot in crlf.slots] == [
        slot.content_hash for slot in lf.slots
    ]
    assert [slot.count for slot in crlf.slots] == [slot.count for slot in lf.slots]
    assert baseline.read_bytes() == baseline_before


def test_tampered_protected_area_is_rejected_without_refreshing_baseline(
    workspace: Path,
) -> None:
    prepare(workspace)
    baseline = workspace / ".paperflow" / "outline_baseline.json"
    baseline_before = baseline.read_bytes()
    original = draft_text(workspace)

    write_draft(
        workspace,
        original.replace(
            "English topic sentence outside the fence.",
            "English topic sentence was silently changed.",
        ),
    )
    with pytest.raises(OutlineCompileError) as tampered:
        compile_outline(workspace)
    assert tampered.value.code == "ERR_PROTECTED_BASELINE_MISMATCH"
    assert (
        tampered.value.details["actual_protected_text_sha256"]
        != tampered.value.details["expected_protected_text_sha256"]
    )
    assert baseline.read_bytes() == baseline_before

    # Changing only fenced slot bodies is allowed and still leaves the baseline alone.
    write_draft(
        workspace,
        original.replace(
            ENGLISH_BODY,
            "A completely different fenced body.",
        ),
    )
    assert compile_outline(workspace).protected_text_sha256
    assert baseline.read_bytes() == baseline_before


def test_combined_unauthorized_citation_is_rejected(workspace: Path) -> None:
    prepare(workspace)
    write_draft(
        workspace,
        draft_text(workspace).replace(
            "[@alpha2020]",
            "[@alpha2020; @beta2021]",
        ),
    )

    with pytest.raises(OutlineCompileError) as unauthorized:
        compile_outline(workspace)
    assert unauthorized.value.code == "ERR_REF_NOT_WHITELISTED"
    assert unauthorized.value.details["unauthorized_citations"] == ["beta2021"]
    assert unauthorized.value.details["slots"] == {
        "english_slot": ["beta2021"]
    }


def test_signed_card_key_outside_revoked_whitelist_is_rejected(
    workspace: Path,
) -> None:
    prepare(workspace)
    body = read_slot_body(workspace, "english_slot")
    database = workspace / ".paperflow" / "state.sqlite"
    with connect_database(database) as connection:
        connection.execute(
            "INSERT INTO slot_audits(audit_id, slot_id, content_hash, status) "
            "VALUES (?, ?, ?, 'in_progress')",
            ("audit-e1", "english_slot", body.content_hash),
        )
        connection.execute(
            "INSERT INTO evidence_cards("
            "card_id, audit_id, slot_id, content_hash, basis_type, status, "
            "error_category, claim_text, claim_judgment_json, quote_match_json"
            ") VALUES (?, ?, ?, ?, 'literature', 'green', 'none', ?, ?, ?)",
            (
                "card-e1",
                "audit-e1",
                "english_slot",
                body.content_hash,
                "Previously signed claim.",
                '{"supports_claim": true, "reasoning": "fixture"}',
                json.dumps({"cite_key": "beta2021"}),
            ),
        )

    with pytest.raises(OutlineCompileError) as unauthorized:
        compile_outline(workspace)
    assert unauthorized.value.code == "ERR_REF_NOT_WHITELISTED"
    assert unauthorized.value.details["unauthorized_citations"] == ["beta2021"]


@pytest.mark.parametrize(
    "mutation",
    [
        "<!-- SLOT_END: english_slot -->\n",
        "<!-- SLOT_START: unknown_slot -->\n",
        "<!-- SLOT_END: english_slot -->\n\n<!-- SLOT_END: english_slot -->\n",
    ],
)
def test_fence_errors_are_reported(workspace: Path, mutation: str) -> None:
    prepare(workspace)
    text = draft_text(workspace)
    if mutation.startswith("<!-- SLOT_END: english_slot -->\n\n"):
        changed = text.replace(
            "<!-- SLOT_END: english_slot -->\n",
            mutation,
        )
    elif "unknown_slot" in mutation:
        changed = text.replace(
            ENGLISH_BODY,
            f"{mutation}{ENGLISH_BODY}",
        )
    else:
        changed = text.replace(mutation, "")
    write_draft(workspace, changed)

    with pytest.raises(OutlineCompileError) as error:
        compile_outline(workspace)
    assert error.value.code == "ERR_SLOT_FENCE"


def test_slot_body_hash_matches_b4_content_hash(workspace: Path) -> None:
    prepare(workspace)
    compiled = compile_outline(workspace)
    english = segment(compiled, "english_slot")
    assert english.content_hash == hashlib.sha256(
        english.body.encode("utf-8")
    ).hexdigest()
    assert english.content_hash == read_slot_body(
        workspace, "english_slot"
    ).content_hash
    assert load_outline(workspace).slots["english_slot"].language.value == "en"


def test_compile_accepts_explicit_word_baseline_without_rewriting_it(
    workspace: Path,
) -> None:
    fixture = FIXTURE.parent / "word_review"
    for folder in ("draft_md", "prewrite"):
        shutil.copytree(fixture / folder, workspace / folder)
    baseline = workspace / "word-baseline.json"
    shutil.copyfile(fixture / "baseline.json", baseline)
    before = baseline.read_bytes()
    compiled = compile_outline(workspace, baseline_path=baseline)
    assert len(compiled.slots) == 2
    assert baseline.read_bytes() == before


def test_compile_does_not_change_sqlite_journal_mode(workspace: Path) -> None:
    prepare(workspace)
    database = workspace / ".paperflow" / "state.sqlite"
    with closing(sqlite3.connect(database)) as connection:
        assert connection.execute("PRAGMA journal_mode = DELETE").fetchone()[0] == "delete"
    compile_outline(workspace)
    with closing(sqlite3.connect(database)) as connection:
        assert connection.execute("PRAGMA journal_mode").fetchone()[0] == "delete"


def test_compile_rejects_locked_sentence_not_present_in_protected_text(workspace: Path) -> None:
    prepare(workspace)
    outline = workspace / "prewrite" / "outline.yaml"
    text = outline.read_text(encoding="utf-8")
    outline.write_text(
        text.replace("English topic sentence outside the fence.", ENGLISH_BODY),
        encoding="utf-8",
    )
    with pytest.raises(OutlineCompileError) as invalid:
        compile_outline(workspace)
    assert invalid.value.code == "ERR_SLOT_LOCKED_SENTENCE"
    assert invalid.value.details == {"slot_id": "english_slot", "field": "topic_sentence"}


def test_baseline_refuses_extra_unnamed_fences(workspace: Path) -> None:
    prepare(workspace, approve=False)
    write_draft(workspace, draft_text(workspace) + "\n% SLOT_START\nextra\n% SLOT_END\n")
    with pytest.raises(OutlineCompileError) as invalid:
        write_outline_baseline(workspace)
    assert invalid.value.code == "ERR_SLOT_FENCE"
