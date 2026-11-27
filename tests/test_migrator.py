from __future__ import annotations

import hashlib
import json
import re
import shutil
import subprocess
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from paperflow.api.app import create_app
from paperflow.core.db import init_workspace
from paperflow.core.models import PapilotLoadCheck
from paperflow.engines import migrator
from paperflow.engines.migrator import (
    MigrationError,
    _analyze_text,
    _compare_counts,
    _undefined_citations,
    _undefined_references,
    run_migration,
)

REPO = Path(__file__).resolve().parents[1]
FIXTURE = REPO / "tests" / "fixtures" / "f1" / "workspace"
TEMPLATE = REPO / "tests" / "fixtures" / "f1" / "elsarticle-pandoc.tex"


def prepare(workspace: Path) -> Path:
    init_workspace(workspace)
    shutil.copytree(FIXTURE, workspace, dirs_exist_ok=True)
    return workspace / "draft_md" / "draft.md"


def papilot_ok(_root: Path, _main: str) -> PapilotLoadCheck:
    return PapilotLoadCheck(
        ok=True,
        method="test-stub",
        detail="stub Papilot load",
        project_id="project-test",
    )


def papilot_fail(_root: Path, _main: str) -> PapilotLoadCheck:
    return PapilotLoadCheck(
        ok=False,
        method="test-stub",
        detail="Papilot refused the candidate",
    )


def git(root: Path, *args: str) -> str:
    completed = subprocess.run(
        ["git", "-C", str(root), *args],
        shell=False,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        check=True,
    )
    return completed.stdout.strip()


def test_complete_migration_passes_and_commits(
    workspace: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    draft = prepare(workspace)
    draft_before = draft.read_bytes()
    commit_submission = migrator._commit_submission

    def check_history_before_commit(
        root: Path, git_binary: str, relative_submission: str, branch: str, class_name: str
    ) -> str:
        report = json.loads((root / relative_submission / "migration_report.json").read_bytes())
        with TestClient(create_app(root), base_url="http://127.0.0.1:8765") as client:
            assert client.get("/api/migrations").json()["migrations"] == []
            assert client.get(f"/api/migrations/{report['migration_id']}").status_code == 404
        return commit_submission(root, git_binary, relative_submission, branch, class_name)

    monkeypatch.setattr(migrator, "_commit_submission", check_history_before_commit)

    run = run_migration(
        workspace,
        branch="submission/elsarticle",
        template=TEMPLATE,
        papilot_probe=papilot_ok,
        force=True,
    )

    assert run.ok is True
    assert run.report.latex_source_of_truth is True
    assert run.report.markdown_source_of_truth is False
    assert run.report.failure_reasons == []
    assert run.report.differences == []
    assert run.report.source.model_dump() == {
        "formulas": 1,
        "figures": 1,
        "tables": 1,
        "citations": 2,
        "cross_references": 3,
        "labels": ["eq:energy", "fig:sample", "tab:metrics"],
        "citation_keys": ["alpha2020", "beta2021"],
        "reference_keys": ["eq:energy", "fig:sample", "tab:metrics"],
    }
    assert run.report.latex.formulas == 1
    assert run.report.latex.figures == 1
    assert run.report.latex.tables == 1
    assert run.report.latex.citations == 2
    assert run.report.latex.cross_references == 3
    assert run.report.compile.ok is True
    assert run.report.compile.exit_code == 0
    assert run.report.compile.undefined_references == []
    assert run.report.compile.undefined_citations == []
    assert run.report.compile.errors == []
    assert run.report.compile.pdf_path is not None
    assert (workspace / run.report.compile.pdf_path).is_file()
    assert run.report.papilot.ok is True
    assert run.report.pandoc_version.startswith("pandoc ")
    assert run.report.document_class == "elsarticle"
    assert run.report.class_version
    assert run.report.class_sha256 == hashlib.sha256(
        Path(run.report.class_path).read_bytes()
    ).hexdigest()
    assert run.report.template_sha256 == hashlib.sha256(TEMPLATE.read_bytes()).hexdigest()
    assert run.handoff_commit is not None
    assert re.fullmatch(r"[0-9a-f]{40}", run.handoff_commit)

    assert draft.read_bytes() == draft_before
    assert git(workspace, "branch", "--show-current") == "submission/elsarticle"
    assert git(workspace, "rev-parse", "HEAD") == run.handoff_commit
    committed = git(workspace, "show", "--pretty=", "--name-only", "HEAD").splitlines()
    assert "submissions/submission-elsarticle/main.tex" in committed
    assert "submissions/submission-elsarticle/main.pdf" in committed
    assert "submissions/submission-elsarticle/migration_report.json" in committed
    assert "submissions/submission-elsarticle/SOURCE_OF_TRUTH" in committed

    submission = workspace / "submissions" / "submission-elsarticle"
    main_tex = (submission / "main.tex").read_text(encoding="utf-8")
    assert "\\citep{alpha2020,beta2021}" in main_tex.replace(", ", ",")
    assert "\\label{eq:energy}" in main_tex
    assert "\\label{fig:sample}" in main_tex
    assert "\\label{tab:metrics}" in main_tex
    assert "\\eqref{eq:energy}" in main_tex
    assert "\\ref{fig:sample}" in main_tex
    assert "\\ref{tab:metrics}" in main_tex
    report_file = json.loads(
        (submission / "migration_report.json").read_text(encoding="utf-8")
    )
    assert report_file["latex_source_of_truth"] is True
    assert report_file["compile"]["ok"] is True
    assert report_file["papilot"]["ok"] is True
    assert (submission / "SOURCE_OF_TRUTH").read_text(encoding="utf-8").startswith(
        "LaTeX\n"
    )
    record = json.loads(run.record_path.read_text(encoding="utf-8"))
    assert record["handoff_commit"] == run.handoff_commit


def test_unresolved_reference_reports_location_and_keeps_markdown_truth(
    workspace: Path,
) -> None:
    draft = prepare(workspace)
    original = draft.read_text(encoding="utf-8")
    draft.write_text(
        original + "\nFigure \\ref{fig:missing} is intentionally unresolved.\n",
        encoding="utf-8",
        newline="\n",
    )
    before = draft.read_bytes()

    run = run_migration(
        workspace,
        branch="submission/unresolved",
        template=TEMPLATE,
        papilot_probe=papilot_ok,
        force=True,
    )

    assert run.ok is False
    assert run.report.latex_source_of_truth is False
    assert run.report.markdown_source_of_truth is True
    assert run.handoff_commit is None
    assert draft.read_bytes() == before
    assert run.report.compile.ok is False
    assert len(run.report.compile.undefined_references) == 1
    issue = run.report.compile.undefined_references[0]
    assert issue.key == "fig:missing"
    assert issue.file == "main.tex"
    assert issue.line is not None and issue.line >= 1
    main_tex = (
        workspace / "submissions" / "submission-unresolved" / "main.tex"
    ).read_text(encoding="utf-8")
    assert "fig:missing" in main_tex.splitlines()[issue.line - 1]
    assert any(
        reason.startswith("ERR_MIGRATION_UNDEFINED_REFERENCE")
        for reason in run.report.failure_reasons
    )
    assert run.report_path.is_file()
    assert git(workspace, "rev-parse", "--verify", "HEAD").strip() != ""
    assert not (
        workspace / "submissions" / "submission-unresolved" / "SOURCE_OF_TRUTH"
    ).exists()


def test_unresolved_citation_reports_location_and_keeps_markdown_truth(
    workspace: Path,
) -> None:
    draft = prepare(workspace)
    draft.write_text(
        draft.read_text(encoding="utf-8")
        + "\nA missing citation [@missing2025] is intentionally unresolved.\n",
        encoding="utf-8",
        newline="\n",
    )
    before = draft.read_bytes()

    run = run_migration(
        workspace,
        branch="submission/unresolved-citation",
        template=TEMPLATE,
        papilot_probe=papilot_ok,
        force=True,
    )

    assert run.ok is False
    assert run.report.markdown_source_of_truth is True
    assert run.report.latex_source_of_truth is False
    assert run.handoff_commit is None
    assert draft.read_bytes() == before
    assert any(
        issue.key == "missing2025" for issue in run.report.compile.undefined_citations
    )


def test_papilot_load_failure_keeps_markdown_truth(workspace: Path) -> None:
    draft = prepare(workspace)
    before = draft.read_bytes()

    run = run_migration(
        workspace,
        branch="submission/papilot-fail",
        template=TEMPLATE,
        papilot_probe=papilot_fail,
        force=True,
    )

    assert run.ok is False
    assert run.report.compile.ok is True
    assert run.report.papilot.ok is False
    assert run.report.latex_source_of_truth is False
    assert run.report.markdown_source_of_truth is True
    assert run.handoff_commit is None
    assert draft.read_bytes() == before
    assert any(
        reason.startswith("ERR_MIGRATION_PAPILOT")
        for reason in run.report.failure_reasons
    )


def test_missing_template_is_a_fatal_error(workspace: Path) -> None:
    prepare(workspace)
    with pytest.raises(MigrationError) as error:
        run_migration(
            workspace,
            branch="submission/elsarticle",
            template=workspace / "missing-template.tex",
        )
    assert error.value.code == "ERR_MIGRATION_TEMPLATE"


def test_existing_branch_and_output_require_force(workspace: Path) -> None:
    prepare(workspace)
    first = run_migration(
        workspace,
        branch="submission/elsarticle",
        template=TEMPLATE,
        papilot_probe=papilot_ok,
        force=True,
    )
    assert first.ok is True

    with pytest.raises(MigrationError) as error:
        run_migration(
            workspace,
            branch="submission/elsarticle",
            template=TEMPLATE,
            papilot_probe=papilot_ok,
        )
    assert error.value.code == "ERR_MIGRATION_OUTPUT_EXISTS"


def test_force_cannot_delete_existing_submission_or_workspace(workspace: Path) -> None:
    draft = prepare(workspace)
    existing = workspace / "submissions" / "working"
    existing.mkdir()
    note = existing / "submission-notes.txt"
    note.write_text("keep", encoding="utf-8")
    for directory, code in (
        (existing, "ERR_MIGRATION_OUTPUT_EXISTS"),
        (workspace, "ERR_MIGRATION_OUTPUT"),
    ):
        with pytest.raises(MigrationError) as error:
            run_migration(
                workspace, branch="submission/retry", template=TEMPLATE,
                submission_dir=directory, force=True,
            )
        assert error.value.code == code
    assert not (workspace / ".git").exists()
    assert draft.is_file() and note.read_text(encoding="utf-8") == "keep"


def test_occurrence_loss_is_reported_with_lines() -> None:
    source, source_lines = _analyze_text(
        "First [@alpha2020] with $x$.\nAgain [@alpha2020] with $y$.\n", markdown=True
    )
    latex, latex_lines = _analyze_text(
        r"First \citep{alpha2020} with \(x\).", markdown=False
    )
    differences = _compare_counts(source, latex, source_lines, latex_lines)
    repeated = next(item for item in differences if item.key == "alpha2020")
    assert repeated.source_lines == [1, 2] and repeated.latex_lines == [1]
    formula = next(item for item in differences if item.container == "formula")
    assert formula.source_lines == [1, 2] and formula.latex_lines == [1]


def test_wrapped_tex_warning_cannot_pass_gate() -> None:
    log = (
        "LaTeX Warning: Reference `fig:independent_missing' on page 2 undefined on input\n"
        " line 2.\nLaTeX Warning: There were undefined references.\n"
        "Package natbib Warning: Citation `citation-that-wraps' on page 2 undefined\n"
        " on input line 3.\n"
    )
    tex = "Intro\nRefer to \\ref{fig:independent_missing}.\n\\citep{citation-that-wraps}"
    ref, = _undefined_references(log, tex)
    cite, = _undefined_citations(log, "", tex)
    assert (ref.key, ref.line) == ("fig:independent_missing", 2)
    assert (cite.key, cite.line) == ("citation-that-wraps", 3)
    assert _undefined_references("LaTeX Warning: There were undefined references.", tex)
