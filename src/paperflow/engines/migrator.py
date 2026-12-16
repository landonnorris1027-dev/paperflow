"""F1 Markdown-to-LaTeX journal migration and handoff.

The Markdown draft remains the source of truth until the complete checklist
passes: deterministic content counts, a real LaTeX compile with no undefined
references/citations, and a successful load in the external Papilot app.  A
candidate Git branch and a machine-readable report make the decision auditable.
"""

# ruff: noqa: RUF001

from __future__ import annotations

import hashlib
import json
import re
import shutil
import subprocess
import uuid
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from paperflow.core.db import PaperFlowError, resolve_workspace
from paperflow.core.models import (
    FigureRecord,
    MigrationCompile,
    MigrationCounts,
    MigrationDifference,
    MigrationLogIssue,
    MigrationReport,
    PapilotLoadCheck,
)
from paperflow.core.papilot_probe import probe_papilot
from paperflow.drafting import (
    DocumentError,
    _content_sha256,
    list_manuscript_paths,
    normalize_lf,
    workspace_publish_lock,
)
from paperflow.engines.export_text import mask_latex_examples, mask_markdown_examples
from paperflow.engines.outline import citation_occurrences, load_outline
from paperflow.figures import list_figure_records

DEFAULT_DRAFT = Path("draft_md") / "draft.md"
DEFAULT_SUBMISSION_ROOT = Path("submissions")
PANDOC_TIMEOUT_SECONDS = 120
LATEX_TIMEOUT_SECONDS = 300
_BRANCH = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._/-]*$")
_DOCUMENT_CLASS = re.compile(r"\\documentclass(?:\[[^\]]*\])?\{([^}]+)\}")
_CLASS_VERSION = re.compile(r"\\RCSversion\{([^}]+)\}")
_CLASS_DATE = re.compile(r"\\RCSdate\{([^}]+)\}")
_LABEL = re.compile(r"\\label\{([^}]+)\}")
_REFERENCE = re.compile(
    r"\\(?:ref|eqref|pageref|autoref|cref|Cref)\{([^}]+)\}"
)
_FORMULA_ENV = re.compile(
    r"\\begin\{(?:equation|align|gather|multline|eqnarray|displaymath)\*?\}"
)
_BRACKET_MATH = re.compile(r"(?<!\\)\\[\[(]")
_DOLLAR_MATH = re.compile(r"(?<![\\$])([$]{1,2})(?![$]).+?(?<![\\$])\1(?!\$)", re.S)
_LATEX_FIGURE_OR_IMAGE = re.compile(
    r"(?<!\\)\\begin\{(?P<figure>figure\*?)\}(?P<body>.*?)\\end\{(?P=figure)\}"
    r"|(?<!\\)\\includegraphics\*?(?=[\s\[{])",
    re.S,
)
_LATEX_IMAGE = re.compile(r"(?<!\\)\\includegraphics\*?(?=[\s\[{])")
_TABLE_ENV = re.compile(r"\\begin\{(?:table|longtable)\*?\}")
_MARKDOWN_IMAGE = re.compile(r"(?<!\\)!\[[^\]]*\]\([^)]+\)")
_MARKDOWN_IMAGE_TARGET = re.compile(r"(?<!\\)!\[([^\]]*)\]\(([^)\s]+(?:\s+\"[^\"]*\")?)\)")
_FIG_TOKEN_RE = re.compile(r"(?<!\\)\[Fig:(fig:[a-z0-9][a-z0-9_-]*)\]")
_MARKDOWN_TABLE = re.compile(r"(?m)(?:^\|.*\|[ \t]*\n){2,}")
_UNDEFINED_REFERENCE = re.compile(
    r"(?:LaTeX|Package hyperref) Warning: (?:Hyper )?[Rr]eference [`']([^']+)'"
    r"(?:\s+on\s+page\s+\d+)?\s+undefined(?:\s+on\s+input\s+line\s+(\d+))?\."
)
_UNDEFINED_CITATION = re.compile(
    r"(?:LaTeX|Package natbib) Warning: Citation [`']([^']+)'"
    r"(?:\s+on\s+page\s+\d+)?\s+undefined(?:\s+on\s+input\s+line\s+(\d+))?\."
)
_BIBTEX_MISSING = re.compile(r"Warning--I didn't find a database entry for \"([^\"]+)\"")
_FILE_LINE_ERROR = re.compile(r"^(.+?\.tex):(\d+): (.+)$", re.MULTILINE)
_BANG_ERROR = re.compile(r"^! (.+)$", re.MULTILINE)


class MigrationError(PaperFlowError):
    """A fatal migration setup/tool error rather than a failed checklist."""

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
class MigrationRun:
    report: MigrationReport
    report_path: Path
    record_path: Path
    submission_dir: Path
    handoff_commit: str | None

    @property
    def ok(self) -> bool:
        return self.report.latex_source_of_truth and not self.report.failure_reasons

    def to_dict(self) -> dict[str, object]:
        return {
            "ok": self.ok,
            "report": self.report.model_dump(mode="json"),
            "report_path": str(self.report_path),
            "record_path": str(self.record_path),
            "submission_dir": str(self.submission_dir),
            "handoff_commit": self.handoff_commit,
        }


@dataclass(frozen=True)
class _PandocSource:
    text: str
    duplicate_image_offsets: set[int]
    gallery_number_max: int


def freeze_migration_sources(
    workspace: str | Path | None,
    *,
    draft: str | Path | None = None,
    expected_doc_sha256: str | None = None,
) -> tuple[list[Path], dict[str, str], str]:
    """Snapshot source Markdown files under publish lock and verify expected document hash."""

    root = resolve_workspace(workspace)
    draft_paths = _resolve_drafts(root, draft)
    snapshot: dict[str, str] = {}
    with workspace_publish_lock(root):
        for src_path in draft_paths:
            raw_bytes = src_path.read_bytes()
            try:
                decoded = raw_bytes.decode("utf-8")
            except UnicodeDecodeError as exc:
                raise MigrationError(
                    "ERR_MIGRATION_DRAFT",
                    f"Draft is not UTF-8: {src_path}",
                    "Save the Markdown draft as UTF-8 and retry.",
                ) from exc
            snapshot[_relative(root, src_path)] = normalize_lf(decoded)
    doc_sha256 = _content_sha256(snapshot)
    if expected_doc_sha256 is not None and doc_sha256 != expected_doc_sha256:
        raise MigrationError(
            "ERR_DOC_VERSION_CONFLICT",
            "迁徙前检测到磁盘文稿版本已变化，已停止迁徙以免生成旧版本。",
            "请核对最新文稿版本后重新发起期刊迁徙。",
            details={
                "expected_doc_sha256": expected_doc_sha256,
                "actual_doc_sha256": doc_sha256,
            },
        )
    return draft_paths, snapshot, doc_sha256


def run_migration(
    workspace: str | Path | None,
    *,
    branch: str,
    template: str | Path,
    draft: str | Path | None = None,
    submission_dir: str | Path | None = None,
    document_class: str | None = None,
    papilot_source: str | Path | None = None,
    papilot_port: int | None = None,
    papilot_timeout: int = 120,
    papilot_probe: Callable[[Path, str], PapilotLoadCheck] | None = None,
    force: bool = False,
    expected_doc_sha256: str | None = None,
    source_snapshot: Mapping[str, str] | None = None,
    source_doc_sha256: str | None = None,
    log: Callable[[str], None] | None = None,
) -> MigrationRun:
    """Run the complete F1 checklist on a candidate Git branch."""

    if log:
        log("Checking draft, template, Git and TeX tools.")
    root = resolve_workspace(workspace)
    _validate_branch(branch)
    if source_snapshot is not None:
        draft_paths = _resolve_drafts(root, draft)
        frozen_map = {rel: normalize_lf(text) for rel, text in source_snapshot.items()}
        frozen_doc_sha256 = source_doc_sha256 or _content_sha256(frozen_map)
        if expected_doc_sha256 is not None and frozen_doc_sha256 != expected_doc_sha256:
            raise MigrationError(
                "ERR_DOC_VERSION_CONFLICT",
                "迁徙快照哈希与期望文稿版本不一致。",
                "请重新核对文稿版本后再试。",
                details={
                    "expected_doc_sha256": expected_doc_sha256,
                    "actual_doc_sha256": frozen_doc_sha256,
                },
            )
    else:
        draft_paths, frozen_map, frozen_doc_sha256 = freeze_migration_sources(
            root, draft=draft, expected_doc_sha256=expected_doc_sha256
        )
    source_files = [_relative(root, p) for p in draft_paths]
    draft_path = draft_paths[0]
    template_candidate = Path(template).expanduser()
    template_path = (
        template_candidate
        if template_candidate.is_absolute()
        else root / template_candidate
    ).resolve()
    if not template_path.is_file():
        raise MigrationError(
            "ERR_MIGRATION_TEMPLATE",
            f"Pandoc template not found: {template_path}",
            "Pass --template with an existing journal Pandoc template.",
        )
    try:
        template_bytes = template_path.read_bytes()
        template_text = template_bytes.decode("utf-8")
    except (OSError, UnicodeDecodeError) as exc:
        raise MigrationError(
            "ERR_MIGRATION_READ", f"Could not read {template_path}: {exc}"
        ) from exc
    class_name = _document_class(template_text)
    if document_class and document_class != class_name:
        raise MigrationError(
            "ERR_MIGRATION_TEMPLATE",
            f"Declared class {document_class!r} differs from template class {class_name!r}.",
        )
    pandoc = _tool("pandoc", "ERR_MIGRATION_PANDOC")
    latexmk = _tool("latexmk", "ERR_MIGRATION_LATEXMK")
    git = _tool("git", "ERR_MIGRATION_GIT")
    class_path = _document_class_path(class_name)
    class_text = _read_text(class_path)
    pandoc_version = _first_line(_run([pandoc, "--version"], cwd=root, timeout=30).stdout)
    class_version = _class_version(class_text)
    template_sha256 = hashlib.sha256(template_bytes).hexdigest()
    class_sha256 = _sha256_file(class_path)

    relative_submission = _relative_submission(root, branch, submission_dir)
    destination = root / relative_submission
    _check_new_destination(destination)
    _ensure_git_repo(root, git)
    if log:
        log(f"Preparing candidate branch {branch}.")
    _switch_branch(root, branch, git, force=force)
    try:
        destination.mkdir(parents=True)
    except FileExistsError:
        _check_new_destination(destination)
        raise

    migration_id = uuid.uuid4()
    draft_chunks: list[str] = []
    draft_locations: dict[int, str] = {}
    first_line = 1
    for src_path in draft_paths:
        source_file = _relative(root, src_path)
        if source_file in frozen_map:
            normalized = frozen_map[source_file]
        else:
            raw_bytes = src_path.read_bytes()
            try:
                decoded = raw_bytes.decode("utf-8")
            except UnicodeDecodeError as exc:
                raise MigrationError(
                    "ERR_MIGRATION_DRAFT",
                    f"Draft is not UTF-8: {src_path}",
                    "Save the Markdown draft as UTF-8 and retry.",
                ) from exc
            normalized = normalize_lf(decoded)
        chunk = normalized.strip("\n")
        if chunk:
            leading = len(normalized) - len(normalized.lstrip("\n"))
            count = chunk.count("\n") + 1
            draft_locations.update({
                first_line + offset: f"{source_file}:{leading + offset + 1}"
                for offset in range(count)
            })
            draft_chunks.append(chunk)
            first_line += count + 1
    draft_text = "\n\n".join(draft_chunks) + "\n"

    registered_figures = list_figure_records(root)
    registered_by_key = {rec.fig_key: rec for rec in registered_figures}
    (destination / "pandoc-template.tex").write_bytes(template_bytes)
    _copy_bibliography(root, destination)
    converted_rel_map = _copy_assets(root, destination)
    pandoc_source = _prepare_pandoc_source_markdown(
        draft_text,
        registered_by_key=registered_by_key,
        converted_rel_map=converted_rel_map,
    )
    source_counts, source_lines = _analyze_text(
        draft_text,
        markdown=True,
        registered_figure_keys=set(registered_by_key),
        duplicate_image_offsets=pandoc_source.duplicate_image_offsets,
    )
    (destination / "source.md").write_text(pandoc_source.text, encoding="utf-8", newline="\n")

    pandoc_command = [
        pandoc,
        str(destination / "source.md"),
        "--from=markdown-smart",
        "--to=latex",
        "--standalone",
        f"--template={destination / 'pandoc-template.tex'}",
        "--natbib",
        "--wrap=none",
        f"--bibliography={destination / 'references.bib'}",
        f"--output={destination / 'main.tex'}",
    ]
    if log:
        log("Converting Markdown with Pandoc.")
    pandoc_run = _run(pandoc_command, cwd=destination, timeout=PANDOC_TIMEOUT_SECONDS)
    if pandoc_run.exit_code != 0:
        raise MigrationError(
            "ERR_MIGRATION_PANDOC",
            f"Pandoc failed with code {pandoc_run.exit_code}: {pandoc_run.stderr.strip()}",
            "Fix the draft/template and retry.",
            details={"command": pandoc_command},
        )
    main_tex = destination / "main.tex"
    if not main_tex.is_file():
        raise MigrationError(
            "ERR_MIGRATION_PANDOC",
            "Pandoc exited 0 but did not write main.tex.",
            "Check the template output path.",
        )
    generated_latex = _read_text(main_tex)
    latex_text = generated_latex
    if r"\LTcaptype{none}" in latex_text and r"\newcounter{none}" not in latex_text:
        latex_text = latex_text.replace(
            r"\begin{document}",
            "\\makeatletter\\@ifundefined{c@none}{\\newcounter{none}}{}\\makeatother\n"
            r"\begin{document}",
            1,
        )
    if pandoc_source.gallery_number_max:
        # Ordinary Pandoc figures are emitted before the fixed-number gallery figures.
        latex_text = latex_text.replace(
            r"\begin{document}",
            "\\begin{document}\n"
            f"\\setcounter{{figure}}{{{pandoc_source.gallery_number_max}}}",
            1,
        )
    if latex_text != generated_latex:
        main_tex.write_text(latex_text, encoding="utf-8", newline="\n")
    latex_counts, latex_lines = _analyze_text(latex_text, markdown=False)
    differences = _compare_counts(source_counts, latex_counts, source_lines, latex_lines)
    for difference in differences:
        difference.source_locations = [draft_locations[line] for line in difference.source_lines]

    if log:
        log("Comparing content and compiling main.tex.")
    compile_check = _compile_latex(
        root,
        destination,
        main_tex,
        latexmk,
        migration_id=migration_id,
        latex_text=latex_text,
    )
    main_relative = (destination / "main.tex").relative_to(root).as_posix()
    if log and not differences and compile_check.ok:
        log("Starting isolated Papilot and checking candidate project loading.")
    if differences or not compile_check.ok:
        papilot = PapilotLoadCheck(
            ok=False, method="not-run", detail="Content and compilation checks must pass first."
        )
    elif papilot_probe is not None:
        papilot = papilot_probe(root, main_relative)
    else:
        papilot = probe_papilot(
            root,
            repo_path=root,
            main_file=main_relative,
            papilot_source=papilot_source,
            port=papilot_port,
            timeout_seconds=papilot_timeout,
        )

    failure_reasons: list[str] = []
    if differences:
        failure_reasons.append(
            f"ERR_MIGRATION_CONTENT: {len(differences)} content differences"
        )
    if not compile_check.ok:
        failure_reasons.append("ERR_MIGRATION_COMPILE: LaTeX compile is not clean")
    if compile_check.undefined_references:
        keys = ", ".join(issue.key or "?" for issue in compile_check.undefined_references)
        failure_reasons.append(f"ERR_MIGRATION_UNDEFINED_REFERENCE: {keys}")
    if compile_check.undefined_citations:
        keys = ", ".join(issue.key or "?" for issue in compile_check.undefined_citations)
        failure_reasons.append(f"ERR_MIGRATION_UNDEFINED_CITATION: {keys}")
    if not papilot.ok and papilot.method != "not-run":
        failure_reasons.append(f"ERR_MIGRATION_PAPILOT: {papilot.detail}")

    latex_truth = not failure_reasons
    report = MigrationReport(
        migration_id=migration_id,
        created_at=datetime.now(UTC),
        workspace=str(root),
        branch=branch,
        draft_file=_relative(root, draft_path),
        source_files=source_files,
        source_doc_sha256=frozen_doc_sha256,
        submission_dir=relative_submission,
        template_path=str(template_path),
        template_sha256=template_sha256,
        pandoc_version=pandoc_version,
        pandoc_command=pandoc_command,
        document_class=class_name,
        class_path=str(class_path),
        class_sha256=class_sha256,
        class_version=class_version,
        source=source_counts,
        latex=latex_counts,
        differences=differences,
        compile=compile_check,
        papilot=papilot,
        markdown_source_of_truth=not latex_truth,
        latex_source_of_truth=latex_truth,
        failure_reasons=failure_reasons,
    )
    report_path = destination / "migration_report.json"
    _write_report(report_path, report)
    record_path = root / ".paperflow" / "migrations" / f"{migration_id}.json"

    if not latex_truth:
        _write_report(record_path, report)
        if log:
            log("Checklist failed. Markdown remains the source of truth.")
        return MigrationRun(
            report=report,
            report_path=report_path,
            record_path=record_path,
            submission_dir=destination,
            handoff_commit=None,
        )

    if log:
        log("Creating the Git handoff commit.")
    (destination / "SOURCE_OF_TRUTH").write_text(
        "LaTeX\n"
        f"branch={branch}\n"
        f"main={relative_submission}/main.tex\n"
        f"migration_id={migration_id}\n",
        encoding="utf-8",
        newline="\n",
    )
    try:
        commit = _commit_submission(root, git, relative_submission, branch, class_name)
    except MigrationError as exc:
        (destination / "SOURCE_OF_TRUTH").unlink(missing_ok=True)
        failed_report = report.model_copy(
            update={
                "markdown_source_of_truth": True,
                "latex_source_of_truth": False,
                "failure_reasons": [
                    *report.failure_reasons,
                    f"{exc.code}: {exc.message}",
                ],
            }
        )
        _write_report(report_path, failed_report)
        _write_report(record_path, failed_report)
        exc.details["report"] = failed_report.model_dump(mode="json")
        raise
    final_report = report.model_copy(update={"handoff_commit": commit})
    _write_report(record_path, final_report)
    return MigrationRun(
        report=final_report,
        report_path=report_path,
        record_path=record_path,
        submission_dir=destination,
        handoff_commit=commit,
    )


def _resolve_drafts(root: Path, draft: str | Path | None) -> list[Path]:
    def manuscript_paths() -> list[Path]:
        try:
            return list_manuscript_paths(root)
        except DocumentError as exc:
            raise MigrationError("ERR_MIGRATION_DRAFT", exc.message, exc.hint) from exc

    if draft is not None:
        path = (root / Path(draft).expanduser()).resolve()
        try:
            path.relative_to(root)
        except ValueError as exc:
            raise MigrationError(
                "ERR_MIGRATION_DRAFT",
                f"Draft must stay inside the workspace: {path}",
            ) from exc
        if path.is_dir() and path == (root / "manuscript").resolve():
            files = manuscript_paths()
            if not files:
                raise MigrationError(
                    "ERR_MIGRATION_DRAFT",
                    f"No Markdown files found under manuscript directory: {path}",
                    "Add at least one .md file under manuscript/.",
                )
            return files
        if not path.is_file():
            raise MigrationError(
                "ERR_MIGRATION_DRAFT",
                f"Markdown draft not found: {path}",
                "Pass --draft with an existing UTF-8 Markdown file.",
            )
        return [path]

    ms_files = manuscript_paths()
    if ms_files:
        return ms_files

    try:
        path = load_outline(root).draft_file
    except PaperFlowError:
        path = root / DEFAULT_DRAFT
    if not path.is_file():
        raise MigrationError(
            "ERR_MIGRATION_DRAFT",
            f"Markdown draft not found: {path}",
            "Pass --draft with an existing UTF-8 Markdown file or populate manuscript/.",
        )
    return [path]


def _resolve_draft(root: Path, draft: str | Path | None) -> Path:
    return _resolve_drafts(root, draft)[0]


def _document_class(template_text: str) -> str:
    match = _DOCUMENT_CLASS.search(template_text)
    if match is None:
        raise MigrationError(
            "ERR_MIGRATION_TEMPLATE",
            "Template has no \\documentclass{...} line.",
            "Use a standalone Pandoc LaTeX template with a journal class.",
        )
    return match[1].strip()


def _document_class_path(class_name: str) -> Path:
    kpsewhich = shutil.which("kpsewhich")
    if kpsewhich is None:
        raise MigrationError(
            "ERR_MIGRATION_TEX",
            "kpsewhich was not found; a TeX distribution is required.",
            "Install MiKTeX or TeX Live and restart the terminal.",
        )
    result = _run([kpsewhich, f"{class_name}.cls"], cwd=Path.cwd(), timeout=30)
    path = Path(result.stdout.strip())
    if result.exit_code != 0 or not path.is_file():
        raise MigrationError(
            "ERR_MIGRATION_TEMPLATE",
            f"Document class not found: {class_name}.cls",
            "Install the journal class or pass another template.",
        )
    return path


def _class_version(class_text: str) -> str:
    version = _CLASS_VERSION.search(class_text)
    date = _CLASS_DATE.search(class_text)
    if version is None:
        return "unknown"
    return f"{version[1].strip()} ({date[1].strip() if date else 'unknown'})"


def _ensure_git_repo(root: Path, git: str) -> None:
    inside = _run([git, "rev-parse", "--show-toplevel"], cwd=root, timeout=30)
    if inside.exit_code == 0 and Path(inside.stdout.strip()).resolve() != root:
        raise MigrationError(
            "ERR_MIGRATION_GIT",
            "The paper workspace must be the root of its own Git repository.",
            "Use the Git repository root or a separate paper directory.",
        )
    if inside.exit_code != 0:
        created = _run([git, "init", "-b", "main"], cwd=root, timeout=30)
        if created.exit_code != 0:
            raise MigrationError(
                "ERR_MIGRATION_GIT",
                f"Could not initialize Git: {created.stderr.strip()}",
            )
    _ensure_exclude(root, ".paperflow/")
    head = _run([git, "rev-parse", "--verify", "HEAD"], cwd=root, timeout=30)
    if head.exit_code != 0:
        added = _run([git, "add", "-A", "--", "."], cwd=root, timeout=120)
        if added.exit_code != 0:
            raise MigrationError(
                "ERR_MIGRATION_GIT",
                f"Could not stage the initial workspace snapshot: {added.stderr.strip()}",
            )
        committed = _run(
            [
                git,
                "-c",
                "user.name=PaperFlow",
                "-c",
                "user.email=paperflow@localhost",
                "-c",
                "commit.gpgsign=false",
                "commit",
                "-m",
                "PaperFlow workspace snapshot",
            ],
            cwd=root,
            timeout=120,
        )
        if committed.exit_code != 0:
            raise MigrationError(
                "ERR_MIGRATION_GIT",
                f"Could not create the initial Git commit: {committed.stderr.strip()}",
            )
    status = _run([git, "status", "--porcelain", "--untracked-files=no"], cwd=root, timeout=30)
    if status.stdout.strip():
        raise MigrationError(
            "ERR_MIGRATION_DIRTY",
            "The tracker has uncommitted tracked changes; migration will not commit them.",
            "Commit or stash the paper changes, then retry.",
        )


def _switch_branch(root: Path, branch: str, git: str, *, force: bool) -> None:
    current = _run([git, "branch", "--show-current"], cwd=root, timeout=30).stdout.strip()
    exists = _run([git, "show-ref", "--verify", f"refs/heads/{branch}"], cwd=root, timeout=30)
    if current == branch:
        return
    if exists.exit_code == 0:
        if not force:
            raise MigrationError(
                "ERR_MIGRATION_BRANCH_EXISTS",
                f"Submission branch already exists: {branch}",
                "Choose another branch or pass --force to reuse it.",
            )
        switched = _run([git, "switch", branch], cwd=root, timeout=60)
    else:
        switched = _run([git, "switch", "-c", branch], cwd=root, timeout=60)
    if switched.exit_code != 0:
        raise MigrationError(
            "ERR_MIGRATION_GIT",
            f"Could not switch to branch {branch}: {switched.stderr.strip()}",
        )


def _relative_submission(
    root: Path,
    branch: str,
    submission_dir: str | Path | None,
) -> str:
    base = root / DEFAULT_SUBMISSION_ROOT
    output = submission_dir or base / branch.replace("/", "-")
    path = (root / Path(output).expanduser()).resolve()
    if path == base or not path.is_relative_to(base):
        raise MigrationError(
            "ERR_MIGRATION_OUTPUT",
            f"Submission must be a new directory under {base}: {path}",
        )
    return _relative(root, path)


def _check_new_destination(path: Path) -> None:
    if path.exists():
        raise MigrationError(
            "ERR_MIGRATION_OUTPUT_EXISTS",
            f"Submission directory already exists: {path}",
            "Choose a new --branch or --submission-dir to preserve the existing output.",
        )


def _copy_bibliography(root: Path, destination: Path) -> None:
    source = root / "refs" / "references.bib"
    if source.is_file():
        shutil.copyfile(source, destination / "references.bib")
    else:
        (destination / "references.bib").write_text("", encoding="utf-8", newline="\n")


def _copy_assets(root: Path, destination: Path) -> dict[str, str]:
    converted_rel_map: dict[str, str] = {}
    for name in ("figures", "assets"):
        source = root / name
        if source.is_dir():
            dest_dir = destination / name
            shutil.copytree(source, dest_dir, dirs_exist_ok=True)
            for svg_file in sorted(dest_dir.rglob("*.svg")):
                if not svg_file.is_file():
                    continue
                pdf_file = svg_file.with_suffix(".pdf")
                collision = 0
                while pdf_file.exists():
                    collision += 1
                    pdf_file = svg_file.with_name(f"{svg_file.name}-{collision}.pdf")
                try:
                    import pymupdf

                    mupdf_mod: Any = pymupdf
                    doc = mupdf_mod.open(str(svg_file))
                    try:
                        pdf_bytes = doc.convert_to_pdf()
                        pdf_file.write_bytes(pdf_bytes)
                    finally:
                        doc.close()
                    orig_rel = svg_file.relative_to(destination).as_posix()
                    pdf_rel = pdf_file.relative_to(destination).as_posix()
                    converted_rel_map[orig_rel] = pdf_rel
                except Exception:
                    continue
    return converted_rel_map


def _escape_latex_text(text: str) -> str:
    replacements = {
        "\\": r"\textbackslash{}",
        "&": r"\&",
        "%": r"\%",
        "$": r"\$",
        "#": r"\#",
        "_": r"\_",
        "{": r"\{",
        "}": r"\}",
        "^": r"\textasciicircum{}",
        "~": r"\textasciitilde{}",
    }
    return "".join(replacements.get(char, char) for char in text)


def _prepare_pandoc_source_markdown(
    markdown_text: str,
    *,
    registered_by_key: dict[str, FigureRecord],
    converted_rel_map: dict[str, str],
) -> _PandocSource:
    """Resolve ``[Fig:fig:<slug>]`` and SVG/relative assets before Pandoc -> LaTeX."""

    normalized = normalize_lf(markdown_text)

    masked = mask_markdown_examples(normalized)
    figure_mentions = list(_FIG_TOKEN_RE.finditer(masked))
    referenced = {match[1] for match in figure_mentions}
    gallery = [record for key, record in registered_by_key.items() if key in referenced]
    gallery_paths = {record.file_path for record in gallery if record.display_number is not None}
    duplicate_image_offsets: set[int] = set()
    image_edits: list[tuple[int, int, str]] = []

    for match in _MARKDOWN_IMAGE_TARGET.finditer(normalized):
        if masked[match.start()] != "!":
            continue
        alt, spec = match.groups()
        target, *title_parts = spec.split(maxsplit=1)
        target = target.removeprefix("../")
        local_target = target.removeprefix("./")
        line_start = normalized.rfind("\n", 0, match.start()) + 1
        before_image = normalized[line_start:match.start()]
        after_image = normalized[match.end():].partition("\n")[0]
        if local_target in gallery_paths and not (before_image.strip() or after_image.strip()):
            # The gallery supplies the caption and number for a plain standalone duplicate.
            replacement = ""
            duplicate_image_offsets.add(match.start())
        else:
            mapped = converted_rel_map.get(local_target, target)
            title = f" {title_parts[0]}" if title_parts else ""
            replacement = f"![{alt}]({mapped}{title})"
        image_edits.append((match.start(), match.end(), replacement))

    edits = image_edits.copy()
    for match in figure_mentions:
        key = match[1]
        if key in registered_by_key and not any(
            start <= match.start() < end for start, end, _ in image_edits
        ):
            edits.append((match.start(), match.end(), f"`Fig.~\\ref{{{key}}}`{{=latex}}"))
    for start, end, replacement in sorted(edits, reverse=True):
        normalized = normalized[:start] + replacement + normalized[end:]

    figures: list[str] = []
    gallery_number_max = 0
    for rec in gallery:
        if rec.display_number is None:
            continue
        gallery_number_max = max(gallery_number_max, rec.display_number)
        img_path = converted_rel_map.get(rec.file_path, rec.file_path)
        cap = _escape_latex_text(rec.caption.strip() or rec.fig_key)
        figures.append(
            "\\begin{figure}[htbp]\n"
            "  \\centering\n"
            f"  \\includegraphics[width=0.9\\linewidth]{{{img_path}}}\n"
            f"  \\setcounter{{figure}}{{{rec.display_number - 1}}}\n"
            f"  \\caption{{{cap}}}\n"
            f"  \\label{{{rec.fig_key}}}\n"
            "\\end{figure}"
        )
    result = "\n\n".join([normalized.rstrip("\n"), *figures]) + "\n" if figures else normalized
    return _PandocSource(result, duplicate_image_offsets, gallery_number_max)


def _analyze_text(
    text: str,
    *,
    markdown: bool,
    registered_figure_keys: set[str] | None = None,
    duplicate_image_offsets: set[int] | None = None,
) -> tuple[MigrationCounts, dict[str, list[int]]]:
    if markdown:
        text = mask_markdown_examples(text, preserve_raw_latex=True)
    else:
        text = mask_latex_examples(text)
    reg_keys = registered_figure_keys or set()
    labels_set = {label.strip() for label in _LABEL.findall(text)}
    references = [
        (key.strip(), text.count("\n", 0, match.start()) + 1)
        for match in _REFERENCE.finditer(text)
        for key in match[1].split(",")
        if key.strip()
    ]
    citations = citation_occurrences(text, latex=not markdown)
    patterns = {
        "formula": [_FORMULA_ENV, _BRACKET_MATH],
        "table": [_TABLE_ENV],
    }
    if markdown:
        patterns["formula"].append(_DOLLAR_MATH)
        patterns["table"].append(_MARKDOWN_TABLE)
    lines = {
        kind: sorted(
            text.count("\n", 0, match.start()) + 1
            for pattern in group
            for match in pattern.finditer(text)
        )
        for kind, group in patterns.items()
    }
    figure_offsets: list[int] = []
    for match in _LATEX_FIGURE_OR_IMAGE.finditer(text):
        if match["body"] is not None:
            images = [
                match.start("body") + image.start()
                for image in _LATEX_IMAGE.finditer(match["body"])
            ]
            figure_offsets.extend(images or [match.start()])
        else:
            figure_offsets.append(match.start())
    if markdown:
        excluded = duplicate_image_offsets or set()
        figure_offsets.extend(
            match.start() for match in _MARKDOWN_IMAGE.finditer(text)
            if match.start() not in excluded
        )
    lines["figure"] = sorted(text.count("\n", 0, offset) + 1 for offset in figure_offsets)
    for match in _LABEL.finditer(text):
        key = match[1].strip()
        lines.setdefault(f"label:{key}", []).append(text.count("\n", 0, match.start()) + 1)

    if markdown:
        seen_fig_keys: set[str] = set()
        for match in _FIG_TOKEN_RE.finditer(text):
            key = match.group(1)
            line_no = text.count("\n", 0, match.start()) + 1
            references.append((key, line_no))
            if key in reg_keys and key not in seen_fig_keys:
                seen_fig_keys.add(key)
                lines["figure"].append(line_no)
                if key not in labels_set:
                    labels_set.add(key)
                    lines.setdefault(f"label:{key}", []).append(line_no)
        lines["figure"].sort()

    for kind, matches in (("citation", citations), ("cross-reference", references)):
        lines[kind] = sorted(line for _, line in matches)
        for key, line in matches:
            lines.setdefault(f"{kind}:{key}", []).append(line)
    labels = sorted(labels_set)
    return MigrationCounts(
        formulas=len(lines["formula"]),
        figures=len(lines["figure"]),
        tables=len(lines["table"]),
        citations=len(citations),
        cross_references=len(references),
        labels=labels,
        citation_keys=sorted({key for key, _ in citations}),
        reference_keys=sorted({key for key, _ in references}),
    ), lines


def _compare_counts(
    source: MigrationCounts,
    latex: MigrationCounts,
    source_lines: dict[str, list[int]],
    latex_lines: dict[str, list[int]],
) -> list[MigrationDifference]:
    differences: list[MigrationDifference] = []
    keys = {"formula", "figure", "table", "citation", "cross-reference"}
    for group in ("citation", "cross-reference"):
        keys.update(key for key in source_lines.keys() | latex_lines.keys()
                    if key.startswith(f"{group}:"))
    for item in sorted(keys):
        original = source_lines.get(item, [])
        converted = latex_lines.get(item, [])
        if len(original) != len(converted):
            label, _, key = item.partition(":")
            differences.append(
                MigrationDifference(
                    kind="count_mismatch",
                    container=label,
                    key=key,
                    message=f"{item} count changed from {len(original)} to {len(converted)}",
                    source_count=len(original),
                    latex_count=len(converted),
                    source_lines=original,
                    latex_lines=converted,
                )
            )
    latex_labels = set(latex.labels)
    for label in sorted(set(source.labels) - latex_labels):
        differences.append(
            MigrationDifference(
                kind="missing_label",
                container="label",
                key=label,
                message=f"Label {label!r} disappeared during migration",
                source_lines=source_lines[f"label:{label}"],
            )
        )
    for key in sorted(set(source.citation_keys) - set(latex.citation_keys)):
        differences.append(
            MigrationDifference(
                kind="missing_citation",
                container="citation",
                key=key,
                message=f"Citation {key!r} disappeared during migration",
                source_lines=source_lines[f"citation:{key}"],
            )
        )
    for key in sorted(set(latex.citation_keys) - set(source.citation_keys)):
        differences.append(
            MigrationDifference(
                kind="extra_citation",
                container="citation",
                key=key,
                message=f"Unexpected citation {key!r} appeared during migration",
                latex_lines=latex_lines[f"citation:{key}"],
            )
        )
    for key in sorted(set(source.reference_keys) - set(latex.reference_keys)):
        differences.append(
            MigrationDifference(
                kind="missing_reference",
                container="cross_reference",
                key=key,
                message=f"Reference {key!r} disappeared during migration",
                source_lines=source_lines[f"cross-reference:{key}"],
            )
        )
    for key in sorted(set(latex.reference_keys) - set(source.reference_keys)):
        differences.append(
            MigrationDifference(
                kind="extra_reference",
                container="cross_reference",
                key=key,
                message=f"Unexpected reference {key!r} appeared during migration",
                latex_lines=latex_lines[f"cross-reference:{key}"],
            )
        )
    return differences


def _compile_latex(
    root: Path,
    destination: Path,
    main_tex: Path,
    latexmk: str,
    *,
    migration_id: uuid.UUID,
    latex_text: str,
) -> MigrationCompile:
    build_dir = root / ".paperflow" / "cache" / "migrate" / str(migration_id) / "build"
    build_dir.mkdir(parents=True, exist_ok=True)
    command = [
        latexmk,
        "-pdf",
        "-interaction=nonstopmode",
        "-file-line-error",
        "-synctex=1",
        f"-outdir={build_dir}",
        str(main_tex),
    ]
    run = _run(command, cwd=destination, timeout=LATEX_TIMEOUT_SECONDS)
    log_candidates = [build_dir / "main.log", destination / "main.log"]
    log_text = ""
    for candidate in log_candidates:
        if candidate.is_file():
            log_text = candidate.read_text(encoding="utf-8", errors="replace")
            break
    blg_candidates = [build_dir / "main.blg", destination / "main.blg"]
    blg_text = ""
    for candidate in blg_candidates:
        if candidate.is_file():
            blg_text = candidate.read_text(encoding="utf-8", errors="replace")
            break
    log_path = destination / "migration_compile.log"
    log_path.write_text(log_text, encoding="utf-8", newline="\n")
    pdf_source = build_dir / "main.pdf"
    pdf_path = destination / "main.pdf"
    if pdf_source.is_file():
        shutil.copyfile(pdf_source, pdf_path)
    undefined_references = _undefined_references(log_text, latex_text)
    undefined_citations = _undefined_citations(log_text, blg_text, latex_text)
    errors = _compile_errors(log_text)
    if not log_text.strip():
        errors.append(MigrationLogIssue(
            kind="missing_log",
            file="main.tex",
            message="The final LaTeX log is missing or empty.",
        ))
    if run.exit_code != 0 and not errors:
        errors.append(
            MigrationLogIssue(
                kind="latex_error",
                message=f"latexmk exited with code {run.exit_code}",
                file="main.tex",
            )
        )
    if not pdf_path.is_file() and run.exit_code == 0:
        errors.append(
            MigrationLogIssue(
                kind="missing_pdf",
                message="latexmk exited 0 but no main.pdf was produced",
                file="main.tex",
            )
        )
    warnings = [
        line.strip()
        for line in log_text.splitlines()
        if line.startswith("LaTeX Warning:") and "undefined" not in line.lower()
    ][:50]
    ok = (
        run.exit_code == 0
        and pdf_path.is_file()
        and not undefined_references
        and not undefined_citations
        and not errors
    )
    return MigrationCompile(
        ok=ok,
        command=command,
        exit_code=run.exit_code,
        log_path=_relative(root, log_path),
        log_sha256=_sha256_text(log_text),
        pdf_path=_relative(root, pdf_path) if pdf_path.is_file() else None,
        pdf_sha256=_sha256_file(pdf_path) if pdf_path.is_file() else None,
        undefined_references=undefined_references,
        undefined_citations=undefined_citations,
        errors=errors,
        warnings=warnings,
    )


def _undefined_references(log_text: str, latex_text: str) -> list[MigrationLogIssue]:
    issues: list[MigrationLogIssue] = []
    seen: set[tuple[str, int | None]] = set()
    for match in _UNDEFINED_REFERENCE.finditer(log_text):
        key = "".join(match[1].split())
        line = int(match[2]) if match[2] else _line_for_reference(latex_text, key)
        marker = (key, line)
        if marker in seen:
            continue
        seen.add(marker)
        issues.append(
            MigrationLogIssue(
                kind="undefined_reference",
                key=key,
                file="main.tex",
                line=line,
                message=f"Reference {key!r} is undefined",
            )
        )
    if not issues and re.search(
        r"There\s+were\s+undefined\s+references", log_text, re.IGNORECASE
    ):
        issues.append(MigrationLogIssue(
            kind="undefined_reference",
            file="main.tex",
            message="The final LaTeX log reports undefined references without a location.",
        ))
    return issues


def _undefined_citations(
    log_text: str,
    blg_text: str,
    latex_text: str,
) -> list[MigrationLogIssue]:
    issues: list[MigrationLogIssue] = []
    seen: set[tuple[str, int | None]] = set()
    for match in _UNDEFINED_CITATION.finditer(log_text):
        key = "".join(match[1].split())
        line = int(match[2]) if match[2] else _line_for_citation(latex_text, key)
        marker = (key, line)
        if marker in seen:
            continue
        seen.add(marker)
        issues.append(
            MigrationLogIssue(
                kind="undefined_citation",
                key=key,
                file="main.tex",
                line=line,
                message=f"Citation {key!r} is undefined",
            )
        )
    for match in _BIBTEX_MISSING.finditer(blg_text):
        key = match[1]
        line = _line_for_citation(latex_text, key)
        marker = (key, line)
        if marker in seen:
            continue
        seen.add(marker)
        issues.append(
            MigrationLogIssue(
                kind="undefined_citation",
                key=key,
                file="main.tex",
                line=line,
                message=f"BibTeX has no database entry for {key!r}",
            )
        )
    if not issues and re.search(
        r"There\s+were\s+undefined\s+citations", log_text, re.IGNORECASE
    ):
        issues.append(MigrationLogIssue(
            kind="undefined_citation",
            file="main.tex",
            message="The final LaTeX log reports undefined citations without a location.",
        ))
    return issues


def _compile_errors(log_text: str) -> list[MigrationLogIssue]:
    issues: list[MigrationLogIssue] = []
    seen: set[tuple[str, int | None, str]] = set()
    for match in _FILE_LINE_ERROR.finditer(log_text):
        file, line, message = match[1], int(match[2]), match[3].strip()
        marker = (file, line, message)
        if marker in seen:
            continue
        seen.add(marker)
        issues.append(
            MigrationLogIssue(
                kind="latex_error",
                file=file,
                line=line,
                message=message,
            )
        )
    for match in _BANG_ERROR.finditer(log_text):
        message = match[1].strip()
        bang_marker = ("main.tex", None, message)
        if bang_marker in seen:
            continue
        seen.add(bang_marker)
        issues.append(
            MigrationLogIssue(
                kind="latex_error",
                file="main.tex",
                message=message,
            )
        )
    return issues


def _line_for_reference(latex_text: str, key: str) -> int | None:
    pattern = re.compile(
        rf"\\(?:ref|eqref|pageref|autoref|cref|Cref)\{{[^}}]*{re.escape(key)}[^}}]*\}}"
    )
    return _line_of(latex_text, pattern)


def _line_for_citation(latex_text: str, key: str) -> int | None:
    pattern = re.compile(
        rf"\\(?:cite|citep|citet|citealp|citealt)\*?(?:\[[^\]]*\]\s*)*\{{[^}}]*"
        rf"{re.escape(key)}[^}}]*\}}"
    )
    return _line_of(latex_text, pattern)


def _line_of(text: str, pattern: re.Pattern[str]) -> int | None:
    match = pattern.search(text)
    if match is None:
        return None
    return text.count("\n", 0, match.start()) + 1


def _commit_submission(
    root: Path,
    git: str,
    relative_submission: str,
    branch: str,
    class_name: str,
) -> str:
    added = _run([git, "add", "--", relative_submission], cwd=root, timeout=60)
    if added.exit_code != 0:
        raise MigrationError(
            "ERR_MIGRATION_GIT",
            f"Could not stage the submission: {added.stderr.strip()}",
        )
    committed = _run(
        [
            git,
            "-c",
            "user.name=PaperFlow",
            "-c",
            "user.email=paperflow@localhost",
            "-c",
            "commit.gpgsign=false",
            "commit",
            "--only",
            "-m",
            f"Migrate {branch} to {class_name}",
            "--",
            relative_submission,
        ],
        cwd=root,
        timeout=120,
    )
    if committed.exit_code != 0:
        raise MigrationError(
            "ERR_MIGRATION_GIT",
            f"Could not create the handoff commit: {committed.stderr.strip()}",
        )
    revision = _run([git, "rev-parse", "HEAD"], cwd=root, timeout=30)
    commit = revision.stdout.strip()
    if re.fullmatch(r"[0-9a-f]{40}", commit) is None:
        raise MigrationError(
            "ERR_MIGRATION_GIT",
            f"Git returned an invalid commit id: {commit!r}",
        )
    return commit


def _ensure_exclude(root: Path, entry: str) -> None:
    exclude = root / ".git" / "info" / "exclude"
    exclude.parent.mkdir(parents=True, exist_ok=True)
    existing = exclude.read_text(encoding="utf-8") if exclude.is_file() else ""
    lines = {line.strip() for line in existing.splitlines()}
    if entry not in lines:
        with exclude.open("a", encoding="utf-8", newline="\n") as handle:
            if existing and not existing.endswith("\n"):
                handle.write("\n")
            handle.write(entry + "\n")


def _validate_branch(branch: str) -> None:
    if (
        not branch.strip()
        or _BRANCH.fullmatch(branch) is None
        or ".." in branch
        or branch.endswith("/")
        or branch.endswith(".")
    ):
        raise MigrationError(
            "ERR_MIGRATION_BRANCH",
            f"Invalid submission branch name: {branch!r}",
            "Use letters, digits, dots, underscores, slashes or dashes.",
        )


def _tool(name: str, code: str) -> str:
    found = shutil.which(name)
    if found is None:
        raise MigrationError(
            code,
            f"Required external tool not found: {name}",
            f"Install {name} and restart the terminal.",
        )
    return found


def _run(
    command: list[str],
    *,
    cwd: Path,
    timeout: int,
) -> _RunResult:
    try:
        completed = subprocess.run(
            command,
            shell=False,
            cwd=str(cwd),
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout,
        )
    except FileNotFoundError as exc:
        raise MigrationError(
            "ERR_MIGRATION_TOOL",
            f"Could not start {command[0]}: {exc}",
        ) from exc
    except subprocess.TimeoutExpired as exc:
        raise MigrationError(
            "ERR_MIGRATION_TIMEOUT",
            f"Command timed out after {timeout} seconds: {' '.join(command[:2])}",
            "Shorten the paper or retry with a working toolchain.",
        ) from exc
    except OSError as exc:
        raise MigrationError(
            "ERR_MIGRATION_TOOL",
            f"Could not run {command[0]}: {exc}",
        ) from exc
    return _RunResult(
        exit_code=completed.returncode,
        stdout=completed.stdout or "",
        stderr=completed.stderr or "",
    )


@dataclass(frozen=True)
class _RunResult:
    exit_code: int
    stdout: str
    stderr: str


def _write_report(path: Path, report: MigrationReport) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(f".{path.name}.{uuid.uuid4().hex}.tmp")
    try:
        temporary.write_text(
            json.dumps(report.model_dump(mode="json"), ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8",
            newline="\n",
        )
        temporary.replace(path)
    except OSError as exc:
        temporary.unlink(missing_ok=True)
        raise MigrationError(
            "ERR_MIGRATION_REPORT",
            f"Could not write migration report {path}: {exc}",
        ) from exc


def _read_text(path: Path) -> str:
    try:
        return path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as exc:
        raise MigrationError(
            "ERR_MIGRATION_READ",
            f"Could not read {path}: {exc}",
        ) from exc


def _sha256_file(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _sha256_text(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _first_line(text: str) -> str:
    lines = [line.strip() for line in text.splitlines() if line.strip()]
    return lines[0] if lines else ""


def _relative(root: Path, path: Path) -> str:
    try:
        return path.relative_to(root).as_posix()
    except ValueError:
        return str(path)


__all__ = [
    "DEFAULT_DRAFT",
    "MigrationError",
    "MigrationRun",
    "run_migration",
]
