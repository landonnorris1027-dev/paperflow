"""R1 acceptance through fresh CLI processes and real SQLite transactions."""

from __future__ import annotations

import json
import subprocess
import sys
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from hashlib import sha256
from pathlib import Path
from threading import Barrier
from typing import Any
from uuid import uuid4

import pytest
from pydantic import ValidationError

from paperflow.core.db import connect_database, database_path
from paperflow.core.models import RebuttalAnchorInput

FIXTURE = Path(__file__).parent / "fixtures" / "r1"


class Cli:
    def __init__(self, workspace: Path) -> None:
        self.workspace = workspace
        self.calls: list[dict[str, Any]] = []

    def run(
        self, *args: str, global_workspace: bool = False
    ) -> subprocess.CompletedProcess[str]:
        workspace_args = ["--workspace", str(self.workspace)]
        tail = [*workspace_args, *args] if global_workspace else [*args, *workspace_args]
        command = [sys.executable, "-X", "utf8", "-m", "paperflow", *tail]
        process = subprocess.run(
            command, capture_output=True, encoding="utf-8", timeout=45, shell=False
        )
        self.calls.append({
            "command": command, "exit_code": process.returncode,
            "stdout": process.stdout, "stderr": process.stderr,
        })
        return process

    def ok(self, key: str, *args: str, global_workspace: bool = False) -> Any:
        process = self.run("rebuttal", *args, global_workspace=global_workspace)
        assert process.returncode == 0, process.stderr
        payload = json.loads(process.stdout)
        assert payload["ok"] is True
        return payload[key]

    def error(self, code: str, *args: str) -> dict[str, Any]:
        process = self.run("rebuttal", *args)
        assert process.returncode == 1, (process.stdout, process.stderr)
        payload = json.loads(process.stderr)
        assert payload["error_code"] == code
        return payload

    def init(self) -> str:
        process = self.run("init")
        assert process.returncode == 0, process.stderr
        return process.stdout


@pytest.fixture
def cli(workspace: Path, tmp_path: Path) -> Iterator[Cli]:
    cli = Cli(workspace)
    yield cli
    (tmp_path / "cli-transcript.json").write_text(
        json.dumps(cli.calls, indent=2, ensure_ascii=False) + "\n", encoding="utf-8"
    )


def test_r1_round_item_history_across_processes(cli: Cli, tmp_path: Path) -> None:
    cli.init()
    first = cli.ok("round", "round", "create", "--name", "首轮 返修", global_workspace=True)
    second = cli.ok("round", "round", "create", "--name", "第二轮")
    round_id = first["round_id"]
    assert cli.ok("rounds", "round", "list") == [first, second]

    comment = FIXTURE / "评论 原文.txt"
    reply = tmp_path / "中英 多行回复.txt"
    reply_bytes = (FIXTURE / "回复 正文.txt").read_text(encoding="utf-8").replace("\n", "\r\n")
    reply.write_bytes(reply_bytes.encode("utf-8"))
    a = cli.ok(
        "item", "item", "add", "--round", round_id, "--reviewer", "审稿人甲", "--order", "1",
        "--comment-file", str(comment), "--treatment", "manuscript_change",
    )
    b = cli.ok(
        "item", "item", "add", "--round", round_id, "--reviewer", "审稿人乙", "--order", "1",
        "--comment", "说明外推边界。",
    )
    item_id = a["item_id"]
    assert cli.ok("items", "item", "list", "--round", round_id) == [b, a]
    assert cli.ok("items", "item", "list", "--round", second["round_id"]) == []
    cli.error(
        "ERR_REBUTTAL_DUPLICATE_ORDER", "item", "add", "--round", round_id,
        "--reviewer", " 审稿人甲 ", "--order", "1", "--comment", "重复意见",
    )
    cli.error(
        "ERR_REBUTTAL_INVALID", "item", "update", item_id, "--expected-version", "1",
        "--reply", " \t", "--status", "completed",
    )
    cli.error(
        "ERR_REBUTTAL_INVALID", "item", "update", item_id, "--expected-version", "1",
        "--reply-file", str(reply), "--status", "completed",
    )
    drafting = cli.ok(
        "item", "item", "update", item_id, "--expected-version", "1", "--status", "drafting",
        "--reply-file", str(reply), "--anchors-file", str(FIXTURE / "锚点 列表.json"),
    )
    assert drafting["comment"] == comment.read_bytes().decode("utf-8")
    assert drafting["reply"] == reply_bytes and len(drafting["anchors"]) == 2
    assert cli.ok("item", "item", "show", item_id) == drafting
    completed = cli.ok(
        "item", "item", "update", item_id, "--expected-version", "2", "--status", "completed"
    )
    anchors = drafting["anchors"]
    anchors_path = tmp_path / "保留 标识的锚点.json"
    newer_anchors = [{**anchors[0], "source_line_hint": 32}, anchors[1]]
    anchors_path.write_text(json.dumps(newer_anchors, ensure_ascii=False), encoding="utf-8")
    edited = cli.ok(
        "item", "item", "update", item_id, "--expected-version", "3",
        "--anchors-file", str(anchors_path), "--reply", "已修改回复。",
    )
    assert edited["status"] == "drafting" and edited["anchors"] == newer_anchors
    assert [a["anchor_id"] for a in edited["anchors"]] == [a["anchor_id"] for a in anchors]
    completed_again = cli.ok(
        "item", "item", "update", item_id, "--expected-version", "4", "--status", "completed"
    )
    reopened = cli.ok(
        "item", "item", "update", item_id, "--expected-version", "5", "--status", "drafting"
    )
    assert reopened["status"] == "drafting"

    # Each process submits the same version independently.
    gate = Barrier(2)

    def competing_update(text: str) -> subprocess.CompletedProcess[str]:
        gate.wait(timeout=5)
        return cli.run("rebuttal", "item", "update", item_id, "--expected-version", "6",
                       "--reply", text)

    with ThreadPoolExecutor(max_workers=2) as pool:
        decisions = list(pool.map(competing_update, ["并发修改 A", "并发修改 B"]))
    assert sorted(p.returncode for p in decisions) == [0, 1]
    winner = json.loads(next(p.stdout for p in decisions if p.returncode == 0))["item"]
    conflict = json.loads(next(p.stderr for p in decisions if p.returncode == 1))
    assert conflict["error_code"] == "ERR_REBUTTAL_VERSION_CONFLICT"
    assert conflict["current_version"] == winner["version"] == 7

    # Fail the second write after UPDATE, then after INSERT for a new item.
    with closing(connect_database(database_path(cli.workspace), load_vector=False)) as conn:
        conn.execute(
            "CREATE TRIGGER reject_r1_history BEFORE INSERT ON rebuttal_item_history "
            "BEGIN SELECT RAISE(ABORT, 'R1 fault after item write'); END"
        )
    for args in (
        ("update", item_id, "--expected-version", "7", "--reply", "事务失败不得落库"),
        ("add", "--round", round_id, "--reviewer", "审稿人甲", "--order", "2",
         "--comment", "事务失败不得新增"),
    ):
        error = cli.error("ERR_REBUTTAL_STORAGE", "item", *args)
        assert "R1 fault after item write" in error["message"]
    assert cli.ok("item", "item", "show", item_id) == winner
    assert cli.ok("items", "item", "list", "--round", round_id) == [b, winner]
    history = cli.ok("history", "item", "history", item_id)
    expected = [a, drafting, completed, edited, completed_again, reopened, winner]
    assert [entry["version"] for entry in history] == list(range(1, 8))
    assert [entry["snapshot"] for entry in history] == expected
    assert all(entry["changed_at"] == entry["snapshot"]["updated_at"] for entry in history)
    with closing(connect_database(database_path(cli.workspace), load_vector=False)) as conn:
        conn.execute("DROP TRIGGER reject_r1_history")
    retried = cli.ok(
        "item", "item", "update", item_id, "--expected-version", "7", "--reply", "失败后重试成功。"
    )
    assert retried["version"] == 8
    history = cli.ok("history", "item", "history", item_id)
    assert [entry["snapshot"] for entry in history] == [*expected, retried]
    (tmp_path / "history-v1-v8.json").write_text(
        json.dumps(history, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
    b_completed = cli.ok(
        "item", "item", "update", b["item_id"], "--expected-version", "1",
        "--reply", "结果仅适用于样本范围。", "--status", "completed",
    )
    assert b_completed["status"] == "completed" and b_completed["anchors"] == []
    b_edited = cli.ok(
        "item", "item", "update", b["item_id"], "--expected-version", "2",
        "--comment", "补充说明外推边界。",
    )
    assert b_edited["status"] == "drafting"
    b_history = cli.ok("history", "item", "history", b["item_id"])
    assert [entry["snapshot"] for entry in b_history] == [b, b_completed, b_edited]


def test_r1_legacy_read_rollback_and_repeat_init(cli: Cli, tmp_path: Path) -> None:
    cli.init()
    db = database_path(cli.workspace)
    tables = ("system_meta", "references_meta", "slot_audits", "evidence_cards", "word_proposals")
    audit_id = str(uuid4())
    with closing(connect_database(db, load_vector=False)) as conn:
        for table in ("rebuttal_item_history", "rebuttal_items", "rebuttal_rounds"):
            conn.execute(f"DROP TABLE {table}")
        conn.execute(
            "INSERT INTO references_meta (cite_key, title, authors_json, bibtex_raw) "
            "VALUES ('legacy2026', '旧文献', '[]', '@article{legacy2026}')"
        )
        conn.execute(
            "INSERT INTO slot_audits VALUES (?, 'discussion', ?, 'in_progress', 0, 0, 0, 0, "
            "0, '[]', '[]', '[]', '2026-01-01T00:00:00Z', NULL)",
            (audit_id, "a" * 64),
        )
        conn.execute(
            "INSERT INTO evidence_cards "
            "(card_id, audit_id, slot_id, content_hash, basis_type, status, error_category, "
            "claim_text, claim_judgment_json, synthesis_target_json) "
            "VALUES (?, ?, 'discussion', ?, 'synthesis', 'orange', 'synthesis_risk', "
            "'既有论断', ?, ?)",
            (
                str(uuid4()), audit_id, "a" * 64,
                '{"supports_claim":false,"reasoning":"样本范围有限"}',
                '{"risk_type":"omitted_limitation","target_reasoning_step":"外推"}',
            ),
        )
        conn.execute(
            "INSERT INTO word_proposals (proposal_id, fingerprint, import_id, docx_path, "
            "baseline_path, kind, mapping_status, proposed_text) "
            "VALUES (?, ?, ?, 'submissions/reviewed.docx', 'baseline.json', "
            "'comment', 'unmapped', '已有 Word 批注')",
            (str(uuid4()), "b" * 64, str(uuid4())),
        )

    def snapshot() -> dict[str, list[dict[str, Any]]]:
        with closing(connect_database(db, load_vector=False)) as conn:
            return {
                table: [dict(row) for row in conn.execute(f"SELECT * FROM {table} ORDER BY rowid")]
                for table in tables
            }

    def r1_tables() -> list[str]:
        with closing(connect_database(db, load_vector=False)) as conn:
            return [row[0] for row in conn.execute(
                "SELECT name FROM sqlite_schema WHERE type = 'table' AND name LIKE 'rebuttal_%'"
            )]

    baseline = snapshot()
    sha_before = sha256(db.read_bytes()).hexdigest()
    absent = str(uuid4())
    assert cli.ok("rounds", "round", "list") == []
    assert cli.ok("items", "item", "list", "--round", absent) == []
    assert cli.ok("history", "item", "history", absent) == []
    cli.error("ERR_REBUTTAL_ITEM_NOT_FOUND", "item", "show", absent)
    assert sha256(db.read_bytes()).hexdigest() == sha_before
    cli.error(
        "ERR_REBUTTAL_ROUND_NOT_FOUND", "item", "add", "--round", absent, "--reviewer", "甲",
        "--order", "1", "--comment", "不存在的批次",
    )
    assert r1_tables() == [] and snapshot() == baseline
    created = cli.ok("round", "round", "create", "--name", "从旧工作区升级")
    assert set(r1_tables()) == {"rebuttal_rounds", "rebuttal_items", "rebuttal_item_history"}
    assert cli.ok("rounds", "round", "list") == [created]
    cli.init()
    assert cli.ok("rounds", "round", "list") == [created]
    after = snapshot()
    assert after == baseline
    (tmp_path / "legacy-before-after.json").write_text(
        json.dumps(
            {"old_db_sha256": sha_before, "read_only_bytes_match": True,
             "first_write_rollback_left_no_r1_tables": True, "before": baseline, "after": after},
            ensure_ascii=False, indent=2,
        ) + "\n",
        encoding="utf-8",
    )


@pytest.mark.parametrize("path", [
    "../main.tex", "dir/../main.tex", "dir/.. /main.tex", "/main.tex",
    "C:/main.tex", "C:main.tex", "dir\\main.tex", "a//b.tex", "a.pdf", "main.tex\n",
])
def test_anchor_rejects_noncanonical_relative_tex_path(path: str) -> None:
    with pytest.raises(ValidationError, match="tex_path"):
        RebuttalAnchorInput(tex_path=path, source_quote="short quote")

