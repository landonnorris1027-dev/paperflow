"""The ``pf`` command line entry point."""

from __future__ import annotations

from pathlib import Path
from typing import Annotated

import typer
from rich.console import Console
from rich.table import Table
from rich.text import Text

from paperflow import __version__
from paperflow.core.db import (
    PaperFlowError,
    init_workspace,
    resolve_workspace,
)
from paperflow.core.doctor import CheckStatus, DoctorReport, run_doctor

app = typer.Typer(
    name="pf",
    help="PaperFlow engine A: local-first research writing verification workbench.",
    no_args_is_help=True,
    add_completion=False,
)
console = Console()

_WORKSPACE_HELP = "Workspace directory (defaults to the current directory)."


@app.callback()
def _root(
    ctx: typer.Context,
    workspace: Annotated[
        Path | None,
        typer.Option("--workspace", "-w", help=_WORKSPACE_HELP),
    ] = None,
) -> None:
    ctx.ensure_object(dict)
    ctx.obj["workspace"] = workspace


@app.command()
def init(
    ctx: typer.Context,
    workspace: Annotated[
        Path | None,
        typer.Option("--workspace", "-w", help=_WORKSPACE_HELP),
    ] = None,
) -> None:
    """Create the workspace layout and initialise .paperflow/state.sqlite."""

    target = _workspace(ctx, workspace)
    try:
        result = init_workspace(target)
    except PaperFlowError as exc:
        console.print(Text(f"Error: {exc}", style="bold red"))
        raise typer.Exit(code=1) from exc

    if result.already_initialized:
        console.print(Text("Workspace already initialized; existing data preserved."))
    else:
        console.print(Text("PaperFlow workspace initialized."))
    console.print(Text(f"Workspace: {result.workspace}"))
    console.print(Text(f"Database:  {result.database_path}"))
    console.print(
        f"Schema:    {result.embedding_model} "
        f"({result.embedding_dim} dimensions, WAL)"
    )


@app.command()
def doctor(
    ctx: typer.Context,
    workspace: Annotated[
        Path | None,
        typer.Option("--workspace", "-w", help=_WORKSPACE_HELP),
    ] = None,
    strict: Annotated[
        bool,
        typer.Option(
            "--strict",
            help="Fail when an optional external tool is missing or cannot run.",
        ),
    ] = False,
) -> None:
    """Verify SQLite, FTS5, sqlite-vec and external tool availability."""

    target = _workspace(ctx, workspace)
    report = run_doctor(target, strict=strict)
    _render_report(report)
    raise typer.Exit(code=report.exit_code)


@app.command()
def version() -> None:
    """Print the PaperFlow version."""

    console.print(__version__)


def _workspace(ctx: typer.Context, local: Path | None) -> Path:
    if local is not None:
        return local
    if ctx.obj is not None and ctx.obj.get("workspace") is not None:
        return Path(ctx.obj["workspace"])
    return resolve_workspace()


def _render_report(report: DoctorReport) -> None:
    console.print(Text("PaperFlow doctor", style="bold"))
    console.print(Text(f"Workspace: {report.workspace}"))
    console.print()

    table = Table(title="Database and environment", expand=True)
    table.add_column("Check", no_wrap=True)
    table.add_column("Status", no_wrap=True)
    table.add_column("Detail", overflow="fold")
    for check in report.checks:
        table.add_row(check.name, _status_text(check.status), Text(check.detail))
    console.print(table)

    tools = Table(title="External tools", expand=True)
    tools.add_column("Tool", no_wrap=True)
    tools.add_column("Status", no_wrap=True)
    tools.add_column("Detail", overflow="fold")
    for tool in report.tools:
        tools.add_row(tool.name, _status_text(tool.status), Text(tool.detail))
    console.print(tools)

    core_failures = [check.name for check in report.checks if check.required and not check.passed]
    if report.ok:
        console.print(Text("Doctor checks passed.", style="bold green"))
        if report.strict:
            console.print("All optional tools are usable.")
        else:
            console.print(
                "Missing optional tools are reported above and do not fail this run; "
                "use --strict to require them."
            )
    else:
        if core_failures:
            console.print(
                Text(
                    f"Doctor checks failed: {', '.join(core_failures)}.",
                    style="bold red",
                )
            )
        if report.strict:
            unavailable = [tool.name for tool in report.tools if not tool.passed]
            if unavailable:
                console.print(
                    Text(
                        f"--strict: external tool checks failed: {', '.join(unavailable)}.",
                        style="bold red",
                    )
                )


def _status_text(status: CheckStatus) -> Text:
    colors = {
        CheckStatus.OK: "green",
        CheckStatus.MISSING: "yellow",
        CheckStatus.BROKEN: "red",
        CheckStatus.FAIL: "red",
    }
    labels = {
        CheckStatus.OK: "OK",
        CheckStatus.MISSING: "MISSING",
        CheckStatus.BROKEN: "BROKEN",
        CheckStatus.FAIL: "FAIL",
    }
    return Text(labels[status], style=f"bold {colors[status]}")


def main() -> None:
    app()


if __name__ == "__main__":  # pragma: no cover
    main()
