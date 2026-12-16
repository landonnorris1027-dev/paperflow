"""The ``pf`` command line entry point."""

from __future__ import annotations

import json
import sqlite3
from collections.abc import Callable, Sequence
from dataclasses import asdict
from pathlib import Path
from typing import Annotated
from uuid import UUID

import typer
from pydantic import BaseModel, TypeAdapter, ValidationError
from rich.console import Console
from rich.table import Table
from rich.text import Text

from paperflow import __version__
from paperflow.core.agent_runner import AgentRunError
from paperflow.core.db import (
    DEFAULT_EMBEDDING_MODEL,
    PaperFlowError,
    init_workspace,
    resolve_workspace,
)
from paperflow.core.db_migrate import (
    DbMigrationError,
    downgrade_v2_to_v1,
    ensure_v2_m3_schema,
    restore_v1_backup,
)
from paperflow.core.doctor import CheckStatus, DoctorReport, run_doctor
from paperflow.core.models import (
    RebuttalAnchorInput,
    RebuttalDiffReport,
    RebuttalItemInput,
    RebuttalItemUpdate,
    RebuttalLetterMode,
    RebuttalLocationConfirmInput,
    RebuttalRoundInput,
    RebuttalStatus,
    RebuttalTreatment,
)
from paperflow.engines import rebuttal
from paperflow.engines.assets import AssetError, get_asset_facts, register_results_manifest
from paperflow.engines.expand import ExpansionError, expand_slot
from paperflow.engines.migrator import MigrationError, MigrationRun, run_migration
from paperflow.engines.outline import (
    OutlineCompileError,
    compile_outline,
    write_outline_baseline,
)
from paperflow.engines.refs import (
    PageContent,
    import_library,
    list_references,
    read_ref_page,
)
from paperflow.engines.search import FastEmbedBackend, index_library, search_library
from paperflow.engines.verifier import emit_evidence_card
from paperflow.engines.word_bridge import WordBridgeError, export_word_docx
from paperflow.engines.word_review import (
    approve_word_proposal,
    import_word_proposals,
    list_word_proposals,
    reject_word_proposal,
)
from paperflow.mcp_server.server import serve as serve_mcp

app = typer.Typer(
    name="pf",
    help="PaperFlow engine A: local-first research writing verification workbench.",
    no_args_is_help=True,
    add_completion=False,
)
refs_app = typer.Typer(
    help="Import a local literature library and read physical PDF pages.",
    no_args_is_help=True,
)
app.add_typer(refs_app, name="refs")
mcp_app = typer.Typer(
    help="Run the shared local MCP server over stdio.",
    no_args_is_help=True,
)
app.add_typer(mcp_app, name="mcp")
assets_app = typer.Typer(
    help="Register and inspect the locked experiment results manifest.",
    no_args_is_help=True,
)
app.add_typer(assets_app, name="assets")
outline_app = typer.Typer(
    help="Compile fenced slots against the protected baseline and slot budgets.",
    no_args_is_help=True,
)
app.add_typer(outline_app, name="outline")
agent_app = typer.Typer(
    help="Run the configured local Agent CLI for one slot expansion.",
    no_args_is_help=True,
)
app.add_typer(agent_app, name="agent")
migrate_app = typer.Typer(
    help="Migrate a Markdown draft to a journal LaTeX submission branch.",
    no_args_is_help=True,
)
app.add_typer(migrate_app, name="migrate")
word_app = typer.Typer(
    help="Export advisor-review DOCX files with hidden slot bookmarks.",
    no_args_is_help=True,
)
app.add_typer(word_app, name="word")
rebuttal_app = typer.Typer(help="Manage reviewer rounds and item history.", no_args_is_help=True)
rebuttal_round_app = typer.Typer(help="Manage revision rounds.", no_args_is_help=True)
rebuttal_item_app = typer.Typer(help="Manage reviewer comments and replies.", no_args_is_help=True)
rebuttal_diff_app = typer.Typer(help="Compile and compare two Git revisions.", no_args_is_help=True)
rebuttal_locations_app = typer.Typer(
    help="Refresh and confirm revised PDF anchor locations.", no_args_is_help=True
)
rebuttal_letter_app = typer.Typer(
    help="Export point-by-point rebuttal letters.", no_args_is_help=True
)
rebuttal_app.add_typer(rebuttal_round_app, name="round")
rebuttal_app.add_typer(rebuttal_item_app, name="item")
rebuttal_app.add_typer(rebuttal_diff_app, name="diff")
rebuttal_app.add_typer(rebuttal_locations_app, name="locations")
rebuttal_app.add_typer(rebuttal_letter_app, name="letter")
app.add_typer(rebuttal_app, name="rebuttal")
web_app = typer.Typer(
    help="Run the local web workbench.",
    no_args_is_help=True,
)
app.add_typer(web_app, name="web")
db_app = typer.Typer(
    help="Manage incremental v2 SQLite schema migrations, backups, and rollbacks.",
    no_args_is_help=True,
)
app.add_typer(db_app, name="db")
console = Console()

_WORKSPACE_HELP = "Workspace directory (defaults to the current directory)."
_RebuttalWorkspace = Annotated[Path | None, typer.Option("--workspace", "-w", help=_WORKSPACE_HELP)]


def _rebuttal_command(
    key: str, operation: Callable[[], BaseModel | Sequence[BaseModel]], *, fail_build: bool = False,
) -> None:
    error: dict[str, object]
    try:
        result = operation()
        payload = (
            result.model_dump(mode="json")
            if isinstance(result, BaseModel)
            else [entry.model_dump(mode="json") for entry in result]
        )
        if fail_build and isinstance(result, RebuttalDiffReport) and result.failure:
            typer.echo(
                json.dumps({
                    "ok": False,
                    "error_code": result.failure.code,
                    "message": result.failure.message,
                    key: payload,
                }, ensure_ascii=False, indent=2),
                file=typer.get_text_stream("stderr", encoding="utf-8"),
            )
            raise typer.Exit(1)
        typer.echo(
            json.dumps({"ok": True, key: payload}, ensure_ascii=False, indent=2),
            file=typer.get_text_stream("stdout", encoding="utf-8"),
        )
        return
    except rebuttal.RebuttalError as exc:
        error = {"error_code": exc.code, "message": str(exc)}
        if exc.current_version is not None:
            error["current_version"] = exc.current_version
        if exc.details is not None:
            error.update(exc.details)
    except ValidationError as exc:
        details = exc.errors(include_input=False, include_context=False, include_url=False)
        error = {
            "error_code": "ERR_REBUTTAL_INVALID",
            "message": "Invalid input.",
            "details": details,
        }
    except (OSError, UnicodeError) as exc:
        error = {"error_code": "ERR_REBUTTAL_FILE", "message": str(exc)}
    typer.echo(
        json.dumps({"ok": False, **error}, ensure_ascii=False, indent=2),
        file=typer.get_text_stream("stderr", encoding="utf-8"),
    )
    raise typer.Exit(1)


def _rebuttal_text(text: str | None, path: Path | None, label: str) -> str | None:
    if path is None:
        return text
    if text is not None:
        raise rebuttal.RebuttalError("ERR_REBUTTAL_INVALID", f"Supply one {label} input.")
    with path.open(encoding="utf-8", newline="") as stream:
        return stream.read()


_rebuttal_anchor_inputs = TypeAdapter(list[RebuttalAnchorInput])


def _rebuttal_anchors(path: Path | None) -> list[RebuttalAnchorInput] | None:
    if path is None:
        return None
    return _rebuttal_anchor_inputs.validate_json(path.read_text(encoding="utf-8"))


@rebuttal_round_app.command("create")
def rebuttal_round_create(
    ctx: typer.Context,
    name: Annotated[str, typer.Option("--name", help="Display name of the round.")],
    workspace: _RebuttalWorkspace = None,
) -> None:
    _rebuttal_command("round", lambda: rebuttal.create_round(
        _workspace(ctx, workspace), RebuttalRoundInput(display_name=name)
    ))


@rebuttal_round_app.command("list")
def rebuttal_round_list(ctx: typer.Context, workspace: _RebuttalWorkspace = None) -> None:
    _rebuttal_command("rounds", lambda: rebuttal.list_rounds(_workspace(ctx, workspace)))


@rebuttal_item_app.command("add")
def rebuttal_item_add(
    ctx: typer.Context,
    round_id: Annotated[UUID, typer.Option("--round")],
    reviewer: Annotated[str, typer.Option("--reviewer")],
    order: Annotated[int, typer.Option("--order")],
    comment: Annotated[str | None, typer.Option("--comment")] = None,
    comment_file: Annotated[Path | None, typer.Option("--comment-file")] = None,
    reply: Annotated[str | None, typer.Option("--reply")] = None,
    reply_file: Annotated[Path | None, typer.Option("--reply-file")] = None,
    treatment: Annotated[RebuttalTreatment, typer.Option("--treatment")] = (
        RebuttalTreatment.EXPLAIN_ONLY
    ),
    anchors_file: Annotated[Path | None, typer.Option("--anchors-file")] = None,
    workspace: _RebuttalWorkspace = None,
) -> None:
    _rebuttal_command("item", lambda: rebuttal.add_item(
        _workspace(ctx, workspace),
        RebuttalItemInput(
            round_id=round_id, reviewer=reviewer, order=order,
            comment=_rebuttal_text(comment, comment_file, "comment") or "",
            reply=_rebuttal_text(reply, reply_file, "reply") or "",
            treatment=treatment, anchors=_rebuttal_anchors(anchors_file) or [],
        ),
    ))


@rebuttal_item_app.command("list")
def rebuttal_item_list(
    ctx: typer.Context,
    round_id: Annotated[UUID, typer.Option("--round")],
    workspace: _RebuttalWorkspace = None,
) -> None:
    _rebuttal_command("items", lambda: rebuttal.list_items(_workspace(ctx, workspace), round_id))


@rebuttal_item_app.command("show")
def rebuttal_item_show(
    ctx: typer.Context, item_id: UUID, workspace: _RebuttalWorkspace = None
) -> None:
    _rebuttal_command("item", lambda: rebuttal.show_item(_workspace(ctx, workspace), item_id))


@rebuttal_item_app.command("update")
def rebuttal_item_update(
    ctx: typer.Context,
    item_id: UUID,
    expected_version: Annotated[int, typer.Option("--expected-version")],
    comment: Annotated[str | None, typer.Option("--comment")] = None,
    comment_file: Annotated[Path | None, typer.Option("--comment-file")] = None,
    reply: Annotated[str | None, typer.Option("--reply")] = None,
    reply_file: Annotated[Path | None, typer.Option("--reply-file")] = None,
    treatment: Annotated[RebuttalTreatment | None, typer.Option("--treatment")] = None,
    status: Annotated[RebuttalStatus | None, typer.Option("--status")] = None,
    anchors_file: Annotated[Path | None, typer.Option("--anchors-file")] = None,
    workspace: _RebuttalWorkspace = None,
) -> None:
    _rebuttal_command("item", lambda: rebuttal.update_item(
        _workspace(ctx, workspace), item_id,
        RebuttalItemUpdate(
            expected_version=expected_version,
            comment=_rebuttal_text(comment, comment_file, "comment"),
            reply=_rebuttal_text(reply, reply_file, "reply"),
            treatment=treatment, status=status, anchors=_rebuttal_anchors(anchors_file),
        ),
    ))


@rebuttal_item_app.command("history")
def rebuttal_item_history(
    ctx: typer.Context, item_id: UUID, workspace: _RebuttalWorkspace = None
) -> None:
    _rebuttal_command("history", lambda: rebuttal.item_history(_workspace(ctx, workspace), item_id))


@rebuttal_diff_app.command("build")
def rebuttal_diff_build(
    ctx: typer.Context,
    round_id: Annotated[UUID, typer.Option("--round")],
    migration_id: Annotated[UUID, typer.Option("--migration")],
    base: Annotated[str, typer.Option("--base", help="Original submission Git ref.")],
    revised: Annotated[str, typer.Option("--revised", help="Revised submission Git ref.")],
    workspace: _RebuttalWorkspace = None,
) -> None:
    _rebuttal_command(
        "run",
        lambda: rebuttal.build_diff(
            _workspace(ctx, workspace), round_id, migration_id, base, revised
        ),
        fail_build=True,
    )


@rebuttal_diff_app.command("show")
def rebuttal_diff_show(
    ctx: typer.Context, run_id: UUID, workspace: _RebuttalWorkspace = None,
) -> None:
    _rebuttal_command("run", lambda: rebuttal.show_diff(_workspace(ctx, workspace), run_id))


@rebuttal_locations_app.command("refresh")
def rebuttal_locations_refresh(
    ctx: typer.Context,
    round_id: Annotated[UUID, typer.Option("--round")],
    run_id: Annotated[UUID, typer.Option("--run")],
    force: Annotated[
        bool,
        typer.Option("--force", help="Recompute even anchors with matching manual confirmations."),
    ] = False,
    workspace: _RebuttalWorkspace = None,
) -> None:
    _rebuttal_command(
        "refresh",
        lambda: rebuttal.refresh_locations(
            _workspace(ctx, workspace), round_id, run_id, force=force
        ),
    )


@rebuttal_locations_app.command("list")
def rebuttal_locations_list(
    ctx: typer.Context,
    round_id: Annotated[UUID, typer.Option("--round")],
    run_id: Annotated[UUID | None, typer.Option("--run")] = None,
    include_stale: Annotated[
        bool,
        typer.Option("--include-stale", help="Include superseded or stale location records."),
    ] = False,
    workspace: _RebuttalWorkspace = None,
) -> None:
    _rebuttal_command(
        "locations",
        lambda: rebuttal.list_locations(
            _workspace(ctx, workspace), round_id, run_id=run_id, include_stale=include_stale
        ),
    )


@rebuttal_locations_app.command("confirm")
def rebuttal_locations_confirm(
    ctx: typer.Context,
    round_id: Annotated[UUID, typer.Option("--round")],
    run_id: Annotated[UUID, typer.Option("--run")],
    anchor_id: Annotated[UUID, typer.Option("--anchor")],
    note: Annotated[str, typer.Option("--note", help="Human review note.")],
    candidate: Annotated[
        int | None,
        typer.Option("--candidate", min=1, help="1-based candidate index to select."),
    ] = None,
    accept_page_only: Annotated[
        bool,
        typer.Option("--accept-page-only", help="Explicitly accept page-only location."),
    ] = False,
    tex_line_start: Annotated[int | None, typer.Option("--tex-line-start", min=1)] = None,
    tex_line_end: Annotated[int | None, typer.Option("--tex-line-end", min=1)] = None,
    page_start: Annotated[int | None, typer.Option("--page-start", min=1)] = None,
    page_end: Annotated[int | None, typer.Option("--page-end", min=1)] = None,
    line_start: Annotated[int | None, typer.Option("--line-start", min=1)] = None,
    line_end: Annotated[int | None, typer.Option("--line-end", min=1)] = None,
    workspace: _RebuttalWorkspace = None,
) -> None:
    _rebuttal_command(
        "location",
        lambda: rebuttal.confirm_location(
            _workspace(ctx, workspace),
            round_id,
            RebuttalLocationConfirmInput(
                run_id=run_id,
                anchor_id=anchor_id,
                candidate_index=candidate,
                accept_page_only=accept_page_only,
                tex_line_start=tex_line_start,
                tex_line_end=tex_line_end,
                pdf_page_start=page_start,
                pdf_page_end=page_end,
                printed_line_start=line_start,
                printed_line_end=line_end,
                note=note,
            ),
        ),
    )


@rebuttal_letter_app.command("export")
def rebuttal_letter_export(
    ctx: typer.Context,
    round_id: Annotated[UUID, typer.Option("--round")],
    mode: Annotated[RebuttalLetterMode, typer.Option("--mode")],
    run_id: Annotated[UUID | None, typer.Option("--run")] = None,
    output: Annotated[Path | None, typer.Option("--output")] = None,
    workspace: _RebuttalWorkspace = None,
) -> None:
    _rebuttal_command(
        "export",
        lambda: rebuttal.export_letter(
            _workspace(ctx, workspace), round_id, mode, run_id=run_id, output=output
        ),
    )


@rebuttal_letter_app.command("list")
def rebuttal_letter_list(
    ctx: typer.Context,
    round_id: Annotated[UUID, typer.Option("--round")],
    workspace: _RebuttalWorkspace = None,
) -> None:
    _rebuttal_command(
        "exports",
        lambda: rebuttal.list_exports(_workspace(ctx, workspace), round_id),
    )


@rebuttal_letter_app.command("show")
def rebuttal_letter_show(
    ctx: typer.Context,
    export_id: UUID,
    workspace: _RebuttalWorkspace = None,
) -> None:
    _rebuttal_command(
        "export",
        lambda: rebuttal.show_export(_workspace(ctx, workspace), export_id),
    )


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
            help="Require Git, Pandoc, and the Papilot command on PATH.",
        ),
    ] = False,
    desktop: Annotated[
        bool, typer.Option(help="Include the desktop runtime and feature prerequisites."),
    ] = False,
) -> None:
    """Verify SQLite, FTS5, sqlite-vec and external tool availability."""

    target = _workspace(ctx, workspace)
    report = run_doctor(target, strict=strict, desktop=desktop)
    _render_report(report)
    raise typer.Exit(code=report.exit_code)


@refs_app.command("import")
def refs_import(
    ctx: typer.Context,
    workspace: Annotated[
        Path | None,
        typer.Option("--workspace", "-w", help=_WORKSPACE_HELP),
    ] = None,
    source: Annotated[
        str,
        typer.Option(
            "--source",
            help="Import source: auto, bbt (refs/library.json) or dir (refs/pdfs).",
        ),
    ] = "auto",
    library: Annotated[
        Path | None,
        typer.Option("--library", help="Better BibTeX JSON path (default: refs/library.json)."),
    ] = None,
    bib: Annotated[
        Path | None,
        typer.Option("--bib", help="BibTeX path (default: refs/references.bib)."),
    ] = None,
    pdf_dir: Annotated[
        Path | None,
        typer.Option("--pdf-dir", help="PDF directory for dir mode (default: refs/pdfs)."),
    ] = None,
    parser: Annotated[
        str,
        typer.Option("--parser", help="PDF parser to use: pymupdf or docling."),
    ] = "pymupdf",
) -> None:
    """Import metadata and page text without modifying source files."""

    target = _workspace(ctx, workspace)
    try:
        report = import_library(
            target,
            source=source,
            library_path=library,
            bib_path=bib,
            pdf_dir=pdf_dir,
            parser=parser,
        )
    except PaperFlowError as exc:
        console.print(Text(f"Error: {exc}", style="bold red"))
        raise typer.Exit(code=1) from exc

    console.print(Text(f"Source: {report.source} ({report.source_path})"))
    console.print(f"Entries: {report.entries_seen}")
    console.print(
        f"New: {report.imported}  Updated: {report.updated}  "
        f"Reused: {report.reused}  Metadata-only: {report.metadata_only}"
    )
    console.print(
        f"Pages parsed: {report.parsed_pages}  Pages written: {report.pages_written}"
    )
    if report.missing_pdf:
        console.print(f"Missing PDFs: {report.missing_pdf}", style="yellow")
    for warning in report.warnings:
        console.print(Text(f"Warning: {warning}", style="yellow"))


@refs_app.command("list")
def refs_list(
    ctx: typer.Context,
    workspace: Annotated[
        Path | None,
        typer.Option("--workspace", "-w", help=_WORKSPACE_HELP),
    ] = None,
) -> None:
    """List imported bibliography records."""

    target = _workspace(ctx, workspace)
    try:
        references = list_references(target)
    except PaperFlowError as exc:
        console.print(Text(f"Error: {exc}", style="bold red"))
        raise typer.Exit(code=1) from exc

    table = Table(title="Imported references", expand=True)
    table.add_column("Cite key", no_wrap=True)
    table.add_column("Year", no_wrap=True)
    table.add_column("Pages", no_wrap=True)
    table.add_column("PDF SHA-256", no_wrap=True)
    table.add_column("Title", overflow="fold")
    for reference in references:
        table.add_row(
            reference.cite_key,
            str(reference.year) if reference.year is not None else "",
            str(reference.page_count),
            (reference.pdf_sha256 or "")[:12],
            Text(reference.title),
        )
    console.print(table)
    console.print(f"Total: {len(references)}")


@refs_app.command("page")
def refs_page(
    ctx: typer.Context,
    cite_key: Annotated[str, typer.Argument(help="Citation key.")],
    page_num: Annotated[int, typer.Argument(help="1-based physical page number.")],
    workspace: Annotated[
        Path | None,
        typer.Option("--workspace", "-w", help=_WORKSPACE_HELP),
    ] = None,
    render: Annotated[
        bool,
        typer.Option("--render", help="Lazily render the page to PNG at 150 DPI."),
    ] = False,
    raw: Annotated[
        bool,
        typer.Option("--raw", help="Print the raw extracted text instead of normalised text."),
    ] = False,
    as_json: Annotated[
        bool,
        typer.Option("--json", help="Emit a JSON object including both text forms."),
    ] = False,
) -> None:
    """Read one complete physical page from the local PDF."""

    target = _workspace(ctx, workspace)
    try:
        content = read_ref_page(target, cite_key, page_num, render_image=render)
    except PaperFlowError as exc:
        console.print(Text(f"Error: {exc}", style="bold red"))
        raise typer.Exit(code=1) from exc

    if as_json:
        payload = _page_payload(content)
        console.print(Text(json.dumps(payload, ensure_ascii=False, indent=2)), soft_wrap=True)
        return

    console.print(
        Text(
            f"{content.cite_key} page {content.page_num}/{content.total_pages} "
            f"sha256={content.pdf_sha256[:12]}"
        )
    )
    text = content.raw_text if raw else content.normalized_text
    console.print(Text(text))
    if content.image_path is not None:
        console.print(Text(f"Image: {content.image_path}"))


def _page_payload(content: PageContent) -> dict[str, object]:
    return {
        "ok": True,
        "cite_key": content.cite_key,
        "page_num": content.page_num,
        "total_pages": content.total_pages,
        "pdf_sha256": content.pdf_sha256,
        "raw_text": content.raw_text,
        "normalized_text": content.normalized_text,
        "image_path": str(content.image_path) if content.image_path is not None else None,
    }


@refs_app.command("card")
def refs_card(
    ctx: typer.Context,
    card_file: Annotated[
        Path,
        typer.Option(
            "--card-file",
            exists=True,
            dir_okay=False,
            help="UTF-8 JSON file containing one EvidenceCardInput.",
        ),
    ],
    workspace: Annotated[
        Path | None,
        typer.Option("--workspace", "-w", help=_WORKSPACE_HELP),
    ] = None,
    allowed_ref: Annotated[
        list[str] | None,
        typer.Option(
            "--allowed-ref",
            help="Authorized cite_key for literature cards (repeatable).",
        ),
    ] = None,
) -> None:
    """Validate and persist a literature, artifact or orange synthesis evidence card."""

    target = _workspace(ctx, workspace)
    try:
        payload = json.loads(card_file.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        result = {
            "ok": False,
            "error_code": "ERR_INVALID_CARD",
            "message": f"Could not read card JSON: {exc}",
            "hint": "Pass a UTF-8 JSON object with a supported basis_type.",
        }
        console.print(Text(json.dumps(result, ensure_ascii=False, indent=2)), soft_wrap=True)
        raise typer.Exit(code=1) from exc
    if not isinstance(payload, dict):
        result = {
            "ok": False,
            "error_code": "ERR_INVALID_CARD",
            "message": "Card JSON must be an object.",
            "hint": "Use a discriminated card with basis_type literature, artifact or synthesis.",
        }
        console.print(Text(json.dumps(result, ensure_ascii=False, indent=2)), soft_wrap=True)
        raise typer.Exit(code=1)

    issuance = emit_evidence_card(
        target,
        payload,
        allowed_refs=allowed_ref if allowed_ref else None,
    )
    console.print(
        Text(json.dumps(issuance.to_dict(), ensure_ascii=False, indent=2)),
        soft_wrap=True,
    )
    if not issuance.ok:
        raise typer.Exit(code=1)


@refs_app.command("index")
def refs_index(
    ctx: typer.Context,
    workspace: Annotated[
        Path | None,
        typer.Option("--workspace", "-w", help=_WORKSPACE_HELP),
    ] = None,
    model: Annotated[
        str,
        typer.Option("--model", help="FastEmbed model name."),
    ] = DEFAULT_EMBEDDING_MODEL,
    cache_dir: Annotated[
        Path | None,
        typer.Option("--cache-dir", help="Override the FastEmbed model cache directory."),
    ] = None,
    offline: Annotated[
        bool,
        typer.Option("--offline", help="Require a pre-cached model; never download."),
    ] = False,
    force: Annotated[
        bool,
        typer.Option("--force", help="Recompute every vector even if the model is unchanged."),
    ] = False,
    batch_size: Annotated[
        int,
        typer.Option("--batch-size", min=1, max=256, help="FastEmbed batch size."),
    ] = 32,
) -> None:
    """Build page chunks and local FTS5/sqlite-vec indexes."""

    target = _workspace(ctx, workspace)
    backend: FastEmbedBackend | None = None
    try:
        backend = FastEmbedBackend(
            model_name=model,
            cache_dir=cache_dir,
            batch_size=batch_size,
            offline=offline,
        )
        report = index_library(
            target,
            backend=backend,
            force=force,
            batch_size=batch_size,
        )
    except PaperFlowError as exc:
        console.print(Text(f"Error: {exc}", style="bold red"))
        raise typer.Exit(code=1) from exc
    finally:
        if backend is not None:
            backend.close()

    console.print(Text(f"Indexed workspace: {report.workspace}"))
    console.print(f"Model: {report.model_name} ({report.dimension} dims)")
    console.print(
        f"Chunks: written={report.chunks_written} reused={report.chunks_reused} "
        f"deleted={report.chunks_deleted}"
    )
    console.print(
        f"Vectors: written={report.vectors_written} reused={report.vectors_reused}  "
        f"FTS rebuilt={report.fts_rebuilt}"
    )
    if report.model_changed or report.dimension_changed or report.chunk_config_changed:
        console.print(
            "Index changes: "
            f"model={report.model_changed} dimension={report.dimension_changed} "
            f"chunk_config={report.chunk_config_changed}"
        )


@refs_app.command("search")
def refs_search(
    ctx: typer.Context,
    query: Annotated[str, typer.Argument(help="Search query.")],
    workspace: Annotated[
        Path | None,
        typer.Option("--workspace", "-w", help=_WORKSPACE_HELP),
    ] = None,
    allowed_ref: Annotated[
        list[str] | None,
        typer.Option(
            "--allowed-ref",
            help="Restrict both recall paths to this cite_key (repeatable).",
        ),
    ] = None,
    top_k: Annotated[
        int,
        typer.Option("--top-k", min=1, max=15, help="Number of fused results."),
    ] = 5,
    model: Annotated[
        str,
        typer.Option("--model", help="FastEmbed model name."),
    ] = DEFAULT_EMBEDDING_MODEL,
    cache_dir: Annotated[
        Path | None,
        typer.Option("--cache-dir", help="Override the FastEmbed model cache directory."),
    ] = None,
    offline: Annotated[
        bool,
        typer.Option("--offline", help="Require a pre-cached model; never download."),
    ] = False,
    as_json: Annotated[
        bool,
        typer.Option("--json", help="Emit a JSON object."),
    ] = False,
) -> None:
    """Hybrid FTS5 + sqlite-vec search fused with RRF."""

    target = _workspace(ctx, workspace)
    backend: FastEmbedBackend | None = None
    try:
        backend = FastEmbedBackend(
            model_name=model, cache_dir=cache_dir, offline=offline
        )
        response = search_library(
            target,
            query,
            allowed_refs=allowed_ref if allowed_ref else None,
            top_k=top_k,
            backend=backend,
        )
    except PaperFlowError as exc:
        console.print(Text(f"Error: {exc}", style="bold red"))
        raise typer.Exit(code=1) from exc
    finally:
        if backend is not None:
            backend.close()

    if as_json:
        payload = json.dumps(asdict(response), ensure_ascii=False, indent=2)
        console.print(Text(payload), soft_wrap=True)
        return

    console.print(Text(f"Applied whitelist: {response.applied_whitelist}"))
    console.print(
        f"Candidates: vector={response.vector_candidates} fts={response.fts_candidates}"
    )
    if not response.hits:
        console.print("No hits.")
        return
    table = Table(title="Hybrid search", expand=True)
    table.add_column("Rank", no_wrap=True)
    table.add_column("Cite key", no_wrap=True)
    table.add_column("Page", no_wrap=True)
    table.add_column("Vec", no_wrap=True)
    table.add_column("FTS", no_wrap=True)
    table.add_column("RRF", no_wrap=True)
    table.add_column("Snippet", overflow="fold")
    for rank, hit in enumerate(response.hits, 1):
        table.add_row(
            str(rank),
            hit.cite_key,
            str(hit.page_num),
            str(hit.vector_rank) if hit.vector_rank is not None else "-",
            str(hit.fts_rank) if hit.fts_rank is not None else "-",
            f"{hit.rrf_score:.6f}",
            Text(hit.snippet),
        )
    console.print(table)


@assets_app.command("register")
def assets_register(
    ctx: typer.Context,
    workspace: Annotated[
        Path | None,
        typer.Option("--workspace", "-w", help=_WORKSPACE_HELP),
    ] = None,
    manifest: Annotated[
        Path | None,
        typer.Option(
            "--manifest",
            help="Manifest path inside the workspace (default: artifacts/results_manifest.json).",
        ),
    ] = None,
    force: Annotated[
        bool,
        typer.Option(
            "--force",
            help="Re-lock a changed manifest explicitly; old artifact cards stay historical.",
        ),
    ] = False,
) -> None:
    """Validate and lock the experiment results manifest."""

    target = _workspace(ctx, workspace)
    try:
        result = register_results_manifest(target, manifest, force=force)
    except (PaperFlowError, sqlite3.Error) as exc:
        _print_asset_error(exc)
        raise typer.Exit(code=1) from exc

    if result.already_locked:
        console.print(Text("Results manifest already registered; existing lock preserved."))
    elif result.relocked:
        console.print(
            Text(
                "Results manifest re-locked. Existing artifact cards remain historical."
            )
        )
    else:
        console.print(Text("Results manifest registered and locked."))
    console.print(Text(f"Manifest: {result.manifest_path}"))
    console.print(Text(f"SHA-256:  {result.manifest_sha256}"))
    console.print(f"Assets: {result.asset_count}  Metrics: {result.metric_count}")


@assets_app.command("show")
def assets_show(
    ctx: typer.Context,
    workspace: Annotated[
        Path | None,
        typer.Option("--workspace", "-w", help=_WORKSPACE_HELP),
    ] = None,
    asset_id: Annotated[
        str | None,
        typer.Option("--asset-id", help="Exact asset id to show."),
    ] = None,
    query: Annotated[
        str | None,
        typer.Option("--query", help="Keyword query over asset and metric fields."),
    ] = None,
    as_json: Annotated[
        bool,
        typer.Option("--json", help="Emit the same JSON shape as get_asset_fact."),
    ] = False,
) -> None:
    """Show the locked experiment manifest by id or keyword query."""

    target = _workspace(ctx, workspace)
    try:
        facts = get_asset_facts(target, asset_id=asset_id, query=query)
    except (PaperFlowError, sqlite3.Error) as exc:
        _print_asset_error(exc)
        raise typer.Exit(code=1) from exc

    if as_json:
        console.print(
            Text(json.dumps(facts.to_dict(), ensure_ascii=False, indent=2)),
            soft_wrap=True,
        )
        return

    table = Table(title="Locked experiment manifest", expand=True)
    table.add_column("Asset", no_wrap=True)
    table.add_column("Metric", no_wrap=True)
    table.add_column("Value", no_wrap=True)
    table.add_column("Unit", no_wrap=True)
    table.add_column("Stat method", overflow="fold")
    table.add_column("Source", overflow="fold")
    for asset in facts.assets:
        metrics = asset["metrics"]
        if not metrics:
            table.add_row(
                Text(str(asset["asset_id"])),
                "-",
                "-",
                "-",
                Text(str(asset["description"])),
                Text(str(asset["source_file"])),
            )
            continue
        for metric in metrics:
            table.add_row(
                Text(str(asset["asset_id"])),
                Text(str(metric["metric_key"])),
                f"{metric['value']:g}",
                Text(str(metric["unit"])),
                Text(str(metric["stat_method"])),
                Text(str(asset["source_file"])),
            )
    console.print(table)
    console.print(
        f"Locked: {facts.manifest_locked}  Assets: {len(facts.assets)}"
    )


@outline_app.command("baseline")
def outline_baseline(
    ctx: typer.Context,
    workspace: Annotated[
        Path | None,
        typer.Option("--workspace", "-w", help=_WORKSPACE_HELP),
    ] = None,
    outline: Annotated[
        Path | None,
        typer.Option("--outline", help="Outline YAML (default: prewrite/outline.yaml)."),
    ] = None,
    baseline: Annotated[
        Path | None,
        typer.Option(
            "--baseline",
            help="Baseline JSON (default: .paperflow/outline_baseline.json).",
        ),
    ] = None,
    force: Annotated[
        bool,
        typer.Option(
            "--force",
            help="Explicitly refresh an existing human-approved baseline.",
        ),
    ] = False,
    as_json: Annotated[
        bool,
        typer.Option("--json", help="Emit a machine-readable baseline summary."),
    ] = False,
) -> None:
    """Explicitly approve the current text outside all slot fences."""

    target = _workspace(ctx, workspace)
    try:
        path, model = write_outline_baseline(
            target,
            outline_path=outline,
            baseline_path=baseline,
            force=force,
        )
    except (PaperFlowError, OSError) as exc:
        if as_json:
            console.print(
                Text(
                    json.dumps(_outline_error_payload(exc), ensure_ascii=False, indent=2)
                ),
                soft_wrap=True,
            )
        else:
            _print_outline_error(exc)
        raise typer.Exit(code=1) from exc

    if as_json:
        console.print(
            Text(
                json.dumps(
                    {
                        "ok": True,
                        "baseline_path": str(path),
                        "draft_file": model.draft_file,
                        "outline_path": model.outline_path,
                        "source_sha256": model.source_sha256,
                        "protected_text_sha256": model.protected_text_sha256,
                        "approved_at": model.approved_at.isoformat(),
                    },
                    ensure_ascii=False,
                    indent=2,
                )
            ),
            soft_wrap=True,
        )
        return

    console.print(Text("Protected outline baseline approved."))
    console.print(Text(f"Baseline: {path}"))
    console.print(Text(f"Draft:    {model.draft_file}"))
    console.print(Text(f"Protected SHA-256: {model.protected_text_sha256}"))
    console.print(Text(f"Source SHA-256:    {model.source_sha256}"))


@outline_app.command("compile")
def outline_compile(
    ctx: typer.Context,
    workspace: Annotated[
        Path | None,
        typer.Option("--workspace", "-w", help=_WORKSPACE_HELP),
    ] = None,
    outline: Annotated[
        Path | None,
        typer.Option("--outline", help="Outline YAML (default: prewrite/outline.yaml)."),
    ] = None,
    baseline: Annotated[
        Path | None,
        typer.Option(
            "--baseline",
            help="Baseline JSON (default: .paperflow/outline_baseline.json).",
        ),
    ] = None,
    as_json: Annotated[
        bool,
        typer.Option("--json", help="Emit a machine-readable compile report."),
    ] = False,
) -> None:
    """Validate fences, protected baseline, budgets and citation whitelists."""

    target = _workspace(ctx, workspace)
    try:
        result = compile_outline(
            target,
            outline_path=outline,
            baseline_path=baseline,
        )
    except (PaperFlowError, OSError) as exc:
        if as_json:
            console.print(
                Text(
                    json.dumps(_outline_error_payload(exc), ensure_ascii=False, indent=2)
                ),
                soft_wrap=True,
            )
        else:
            _print_outline_error(exc)
        raise typer.Exit(code=1) from exc

    if as_json:
        console.print(
            Text(json.dumps(result.to_dict(), ensure_ascii=False, indent=2)),
            soft_wrap=True,
        )
        return

    console.print(Text("Outline compiled."))
    console.print(Text(f"Draft:     {result.draft_file}"))
    console.print(Text(f"Baseline:  {result.baseline_path}"))
    console.print(Text(f"Protected SHA-256: {result.protected_text_sha256}"))
    table = Table(title="Slot budgets", expand=True)
    table.add_column("Slot", no_wrap=True)
    table.add_column("Lang", no_wrap=True)
    table.add_column("Count", no_wrap=True)
    table.add_column("Budget", no_wrap=True)
    table.add_column("Unit", no_wrap=True)
    table.add_column("Citations", overflow="fold")
    for slot in result.slots:
        table.add_row(
            slot.slot_id,
            slot.language.value,
            str(slot.count),
            str(slot.budget),
            slot.unit,
            ", ".join(slot.citations) or "-",
        )
    console.print(table)


@agent_app.command("expand")
def agent_expand(
    ctx: typer.Context,
    slot_id: Annotated[str, typer.Argument(help="Slot id to expand.")],
    workspace: Annotated[
        Path | None,
        typer.Option("--workspace", "-w", help=_WORKSPACE_HELP),
    ] = None,
    runtime: Annotated[
        Path | None,
        typer.Option(
            "--runtime",
            help="Agent runtime YAML (default: .paperflow/runtime.yaml).",
        ),
    ] = None,
    baseline: Annotated[
        Path | None,
        typer.Option(
            "--baseline",
            help="Protected baseline (default: .paperflow/outline_baseline.json).",
        ),
    ] = None,
    outline: Annotated[
        Path | None,
        typer.Option("--outline", help="Outline YAML (default: prewrite/outline.yaml)."),
    ] = None,
    dry_run: Annotated[
        bool,
        typer.Option(
            "--dry-run",
            help="Run the Agent and validate the candidate without publishing it.",
        ),
    ] = False,
    as_json: Annotated[
        bool,
        typer.Option("--json", help="Emit a machine-readable expansion report."),
    ] = False,
) -> None:
    """Run one local Agent CLI expansion and deliver only a valid candidate."""

    target = _workspace(ctx, workspace)
    try:
        result = expand_slot(
            target,
            slot_id,
            runtime_path=runtime,
            baseline_path=baseline,
            outline_path=outline,
            dry_run=dry_run,
        )
    except (PaperFlowError, OSError) as exc:
        if as_json:
            console.print(
                Text(
                    json.dumps(_expansion_error_payload(exc), ensure_ascii=False, indent=2)
                ),
                soft_wrap=True,
            )
        else:
            _print_expansion_error(exc)
        raise typer.Exit(code=1) from exc

    if as_json:
        console.print(
            Text(json.dumps(result.to_dict(), ensure_ascii=False, indent=2)),
            soft_wrap=True,
        )
        return

    console.print(Text("Slot expansion validated."))
    console.print(Text(f"Slot:      {result.slot_id}"))
    console.print(Text(f"Draft:     {result.draft_path}"))
    console.print(Text(f"Candidate: {result.candidate_path}"))
    console.print(Text(f"Run dir:   {result.run.run_dir}"))
    console.print(
        f"Budget:    {result.after.count}/{result.after.budget} {result.after.unit}"
    )
    console.print(
        f"Published: {result.published}  Dry run: {result.dry_run}  "
        f"Agent exit: {result.run.exit_code}"
    )
    console.print(Text(f"Before SHA-256: {result.before_content_hash}"))
    console.print(Text(f"After SHA-256:  {result.after_content_hash}"))


@migrate_app.command("run")
def migrate_run(
    ctx: typer.Context,
    branch: Annotated[
        str,
        typer.Option("--branch", help="Candidate submission Git branch."),
    ] = "submission/elsarticle",
    template: Annotated[
        Path,
        typer.Option("--template", help="Pandoc LaTeX template with a journal class."),
    ] = Path("prewrite") / "elsarticle-pandoc.tex",
    workspace: Annotated[
        Path | None,
        typer.Option("--workspace", "-w", help=_WORKSPACE_HELP),
    ] = None,
    draft: Annotated[
        Path | None,
        typer.Option("--draft", help="Markdown draft (default: outline draft_file)."),
    ] = None,
    submission_dir: Annotated[
        Path | None,
        typer.Option(
            "--submission-dir",
            help="New directory under submissions/ (default: submissions/<branch-slug>).",
        ),
    ] = None,
    document_class: Annotated[
        str | None,
        typer.Option(
            "--document-class",
            help="Require this class in the template.",
        ),
    ] = None,
    papilot_source: Annotated[
        Path | None,
        typer.Option(
            "--papilot-source",
            help="Papilot source checkout containing bin/papilot.mjs.",
        ),
    ] = None,
    papilot_port: Annotated[
        int | None,
        typer.Option("--papilot-port", help="Papilot local port (default: free port)."),
    ] = None,
    papilot_timeout: Annotated[
        int,
        typer.Option("--papilot-timeout", min=1, help="Seconds to wait for Papilot."),
    ] = 120,
    force: Annotated[
        bool,
        typer.Option("--force", help="Reuse an existing branch with a fresh submission directory."),
    ] = False,
    as_json: Annotated[
        bool,
        typer.Option("--json", help="Emit a machine-readable migration report."),
    ] = False,
) -> None:
    """Run the F1 checklist and only then mark LaTeX as source of truth."""

    target = _workspace(ctx, workspace)
    try:
        run = run_migration(
            target,
            branch=branch,
            template=template,
            draft=draft,
            submission_dir=submission_dir,
            document_class=document_class,
            papilot_source=papilot_source,
            papilot_port=papilot_port,
            papilot_timeout=papilot_timeout,
            force=force,
        )
    except (PaperFlowError, OSError) as exc:
        if as_json:
            console.print(
                Text(
                    json.dumps(_migration_error_payload(exc), ensure_ascii=False, indent=2)
                ),
                soft_wrap=True,
            )
        else:
            _print_migration_error(exc)
        raise typer.Exit(code=1) from exc

    if as_json:
        console.print(
            Text(json.dumps(run.to_dict(), ensure_ascii=False, indent=2)),
            soft_wrap=True,
        )
    else:
        _render_migration_run(run)
    if not run.ok:
        raise typer.Exit(code=1)


@word_app.command("export")
def word_export(
    ctx: typer.Context,
    workspace: Annotated[
        Path | None,
        typer.Option("--workspace", "-w", help=_WORKSPACE_HELP),
    ] = None,
    draft: Annotated[
        Path | None,
        typer.Option("--draft", help="Markdown draft (default: outline draft_file)."),
    ] = None,
    output: Annotated[
        Path | None,
        typer.Option(
            "--output",
            help="DOCX output (default: submissions/<draft_stem>_advisor.docx).",
        ),
    ] = None,
    baseline: Annotated[
        Path | None,
        typer.Option(
            "--baseline",
            help="Baseline JSON (default: .paperflow/word_baselines/<docx_stem>.json).",
        ),
    ] = None,
    pandoc: Annotated[
        Path | None,
        typer.Option(
            "--pandoc",
            help="Pandoc executable (default: PATH or a standard Windows install).",
        ),
    ] = None,
    force: Annotated[
        bool,
        typer.Option("--force", help="Replace an existing DOCX and baseline."),
    ] = False,
    as_json: Annotated[
        bool,
        typer.Option("--json", help="Emit a machine-readable export summary."),
    ] = False,
) -> None:
    """Export an advisor DOCX with hidden pf_slot_<slot_id> bookmarks."""

    target = _workspace(ctx, workspace)
    try:
        result = export_word_docx(
            target,
            draft=draft,
            output=output,
            baseline=baseline,
            pandoc=pandoc,
            force=force,
        )
    except (PaperFlowError, OSError) as exc:
        if as_json:
            console.print(
                Text(
                    json.dumps(_word_error_payload(exc), ensure_ascii=False, indent=2)
                ),
                soft_wrap=True,
            )
        else:
            _print_word_error(exc)
        raise typer.Exit(code=1) from exc

    if as_json:
        console.print(
            Text(json.dumps(result.to_dict(), ensure_ascii=False, indent=2)),
            soft_wrap=True,
        )
        return

    console.print(Text("Advisor DOCX exported."))
    console.print(Text(f"DOCX: {result.docx_path}"))
    console.print(Text(f"Baseline: {result.baseline_path}"))
    console.print(Text(f"Pandoc: {result.baseline.pandoc_version}"))
    console.print(
        "Slots: " + ", ".join(slot.slot_id for slot in result.baseline.slots)
    )
    console.print(Text(f"Protected SHA-256: {result.baseline.protected_text_sha256}"))
    console.print(Text(f"DOCX SHA-256:      {result.baseline.docx_sha256}"))


@word_app.command("import")
def word_import(
    ctx: typer.Context,
    docx: Annotated[
        Path,
        typer.Option("--docx", help="Word-saved reviewed .docx inside the workspace."),
    ],
    workspace: Annotated[
        Path | None,
        typer.Option("--workspace", "-w", help=_WORKSPACE_HELP),
    ] = None,
    baseline: Annotated[
        Path | None,
        typer.Option(
            "--baseline",
            help="D1 baseline JSON (default: .paperflow/word_baselines/<docx_stem>.json).",
        ),
    ] = None,
    as_json: Annotated[
        bool,
        typer.Option("--json", help="Emit a machine-readable import report."),
    ] = False,
) -> None:
    """Import Word comments and tracked revisions as pending proposals."""

    target = _workspace(ctx, workspace)
    try:
        report = import_word_proposals(target, docx, baseline=baseline)
    except (PaperFlowError, OSError, sqlite3.Error) as exc:
        if as_json:
            console.print(
                Text(
                    json.dumps(_word_error_payload(exc), ensure_ascii=False, indent=2)
                ),
                soft_wrap=True,
            )
        else:
            _print_word_error(exc)
        raise typer.Exit(code=1) from exc

    if as_json:
        console.print(
            Text(json.dumps(report.to_dict(), ensure_ascii=False, indent=2)),
            soft_wrap=True,
        )
        return

    console.print(Text("Word review imported."))
    console.print(Text(f"Import: {report.import_id}"))
    console.print(Text(f"DOCX: {report.docx_path}"))
    console.print(Text(f"Baseline: {report.baseline_path}"))
    counts = report.to_dict()
    console.print(
        f"Inserted: {report.inserted}  Skipped: {report.skipped}  "
        f"Mapped: {counts['mapped']}  "
        f"Protected: {counts['protected']}  "
        f"Unmapped: {counts['unmapped']}"
    )
    for warning in report.warnings:
        console.print(Text(f"Warning: {warning}", style="yellow"))


@word_app.command("proposals")
def word_proposals(
    ctx: typer.Context,
    workspace: Annotated[
        Path | None,
        typer.Option("--workspace", "-w", help=_WORKSPACE_HELP),
    ] = None,
    status: Annotated[
        str | None,
        typer.Option("--status", help="Filter by pending, accepted or rejected."),
    ] = None,
    as_json: Annotated[
        bool,
        typer.Option("--json", help="Emit proposals as JSON."),
    ] = False,
) -> None:
    """List imported Word proposals awaiting human review."""

    target = _workspace(ctx, workspace)
    try:
        proposals = list_word_proposals(target, status=status)
    except (PaperFlowError, OSError, sqlite3.Error) as exc:
        if as_json:
            console.print(
                Text(
                    json.dumps(_word_error_payload(exc), ensure_ascii=False, indent=2)
                ),
                soft_wrap=True,
            )
        else:
            _print_word_error(exc)
        raise typer.Exit(code=1) from exc

    if as_json:
        console.print(
            Text(
                json.dumps(
                    {
                        "ok": True,
                        "proposals": [
                            proposal.model_dump(mode="json")
                            for proposal in proposals
                        ],
                    },
                    ensure_ascii=False,
                    indent=2,
                )
            ),
            soft_wrap=True,
        )
        return

    if not proposals:
        console.print("No Word proposals.")
        return
    for proposal in proposals:
        console.print(
            Text(
                f"{proposal.proposal_id}  {proposal.kind.value}  "
                f"{proposal.mapping_status.value}  {proposal.status.value}"
            )
        )
        console.print(
            f"  slots: {', '.join(proposal.affected_slots) or '-'}  "
            f"author: {proposal.author or '-'}"
        )
        content = (
            proposal.anchor_text
            if proposal.kind.value != "comment"
            else proposal.proposed_text
        )
        console.print(Text(f"  content: {content}", overflow="fold"))
        if proposal.mapping_reason:
            console.print(Text(f"  mapping: {proposal.mapping_reason}", overflow="fold"))
        console.print()


@word_app.command("approve")
def word_approve(
    ctx: typer.Context,
    proposal: Annotated[
        str,
        typer.Option("--proposal", help="Proposal UUID from `pf word proposals`."),
    ],
    workspace: Annotated[
        Path | None,
        typer.Option("--workspace", "-w", help=_WORKSPACE_HELP),
    ] = None,
    replacement: Annotated[
        str | None,
        typer.Option(
            "--replacement",
            help="Human-approved replacement text for a Word comment.",
        ),
    ] = None,
    refresh_baseline: Annotated[
        bool,
        typer.Option(
            "--refresh-baseline",
            help="Explicitly refresh the protected baseline after a protected edit.",
        ),
    ] = False,
    acknowledge: Annotated[
        bool,
        typer.Option(
            "--acknowledge",
            help="Close a comment/unmapped item without changing the draft.",
        ),
    ] = False,
    as_json: Annotated[
        bool,
        typer.Option("--json", help="Emit a machine-readable approval result."),
    ] = False,
) -> None:
    """Approve one pending proposal and apply its accepted change."""

    target = _workspace(ctx, workspace)
    try:
        result = approve_word_proposal(
            target,
            proposal,
            replacement=replacement,
            refresh_baseline=refresh_baseline,
            acknowledge=acknowledge,
        )
    except (PaperFlowError, OSError, sqlite3.Error) as exc:
        if as_json:
            console.print(
                Text(
                    json.dumps(_word_error_payload(exc), ensure_ascii=False, indent=2)
                ),
                soft_wrap=True,
            )
        else:
            _print_word_error(exc)
        raise typer.Exit(code=1) from exc

    if as_json:
        console.print(
            Text(json.dumps(result.to_dict(), ensure_ascii=False, indent=2)),
            soft_wrap=True,
        )
        return

    console.print(Text(result.message))
    console.print(
        f"Draft changed: {result.draft_changed}  "
        f"Outline changed: {result.outline_changed}  "
        f"Baseline refreshed: {result.baseline_refreshed}"
    )


@word_app.command("reject")
def word_reject(
    ctx: typer.Context,
    proposal: Annotated[
        str,
        typer.Option("--proposal", help="Proposal UUID from `pf word proposals`."),
    ],
    workspace: Annotated[
        Path | None,
        typer.Option("--workspace", "-w", help=_WORKSPACE_HELP),
    ] = None,
    as_json: Annotated[
        bool,
        typer.Option("--json", help="Emit a machine-readable rejection result."),
    ] = False,
) -> None:
    """Reject a pending proposal without touching the draft or baseline."""

    target = _workspace(ctx, workspace)
    try:
        result = reject_word_proposal(target, proposal)
    except (PaperFlowError, OSError, sqlite3.Error) as exc:
        if as_json:
            console.print(
                Text(
                    json.dumps(_word_error_payload(exc), ensure_ascii=False, indent=2)
                ),
                soft_wrap=True,
            )
        else:
            _print_word_error(exc)
        raise typer.Exit(code=1) from exc

    if as_json:
        console.print(
            Text(
                json.dumps(
                    {
                        "ok": True,
                        "proposal_id": str(result.proposal_id),
                        "status": result.status.value,
                    },
                    ensure_ascii=False,
                    indent=2,
                )
            ),
            soft_wrap=True,
        )
        return
    console.print(Text(f"Rejected proposal {result.proposal_id}."))


@mcp_app.command("serve")
def mcp_serve(
    ctx: typer.Context,
    workspace: Annotated[
        Path | None,
        typer.Option("--workspace", "-w", help=_WORKSPACE_HELP),
    ] = None,
    slot: Annotated[
        str | None,
        typer.Option("--slot", help="Bind a slot_id; single-slot outlines infer it."),
    ] = None,
    read_only: Annotated[
        bool, typer.Option("--read-only", help="Expose evidence lookups only."),
    ] = False,
    figures_only: Annotated[bool, typer.Option("--figures-only")] = False,
    figure_auth: Annotated[
        Path | None,
        typer.Option("--figure-auth", help="Optional task-scoped figure authorization file."),
    ] = None,
) -> None:
    """Serve PaperFlow MCP tools on stdio for a bound workspace/slot."""

    target = _workspace(ctx, workspace)
    try:
        serve_mcp(
            target, slot, read_only=read_only, figure_auth=figure_auth, figures_only=figures_only
        )
    except PaperFlowError as exc:
        typer.echo(f"MCP server error: {exc}", err=True)
        raise typer.Exit(code=1) from exc


@web_app.command("serve")
def web_serve(
    ctx: typer.Context,
    workspace: Annotated[
        Path | None,
        typer.Option("--workspace", "-w", help=_WORKSPACE_HELP),
    ] = None,
    port: Annotated[
        int,
        typer.Option("--port", help="Loopback port for the workbench.", min=1, max=65535),
    ] = 8765,
    offline: Annotated[
        bool,
        typer.Option(
            "--offline",
            help="Require the cached FastEmbed model; never download during index/search.",
        ),
    ] = False,
    papilot_source: Annotated[
        Path | None,
        typer.Option("--papilot-source", help="Local Papilot source directory for handoffs."),
    ] = None,
    desktop_session: Annotated[
        str | None, typer.Option(help="Use the desktop stdio readiness protocol."),
    ] = None,
    desktop_init: Annotated[
        bool, typer.Option(help="Initialize a missing workspace after desktop confirmation."),
    ] = False,
    dist_dir: Annotated[
        Path | None, typer.Option(help="Directory containing the desktop workbench assets."),
    ] = None,
) -> None:
    """Serve the workspace workbench on http://127.0.0.1:<port>/."""

    target = _workspace(ctx, workspace)
    if desktop_session is not None:
        from paperflow.api.desktop import serve_desktop

        serve_desktop(
            target.resolve(),
            session_id=desktop_session,
            initialize=desktop_init,
            offline=offline,
            papilot_source=papilot_source,
            dist_dir=dist_dir,
        )
        return
    if desktop_init:
        raise typer.BadParameter("--desktop-init requires --desktop-session.")
    if dist_dir is not None:
        raise typer.BadParameter("--dist-dir requires --desktop-session.")
    try:
        from paperflow.api import serve as serve_web
    except ModuleNotFoundError as exc:
        if exc.name in {"fastapi", "starlette", "uvicorn"}:
            console.print(
                Text(
                    "Web dependencies are not installed. Run `uv sync --extra web`.",
                    style="bold red",
                )
            )
            raise typer.Exit(code=1) from exc
        raise
    console.print(Text(f"PaperFlow web workbench: http://127.0.0.1:{port}/"))
    console.print(Text(f"Workspace: {target}"))
    console.print(Text(f"Offline model mode: {'on' if offline else 'off'}"))
    try:
        serve_web(target, port=port, offline=offline, papilot_source=papilot_source)
    except ModuleNotFoundError as exc:
        if exc.name in {"fastapi", "starlette", "uvicorn"}:
            console.print(
                Text(
                    "Web dependencies are not installed. Run `uv sync --extra web`.",
                    style="bold red",
                )
            )
            raise typer.Exit(code=1) from exc
        raise
    except OSError as exc:
        console.print(Text(f"Could not start the web server: {exc}", style="bold red"))
        raise typer.Exit(code=1) from exc


@db_app.command("migrate")
def db_migrate(
    ctx: typer.Context,
    workspace: _RebuttalWorkspace = None,
    json_output: Annotated[bool, typer.Option("--json", help="Emit JSON output.")] = False,
) -> None:
    """Upgrade workspace SQLite incrementally to latest v2 schema with WAL backup."""

    target = _workspace(ctx, workspace)
    try:
        result = ensure_v2_m3_schema(target)
    except (DbMigrationError, PaperFlowError) as exc:
        if json_output:
            typer.echo(
                json.dumps(
                    {
                        "ok": False,
                        "error_code": getattr(exc, "code", "ERR_DB"),
                        "message": str(exc),
                        "hint": getattr(exc, "hint", ""),
                    },
                    ensure_ascii=False,
                    indent=2,
                ),
                err=True,
            )
        else:
            console.print(Text(f"Error: {exc}", style="bold red"))
        raise typer.Exit(code=1) from exc

    if json_output:
        typer.echo(
            json.dumps(
                {
                    "ok": True,
                    "workspace": str(result.workspace),
                    "database_path": str(result.database_path),
                    "schema_version": result.schema_version,
                    "v2_schema_version": result.v2_schema_version,
                    "already_upgraded": result.already_upgraded,
                    "backup_path": str(result.backup_path) if result.backup_path else None,
                    "tables_created": list(result.tables_created),
                },
                ensure_ascii=False,
                indent=2,
            )
        )
    else:
        console.print(
            Text(
                f"SQLite v2 schema={result.v2_schema_version} "
                f"(v1 schema_version={result.schema_version}).",
                style="green",
            )
        )


@db_app.command("downgrade")
def db_downgrade(
    ctx: typer.Context,
    to: Annotated[int, typer.Option("--to", help="Target schema version (only 1 supported).")],
    workspace: _RebuttalWorkspace = None,
    json_output: Annotated[bool, typer.Option("--json", help="Emit JSON output.")] = False,
) -> None:
    """Losslessly archive v2 tables and downgrade workspace SQLite to v1."""

    target = _workspace(ctx, workspace)
    try:
        result = downgrade_v2_to_v1(target, to_version=to)
    except (DbMigrationError, PaperFlowError) as exc:
        if json_output:
            typer.echo(
                json.dumps(
                    {
                        "ok": False,
                        "error_code": getattr(exc, "code", "ERR_DB"),
                        "message": str(exc),
                        "hint": getattr(exc, "hint", ""),
                    },
                    ensure_ascii=False,
                    indent=2,
                ),
                err=True,
            )
        else:
            console.print(Text(f"Error: {exc}", style="bold red"))
        raise typer.Exit(code=1) from exc

    if json_output:
        typer.echo(
            json.dumps(
                {
                    "ok": True,
                    "workspace": str(result.workspace),
                    "schema_version": result.schema_version,
                    "v2_schema_version": result.v2_schema_version,
                    "backup_path": str(result.backup_path),
                    "archive_path": str(result.archive_path),
                    "dropped_tables": list(result.dropped_tables),
                },
                ensure_ascii=False,
                indent=2,
            )
        )
    else:
        console.print(
            Text(
                f"Downgraded to v1; v2 data archived at {result.archive_path}",
                style="green",
            )
        )


@db_app.command("restore-v1")
def db_restore_v1(
    ctx: typer.Context,
    confirm_data_loss: Annotated[
        str,
        typer.Option(
            "--confirm-data-loss",
            help="Must be RESTORE_V1_BACKUP to confirm discarding post-upgrade records.",
        ),
    ],
    workspace: _RebuttalWorkspace = None,
    json_output: Annotated[bool, typer.Option("--json", help="Emit JSON output.")] = False,
) -> None:
    """Extreme recovery: restore pre-upgrade .v1.bak after preserving current DB."""

    target = _workspace(ctx, workspace)
    try:
        result = restore_v1_backup(target, confirm=confirm_data_loss)
    except (DbMigrationError, PaperFlowError) as exc:
        if json_output:
            typer.echo(
                json.dumps(
                    {
                        "ok": False,
                        "error_code": getattr(exc, "code", "ERR_DB"),
                        "message": str(exc),
                        "hint": getattr(exc, "hint", ""),
                    },
                    ensure_ascii=False,
                    indent=2,
                ),
                err=True,
            )
        else:
            console.print(Text(f"Error: {exc}", style="bold red"))
        raise typer.Exit(code=1) from exc

    if json_output:
        typer.echo(
            json.dumps(
                {
                    "ok": True,
                    "workspace": str(result.workspace),
                    "restored_from": str(result.restored_from),
                    "damaged_backup_path": str(result.damaged_backup_path),
                    "backup_at": result.backup_at,
                },
                ensure_ascii=False,
                indent=2,
            )
        )
    else:
        console.print(
            Text(
                f"Restored from {result.restored_from} (backup_at={result.backup_at}).",
                style="yellow",
            )
        )


@app.command()
def version(
    workspace: Annotated[
        Path | None,
        typer.Option("--workspace", "-w", help=_WORKSPACE_HELP),
    ] = None,
) -> None:
    """Print the PaperFlow version."""

    console.print(__version__)


def _print_asset_error(exc: Exception) -> None:
    console.print(Text(f"Error: {exc}", style="bold red"))
    if isinstance(exc, AssetError) and exc.hint:
        console.print(Text(f"Hint: {exc.hint}", style="yellow"))


def _print_word_error(exc: Exception) -> None:
    console.print(Text(f"Error: {exc}", style="bold red"))
    if isinstance(exc, WordBridgeError) and exc.hint:
        console.print(Text(f"Hint: {exc.hint}", style="yellow"))


def _print_outline_error(exc: Exception) -> None:
    console.print(Text(f"Error: {exc}", style="bold red"))
    if isinstance(exc, OutlineCompileError) and exc.hint:
        console.print(Text(f"Hint: {exc.hint}", style="yellow"))


def _outline_error_payload(exc: Exception) -> dict[str, object]:
    if isinstance(exc, OutlineCompileError):
        payload = exc.to_dict()
        details = exc.details
        unauthorized = details.get("unauthorized_citations")
        if isinstance(unauthorized, list):
            payload["unauthorized_citations"] = unauthorized
        return payload
    return {
        "ok": False,
        "error_code": "ERR_OUTLINE_FAILED",
        "message": str(exc),
        "hint": "",
    }


def _print_expansion_error(exc: Exception) -> None:
    console.print(Text(f"Error: {exc}", style="bold red"))
    if isinstance(exc, (AgentRunError, ExpansionError)) and exc.hint:
        console.print(Text(f"Hint: {exc.hint}", style="yellow"))


def _expansion_error_payload(exc: Exception) -> dict[str, object]:
    if isinstance(exc, (AgentRunError, ExpansionError)):
        return exc.to_dict()
    return {
        "ok": False,
        "error_code": "ERR_EXPANSION_FAILED",
        "message": str(exc),
        "hint": "",
    }


def _print_migration_error(exc: Exception) -> None:
    console.print(Text(f"Error: {exc}", style="bold red"))
    if isinstance(exc, MigrationError) and exc.hint:
        console.print(Text(f"Hint: {exc.hint}", style="yellow"))


def _migration_error_payload(exc: Exception) -> dict[str, object]:
    if isinstance(exc, MigrationError):
        return exc.to_dict()
    return {
        "ok": False,
        "error_code": "ERR_MIGRATION_FAILED",
        "message": str(exc),
        "hint": "",
    }


def _render_migration_run(run: MigrationRun) -> None:
    report = run.report
    console.print(Text("Journal migration report"))
    console.print(Text(f"Branch:     {report.branch}"))
    console.print(Text(f"Submission: {run.submission_dir}"))
    console.print(Text(f"Template:   {report.template_path}"))
    console.print(Text(f"Class:      {report.document_class} {report.class_version}"))
    console.print(Text(f"Pandoc:     {report.pandoc_version}"))
    table = Table(title="Before / after counts", expand=True)
    table.add_column("Object", no_wrap=True)
    table.add_column("Markdown", no_wrap=True)
    table.add_column("LaTeX", no_wrap=True)
    for label, source, latex in (
        ("formulas", report.source.formulas, report.latex.formulas),
        ("figures", report.source.figures, report.latex.figures),
        ("tables", report.source.tables, report.latex.tables),
        ("citations", report.source.citations, report.latex.citations),
        ("cross-refs", report.source.cross_references, report.latex.cross_references),
    ):
        table.add_row(label, str(source), str(latex))
    console.print(table)
    console.print(
        f"Compile: exit={report.compile.exit_code} ok={report.compile.ok} "
        f"undefined_refs={len(report.compile.undefined_references)} "
        f"undefined_cites={len(report.compile.undefined_citations)}"
    )
    console.print(
        f"Papilot: ok={report.papilot.ok} method={report.papilot.method} "
        f"version={report.papilot.version or '-'} "
        f"project={report.papilot.project_id or '-'}"
    )
    for issue in report.compile.undefined_references + report.compile.undefined_citations:
        console.print(
            Text(
                f"  {issue.kind}: {issue.key} at {issue.file}:{issue.line or '?'}",
                style="yellow",
            )
        )
    for difference in report.differences:
        console.print(Text(f"  {difference.kind}: {difference.message}", style="yellow"))
    for reason in report.failure_reasons:
        console.print(Text(f"  {reason}", style="red"))
    if report.latex_source_of_truth:
        console.print(Text("LaTeX is now the source of truth for this branch.", style="bold green"))
    else:
        console.print(
            Text("Checklist incomplete; Markdown remains the source of truth.", style="bold yellow")
        )
    if run.handoff_commit:
        console.print(Text(f"Handoff commit: {run.handoff_commit}"))
    console.print(Text(f"Report: {run.report_path}"))


def _word_error_payload(exc: Exception) -> dict[str, object]:
    return {
        "ok": False,
        "error_code": getattr(exc, "code", "ERR_WORD_FAILED"),
        "message": str(exc),
        "hint": getattr(exc, "hint", ""),
    }


def _workspace(ctx: typer.Context, local: Path | None) -> Path:
    if local is not None:
        return local
    if ctx.obj is not None and ctx.obj.get("workspace") is not None:
        return Path(ctx.obj["workspace"])
    return resolve_workspace()


@app.command("demo")
def demo_command(
    ctx: typer.Context,
    workspace: Annotated[
        Path | None,
        typer.Option("--workspace", "-w", help="Directory for the self-contained demo paper."),
    ] = None,
    port: Annotated[
        int,
        typer.Option("--port", help="Loopback port for the demo workbench.", min=1, max=65535),
    ] = 8765,
    force: Annotated[
        bool,
        typer.Option(
            "--force",
            help="Create an isolated demo subfolder if the workspace already contains files.",
        ),
    ] = False,
    no_serve: Annotated[
        bool,
        typer.Option(
            "--no-serve",
            help="Bootstrap the demo workspace on disk without starting the web server.",
        ),
    ] = False,
    json_output: Annotated[
        bool,
        typer.Option("--json", help="Emit machine-readable JSON output."),
    ] = False,
) -> None:
    """Create and launch a zero-dependency PaperFlow v2.0 interactive demo paper."""

    from paperflow.demo import DemoError, bootstrap_demo_workspace

    target = workspace if workspace is not None else _workspace(ctx, None)
    try:
        result = bootstrap_demo_workspace(target, force=force)
    except DemoError as exc:
        if json_output:
            typer.echo(
                json.dumps(
                    {"ok": False, "error_code": exc.code, "message": str(exc), "hint": exc.hint},
                    ensure_ascii=False,
                    indent=2,
                )
            )
        else:
            console.print(Text(f"{exc.code}: {exc}", style="bold red"))
            if exc.hint:
                console.print(exc.hint)
        raise typer.Exit(code=1) from exc

    if json_output:
        typer.echo(json.dumps(result.to_dict(), ensure_ascii=False, indent=2))
        if no_serve:
            return
    else:
        console.print(Text(f"Demo workspace ready: {result.workspace}", style="bold green"))
        if result.isolated_subdir:
            console.print("Preserved existing files using an isolated demo subdirectory.")
        console.print(Text(f"Demo URL: http://127.0.0.1:{port}/"))

    if no_serve:
        return

    try:
        from paperflow.api import serve as serve_web
    except ModuleNotFoundError as exc:
        if exc.name in {"fastapi", "starlette", "uvicorn"}:
            console.print(
                Text("Web dependencies missing. Run `uv sync --extra web`.", style="bold red")
            )
            raise typer.Exit(code=1) from exc
        raise
    serve_web(result.workspace, port=port, offline=True)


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

    if report.features:
        features = Table(title="Desktop feature prerequisites", expand=True)
        features.add_column("Feature", no_wrap=True)
        features.add_column("Status", no_wrap=True)
        features.add_column("Detail", overflow="fold")
        for check in report.features:
            features.add_row(check.name, _status_text(check.status), Text(check.detail))
        console.print(features)

    core_failures = [check.name for check in report.checks if check.required and not check.passed]
    if report.ok:
        console.print(Text("Doctor checks passed.", style="bold green"))
        if report.strict:
            console.print("Git, Pandoc, and the Papilot command are usable.")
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
