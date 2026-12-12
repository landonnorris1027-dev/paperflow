"""Milestone 5 tests for Document-First multi-file migration & figure parity."""

from __future__ import annotations

import shutil
import subprocess
from pathlib import Path

import pymupdf

from paperflow.core.db import init_workspace
from paperflow.core.models import PapilotLoadCheck
from paperflow.engines.migrator import run_migration
from paperflow.figures import upload_figure

FIXTURE_TEMPLATE = Path(__file__).resolve().parent / "fixtures" / "f1" / "elsarticle-pandoc.tex"


def _init_git_repo(root: Path) -> None:
    git = shutil.which("git")
    assert git is not None
    subprocess.run([git, "init"], cwd=root, check=True, capture_output=True)
    subprocess.run(
        [git, "config", "user.email", "paperflow@example.com"],
        cwd=root,
        check=True,
        capture_output=True,
    )
    subprocess.run(
        [git, "config", "user.name", "PaperFlow Test"],
        cwd=root,
        check=True,
        capture_output=True,
    )
    subprocess.run([git, "add", "."], cwd=root, check=True, capture_output=True)
    subprocess.run(
        [git, "commit", "-m", "init"],
        cwd=root,
        check=True,
        capture_output=True,
    )


def _setup_v2_migration_workspace(root: Path, *, with_broken_citation: bool = False) -> Path:
    init_workspace(root)
    upload_figure(
        root,
        filename="fig_pipeline.svg",
        data=(
            b'<svg xmlns="http://www.w3.org/2000/svg" width="160" height="90">'
            b'<rect x="10" y="10" width="140" height="70" fill="#2563EB"/>'
            b"</svg>"
        ),
        caption=r"Verification pipeline A \ B ^ C ~ D.",
        fig_key="fig:pipeline",
    )

    refs_dir = root / "refs"
    refs_dir.mkdir(parents=True, exist_ok=True)
    (refs_dir / "references.bib").write_text(
        "@article{smith2024,\n"
        "  author = {Smith, Jane},\n"
        "  title = {Deterministic Verification for Scientific Manuscripts},\n"
        "  journal = {Journal of Reproducible Computing},\n"
        "  year = {2024},\n"
        "  volume = {12},\n"
        "  pages = {1--10}\n"
        "}\n",
        encoding="utf-8",
    )

    ms = root / "manuscript"
    ms.mkdir(parents=True, exist_ok=True)
    cite_suffix = " [@missingkey2025]" if with_broken_citation else ""
    (ms / "01_intro.md").write_text(
        "<!-- pf:sec=intro -->\n"
        "# Introduction\n\n"
        f"Recent studies show reproducible gains [@smith2024]{cite_suffix} "
        "using deterministic guards as shown in [Fig:fig:pipeline].\n\n"
        "$$E = mc^2$$\n",
        encoding="utf-8",
    )
    (ms / "02_results.md").write_text(
        "<!-- pf:sec=results -->\n"
        "# Results\n\n"
        "| Method | Score |\n"
        "| --- | --- |\n"
        "| PaperFlow | 0.94 |\n\n"
        "The design in [Fig:fig:pipeline] maintains full figure parity.\n",
        encoding="utf-8",
    )
    _init_git_repo(root)
    return root


def test_v2_multifile_migration_elsarticle_figure_svg_parity(tmp_path: Path) -> None:
    root = _setup_v2_migration_workspace(tmp_path)
    original = root / "figures" / "pipeline.pdf"
    with pymupdf.open() as pdf:
        pdf.new_page().insert_text((72, 72), "Original PDF asset")
        pdf.save(original)
    upload_figure(
        root,
        filename="another.svg",
        data=(b'<svg xmlns="http://www.w3.org/2000/svg" width="20" height="20">'
              b'<rect width="20" height="20"/></svg>'),
        caption="Another numbered gallery figure",
        fig_key="fig:another",
    )
    code_example = "`![Example](../figures/pipeline.svg)`"
    indented_example = "    ![Literal](../figures/pipeline.svg) [Fig:fig:fake]"
    fenced_example = "```\n\\ref{fig:fake}\n\\begin{figure}\n\\cite{fake}\n```"
    raw_inline = "`\\ref{fig:pipeline}`{=latex}"
    raw_block = "```{=tex}\n\\ref{fig:pipeline}\n```"
    chapter = root / "manuscript" / "02_results.md"
    with chapter.open("a", encoding="utf-8") as stream:
        stream.write(
            f"\nExample syntax: {code_example}.\n\n{indented_example}\n\n{fenced_example}\n"
            f"\nA real reference: {raw_inline}.\n\n{raw_block}\n"
            "\n![Duplicate legacy caption](../figures/pipeline.svg)\n"
            "\n[Fig:fig:another]\n"
            "\n![Independent artwork](../figures/pipeline.pdf){width=30%}\n"
            "\nInline ![artwork](../figures/pipeline.pdf){width=15%} remains inline.\n"
        )
    _init_git_repo(root)

    run = run_migration(
        root,
        branch="submit/elsarticle-m5",
        template=FIXTURE_TEMPLATE,
        papilot_probe=lambda _root, main_rel: PapilotLoadCheck(
            ok=True,
            method="stub-probe",
            detail=f"Loaded {main_rel}",
        ),
    )

    assert run.ok is True
    assert run.report.latex_source_of_truth is True
    assert run.report.markdown_source_of_truth is False
    assert run.report.source_files == ["manuscript/01_intro.md", "manuscript/02_results.md"]
    assert run.report.differences == []
    assert run.report.compile.ok is True
    assert run.report.compile.undefined_references == []
    assert run.report.compile.undefined_citations == []
    assert run.report.source.figures == 4
    assert run.report.latex.figures == 4
    assert run.report.source.cross_references == 5
    assert run.report.latex.cross_references == 5
    assert run.report.latex.reference_keys == ["fig:another", "fig:pipeline"]
    assert "fig:pipeline" in run.report.latex.labels

    main_tex = (run.submission_dir / "main.tex").read_text(encoding="utf-8")
    assert r"Fig.~\ref{fig:pipeline}" in main_tex
    assert r"\label{fig:pipeline}" in main_tex
    assert (run.submission_dir / "figures" / "pipeline.pdf").read_bytes() == original.read_bytes()
    assert "{figures/pipeline.svg-1.pdf}" in main_tex
    assert (run.submission_dir / "figures" / "pipeline.svg-1.pdf").read_bytes().startswith(b"%PDF-")
    assert r"A \textbackslash{} B \textasciicircum{} C \textasciitilde{} D." in main_tex
    pandoc_source = (run.submission_dir / "source.md").read_text(encoding="utf-8")
    assert code_example in pandoc_source
    assert indented_example in pandoc_source
    assert fenced_example in pandoc_source
    with pymupdf.open(run.submission_dir / "main.pdf") as pdf:
        pdf_text = "\n".join(page.get_text() for page in pdf)
    assert "Duplicate legacy caption" not in pdf_text
    assert "Figure 1: Veri" in pdf_text
    assert "Figure 2: Another numbered gallery" in pdf_text
    assert "Figure 3: Independent artwork" in pdf_text
    assert all(pdf_text.count(f"Figure {number}:") == 1 for number in (1, 2, 3))
    assert run.handoff_commit is not None


def test_v2_migration_failure_keeps_markdown_source_of_truth(tmp_path: Path) -> None:
    root = _setup_v2_migration_workspace(tmp_path, with_broken_citation=True)

    run = run_migration(
        root,
        branch="submit/elsarticle-fail",
        template=FIXTURE_TEMPLATE,
        papilot_probe=lambda _root, _main: PapilotLoadCheck(ok=True, method="stub", detail="ok"),
    )

    assert run.ok is False
    assert run.report.markdown_source_of_truth is True
    assert run.report.latex_source_of_truth is False
    assert any("UNDEFINED_CITATION" in reason for reason in run.report.failure_reasons)
    assert run.handoff_commit is None
    assert (root / "manuscript" / "01_intro.md").is_file()
