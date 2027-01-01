"""Real Git/LaTeX tests for the R2 CLI and published run recovery."""

from __future__ import annotations

import hashlib
import json
import re
import shutil
import sqlite3
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from pathlib import Path
from typing import Any

import pymupdf
import pytest

from paperflow.core.db import database_path
from paperflow.engines.migrator import run_migration
from test_migrator import TEMPLATE, git, papilot_ok, prepare

FIXTURE = Path(__file__).parent / "fixtures" / "r2"
TOOLS = ("git", "pdflatex", "latexmk", "latexpand", "latexdiff", "pandoc")
requires_tools = pytest.mark.skipif(
    any(shutil.which(tool) is None for tool in TOOLS), reason="requires a real LaTeX toolchain"
)


def digest(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def write_pdf(path: Path, text: str) -> None:
    with pymupdf.open() as pdf:  # type: ignore[no-untyped-call]
        page = pdf.new_page(width=170, height=52)
        page.draw_rect(pymupdf.Rect(3, 3, 167, 49))
        page.insert_text((12, 30), text, fontsize=14)
        pdf.save(path)


def prepare_pair(root: Path, source: Path | None = None) -> dict[str, str]:
    if source is None:
        prepare(root)
        migration = run_migration(
            root,
            branch="submission/r2",
            template=TEMPLATE,
            papilot_probe=papilot_ok,
        )
        assert migration.ok
        manifest = migration.report.model_dump(mode="json")
    else:
        shutil.copytree(
            source,
            root,
            ignore=shutil.ignore_patterns("state.sqlite-wal", "state.sqlite-shm", "*.log"),
        )
        with (
            closing(sqlite3.connect(database_path(source).as_uri() + "?mode=ro", uri=True)) as src,
            closing(sqlite3.connect(database_path(root))) as dst,
        ):
            src.backup(dst)
        manifest = json.loads(
            next((root / ".paperflow" / "migrations").glob("*.json")).read_bytes()
        )
        assert manifest["latex_source_of_truth"] and manifest["papilot"]["ok"]
    git(root, "config", "user.name", "R2 fixture")
    git(root, "config", "user.email", "r2-fixture@example.test")
    main = root / manifest["submission_dir"]
    (main / "sections").mkdir()
    (main / "figures").mkdir(exist_ok=True)
    for source_name, destination in (
        ("main.tex", "main.tex"),
        ("original-body.tex", "sections/body.tex"),
        ("appendix.tex", "sections/appendix.tex"),
        ("references.bib", "references.bib"),
    ):
        shutil.copyfile(FIXTURE / source_name, main / destination)
    (main / "changes.tex").write_text("Shared chapter text.\n", encoding="utf-8")
    write_pdf(main / "figures" / "sample.pdf", "Original image")
    write_pdf(main / "figures" / "original-only.pdf", "Original-only image")
    git(root, "add", "-f", "--", manifest["submission_dir"])
    git(root, "commit", "-m", "R2 original submission")
    base = git(root, "rev-parse", "HEAD")
    git(root, "tag", "original-submission", base)
    git(root, "switch", "-c", "r2-authors-revision")
    shutil.copyfile(FIXTURE / "revised-body.tex", main / "sections" / "body.tex")
    write_pdf(main / "figures" / "sample.pdf", "Revised image")
    (main / "figures" / "original-only.pdf").unlink()
    git(root, "add", "-u", "--", manifest["submission_dir"])
    git(root, "commit", "-m", "R2 revised submission")
    revised = git(root, "rev-parse", "HEAD")
    return {
        "base": base,
        "revised": revised,
        "migration": manifest["migration_id"],
        "submission_dir": manifest["submission_dir"],
        "handoff": manifest["handoff_commit"],
    }


_ONNXRUNTIME_PCI_BUS_WARNING = re.compile(
    r"(?m)^(?:\x1b\[[0-9;]*m)*"
    r"\d{4}-\d{2}-\d{2}[ T]\d{2}:\d{2}:\d{2}\.\d+\s+"
    r"\[W:onnxruntime:Default,\s*device_discovery\.cc:\d+\s+GetPciBusId\]\s+"
    r"Skipping pci_bus_[^\r\n]*(?:\x1b\[[0-9;]*m)*\r?\n?"
)


def _strip_onnxruntime_pci_bus_warning(stderr: str) -> str:
    """Drop only the onnxruntime PCI-bus discovery warning from stderr."""
    return _ONNXRUNTIME_PCI_BUS_WARNING.sub("", stderr)


class Cli:
    def __init__(self, root: Path, *, installed: bool = False) -> None:
        self.root = root
        self.calls: list[dict[str, Any]] = []
        executable = shutil.which("pf") if installed else None
        self.prefix = (
            [executable] if executable else [sys.executable, "-X", "utf8", "-m", "paperflow"]
        )

    def call(self, *args: str, exit_code: int = 0) -> dict[str, Any]:
        command = [*self.prefix, "rebuttal", *args, "--workspace", str(self.root)]
        outcome = subprocess.run(
            command,
            shell=False,
            capture_output=True,
            timeout=240,
        )
        stdout, stderr = outcome.stdout.decode("utf-8"), outcome.stderr.decode("utf-8")
        self.calls.append(
            {
                "command": command,
                "exit_code": outcome.returncode,
                "stdout": stdout,
                "stderr": stderr,
            }
        )
        payload = stdout if outcome.returncode == 0 else stderr
        assert outcome.returncode == exit_code, payload[-12000:]
        if outcome.returncode != 0:
            payload = _strip_onnxruntime_pci_bus_warning(payload)
        return json.loads(payload)

    def build(
        self,
        round_id: str,
        versions: dict[str, str],
        *,
        base: str = "original-submission",
        revised: str = "r2-authors-revision",
        exit_code: int = 0,
    ) -> dict[str, Any]:
        return self.call(
            "diff",
            "build",
            "--round",
            round_id,
            "--migration",
            versions["migration"],
            "--base",
            base,
            "--revised",
            revised,
            exit_code=exit_code,
        )["run"]


def read_pdfs(directory: Path) -> dict[str, str]:
    texts = {}
    for filename in ("original", "revised", "changes"):
        with pymupdf.open(directory / f"{filename}.pdf") as pdf:  # type: ignore[no-untyped-call]
            assert pdf.page_count >= 2  # Includes a genuine \include'ed appendix.
            texts[filename] = "\n".join(page.get_text() for page in pdf)
    return texts


def verify_success(root: Path, report: dict[str, Any], versions: dict[str, str]) -> Path:
    assert report["status"] == "succeeded"
    assert (report["base_commit"], report["revised_commit"], report["handoff_commit"]) == (
        versions["base"],
        versions["revised"],
        versions["handoff"],
    )
    run_dir = root / "rebuttal" / "runs" / report["run_id"]
    for info in report["artifacts"].values():
        path = run_dir / info["path"]
        assert info["sha256"] == digest(path)
        assert info["size"] == path.stat().st_size
    assert any(name.endswith("/sections/body.tex") for name in report["synctex_inputs"].values())
    assert versions["submission_dir"] + "/figures/sample.pdf" in report["changed_images"]
    assert (
        versions["submission_dir"] + "/figures/original-only.pdf" in report["original_only_files"]
    )
    source = run_dir / report["revised_tree"] / versions["submission_dir"] / "sections" / "body.tex"
    assert source.read_bytes() == (FIXTURE / "revised-body.tex").read_bytes()
    texts = read_pdfs(run_dir)
    assert "only winter conditions" in texts["original"]
    assert "summer observations" in texts["revised"]
    assert "only winter conditions" not in texts["revised"]
    # The marked PDF adds line numbers and underline glyphs between text spans.
    marked_text = " ".join(re.sub(r"(?m)^\d+[ \t]*$|:{2,}", "", texts["changes"]).split())
    assert "only winter conditions" in marked_text
    assert "summer observations" in marked_text
    marked = (run_dir / "changes.tex").read_text(encoding="utf-8")
    assert r"\DIFdel" in marked and r"\DIFadd" in marked
    return run_dir


def _commit_failure(root: Path, main: Path, change: str) -> str:
    body = main / "sections" / "body.tex"
    body.write_text(change, encoding="utf-8")
    git(root, "add", "--", str(body))
    git(root, "commit", "-m", "R2 deterministic failure")
    return git(root, "rev-parse", "HEAD")


@requires_tools
def test_r2_real_cli_revision_publication_recovery_and_failures(
    workspace: Path,
    tmp_path: Path,
) -> None:
    versions = prepare_pair(workspace)
    cli = Cli(workspace)
    try:
        _exercise(workspace, cli, versions)
    finally:
        (tmp_path / "r2-cli-transcript.json").write_text(
            json.dumps(cli.calls, ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8",
        )


def _exercise(workspace: Path, cli: Cli, versions: dict[str, str]) -> None:
    round_id = cli.call("round", "create", "--name", "首轮 R2")["round"]["round_id"]
    main = workspace / versions["submission_dir"]
    bad_ref = _commit_failure(workspace, main, r"\undefinedRtwoCommand")
    missing_ref = _commit_failure(workspace, main, r"\input{sections/missing_file.tex}")
    unresolved_ref = _commit_failure(workspace, main, r"See Figure \ref{missing_figure}.")
    marker = main / "SOURCE_OF_TRUTH"
    marker.write_text("Markdown\n", encoding="utf-8")
    git(workspace, "add", "--", str(marker))
    git(workspace, "commit", "-m", "R2 invalid handoff marker")
    marker_ref = git(workspace, "rev-parse", "HEAD")
    branch = git(workspace, "branch", "--show-current")
    body = main / "sections" / "body.tex"
    body.write_text("Dirty local text, never compile this.", encoding="utf-8")
    dirty = body.read_bytes()
    unrelated = workspace / "local note.txt"
    unrelated.write_text("Keep this local file.", encoding="utf-8")
    staged = workspace / "staged note.txt"
    staged.write_text("Keep this staged file.", encoding="utf-8")
    git(workspace, "add", "--", str(staged))
    index = digest(workspace / ".git" / "index")
    with ThreadPoolExecutor(max_workers=2) as pool:
        primary, repeated = list(
            pool.map(lambda _: cli.build(round_id, versions, revised=versions["revised"]), range(2))
        )
    assert primary["run_id"] != repeated["run_id"]
    published = verify_success(workspace, primary, versions)
    verify_success(workspace, repeated, versions)
    assert any("sections/body.tex" in path for path in primary["dirty_paths"])
    assert any("staged note.txt" in path for path in primary["dirty_paths"])

    report = published / "report.json"
    original_report = report.read_bytes()
    registration = workspace / ".paperflow" / "rebuttal_runs" / (primary["run_id"] + ".json")
    registration.unlink()
    output = published / "revised.pdf"
    correct_pdf = output.read_bytes()
    try:
        output.write_bytes(b"damaged")
        corrupted = cli.call("diff", "show", primary["run_id"], exit_code=1)
        assert corrupted["error_code"] == "ERR_REBUTTAL_DIFF_RECORD"
        assert not registration.exists()
    finally:
        output.write_bytes(correct_pdf)
    assert cli.call("diff", "show", primary["run_id"])["run"] == primary
    assert registration.read_bytes() == original_report

    for ref, code in (
        ("refs/heads/no-such-branch", "REF"),
        (bad_ref, "COMPILE"),
        (missing_ref, "DEPENDENCY"),
        (unresolved_ref, "COMPILE"),
        (marker_ref, "MARKER"),
        (git(workspace, "rev-parse", versions["handoff"] + "^"), "LINEAGE"),
    ):
        failed = cli.build(round_id, versions, revised=ref, exit_code=1)
        assert failed["failure"]["code"] == f"ERR_REBUTTAL_DIFF_{code}"
        assert failed["artifacts"] == {}
        assert cli.call("diff", "show", failed["run_id"])["run"] == failed
        failed_dir = workspace / "rebuttal" / "runs" / failed["run_id"]
        assert not list(failed_dir.glob("*.pdf"))
    assert report.read_bytes() == original_report
    verify_success(workspace, primary, versions)
    assert git(workspace, "branch", "--show-current") == branch
    assert git(workspace, "rev-parse", "HEAD") == marker_ref
    assert digest(workspace / ".git" / "index") == index
    assert body.read_bytes() == dirty
    assert unrelated.read_text(encoding="utf-8") == "Keep this local file."
    assert staged.read_text(encoding="utf-8") == "Keep this staged file."
