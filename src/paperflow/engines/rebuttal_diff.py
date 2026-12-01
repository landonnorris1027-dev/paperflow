"""R2 builds from immutable Git objects and publishes isolated rebuttal runs."""

from __future__ import annotations

import gzip
import hashlib
import re
import shutil
import subprocess
import tempfile
from datetime import UTC, datetime
from pathlib import Path
from uuid import UUID, uuid4

import pymupdf
from pydantic import ValidationError

from paperflow.core.db import resolve_workspace
from paperflow.core.models import (
    MigrationCompile,
    MigrationLogIssue,
    MigrationReport,
    RebuttalDiffArtifact,
    RebuttalDiffCommand,
    RebuttalDiffFailure,
    RebuttalDiffReport,
    RebuttalDiffTool,
    RebuttalVersionPreview,
)
from paperflow.engines import migrator, rebuttal

_GIT_TIMEOUT = 60
_TOOL_TIMEOUT = 30
_IMAGE_SUFFIXES = {".pdf", ".png", ".jpg", ".jpeg", ".eps", ".svg", ".tiff", ".webp"}
_TOOL_FLAGS = {
    "git": "--version",
    "latexmk": "-v",
    "pdflatex": "--version",
    "latexpand": "--version",
    "latexdiff": "--version",
}
_OUTPUTS = {
    "original_pdf": "original.pdf",
    "revised_pdf": "revised.pdf",
    "changes_tex": "changes.tex",
    "changes_pdf": "changes.pdf",
    "revised_synctex": "revised.synctex.gz",
    "revised_recorder": "revised.fls",
}
_RUN_REPORT = "report.json"
_REVISED_TREE = "revised-source"


def _error(code: str, message: str) -> rebuttal.RebuttalError:
    return rebuttal.RebuttalError("ERR_REBUTTAL_DIFF_" + code, message)


def _relative(path: str) -> Path:
    # Git paths already use slashes. Reject names with unsafe Windows aliases
    # before creating a directory or opening an output file.
    components = path.split("/")
    if any(
        not part
        or part in {".", ".."}
        or part.endswith((" ", "."))
        or re.search(r'[\\:<>"|?*\x00-\x1f]', part)
        or part.casefold() == ".git"
        or re.fullmatch(
            r"(con|prn|aux|nul|com[1-9¹²³]|lpt[1-9¹²³])", part.split(".")[0].rstrip(), re.IGNORECASE
        )
        for part in components
    ):
        raise _error("PATH", f"Unsafe relative path: {path!r}")
    return Path(*components)


def _within(root: Path, path: Path) -> Path:
    if not path.resolve().is_relative_to(root.resolve()):
        raise _error("PATH", f"Path leaves its workspace: {path}")
    return path


def _fingerprint(path: Path) -> str:
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def _write_report(path: Path, report: RebuttalDiffReport) -> None:
    temporary = path.with_name(f".{uuid4().hex}.tmp")
    try:
        temporary.write_text(report.model_dump_json(indent=2) + "\n", encoding="utf-8")
        temporary.replace(path)
    finally:
        temporary.unlink(missing_ok=True)


def _read_report(path: Path) -> RebuttalDiffReport:
    try:
        return RebuttalDiffReport.model_validate_json(path.read_bytes())
    except (OSError, ValidationError) as exc:
        raise _error("RECORD", f"Invalid run report at {path}: {exc}") from exc


def _run_roots(root: Path) -> tuple[Path, Path]:
    return (
        _within(root, root / "rebuttal" / "runs"),
        _within(root, root / ".paperflow" / "rebuttal_runs"),
    )


def _check_published(run_dir: Path, report: RebuttalDiffReport) -> None:
    if report.status == "failed":
        return
    try:
        for key, artifact in report.artifacts.items():
            path = _within(run_dir, run_dir / _relative(artifact.path))
            if artifact.path != _OUTPUTS[key] or path.stat().st_size != artifact.size:
                raise _error("RECORD", f"Unexpected artifact path or size: {artifact.path}")
            if _fingerprint(path) != artifact.sha256:
                raise _error("RECORD", f"Artifact fingerprint differs: {artifact.path}")
        if report.revised_tree != _REVISED_TREE:
            raise _error("RECORD", "Unexpected revised source tree.")
        snapshot = _within(run_dir, run_dir / _REVISED_TREE)
        for name, expected in report.revised_files.items():
            if _fingerprint(_within(snapshot, snapshot / _relative(name))) != expected:
                raise _error("RECORD", f"Revised source fingerprint differs: {name}")
        if any(target not in report.revised_files for target in report.synctex_inputs.values()):
            raise _error("RECORD", "SyncTeX inputs do not match the published source tree.")
    except OSError as exc:
        raise _error("RECORD", f"Published run is incomplete: {exc}") from exc


class _Build:
    def __init__(self, root: Path, stage_dir: Path) -> None:
        self.root = root
        self.directory = stage_dir
        self.logs = stage_dir / "logs"
        self.logs.mkdir()
        self.scratch = stage_dir / ".work"
        self.scratch.mkdir()
        self.stage = "migration"
        self.tools: dict[str, RebuttalDiffTool] = {}
        self.commands: list[RebuttalDiffCommand] = []
        self.compiles: dict[str, MigrationCompile] = {}
        self.dirty_paths: list[str] = []
        self.warnings: list[str] = []
        self.changed_images: list[str] = []
        self.original_only_files: list[str] = []
        self.base_commit: str | None = None
        self.revised_commit: str | None = None
        self.migration: MigrationReport | None = None
        self.main_file: str | None = None
        self.artifacts: dict[str, RebuttalDiffArtifact] = {}
        self.revised_files: dict[str, str] = {}
        self.synctex_inputs: dict[str, str] = {}

    def run(
        self, argv: list[str], cwd: Path, timeout: int, *, stdout: Path | None = None
    ) -> subprocess.CompletedProcess[bytes]:
        slug = f"{len(self.commands) + 1:03d}-{self.stage}"
        out_log = self.logs / f"{slug}.stdout"
        err_log = self.logs / f"{slug}.stderr"
        exit_code = None
        out_data = b""
        err_data = b""
        try:
            if stdout is None:
                result = subprocess.run(
                    argv,
                    cwd=cwd,
                    timeout=timeout,
                    stdin=subprocess.DEVNULL,
                    capture_output=True,
                    shell=False,
                )
                out_data = result.stdout
            else:
                with stdout.open("xb") as stream:
                    result = subprocess.run(
                        argv,
                        cwd=cwd,
                        timeout=timeout,
                        stdin=subprocess.DEVNULL,
                        stdout=stream,
                        stderr=subprocess.PIPE,
                        shell=False,
                    )
                out_data = f"Git blob written to {stdout}\n".encode()
            exit_code, err_data = result.returncode, result.stderr
            return result
        except subprocess.TimeoutExpired as exc:
            out_data = exc.stdout or b""
            err_data = (exc.stderr or b"") + str(exc).encode()
            raise _error("TIMEOUT", f"{Path(argv[0]).name} exceeded {timeout} seconds.") from exc
        except OSError as exc:
            err_data = str(exc).encode()
            raise _error("TOOL", f"Could not run {Path(argv[0]).name}: {exc}") from exc
        finally:
            out_log.write_bytes(out_data)
            err_log.write_bytes(err_data)
            self.commands.append(
                RebuttalDiffCommand(
                    stage=self.stage,
                    argv=argv,
                    cwd=str(cwd),
                    timeout_seconds=timeout,
                    exit_code=exit_code,
                    stdout_path=out_log.relative_to(self.directory).as_posix(),
                    stderr_path=err_log.relative_to(self.directory).as_posix(),
                )
            )

    def tool(self, name: str) -> str:
        try:
            executable = migrator._tool(name, "ERR_REBUTTAL_DIFF_TOOL_MISSING")
        except migrator.MigrationError as exc:
            raise rebuttal.RebuttalError(exc.code, exc.message) from exc
        command = [executable, _TOOL_FLAGS[name]]
        result = self.run(command, self.scratch, _TOOL_TIMEOUT)
        if result.returncode:
            raise _error("TOOL", f"Could not probe {name}. See the command logs.")
        output = (result.stdout + b"\n" + result.stderr).decode("utf-8", errors="replace")
        label = "pdftex" if name == "pdflatex" else name
        message = next(
            (
                line.strip()
                for line in output.splitlines()
                if re.search(rf"\b{label}\b.*\d", line, re.IGNORECASE)
            ),
            "",
        )
        if not message:
            raise _error("TOOL", f"{name} did not report a version.")
        self.tools[name] = RebuttalDiffTool(path=executable, version=message)
        return executable

    def git(self, *args: str, stdout: Path | None = None) -> subprocess.CompletedProcess[bytes]:
        return self.run(
            [self.tools["git"].path, "--no-optional-locks", "--no-replace-objects", *args],
            self.root,
            _GIT_TIMEOUT,
            stdout=stdout,
        )

    def resolve_commits(self, base_ref: str, revised_ref: str) -> tuple[str, str]:
        self.stage = "git_refs"
        self.tool("git")
        top = self.git("rev-parse", "--show-toplevel")
        if top.returncode or Path(top.stdout.decode("utf-8").strip()).resolve() != self.root:
            raise _error("GIT_ROOT", "The workspace must be the root of its Git repository.")
        status = self.git(
            "status",
            "--porcelain=v1",
            "-z",
            "--untracked-files=normal",
            "--",
            ".",
            ":(exclude)rebuttal/runs",
            ":(exclude).paperflow/rebuttal_runs",
        )
        if status.returncode:
            raise _error("GIT_STATUS", "Could not read the workspace Git status.")
        self.dirty_paths = _dirty_entries(status.stdout)
        if self.dirty_paths:
            self.warnings.append("Uncommitted changes were excluded from both snapshots.")
        self.base_commit = self.resolve_ref(base_ref)
        self.revised_commit = self.resolve_ref(revised_ref)
        return self.base_commit, self.revised_commit

    def resolve_ref(self, ref: str) -> str:
        if not ref.strip() or "\0" in ref:
            raise _error("REF", f"Invalid commit ref: {ref!r}")
        parsed = self.git("rev-parse", "--verify", "--end-of-options", f"{ref}^{{commit}}")
        sha = parsed.stdout.decode("ascii", errors="replace").strip()
        if parsed.returncode or not re.fullmatch(r"[0-9a-f]{40}", sha):
            raise _error("REF", f"Could not resolve commit ref: {ref!r}")
        return sha

    def markers(self, commits: tuple[str, ...], report: MigrationReport, main: str) -> None:
        handoff = report.handoff_commit
        assert handoff is not None
        for commit in commits:
            if self.git("merge-base", "--is-ancestor", handoff, commit).returncode:
                raise _error("LINEAGE", f"{commit} does not descend from handoff {handoff}.")
        marker = (Path(report.submission_dir) / "SOURCE_OF_TRUTH").as_posix()
        for commit in dict.fromkeys((handoff, *commits)):
            raw = self.git("cat-file", "blob", f"{commit}:{marker}")
            lines = raw.stdout.decode("utf-8").splitlines()
            expected = [
                f"branch={report.branch}",
                f"main={main}",
                f"migration_id={report.migration_id}",
            ]
            if raw.returncode or lines[:1] != ["LaTeX"] or sorted(lines[1:]) != sorted(expected):
                raise _error("MARKER", f"Invalid SOURCE_OF_TRUTH at {commit}:{marker}.")

    def snapshot(self, commit: str, directory: Path) -> dict[str, str]:
        listed = self.git("ls-tree", "-r", "-z", "--full-tree", commit)
        if listed.returncode:
            raise _error("SNAPSHOT", f"Could not list tree {commit}.")
        files: dict[str, str] = {}
        seen: dict[str, str] = {}
        directory.mkdir()
        for entry in listed.stdout.decode("utf-8").split("\0"):
            if not entry:
                continue
            attributes, name = entry.split("\t", 1)
            mode, kind, oid = attributes.split()
            relative = _relative(name)
            if kind != "blob" or mode not in {"100644", "100755"}:
                raise _error("SNAPSHOT", f"Unsupported Git tree entry {mode} {kind}: {name}")
            for path in [relative, *relative.parents]:
                key = path.as_posix()
                if seen.setdefault(key.casefold(), key) != key:
                    raise _error("SNAPSHOT", f"Case-colliding Git tree path: {name}")
            target = directory / relative
            target.parent.mkdir(exist_ok=True, parents=True)
            result = self.git("cat-file", "blob", oid, stdout=target)
            if result.returncode:
                raise _error("SNAPSHOT", f"Could not extract {commit}:{name}.")
            files[name] = _fingerprint(target)
        return files

    def compile(self, name: str, source: Path, out: Path) -> Path:
        self.stage = f"compile-{name}"
        out.mkdir()
        for directory in source.parent.rglob("*"):
            if directory.is_dir():
                (out / directory.relative_to(source.parent)).mkdir(parents=True, exist_ok=True)
        # Pin the intended engine and ignore user/repository latexmkrc files.
        engine = Path(self.tools["pdflatex"].path).as_posix()
        command = [
            self.tools["latexmk"].path,
            "-norc",
            "-pdf",
            "-recorder",
            f'-pdflatex="{engine}" -no-shell-escape %O %S',
            "-interaction=nonstopmode",
            "-halt-on-error",
            "-file-line-error",
            "-synctex=1",
            f"-outdir={out.as_posix()}",
            source.name,
        ]
        process = self.run(command, source.parent, migrator.LATEX_TIMEOUT_SECONDS)
        prefix = out / source.stem
        log_text = _optional_text(prefix.with_suffix(".log"))
        blg_text = _optional_text(prefix.with_suffix(".blg"))
        stdout = process.stdout.decode("utf-8", errors="replace")
        pdf = prefix.with_suffix(".pdf")
        destination = self.logs / f"{name}.latex.log"
        destination.write_text(log_text, encoding="utf-8")
        if blg_text:
            (self.logs / f"{name}.bibtex.log").write_text(blg_text, encoding="utf-8")
        source_text = source.read_text(encoding="utf-8", errors="replace")
        references = migrator._undefined_references(log_text, source_text)
        citations = migrator._undefined_citations(log_text, blg_text, source_text)
        errors = migrator._compile_errors(log_text)
        if not log_text.strip():
            errors.append(MigrationLogIssue(kind="missing_log", message="Missing final LaTeX log."))
        if re.search(r"There were undefined (?:references|citations)", log_text, re.I):
            errors.append(
                MigrationLogIssue(kind="unresolved", message="Final log has unresolved links.")
            )
        if process.returncode and not errors:
            errors.append(
                MigrationLogIssue(
                    kind="latex_error",
                    message=f"latexmk returned {process.returncode}",
                )
            )
        if not process.returncode:
            try:
                _check_pdf(pdf)
            except rebuttal.RebuttalError as exc:
                errors.append(MigrationLogIssue(kind="invalid_pdf", message=str(exc)))
        self.compiles[name] = MigrationCompile(
            ok=not (process.returncode or references or citations or errors),
            command=command,
            exit_code=process.returncode,
            log_path=destination.relative_to(self.directory).as_posix(),
            log_sha256=_fingerprint(destination),
            pdf_path=_OUTPUTS[
                {"original": "original_pdf", "revised": "revised_pdf", "changes": "changes_pdf"}[
                    name
                ]
            ]
            if pdf.is_file()
            else None,
            pdf_sha256=_fingerprint(pdf) if pdf.is_file() else None,
            undefined_references=references,
            undefined_citations=citations,
            errors=errors,
            warnings=[
                line.strip()
                for line in log_text.splitlines()
                if line.startswith("LaTeX Warning:") and "undefined" not in line
            ][:50],
        )
        if not self.compiles[name].ok:
            diagnostics = "\n".join(issue.message for issue in [*errors, *references, *citations])
            missing = _missing_input(log_text + "\n" + stdout)
            if missing:
                raise _error("DEPENDENCY", f"{name} requires missing input {missing!r}.")
            alternate = re.search(
                r"(?:requires|require|use|need).{0,90}(XeLaTeX|LuaLaTeX|XeTeX|LuaTeX)",
                log_text,
                re.I,
            )
            if alternate:
                raise _error("ENGINE", f"{name} requires {alternate[1]}; R2 uses pdfLaTeX.")
            raise _error("COMPILE", f"{name} failed. {diagnostics[:800]}")
        return prefix

    def compare(
        self,
        old: Path,
        new: Path,
        main: Path,
        original_files: dict[str, str],
        revised_files: dict[str, str],
    ) -> Path:
        self.stage = "expand"
        expanded = [self.scratch / label for label in ("original.tex", "revised.tex")]
        for snapshot, target in zip((old, new), expanded, strict=True):
            source = snapshot / main
            result = self.run(
                [self.tools["latexpand"].path, "--fatal", source.name],
                source.parent,
                migrator.LATEX_TIMEOUT_SECONDS,
            )
            if result.returncode or not result.stdout.strip():
                missing = _missing_input(result.stderr.decode("utf-8", errors="replace"))
                if missing:
                    raise _error("DEPENDENCY", f"latexpand could not locate {missing!r}.")
                raise _error("EXPAND", f"latexpand failed for {source}. See its command logs.")
            target.write_bytes(result.stdout)
        self.stage = "diff"
        comparison = self.scratch / "comparison"
        _copy_tracked(new, comparison, revised_files)
        self.original_only_files = sorted(original_files.keys() - revised_files.keys())
        for path in self.original_only_files:
            relative = _relative(path)
            target = comparison / relative
            if target.exists() or any(parent.is_file() for parent in target.parents):
                self.warnings.append(f"Original-only path collides with revised content: {path}")
                continue
            target.parent.mkdir(exist_ok=True, parents=True)
            shutil.copyfile(old / relative, target)
        self.changed_images = sorted(
            path
            for path in original_files.keys() & revised_files.keys()
            if Path(path).suffix.lower() in _IMAGE_SUFFIXES
            and original_files[path] != revised_files[path]
        )
        if self.changed_images:
            self.warnings.append("Changed images use revised bytes in the marked PDF.")
        # Replace the entry point only in the disposable comparison tree.
        target = comparison / main
        result = self.run(
            [self.tools["latexdiff"].path, "--encoding=utf8", *(str(path) for path in expanded)],
            target.parent,
            migrator.LATEX_TIMEOUT_SECONDS,
        )
        if result.returncode or not result.stdout.strip():
            raise _error("DIFF", "latexdiff failed. See the command logs.")
        target.write_bytes(result.stdout)
        return target

    def collect(
        self,
        old: Path,
        new: Path,
        comparison: Path,
        changes_tex: Path,
        revised_root: Path,
        revised_files: dict[str, str],
    ) -> None:
        self.stage = "verify"
        synctex, recorder = new.with_suffix(".synctex.gz"), new.with_suffix(".fls")
        assert self.main_file is not None
        try:
            inputs = _synctex_inputs(synctex, revised_root, _relative(self.main_file).parent)
        except (OSError, ValueError, EOFError) as exc:
            raise _error("SYNCTEX", f"Could not read revised SyncTeX: {exc}") from exc
        self.synctex_inputs = {
            key: value for key, value in inputs.items() if value in revised_files
        }
        if self.main_file not in self.synctex_inputs.values() or not recorder.is_file():
            raise _error("SYNCTEX", "Revised compile did not record its main file and input paths.")
        sources = {
            "original_pdf": old.with_suffix(".pdf"),
            "revised_pdf": new.with_suffix(".pdf"),
            "changes_tex": changes_tex,
            "changes_pdf": comparison.with_suffix(".pdf"),
            "revised_synctex": synctex,
            "revised_recorder": recorder,
        }
        for key, path in sources.items():
            output = self.directory / _OUTPUTS[key]
            shutil.copyfile(path, output)
            self.artifacts[key] = RebuttalDiffArtifact(
                path=output.name,
                sha256=_fingerprint(output),
                size=output.stat().st_size,
            )
        destination = self.directory / _REVISED_TREE
        _copy_tracked(revised_root, destination, revised_files)
        self.revised_files = revised_files
        for name, sha in revised_files.items():
            if _fingerprint(destination / _relative(name)) != sha:
                raise _error("SNAPSHOT", f"Compile modified a tracked revised input: {name}")


def _copy_tracked(source: Path, destination: Path, tracked: dict[str, str]) -> None:
    destination.mkdir()
    for name in tracked:
        relative = _relative(name)
        target = destination / relative
        target.parent.mkdir(exist_ok=True, parents=True)
        shutil.copyfile(source / relative, target)


def _verify_snapshot(directory: Path, tracked: dict[str, str]) -> None:
    for name, fingerprint in tracked.items():
        if _fingerprint(directory / _relative(name)) != fingerprint:
            raise _error("SNAPSHOT", f"Compile modified a tracked source file: {name}")


def _dirty_entries(raw: bytes) -> list[str]:
    entries = iter(raw.decode("utf-8").split("\0"))
    paths = []
    for row in entries:
        if not row:
            continue
        status, path = row[:2], row[3:]
        if "R" in status or "C" in status:
            paths.append(f"{status} {next(entries)} -> {path}")
        else:
            paths.append(f"{status} {path}")
    return paths


def _optional_text(path: Path) -> str:
    return path.read_text(encoding="utf-8", errors="replace") if path.is_file() else ""


def _missing_input(log: str) -> str | None:
    match = re.search(
        r"(?:File\s+[\x60'\"]([^'\"]+)['\"]\s+not found"
        r"|I can't find file [\x60'\"]([^'\"]+)['\"]"
        r"|(?:Cannot find|Couldn't open|Cannot open) (?:file |database file )?([^\r\n]+))",
        log,
        re.IGNORECASE,
    )
    return next((value for value in match.groups() if value), None) if match else None


def _check_pdf(path: Path) -> None:
    try:
        with pymupdf.open(path) as pdf:  # type: ignore[no-untyped-call]
            if not pdf.is_pdf or not pdf.page_count or pdf.is_encrypted or pdf.is_repaired:
                raise _error("PDF", f"Invalid or unreadable PDF: {path.name}")
            for index in range(pdf.page_count):
                pdf.load_page(index)
    except (RuntimeError, ValueError, OSError) as exc:
        raise _error("PDF", f"Could not read {path.name}: {exc}") from exc


def _synctex_inputs(path: Path, root: Path, main_dir: Path) -> dict[str, str]:
    recorded: dict[str, str] = {}
    with gzip.open(path, mode="rt", encoding="utf-8", errors="replace") as stream:
        if not stream.readline().startswith("SyncTeX Version:"):
            raise ValueError("Missing SyncTeX header")
        for line in stream:
            if not line.startswith("Input:"):
                continue
            raw = line.rstrip("\r\n").split(":", maxsplit=2)[2]
            entered = Path(raw)
            parent = root / main_dir
            absolute = (parent / entered).resolve()
            if absolute.is_relative_to(root) and absolute.is_file():
                recorded[raw] = absolute.relative_to(root).as_posix()
    return recorded


def _migration(root: Path, migration_id: UUID) -> MigrationReport:
    path = _within(root, root / ".paperflow" / "migrations" / f"{migration_id}.json")
    try:
        report = MigrationReport.model_validate_json(path.read_bytes())
    except (OSError, ValidationError) as exc:
        raise _error("MIGRATION", f"Could not read migration {migration_id}: {exc}") from exc
    if (
        report.migration_id != migration_id
        or not report.handoff_commit
        or not report.latex_source_of_truth
        or report.markdown_source_of_truth
        or report.failure_reasons
        or not report.compile.ok
        or not report.papilot.ok
    ):
        raise _error("MIGRATION", f"Migration {migration_id} is not a successful LaTeX handoff.")
    return report


def build_diff(
    workspace: Path,
    round_id: UUID,
    migration_id: UUID,
    base_ref: str,
    revised_ref: str,
) -> RebuttalDiffReport:
    round_id = rebuttal._UUID4.validate_python(round_id)
    migration_id = rebuttal._UUID4.validate_python(migration_id)
    if not base_ref.strip() or not revised_ref.strip():
        raise _error("REF", "Provide both an original and a revised Git ref.")
    root = resolve_workspace(workspace)
    # Check binding before creating run directories in a mistyped workspace.
    with rebuttal._connection(root) as connection:
        if not rebuttal._table_exists(connection, "rebuttal_rounds"):
            raise _error("ROUND", f"Round {round_id} was not found.")
        rebuttal._require_round(connection, round_id)
    runs, records = _run_roots(root)
    runs.mkdir(parents=True, exist_ok=True)
    records.mkdir(parents=True, exist_ok=True)
    run_id = uuid4()
    started = datetime.now(UTC)
    stage_dir = Path(tempfile.mkdtemp(prefix=".build-", dir=runs))
    build = _Build(root, stage_dir)
    failure = None
    try:
        _build_run(build, migration_id, base_ref, revised_ref)
    except (rebuttal.RebuttalError, OSError, ValueError) as exc:
        code = exc.code if isinstance(exc, rebuttal.RebuttalError) else "ERR_REBUTTAL_DIFF_BUILD"
        failure = RebuttalDiffFailure(stage=build.stage, code=code, message=str(exc))
    shutil.rmtree(_within(stage_dir, build.scratch))
    if failure is not None:
        for path in _OUTPUTS.values():
            (stage_dir / path).unlink(missing_ok=True)
        source = stage_dir / _REVISED_TREE
        if source.exists():
            shutil.rmtree(_within(stage_dir, source))
    migration = build.migration
    report = RebuttalDiffReport(
        run_id=run_id,
        round_id=round_id,
        migration_id=migration_id,
        base_ref=base_ref,
        revised_ref=revised_ref,
        base_commit=build.base_commit,
        revised_commit=build.revised_commit,
        handoff_commit=migration.handoff_commit if migration else None,
        submission_dir=migration.submission_dir if migration else None,
        main_file=build.main_file,
        started_at=started,
        finished_at=datetime.now(UTC),
        status="failed" if failure else "succeeded",
        failure=failure,
        tools=build.tools,
        commands=build.commands,
        compiles={
            key: compile.model_copy(update={"pdf_path": None, "pdf_sha256": None})
            if failure
            else compile
            for key, compile in build.compiles.items()
        },
        dirty_paths=build.dirty_paths,
        warnings=build.warnings,
        changed_images=build.changed_images,
        original_only_files=build.original_only_files,
        artifacts={} if failure else build.artifacts,
        revised_tree=None if failure else _REVISED_TREE,
        revised_files={} if failure else build.revised_files,
        synctex_inputs={} if failure else build.synctex_inputs,
    )
    _write_report(stage_dir / _RUN_REPORT, report)
    stage_dir.rename(runs / str(run_id))
    try:
        _write_report(records / f"{run_id}.json", report)
    except OSError as exc:
        raise _error("REGISTER", f"Run {run_id} was published. Recover it with diff show.") from exc
    return report


def _build_run(build: _Build, migration_id: UUID, base_ref: str, revised_ref: str) -> None:
    migration = _migration(build.root, migration_id)
    build.migration = migration
    main = _relative(migration.submission_dir) / "main.tex"
    build.main_file = main.as_posix()
    commits = build.resolve_commits(base_ref, revised_ref)
    build.stage = "migration_marker"
    build.markers(commits, migration, main.as_posix())
    build.stage = "tools"
    for name in _TOOL_FLAGS:
        if name != "git":
            build.tool(name)
    old, new = build.scratch / "base", build.scratch / "revised"
    build.stage = "snapshot-base"
    old_files = build.snapshot(commits[0], old)
    build.stage = "snapshot-revised"
    new_files = build.snapshot(commits[1], new)
    if main.as_posix() not in old_files or main.as_posix() not in new_files:
        raise _error("DEPENDENCY", f"A committed snapshot is missing {main.as_posix()}.")
    original = build.compile("original", old / main, build.scratch / "old-build")
    revised = build.compile("revised", new / main, build.scratch / "new-build")
    build.stage = "verify-snapshots"
    _verify_snapshot(old, old_files)
    _verify_snapshot(new, new_files)
    changes = build.compare(old, new, main, old_files, new_files)
    diff = build.compile("changes", changes, build.scratch / "diff-build")
    build.collect(original, revised, diff, changes, new, new_files)


def preview_versions(
    root: Path, migration_id: UUID, base_ref: str, revised_ref: str,
) -> RebuttalVersionPreview:
    migration = _migration(root, migration_id)
    if Path(migration.workspace).resolve() != root:
        raise _error("MIGRATION", "The selected migration does not belong to this workspace.")
    main = (_relative(migration.submission_dir) / "main.tex").as_posix()
    with tempfile.TemporaryDirectory(prefix="PaperFlow 版本 ") as directory:
        build = _Build(root, Path(directory))
        base, revised = build.resolve_commits(base_ref, revised_ref)
        build.markers((base, revised), migration, main)
        for commit in (base, revised):
            if build.git("cat-file", "-e", f"{commit}:{main}").returncode != 0:
                raise _error("DEPENDENCY", f"Commit {commit} is missing {main}.")
        return RebuttalVersionPreview(
            migration_id=migration_id, branch=migration.branch, main_file=main,
            base_commit=base, revised_commit=revised, dirty_paths=build.dirty_paths,
        )


def show_diff(workspace: Path, run_id: UUID) -> RebuttalDiffReport:
    run_id = rebuttal._UUID4.validate_python(run_id)
    root = resolve_workspace(workspace)
    runs, records = _run_roots(root)
    run_dir = _within(runs, runs / str(run_id))
    registration = _within(records, records / f"{run_id}.json")
    if not run_dir.is_dir():
        raise _error("NOT_FOUND", f"No published run {run_id}.")
    report = _read_report(_within(run_dir, run_dir / _RUN_REPORT))
    if report.run_id != run_id:
        raise _error("RECORD", f"Published report does not identify run {run_id}.")
    if registration.is_file():
        if _read_report(registration) != report:
            raise _error("RECORD", f"Run registration differs from published report for {run_id}.")
    else:
        _check_published(run_dir, report)
        records.mkdir(parents=True, exist_ok=True)
        _write_report(registration, report)
    return report


def list_diffs(workspace: Path, round_id: UUID | None = None) -> list[RebuttalDiffReport]:
    """List persisted R2 build reports read-only, newest started_at first."""

    if round_id is not None:
        round_id = rebuttal._UUID4.validate_python(round_id)
    root = resolve_workspace(workspace)
    runs, records = _run_roots(root)
    reports_by_id: dict[UUID, RebuttalDiffReport] = {}

    if records.is_dir():
        for path in records.glob("*.json"):
            try:
                run_id = UUID(path.stem)
            except ValueError:
                continue
            try:
                report = _read_report(path)
            except rebuttal.RebuttalError:
                continue
            if report.run_id == run_id and (round_id is None or report.round_id == round_id):
                reports_by_id[report.run_id] = report

    if runs.is_dir():
        for directory in runs.iterdir():
            if not directory.is_dir() or directory.name.startswith("."):
                continue
            try:
                run_id = UUID(directory.name)
            except ValueError:
                continue
            if run_id in reports_by_id:
                continue
            report_path = directory / _RUN_REPORT
            if not report_path.is_file():
                continue
            try:
                report = _read_report(report_path)
            except rebuttal.RebuttalError:
                continue
            if report.run_id == run_id and (round_id is None or report.round_id == round_id):
                reports_by_id[report.run_id] = report

    return sorted(
        reports_by_id.values(),
        key=lambda report: (report.started_at, str(report.run_id)),
        reverse=True,
    )


def read_diff_artifact_path(workspace: Path, run_id: UUID, artifact_key: str) -> Path:
    """Resolve and fingerprint-verify one published artifact path for a succeeded build."""

    if artifact_key not in _OUTPUTS:
        raise _error("ARTIFACT_NOT_FOUND", f"Unknown artifact key: {artifact_key}")
    root = resolve_workspace(workspace)
    report = show_diff(root, run_id)
    if report.status != "succeeded":
        raise _error(
            "ARTIFACT_NOT_FOUND",
            f"Run {run_id} failed and has no published artifacts.",
        )
    artifact = report.artifacts.get(artifact_key)
    if artifact is None:
        raise _error(
            "ARTIFACT_NOT_FOUND",
            f"Run {run_id} does not publish artifact {artifact_key}.",
        )
    runs, _ = _run_roots(root)
    run_dir = _within(runs, runs / str(report.run_id))
    path = _within(run_dir, run_dir / _relative(artifact.path))
    if not path.is_file() or _fingerprint(path) != artifact.sha256:
        raise _error(
            "RECORD",
            f"Published artifact {artifact.path} is missing or modified on disk.",
        )
    return path


def read_diff_log(workspace: Path, run_id: UUID, relative_log_path: str) -> str:
    """Read one compile or command log file inside a run's logs directory."""

    root = resolve_workspace(workspace)
    report = show_diff(root, run_id)
    runs, _ = _run_roots(root)
    run_dir = _within(runs, runs / str(report.run_id))
    logs_dir = _within(run_dir, run_dir / "logs")
    allowed = {
        *(compile.log_path for compile in report.compiles.values()),
        *(cmd.stdout_path for cmd in report.commands),
        *(cmd.stderr_path for cmd in report.commands),
    }
    target = _within(logs_dir, run_dir / _relative(relative_log_path))
    rel = target.relative_to(run_dir).as_posix()
    if rel not in allowed or not target.is_file():
        raise _error(
            "LOG_NOT_FOUND",
            f"Log file {relative_log_path} was not found for run {run_id}.",
        )
    return target.read_text(encoding="utf-8", errors="replace")
