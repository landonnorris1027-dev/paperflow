"""Environment and workspace diagnostics used by ``pf doctor``.

Every check executes the capability it claims to verify:

* FTS5 is exercised with a real trigram query;
* sqlite-vec is loaded, queried with a KNN match, and the extension-loading
  permission is afterwards proven to be revoked;
* ``pandoc``/``git``/``papilot`` are located with ``shutil.which`` and then
  actually started with ``subprocess.run(..., shell=False)``.

This keeps "missing" distinct from "present but broken" and from "actually
runs".
"""

from __future__ import annotations

import os
import shutil
import sqlite3
import subprocess
import sys
from collections.abc import Sequence
from dataclasses import dataclass
from io import BytesIO
from pathlib import Path
from tempfile import gettempdir
from typing import Literal

import sqlite_vec  # type: ignore[import-untyped]

from paperflow.core.db import (
    DEFAULT_EMBEDDING_MODEL,
    REQUIRED_TABLES,
    SCHEMA_VERSION,
    PaperFlowError,
    connect_database,
    extension_loading_disabled,
    inspect_workspace,
    resolve_workspace,
)
from paperflow.core.models import DoctorCheckStatus as CheckStatus
from paperflow.core.runtime import is_frozen

MINIMUM_PYTHON = (3, 12)
TOOL_TIMEOUT_SECONDS = 10.0


@dataclass(frozen=True)
class CheckResult:
    name: str
    status: CheckStatus
    detail: str
    required: bool = True

    @property
    def passed(self) -> bool:
        return self.status is CheckStatus.OK


@dataclass(frozen=True)
class ToolProbe:
    name: str
    status: CheckStatus
    detail: str
    executable: Path | None = None

    @property
    def passed(self) -> bool:
        return self.status is CheckStatus.OK


@dataclass(frozen=True)
class DoctorReport:
    workspace: Path
    checks: tuple[CheckResult, ...]
    tools: tuple[ToolProbe, ...]
    strict: bool
    features: tuple[CheckResult, ...] = ()

    @property
    def ok(self) -> bool:
        core_ok = all(check.passed for check in self.checks if check.required)
        tools_ok = all(tool.passed for tool in self.tools) if self.strict else True
        return core_ok and tools_ok

    @property
    def exit_code(self) -> int:
        return 0 if self.ok else 1


def run_doctor(
    workspace: str | Path | None = None,
    *,
    strict: bool = False,
    desktop: bool = False,
    papilot_source: str | Path | None = None,
    scope: Literal["core", "optional", "all"] = "all",
) -> DoctorReport:
    root = resolve_workspace(workspace)
    checks: tuple[CheckResult, ...] = ()
    tools: tuple[ToolProbe, ...] = ()
    features: tuple[CheckResult, ...] = ()

    if scope in {"core", "all"}:
        checks = (
            _check_python(),
            _check_fts5(),
            _check_sqlite_vec(),
            *_check_workspace(root),
            _check_connection_pragmas(),
        )
    if scope in {"optional", "all"}:
        tool_list = TOOL_NAMES if scope == "all" else ("pandoc", "git", "papilot", "latexmk")
        tools = tuple(
            probe_tool(name, fallback_args=_FALLBACK_ARGS.get(name)) for name in tool_list
        )
    if desktop or is_frozen():
        if scope in {"core", "all"}:
            checks += (_check_documents(), _check_onnx())
        if scope in {"optional", "all"}:
            features = _check_desktop_features(root, papilot_source)
    return DoctorReport(
        workspace=root, checks=checks, tools=tools, strict=strict, features=features,
    )


TOOL_NAMES: tuple[str, ...] = ("pandoc", "git", "papilot")
_FALLBACK_ARGS: dict[str, tuple[str, ...]] = {
    # Some GUI-oriented Papilot builds may not implement --version but still
    # start and print help.  Try both before declaring the executable broken.
    "papilot": ("--help",),
}


def _check_documents() -> CheckResult:
    try:
        import pymupdf
        from docx import Document

        with pymupdf.open() as pdf:  # type: ignore[no-untyped-call]
            pdf.new_page().insert_text((72, 72), "PaperFlow PDF probe")
            pdf_bytes = pdf.tobytes()
            with pymupdf.open(stream=pdf_bytes, filetype="pdf") as reopened:  # type: ignore[no-untyped-call]
                if "PaperFlow PDF probe" not in reopened[0].get_text():
                    raise ValueError("PDF text did not round-trip")
        word = Document()
        word.add_paragraph("PaperFlow DOCX probe")
        with BytesIO() as stream:
            word.save(stream)
            stream.seek(0)
            reopened_word = Document(stream)
            if reopened_word.paragraphs[0].text != "PaperFlow DOCX probe":
                raise ValueError("DOCX text did not round-trip")
    except Exception as exc:
        return CheckResult("PDF and DOCX", CheckStatus.FAIL, str(exc))
    return CheckResult("PDF and DOCX", CheckStatus.OK, "PDF page and DOCX read-back passed")


def _check_onnx() -> CheckResult:
    try:
        import onnxruntime  # type: ignore[import-untyped]

        if "CPUExecutionProvider" not in onnxruntime.get_available_providers():
            raise ValueError("ONNX Runtime CPU provider is missing")
    except Exception as exc:
        return CheckResult("ONNX Runtime", CheckStatus.FAIL, str(exc))
    return CheckResult("ONNX Runtime", CheckStatus.OK, f"{onnxruntime.__version__}; CPU provider")


def _check_desktop_features(
    workspace: Path, papilot_source: str | Path | None,
) -> tuple[CheckResult, ...]:
    from paperflow.core.agent_protocol import _argv
    from paperflow.core.agent_runner import AgentRunError, load_runtime_config
    from paperflow.core.models import ProtocolAgent, ProtocolAgentConfig
    from paperflow.core.papilot_probe import _launcher

    results: list[CheckResult] = []
    for tool in ("latexmk", "pdflatex", "bibtex", "latexdiff"):
        located = shutil.which(tool)
        results.append(CheckResult(
            tool, CheckStatus.OK if located else CheckStatus.MISSING,
            located or "Required for submission or rebuttal builds; configure PATH.",
            required=False,
        ))
    source = papilot_source or os.environ.get("PAPERFLOW_PAPILOT_SOURCE")
    papilot, _ = _launcher(source, None, workspace)
    papilot_hint = "Set PAPERFLOW_PAPILOT_SOURCE to Papilot's server directory."
    results.append(CheckResult(
        "Papilot launcher", CheckStatus.OK if papilot else CheckStatus.MISSING,
        " | ".join(papilot[:2]) if papilot else papilot_hint,
        required=False,
    ))
    selected: ProtocolAgentConfig | None = None
    try:
        _, runtime = load_runtime_config(workspace)
        selected = runtime.protocol
    except AgentRunError as exc:
        if exc.code != "ERR_AGENT_CONFIG_MISSING":
            results.append(CheckResult(
                "Agent settings", CheckStatus.BROKEN, str(exc), required=False,
            ))
    for agent in ProtocolAgent:
        config = selected if selected and selected.agent == agent else None
        try:
            executable = _argv(config or ProtocolAgentConfig(agent=agent))[0]
            results.append(CheckResult(agent.value, CheckStatus.OK, executable, required=False))
        except AgentRunError:
            results.append(CheckResult(
                agent.value, CheckStatus.MISSING,
                "Set its native executable in the workspace Agent settings.", required=False,
            ))
    default_cache = Path(gettempdir()) / "fastembed_cache"
    cache = Path(os.environ.get("FASTEMBED_CACHE_PATH", str(default_cache))).resolve()
    cache_has_model = any(path.is_file() for path in cache.rglob("*.onnx"))
    cache_detail = (
        "ONNX files found; verify the workspace model by indexing."
        if cache_has_model else "Set FASTEMBED_CACHE_PATH to a populated model cache directory."
    )
    results.append(CheckResult(
        "FastEmbed cache", CheckStatus.OK if cache_has_model else CheckStatus.MISSING,
        f"{cache}; {cache_detail}", required=False,
    ))
    return tuple(results)


def probe_tool(
    name: str,
    *,
    version_args: Sequence[str] = ("--version",),
    fallback_args: Sequence[str] | None = None,
) -> ToolProbe:
    located = shutil.which(name)
    if located is None:
        return ToolProbe(
            name=name,
            status=CheckStatus.MISSING,
            detail="not found on PATH",
        )

    executable = Path(located)
    failures: list[str] = []
    attempts: list[tuple[str, tuple[str, ...]]] = [("--version", tuple(version_args))]
    if fallback_args:
        attempts.append(("fallback", tuple(fallback_args)))

    for label, args in attempts:
        try:
            completed = subprocess.run(
                [str(executable), *args],
                shell=False,
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=TOOL_TIMEOUT_SECONDS,
                stdin=subprocess.DEVNULL,
                check=False,
                creationflags=_creation_flags(),
            )
        except subprocess.TimeoutExpired:
            failures.append(f"{' '.join(args)} timed out after {TOOL_TIMEOUT_SECONDS:.0f}s")
            continue
        except OSError as exc:
            failures.append(f"{' '.join(args)} could not start: {exc}")
            continue

        output = _first_line(completed.stdout, completed.stderr)
        if completed.returncode == 0:
            if label == "--version" and output:
                detail = f"{output} [{executable}]"
            elif label == "--version":
                detail = f"ran successfully with --version [{executable}]"
            else:
                detail = f"runs, but --version failed; --help succeeded [{executable}]"
            return ToolProbe(
                name=name,
                status=CheckStatus.OK,
                detail=detail,
                executable=executable,
            )
        message = f"{' '.join(args)} exited {completed.returncode}"
        if output:
            message += f": {output}"
        failures.append(message)

    return ToolProbe(
        name=name,
        status=CheckStatus.BROKEN,
        detail=f"found at {executable} but could not run ({'; '.join(failures)})",
        executable=executable,
    )


def _check_python() -> CheckResult:
    version = sys.version_info
    text = f"{version.major}.{version.minor}.{version.micro}"
    if version[:2] < MINIMUM_PYTHON:
        return CheckResult(
            name="Python",
            status=CheckStatus.FAIL,
            detail=f"{text}; Python {MINIMUM_PYTHON[0]}.{MINIMUM_PYTHON[1]}+ is required",
        )
    return CheckResult(name="Python", status=CheckStatus.OK, detail=text)


def _check_fts5() -> CheckResult:
    try:
        connection = sqlite3.connect(":memory:")
        try:
            connection.execute(
                "CREATE VIRTUAL TABLE fts_probe USING fts5(content, tokenize='trigram')"
            )
            connection.execute(
                "INSERT INTO fts_probe(content) VALUES (?)",
                ("Sub-weekly wind mixing; 月均值 composite temperature",),
            )
            chinese = connection.execute(
                "SELECT count(*) FROM fts_probe WHERE fts_probe MATCH ?",
                ("月均值",),
            ).fetchone()
            english = connection.execute(
                "SELECT count(*) FROM fts_probe WHERE fts_probe MATCH ?",
                ("composite",),
            ).fetchone()
        finally:
            connection.close()
    except sqlite3.Error as exc:
        return CheckResult(
            name="SQLite FTS5",
            status=CheckStatus.FAIL,
            detail=f"{sqlite3.sqlite_version}: {exc}",
        )

    hits = int(chinese[0]) + int(english[0]) if chinese and english else 0
    if hits < 2:
        return CheckResult(
            name="SQLite FTS5",
            status=CheckStatus.FAIL,
            detail=f"{sqlite3.sqlite_version}: trigram probe returned no rows",
        )
    return CheckResult(
        name="SQLite FTS5",
        status=CheckStatus.OK,
        detail=f"SQLite {sqlite3.sqlite_version}; trigram Chinese/English query passed",
    )


def _check_sqlite_vec() -> CheckResult:
    connection: sqlite3.Connection | None = None
    try:
        connection = connect_database(":memory:")
        version_row = connection.execute("SELECT vec_version()").fetchone()
        version = str(version_row[0]) if version_row is not None else "unknown"
        connection.execute(
            "CREATE VIRTUAL TABLE vec_probe USING vec0("
            "embedding float[4] distance_metric=cosine)"
        )
        connection.execute(
            "INSERT INTO vec_probe(rowid, embedding) VALUES (1, ?), (2, ?)",
            (
                sqlite_vec.serialize_float32([1.0, 0.0, 0.0, 0.0]),
                sqlite_vec.serialize_float32([0.0, 1.0, 0.0, 0.0]),
            ),
        )
        rows = connection.execute(
            "SELECT rowid FROM vec_probe WHERE embedding MATCH ? AND k = 1",
            (sqlite_vec.serialize_float32([0.98, 0.02, 0.0, 0.0]),),
        ).fetchall()
        if not rows or int(rows[0][0]) != 1:
            return CheckResult(
                name="sqlite-vec",
                status=CheckStatus.FAIL,
                detail=f"{version}: KNN probe returned {rows!r}",
            )
        if not extension_loading_disabled(connection):
            return CheckResult(
                name="sqlite-vec",
                status=CheckStatus.FAIL,
                detail=f"{version}: loaded, but extension-loading permission is still enabled",
            )
    except (PaperFlowError, sqlite3.Error, AttributeError) as exc:
        return CheckResult(
            name="sqlite-vec",
            status=CheckStatus.FAIL,
            detail=str(exc),
        )
    finally:
        if connection is not None:
            connection.close()

    return CheckResult(
        name="sqlite-vec",
        status=CheckStatus.OK,
        detail=f"{version}; KNN query passed; extension loading disabled",
    )


def _check_workspace(root: Path) -> tuple[CheckResult, ...]:
    if not root.exists():
        return (
            CheckResult(
                name="Workspace",
                status=CheckStatus.FAIL,
                detail=f"Workspace does not exist. Run `pf init --workspace` for {root}.",
            ),
        )
    if not root.is_dir():
        return (
            CheckResult(
                name="Workspace",
                status=CheckStatus.FAIL,
                detail=f"{root} is not a directory",
            ),
        )

    try:
        info = inspect_workspace(root)
    except PaperFlowError as exc:
        return (
            CheckResult(name="Workspace", status=CheckStatus.OK, detail=str(root)),
            CheckResult(name="Database", status=CheckStatus.FAIL, detail=str(exc)),
        )

    if not info.database_exists:
        return (
            CheckResult(name="Workspace", status=CheckStatus.OK, detail=str(root)),
            CheckResult(
                name="Database",
                status=CheckStatus.FAIL,
                detail=f"{info.database_path} is missing; run `pf init`",
            ),
        )

    checks: list[CheckResult] = [
        CheckResult(name="Workspace", status=CheckStatus.OK, detail=str(root)),
        CheckResult(
            name="Database",
            status=CheckStatus.OK,
            detail=(
                f"{info.database_path} "
                f"(model={info.embedding_model or DEFAULT_EMBEDDING_MODEL}, "
                f"dim={info.embedding_dim})"
            ),
        ),
    ]

    if info.schema_version == SCHEMA_VERSION:
        checks.append(
            CheckResult(
                name="Schema version",
                status=CheckStatus.OK,
                detail=SCHEMA_VERSION,
            )
        )
    else:
        checks.append(
            CheckResult(
                name="Schema version",
                status=CheckStatus.FAIL,
                detail=(
                    f"found {info.schema_version!r}, expected {SCHEMA_VERSION!r}; "
                    "run `pf init` with a matching PaperFlow build"
                ),
            )
        )

    if info.journal_mode == "wal":
        checks.append(CheckResult(name="WAL", status=CheckStatus.OK, detail="journal_mode=wal"))
    else:
        checks.append(
            CheckResult(
                name="WAL",
                status=CheckStatus.FAIL,
                detail=f"journal_mode={info.journal_mode!r}, expected 'wal'",
            )
        )

    missing = sorted(set(REQUIRED_TABLES) - set(info.tables))
    if missing:
        checks.append(
            CheckResult(
                name="Schema tables",
                status=CheckStatus.FAIL,
                detail=f"missing: {', '.join(missing)}",
            )
        )
    else:
        checks.append(
            CheckResult(
                name="Schema tables",
                status=CheckStatus.OK,
                detail=f"{len(REQUIRED_TABLES)} required tables present",
            )
        )

    if info.integrity == "ok":
        checks.append(CheckResult(name="Integrity", status=CheckStatus.OK, detail="ok"))
    else:
        checks.append(
            CheckResult(
                name="Integrity",
                status=CheckStatus.FAIL,
                detail=f"PRAGMA integrity_check returned {info.integrity!r}",
            )
        )

    return tuple(checks)


def _check_connection_pragmas() -> CheckResult:
    connection: sqlite3.Connection | None = None
    try:
        connection = connect_database(":memory:", load_vector=False)
        foreign_keys = connection.execute("PRAGMA foreign_keys").fetchone()
        busy_timeout = connection.execute("PRAGMA busy_timeout").fetchone()
        synchronous = connection.execute("PRAGMA synchronous").fetchone()
        fk_value = int(foreign_keys[0]) if foreign_keys is not None else 0
        timeout_value = int(busy_timeout[0]) if busy_timeout is not None else 0
        sync_value = int(synchronous[0]) if synchronous is not None else -1
    except (PaperFlowError, sqlite3.Error) as exc:
        return CheckResult(
            name="Connection pragmas",
            status=CheckStatus.FAIL,
            detail=str(exc),
        )
    finally:
        if connection is not None:
            connection.close()

    if fk_value != 1 or timeout_value != 5000 or sync_value != 1:
        return CheckResult(
            name="Connection pragmas",
            status=CheckStatus.FAIL,
            detail=(
                f"foreign_keys={fk_value}, busy_timeout={timeout_value}, "
                f"synchronous={sync_value} (expected 1/NORMAL)"
            ),
        )
    return CheckResult(
        name="Connection pragmas",
        status=CheckStatus.OK,
        detail="foreign_keys=ON, busy_timeout=5000, synchronous=NORMAL",
    )


def _first_line(*streams: str | None) -> str:
    for stream in streams:
        if not stream:
            continue
        for line in stream.splitlines():
            text = line.strip()
            if text:
                return text[:200]
    return ""


def _creation_flags() -> int:
    if sys.platform == "win32":
        return int(getattr(subprocess, "CREATE_NO_WINDOW", 0))
    return 0


__all__ = [
    "CheckResult",
    "CheckStatus",
    "DoctorReport",
    "ToolProbe",
    "probe_tool",
    "run_doctor",
]
