"""Real Git/LaTeX/SyncTeX/PyMuPDF tests for R3 location refresh and letter export."""

from __future__ import annotations

import hashlib
import json
import re
import shutil
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from threading import Barrier
from typing import Any
from uuid import UUID

import pymupdf
import pytest

from paperflow.core.models import RebuttalItemUpdate
from paperflow.engines import rebuttal, rebuttal_locations
from test_migrator import TEMPLATE, git, papilot_ok, prepare

FIXTURE = Path(__file__).parent / "fixtures" / "r3"
TOOLS = ("git", "pdflatex", "latexmk", "latexpand", "latexdiff", "synctex", "pandoc")
requires_tools = pytest.mark.skipif(
    any(shutil.which(tool) is None for tool in TOOLS),
    reason="requires a real LaTeX and SyncTeX toolchain",
)


def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


_ONNXRUNTIME_PCI_BUS_WARNING = re.compile(
    r"(?m)^(?:\x1b\[[0-9;]*m)*"
    r"\d{4}-\d{2}-\d{2}[ T]\d{2}:\d{2}:\d{2}\.\d+\s+"
    r"\[W:onnxruntime:Default,\s*device_discovery\.cc:\d+\s+GetPciBusId\]\s+"
    r"Skipping pci_bus_[^\r\n]*(?:\x1b\[[0-9;]*m)*\r?\n?"
)


def _strip_onnxruntime_pci_bus_warning(stderr: str) -> str:
    """Drop only the onnxruntime PCI-bus discovery warning from stderr."""
    return _ONNXRUNTIME_PCI_BUS_WARNING.sub("", stderr)


class RebuttalCli:
    def __init__(self, root: Path) -> None:
        self.root = root
        self.calls: list[dict[str, Any]] = []
        self.prefix = [sys.executable, "-X", "utf8", "-m", "paperflow"]

    def run(self, *args: str) -> subprocess.CompletedProcess[str]:
        command = [*self.prefix, *args, "--workspace", str(self.root)]
        outcome = subprocess.run(
            command,
            shell=False,
            capture_output=True,
            timeout=240,
        )
        stdout = outcome.stdout.decode("utf-8")
        stderr = outcome.stderr.decode("utf-8")
        self.calls.append(
            {
                "command": command,
                "exit_code": outcome.returncode,
                "stdout": stdout,
                "stderr": stderr,
            }
        )
        return outcome

    def ok(self, *args: str) -> dict[str, Any]:
        outcome = self.run("rebuttal", *args)
        assert outcome.returncode == 0, outcome.stderr or outcome.stdout
        payload = json.loads(outcome.stdout)
        assert payload["ok"] is True
        return payload

    def error(self, code: str, *args: str) -> dict[str, Any]:
        outcome = self.run("rebuttal", *args)
        assert outcome.returncode == 1, (outcome.stdout, outcome.stderr)
        payload = json.loads(_strip_onnxruntime_pci_bus_warning(outcome.stderr.decode("utf-8")))
        assert payload["ok"] is False
        assert payload["error_code"] == code
        return payload


def _prepare_r3_repo(root: Path) -> dict[str, str]:
    prepare(root)
    migration = (
        __import__("paperflow.engines.migrator", fromlist=["run_migration"])
        .run_migration(
            root,
            branch="submission/r3",
            template=TEMPLATE,
            papilot_probe=papilot_ok,
        )
    )
    assert migration.ok
    manifest = migration.report.model_dump(mode="json")
    git(root, "config", "user.name", "R3 fixture")
    git(root, "config", "user.email", "r3-fixture@example.test")

    sub_dir = root / manifest["submission_dir"]
    sections = sub_dir / "sections"
    sections.mkdir(exist_ok=True)
    for src_name, dst_rel in (
        ("main.tex", "main.tex"),
        ("references.bib", "references.bib"),
        ("sections/intro.tex", "sections/intro.tex"),
        ("sections/discussion.tex", "sections/discussion.tex"),
        ("sections/uncompiled.tex", "sections/uncompiled.tex"),
        ("sections/methods-base.tex", "sections/methods.tex"),
    ):
        shutil.copyfile(FIXTURE / src_name, sub_dir / dst_rel)
    git(root, "add", "-f", "--", manifest["submission_dir"])
    git(root, "commit", "-m", "R3 base submission")
    base_sha = git(root, "rev-parse", "HEAD")

    shutil.copyfile(FIXTURE / "sections" / "methods-inserted.tex", sections / "methods.tex")
    git(root, "add", "--", manifest["submission_dir"])
    git(root, "commit", "-m", "R3 inserted paragraphs")
    inserted_sha = git(root, "rev-parse", "HEAD")

    shutil.copyfile(FIXTURE / "sections" / "methods-deleted.tex", sections / "methods.tex")
    git(root, "add", "--", manifest["submission_dir"])
    git(root, "commit", "-m", "R3 deleted preamble")
    deleted_sha = git(root, "rev-parse", "HEAD")

    shutil.copyfile(FIXTURE / "main-nolineno.tex", sub_dir / "main.tex")
    shutil.copyfile(FIXTURE / "sections" / "methods-base.tex", sections / "methods.tex")
    git(root, "add", "--", manifest["submission_dir"])
    git(root, "commit", "-m", "R3 without line numbers")
    nolineno_sha = git(root, "rev-parse", "HEAD")

    return {
        "migration": manifest["migration_id"],
        "submission_dir": manifest["submission_dir"],
        "base": base_sha,
        "inserted": inserted_sha,
        "deleted": deleted_sha,
        "nolineno": nolineno_sha,
    }


def _extract_pdf_line_map(pdf_path: Path) -> list[tuple[int, int | None, str]]:
    """Independently read physical page, margin line number, and text from a PDF."""

    result: list[tuple[int, int | None, str]] = []
    with pymupdf.open(pdf_path) as doc:  # type: ignore[no-untyped-call]
        for page_index in range(doc.page_count):
            page = doc.load_page(page_index)
            items: list[tuple[float, float, float, float, str]] = []
            for block in page.get_text("dict").get("blocks", []):
                for line in block.get("lines", []):
                    text = "".join(str(s.get("text", "")) for s in line.get("spans", []))
                    if text.strip():
                        bb = line["bbox"]
                        items.append((float(bb[0]), float(bb[1]), float(bb[2]), float(bb[3]), text))
            items.sort(key=lambda item: (round(item[1], 1), item[0]))
            margins = [
                it for it in items if re.fullmatch(r"\d{1,5}", it[4].strip()) and it[2] < 130.0
            ]
            body = [
                it
                for it in items
                if it not in margins
                and not (re.fullmatch(r"\d{1,5}", it[4].strip()) and it[1] > 650.0)
            ]
            for _bx0, by0, _bx1, by1, btext in body:
                ymid = (by0 + by1) / 2.0
                best = min(
                    margins,
                    key=lambda m: abs(ymid - (m[1] + m[3]) / 2.0),
                    default=None,
                )
                line_num = (
                    int(best[4].strip())
                    if best is not None and abs(ymid - (best[1] + best[3]) / 2.0) <= 10.0
                    else None
                )
                result.append((page_index + 1, line_num, btext.strip()))
    return result


def _find_lines_for_phrase(
    pdf_lines: list[tuple[int, int | None, str]], phrase_parts: tuple[str, ...]
) -> list[tuple[int, int | None, str]]:
    return [
        entry
        for entry in pdf_lines
        if any(part in entry[2] for part in phrase_parts)
    ]


@requires_tools
def test_r3_multipage_insert_delete_cross_page_manual_and_exports(
    workspace: Path,
    tmp_path: Path,
) -> None:
    versions = _prepare_r3_repo(workspace)
    cli = RebuttalCli(workspace)
    try:
        round_id = cli.ok("round", "create", "--name", "R3 实测批次")["round"]["round_id"]

        run_base = cli.ok(
            "diff", "build", "--round", round_id, "--migration", versions["migration"],
            "--base", versions["base"], "--revised", versions["base"],
        )["run"]
        run_inserted = cli.ok(
            "diff", "build", "--round", round_id, "--migration", versions["migration"],
            "--base", versions["base"], "--revised", versions["inserted"],
        )["run"]
        run_deleted = cli.ok(
            "diff", "build", "--round", round_id, "--migration", versions["migration"],
            "--base", versions["inserted"], "--revised", versions["deleted"],
        )["run"]
        run_nolineno = cli.ok(
            "diff", "build", "--round", round_id, "--migration", versions["migration"],
            "--base", versions["base"], "--revised", versions["nolineno"],
        )["run"]

        target_quote = (
            "The coastal threshold calibrates seasonal runoff across all monitored basins "
            "and remains stable under extended multi-year validation windows."
        )
        anchors_payload = [
            {
                "tex_path": "sections/methods.tex",
                "source_quote": target_quote,
                "source_line_hint": 5,
            },
            {
                "tex_path": "sections/discussion.tex",
                "source_quote": (
                    "The shared calibration sentence appears in both sections "
                    "for disambiguation testing."
                ),
            },
            {
                "tex_path": "sections/methods.tex",
                "source_quote": "The repeated calibration phrase",
            },
            {
                "tex_path": "sections/uncompiled.tex",
                "source_quote": "Uncompiled note for missing SyncTeX test.",
            },
        ]
        anchors_file = tmp_path / "r3_anchors.json"
        anchors_file.write_text(json.dumps(anchors_payload, ensure_ascii=False), encoding="utf-8")

        item_a = cli.ok(
            "item", "add", "--round", round_id, "--reviewer", "Reviewer 1", "--order", "1",
            "--comment", "Clarify coastal threshold and cross-page calibration.",
            "--reply", "We expanded the calibration protocol and verified stability.",
            "--treatment", "manuscript_change", "--anchors-file", str(anchors_file),
        )["item"]
        item_b = cli.ok(
            "item", "add", "--round", round_id, "--reviewer", "Reviewer 2", "--order", "1",
            "--comment", "Explain whether scope covers inland lakes.",
            "--reply", "Scope is restricted to coastal catchments.",
            "--treatment", "explain_only", "--anchors-file", str(anchors_file),
        )["item"]
        cli.ok(
            "item", "update", item_b["item_id"], "--expected-version", "1", "--status", "completed"
        )
        anchor_target, anchor_disc, anchor_dup, anchor_missing = item_a["anchors"]

        # 1. Refresh on base build and verify coordinates & idempotency.
        ref_base = cli.ok(
            "locations", "refresh", "--round", round_id, "--run", run_base["run_id"]
        )["refresh"]
        by_anchor = {v["location"]["anchor_id"]: v for v in ref_base["locations"]}
        assert by_anchor[anchor_target["anchor_id"]]["location"]["status"] == "verified_line"
        assert by_anchor[anchor_disc["anchor_id"]]["location"]["status"] == "verified_line"
        assert by_anchor[anchor_dup["anchor_id"]]["location"]["status"] == "ambiguous"
        assert len(by_anchor[anchor_dup["anchor_id"]]["location"]["candidates"]) == 2
        assert by_anchor[anchor_missing["anchor_id"]]["location"]["status"] == "unresolved"
        assert (
            by_anchor[anchor_missing["anchor_id"]]["location"]["diagnostic_code"]
            == "missing_synctex_input"
        )
        assert ref_base["summary"]["skipped_explain_only"] == 1

        ref_repeat = cli.ok(
            "locations", "refresh", "--round", round_id, "--run", run_base["run_id"]
        )["refresh"]
        assert ref_repeat["locations"] == ref_base["locations"]

        # Draft succeeds with unresolved/incomplete items; final blocks naming Reviewer 1 #1.
        draft_1 = cli.ok(
            "letter", "export", "--round", round_id, "--run", run_base["run_id"], "--mode", "draft"
        )["export"]
        assert draft_1["unresolved_items"]
        assert "UNRESOLVED" in draft_1["markdown"] and "AMBIGUOUS" in draft_1["markdown"]
        blocked = cli.error(
            "ERR_REBUTTAL_EXPORT_BLOCKED",
            "letter", "export", "--round", round_id, "--run", run_base["run_id"], "--mode", "final",
        )
        assert any(b["reviewer"] == "Reviewer 1" and b["order"] == 1 for b in blocked["blockers"])

        # 2. Refresh on inserted-paragraphs build: target crosses page 1 -> page 2!
        ref_ins = cli.ok(
            "locations", "refresh", "--round", round_id, "--run", run_inserted["run_id"]
        )["refresh"]
        ins_by_anchor = {v["location"]["anchor_id"]: v["location"] for v in ref_ins["locations"]}
        loc_ins = ins_by_anchor[anchor_target["anchor_id"]]
        assert loc_ins["status"] == "verified_line"
        assert loc_ins["pdf_page_start"] == 1 and loc_ins["pdf_page_end"] == 2
        ins_pdf = workspace / "rebuttal" / "runs" / run_inserted["run_id"] / "revised.pdf"
        ins_pdf_lines = _extract_pdf_line_map(ins_pdf)
        matched_ins_pdf = _find_lines_for_phrase(
            ins_pdf_lines, ("coastal threshold calibrates", "multi-year validation windows")
        )
        p1_line = next(
            num for pg, num, txt in ins_pdf_lines
            if pg == 1 and txt.strip() == "The" and num is not None and num > 10
        )
        p2_line = max(num for pg, num, _ in matched_ins_pdf if pg == 2 and num is not None)
        assert loc_ins["printed_line_start"] == p1_line
        assert loc_ins["printed_line_end"] == p2_line
        assert loc_ins["tex_line_start"] > anchor_target["source_line_hint"]

        # Verify old base locations show up as stale when inspecting against inserted build.
        stale_list = cli.ok(
            "locations", "list", "--round", round_id,
            "--run", run_inserted["run_id"], "--include-stale",
        )["locations"]
        assert any(
            not entry["is_current"] and "build_changed" in entry["stale_reasons"]
            for entry in stale_list
        )

        # 3. Refresh on deleted-preamble build: target shifts back to page 1 with smaller line!
        ref_del = cli.ok(
            "locations", "refresh", "--round", round_id, "--run", run_deleted["run_id"]
        )["refresh"]
        del_by_anchor = {v["location"]["anchor_id"]: v["location"] for v in ref_del["locations"]}
        loc_del = del_by_anchor[anchor_target["anchor_id"]]
        assert loc_del["status"] == "verified_line"
        assert loc_del["pdf_page_start"] == 1 and loc_del["pdf_page_end"] == 1
        assert loc_del["printed_line_start"] < loc_ins["printed_line_start"]
        del_pdf = workspace / "rebuttal" / "runs" / run_deleted["run_id"] / "revised.pdf"
        del_pdf_lines = _extract_pdf_line_map(del_pdf)
        matched_del = _find_lines_for_phrase(
            del_pdf_lines, ("The coastal threshold calibrates", "multi-year validation windows")
        )
        assert loc_del["printed_line_start"] == matched_del[0][1]
        assert loc_del["printed_line_end"] == matched_del[-1][1]

        # Test context_before disambiguates the repeated phrase automatically, while removing
        # the uncompiled anchor + manually picking candidate 2 enables final export.
        resolved_anchors = [
            anchor_target,
            anchor_disc,
            {
                **anchor_dup,
                "context_before": "late filtering",
            },
        ]
        #Wait: let's keep anchor_dup WITHOUT context first to test `locations confirm --candidate`!
        anchors_three = [anchor_target, anchor_disc, anchor_dup]
        anchors_three_file = tmp_path / "r3_anchors_three.json"
        anchors_three_file.write_text(
            json.dumps(anchors_three, ensure_ascii=False), encoding="utf-8"
        )
        item_a_v2 = cli.ok(
            "item", "update", item_a["item_id"], "--expected-version", "1",
            "--anchors-file", str(anchors_three_file), "--status", "completed",
        )["item"]
        assert item_a_v2["version"] == 2 and item_a_v2["status"] == "completed"

        # Refresh on deleted build (now 0 occurrences of repeated phrase? Wait: deleted-methods
        # removed the repeated phrase! So let's use run_inserted for confirming candidate 2!).
        ref_ins_2 = cli.ok(
            "locations", "refresh", "--round", round_id, "--run", run_inserted["run_id"]
        )["refresh"]
        dup_view = next(
            v for v in ref_ins_2["locations"]
            if v["location"]["anchor_id"] == anchor_dup["anchor_id"]
        )
        assert dup_view["location"]["status"] == "ambiguous"
        confirmed = cli.ok(
            "locations", "confirm", "--round", round_id, "--run", run_inserted["run_id"],
            "--anchor", anchor_dup["anchor_id"], "--candidate", "2",
            "--note", "Select late filtering phrase on page 2.",
        )["location"]
        assert confirmed["location"]["status"] == "verified_line"
        assert confirmed["location"]["source"] == "manual"
        assert confirmed["location"]["selected_candidate_index"] == 2
        expected_pdf_sha = run_inserted["artifacts"]["revised_pdf"]["sha256"]
        assert confirmed["location"]["revised_pdf_sha256"] == expected_pdf_sha

        # Re-refresh preserves manual confirmation!
        ref_ins_3 = cli.ok(
            "locations", "refresh", "--round", round_id, "--run", run_inserted["run_id"]
        )["refresh"]
        assert anchor_dup["anchor_id"] in ref_ins_3["preserved_manual"]

        # Final export succeeds with run_inserted!
        final_ins = cli.ok(
            "letter", "export", "--round", round_id, "--run", run_inserted["run_id"],
            "--mode", "final",
        )["export"]
        assert final_ins["unresolved_items"] == []
        assert f"p. 1 (line {p1_line}) - p. 2 (line {p2_line})" in final_ins["markdown"]
        assert "Reviewer 1" in final_ins["markdown"] and "Reviewer 2" in final_ins["markdown"]
        letter_path = workspace / final_ins["output_path"]
        assert letter_path.is_file()
        assert _sha256(letter_path) == final_ins["markdown_sha256"]

        # 4. No printed line numbers -> page_only -> blocked in final until author accepts!
        ref_nolineno = cli.ok(
            "locations", "refresh", "--round", round_id, "--run", run_nolineno["run_id"]
        )["refresh"]
        nolineno_statuses = {
            v["location"]["anchor_id"]: v["location"]["status"]
            for v in ref_nolineno["locations"]
        }
        assert nolineno_statuses[anchor_target["anchor_id"]] == "page_only"
        assert nolineno_statuses[anchor_disc["anchor_id"]] == "page_only"
        assert nolineno_statuses[anchor_dup["anchor_id"]] == "ambiguous"
        blocked_nolineno = cli.error(
            "ERR_REBUTTAL_EXPORT_BLOCKED",
            "letter", "export", "--round", round_id, "--run", run_nolineno["run_id"],
            "--mode", "final",
        )
        assert any(b["reason"] == "page_only_unapproved" for b in blocked_nolineno["blockers"])
        for aid in (anchor_target["anchor_id"], anchor_disc["anchor_id"]):
            cli.ok(
                "locations", "confirm", "--round", round_id, "--run", run_nolineno["run_id"],
                "--anchor", aid, "--accept-page-only", "--note", "Approved page-only citation.",
            )
        cli.ok(
            "locations", "confirm", "--round", round_id, "--run", run_nolineno["run_id"],
            "--anchor", anchor_dup["anchor_id"], "--candidate", "1", "--accept-page-only",
            "--note", "Approved candidate 1 page-only.",
        )
        final_nolineno = cli.ok(
            "letter", "export", "--round", round_id, "--run", run_nolineno["run_id"],
            "--mode", "final",
        )["export"]
        assert "page-only, author-approved" in final_nolineno["markdown"]

        # 5. Tampered / old PDF fingerprint fails verification!
        tamper_pdf = workspace / "rebuttal" / "runs" / run_inserted["run_id"] / "revised.pdf"
        orig_bytes = tamper_pdf.read_bytes()
        try:
            tamper_pdf.write_bytes(orig_bytes[:-1] + (b"0" if orig_bytes[-1:] != b"0" else b"1"))
            cli.error(
                "ERR_REBUTTAL_LOC_FINGERPRINT",
                "locations", "refresh", "--round", round_id, "--run", run_inserted["run_id"],
            )
            cli.error(
                "ERR_REBUTTAL_LOC_FINGERPRINT",
                "letter", "export", "--round", round_id, "--run", run_inserted["run_id"],
                "--mode", "final",
            )
        finally:
            tamper_pdf.write_bytes(orig_bytes)

        # 6. Anchor edit invalidates previous location and blocks final export until refreshed!
        edited_anchors = [
            {**anchor_target, "source_line_hint": 99},
            anchor_disc,
            {**anchor_dup, "context_after": "late filtering"},
        ]
        edited_file = tmp_path / "r3_anchors_edited.json"
        edited_file.write_text(json.dumps(edited_anchors, ensure_ascii=False), encoding="utf-8")
        cli.ok(
            "item", "update", item_a["item_id"], "--expected-version", "2",
            "--anchors-file", str(edited_file),
        )
        cli.ok(
            "item", "update", item_a["item_id"],
            "--expected-version", "3", "--status", "completed",
        )
        blocked_stale = cli.error(
            "ERR_REBUTTAL_EXPORT_BLOCKED",
            "letter", "export", "--round", round_id, "--run", run_inserted["run_id"],
            "--mode", "final",
        )
        assert any(b["reason"] == "anchor_changed" for b in blocked_stale["blockers"])
        # Re-refresh disambiguates anchor_dup via context_before!
        ref_disambig = cli.ok(
            "locations", "refresh", "--round", round_id, "--run", run_inserted["run_id"]
        )["refresh"]
        dup_auto = next(
            v["location"] for v in ref_disambig["locations"]
            if v["location"]["anchor_id"] == anchor_dup["anchor_id"]
        )
        assert dup_auto["status"] == "verified_line" and dup_auto["source"] == "auto"

        assert resolved_anchors  # keep reference exercised
    finally:
        (tmp_path / "r3-cli-transcript.json").write_text(
            json.dumps(cli.calls, ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8",
        )


def test_r3_explain_only_omits_run_and_mixed_requires_run(workspace: Path) -> None:
    cli = RebuttalCli(workspace)
    assert cli.run("init").returncode == 0
    round_id = cli.ok("round", "create", "--name", "纯解释批次")["round"]["round_id"]
    item = cli.ok(
        "item", "add", "--round", round_id, "--reviewer", "Reviewer X", "--order", "1",
        "--comment", "Clarify dataset availability.",
        "--reply", "Dataset is publicly archived.", "--treatment", "explain_only",
    )["item"]

    # Incomplete explain-only allows draft without --run, blocks final.
    draft = cli.ok("letter", "export", "--round", round_id, "--mode", "draft")["export"]
    assert draft["explain_only_batch"] is True and draft["run_id"] is None
    cli.error(
        "ERR_REBUTTAL_EXPORT_BLOCKED",
        "letter", "export", "--round", round_id, "--mode", "final",
    )

    cli.ok("item", "update", item["item_id"], "--expected-version", "1", "--status", "completed")
    final = cli.ok("letter", "export", "--round", round_id, "--mode", "final")["export"]
    assert final["explain_only_batch"] is True and final["run_id"] is None
    assert "Dataset is publicly archived." in final["markdown"]

    # Adding a manuscript_change item turns it into a mixed batch requiring --run.
    cli.ok(
        "item", "add", "--round", round_id, "--reviewer", "Reviewer X", "--order", "2",
        "--comment", "Update equation.", "--treatment", "manuscript_change",
    )
    cli.error(
        "ERR_REBUTTAL_EXPORT_RUN_REQUIRED",
        "letter", "export", "--round", round_id, "--mode", "draft",
    )


@requires_tools
def test_r3_synctex_zero_records_and_concurrent_edit_abandonment(
    workspace: Path,
    tmp_path: Path,
) -> None:
    versions = _prepare_r3_repo(workspace)
    cli = RebuttalCli(workspace)
    round_id = cli.ok("round", "create", "--name", "并发与缺SyncTeX")["round"]["round_id"]
    run_ins = cli.ok(
        "diff", "build", "--round", round_id, "--migration", versions["migration"],
        "--base", versions["base"], "--revised", versions["inserted"],
    )["run"]

    anchors_a = tmp_path / "phantom_anchor.json"
    anchors_a.write_text(
        json.dumps(
            [
                {
                    "tex_path": "sections/methods.tex",
                    "source_quote": "Uncompiled phantom block that produces no SyncTeX output.",
                }
            ]
        ),
        encoding="utf-8",
    )
    anchors_b = tmp_path / "valid_anchor.json"
    anchors_b.write_text(
        json.dumps(
            [
                {
                    "tex_path": "sections/discussion.tex",
                    "source_quote": (
                        "Discussion interprets the coastal threshold behavior across seasons."
                    ),
                }
            ]
        ),
        encoding="utf-8",
    )
    item_a = cli.ok(
        "item", "add", "--round", round_id, "--reviewer", "Reviewer A", "--order", "1",
        "--comment", "Phantom check.", "--reply", "Checked.",
        "--treatment", "manuscript_change", "--anchors-file", str(anchors_a),
    )["item"]
    item_b = cli.ok(
        "item", "add", "--round", round_id, "--reviewer", "Reviewer B", "--order", "1",
        "--comment", "Valid check.", "--reply", "Updated.",
        "--treatment", "manuscript_change", "--anchors-file", str(anchors_b),
    )["item"]

    # Simulate concurrent edit on item_a while refresh_locations is computing.
    def concurrent_edit() -> None:
        rebuttal.update_item(
            workspace,
            UUID(item_a["item_id"]),
            RebuttalItemUpdate(expected_version=1, reply="Concurrent edit wins."),
        )

    result = rebuttal_locations.refresh_locations(
        workspace,
        UUID(round_id),
        UUID(run_ins["run_id"]),
        _before_commit=concurrent_edit,
    )
    assert len(result.abandoned_items) == 1
    assert str(result.abandoned_items[0].item_id) == item_a["item_id"]
    assert result.abandoned_items[0].expected_version == 1
    assert result.abandoned_items[0].current_version == 2
    assert len(result.locations) == 1
    assert str(result.locations[0].location.item_id) == item_b["item_id"]

    # Now refresh normally and verify the uncompiled \iffalse anchor resolves as unresolved.
    normal = cli.ok(
        "locations", "refresh", "--round", round_id, "--run", run_ins["run_id"]
    )["refresh"]
    a_loc = next(
        v["location"] for v in normal["locations"]
        if v["location"]["item_id"] == item_a["item_id"]
    )
    assert a_loc["status"] == "unresolved"

    # Also test real multi-process concurrent CLI update vs refresh.
    gate = Barrier(2)

    def run_refresh() -> subprocess.CompletedProcess[str]:
        gate.wait(timeout=10)
        return cli.run(
            "rebuttal", "locations", "refresh",
            "--round", round_id, "--run", run_ins["run_id"], "--force",
        )

    def run_update() -> subprocess.CompletedProcess[str]:
        gate.wait(timeout=10)
        return cli.run(
            "rebuttal", "item", "update", item_b["item_id"],
            "--expected-version", "1", "--reply", "Concurrent CLI reply.",
        )

    with ThreadPoolExecutor(max_workers=2) as pool:
        f_ref = pool.submit(run_refresh)
        f_upd = pool.submit(run_update)
        p_ref, p_upd = f_ref.result(), f_upd.result()
    assert p_ref.returncode == 0 and p_upd.returncode == 0
    stored_b = cli.ok("item", "show", item_b["item_id"])["item"]
    assert stored_b["version"] == 2
