from __future__ import annotations

import asyncio
import json
import os
import shutil
import sys
import tempfile
from pathlib import Path

import pytest
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

from paperflow.core.db import connect_database, init_workspace
from paperflow.engines.outline import read_slot_body
from paperflow.engines.refs import import_library
from paperflow.engines.search import FastEmbedBackend, index_library

REPO = Path(__file__).resolve().parents[1]
VERIFIER_FIXTURE = REPO / "tests" / "fixtures" / "verifier"
B4_FIXTURE = REPO / "tests" / "fixtures" / "b4"
CACHE = Path(
    os.environ.get(
        "FASTEMBED_CACHE_PATH",
        str(Path(tempfile.gettempdir()) / "fastembed_cache"),
    )
)
pytestmark = pytest.mark.skipif(
    not (CACHE / "models--intfloat--multilingual-e5-small").is_dir(),
    reason="FastEmbed E5-small cache is not pre-populated.",
)


def prepare_indexed(workspace: Path) -> tuple[str, str]:
    init_workspace(workspace)
    shutil.copytree(VERIFIER_FIXTURE, workspace / "refs", dirs_exist_ok=True)
    shutil.copytree(B4_FIXTURE, workspace, dirs_exist_ok=True)
    import_library(workspace)
    key = json.loads(
        (workspace / "refs" / "library.json").read_text(encoding="utf-8")
    )["items"][0]["citationKey"]
    with connect_database(workspace / ".paperflow" / "state.sqlite") as connection:
        connection.execute(
            "INSERT INTO references_meta"
            "(cite_key, title, authors_json, bibtex_raw, pdf_sha256, page_count) "
            "VALUES (?, ?, ?, ?, ?, ?)",
            ("decoy_key", "Decoy", "[]", "@misc{decoy_key}", "c" * 64, 1),
        )
        connection.execute(
            "INSERT INTO ref_pages"
            "(cite_key, pdf_sha256, page_num, raw_text, normalized_text) "
            "VALUES (?, ?, ?, ?, ?)",
            (
                "decoy_key",
                "c" * 64,
                1,
                "composite temperature decoy",
                "composite temperature decoy",
            ),
        )
    backend = FastEmbedBackend(offline=True)
    try:
        index_library(workspace, backend=backend)
    finally:
        backend.close()
    return key, read_slot_body(workspace, "discussion_1").content_hash


async def _call(
    session: ClientSession,
    name: str,
    arguments: dict[str, object],
) -> dict[str, object]:
    result = await session.call_tool(name, arguments)
    assert result.content, f"{name} returned no content"
    return json.loads(result.content[0].text)


def test_real_mcp_authorization_and_finalize_flow(workspace: Path) -> None:
    key, content_hash = prepare_indexed(workspace)
    env = os.environ.copy()
    env["PYTHONUTF8"] = "1"
    env["PYTHONIOENCODING"] = "utf-8"
    env["HF_HUB_OFFLINE"] = "1"
    env["TRANSFORMERS_OFFLINE"] = "1"
    params = StdioServerParameters(
        command=sys.executable,
        args=[
            "-m",
            "paperflow",
            "mcp",
            "serve",
            "--workspace",
            str(workspace),
            "--slot",
            "discussion_1",
        ],
        cwd=str(REPO),
        env=env,
    )

    async def exercise() -> None:
        async with stdio_client(params) as (read, write), ClientSession(read, write) as session:
                await session.initialize()
                listed = await session.list_tools()
                assert {tool.name for tool in listed.tools} == {
                    "search_library",
                    "read_ref_page",
                    "get_asset_fact",
                    "emit_evidence_card",
                    "finalize_slot_audit",
                    "sync_bibtex",
                }

                search = await _call(
                    session,
                    "search_library",
                    {"query": "composite temperature", "top_k": 5},
                )
                assert search["ok"] is True
                assert search["applied_whitelist"] == [key]
                assert {hit["cite_key"] for hit in search["hits"]} == {key}

                narrowed = await _call(
                    session,
                    "search_library",
                    {
                        "query": "composite temperature",
                        "allowed_refs": ["decoy_key"],
                    },
                )
                assert narrowed == {"ok": True, "applied_whitelist": [], "hits": []}

                read = await _call(
                    session,
                    "read_ref_page",
                    {"cite_key": key, "page": 1, "render_image": True},
                )
                assert read["ok"] is True
                assert Path(read["image_path"]).is_file()

                denied_read = await _call(
                    session,
                    "read_ref_page",
                    {"cite_key": "decoy_key", "page": 1, "render_image": True},
                )
                assert denied_read["ok"] is False
                assert denied_read["error_code"] == "ERR_REF_NOT_WHITELISTED"

                denied_card = await _call(
                    session,
                    "emit_evidence_card",
                    {
                        "card": {
                            "slot_id": "discussion_1",
                            "content_hash": content_hash,
                            "basis_type": "literature",
                            "status": "green",
                            "error_category": "none",
                            "claim_text": "A decoy claim.",
                            "claim_judgment": {
                                "supports_claim": True,
                                "reasoning": "Decoy.",
                            },
                            "literature_input": {
                                "cite_key": "decoy_key",
                                "page_num": 1,
                                "verbatim_quote": "composite temperature decoy",
                            },
                        }
                    },
                )
                assert denied_card["ok"] is False
                assert denied_card["error_code"] == "ERR_REF_NOT_WHITELISTED"

                missing = await _call(
                    session,
                    "finalize_slot_audit",
                    {"slot_id": "discussion_1", "content_hash": content_hash},
                )
                assert missing["ok"] is False
                assert missing["missing_citations"] == [key]

                green = await _call(
                    session,
                    "emit_evidence_card",
                    {
                        "card": {
                            "slot_id": "discussion_1",
                            "content_hash": content_hash,
                            "basis_type": "literature",
                            "status": "green",
                            "error_category": "none",
                            "claim_text": "The measured increase was positive.",
                            "claim_judgment": {
                                "supports_claim": True,
                                "reasoning": "The matched excerpt reports the value.",
                            },
                            "literature_input": {
                                "cite_key": key,
                                "page_num": 1,
                                "verbatim_quote": (
                                    "The measured increase was 1.2% "
                                    "in the primary window."
                                ),
                            },
                        }
                    },
                )
                assert green["ok"] is True

                no_orange = await _call(
                    session,
                    "finalize_slot_audit",
                    {"slot_id": "discussion_1", "content_hash": content_hash},
                )
                assert no_orange["ok"] is False
                assert no_orange["error_code"] == "ERR_MISSING_ORANGE_CARD"

                orange = await _call(
                    session,
                    "emit_evidence_card",
                    {
                        "card": {
                            "slot_id": "discussion_1",
                            "content_hash": content_hash,
                            "basis_type": "synthesis",
                            "status": "orange",
                            "error_category": "synthesis_risk",
                            "claim_text": "The regional result generalises to all basins.",
                            "claim_judgment": {
                                "supports_claim": False,
                                "reasoning": "Only one basin was sampled.",
                            },
                            "synthesis_input": {
                                "risk_type": "omitted_limitation",
                                "target_reasoning_step": "Generalising one basin to all basins.",
                                "reviewer_question": (
                                    "Which other basins were sampled in this study?"
                                ),
                                "suggested_fix": "Restrict the claim to the sampled basin.",
                            },
                        }
                    },
                )
                assert orange["ok"] is True

                passed = await _call(
                    session,
                    "finalize_slot_audit",
                    {"slot_id": "discussion_1", "content_hash": content_hash},
                )
                assert passed["ok"] is True
                assert passed["audit_status"] == "passed"
                assert passed["summary"] == {
                    "green": 1,
                    "yellow": 0,
                    "red": 0,
                    "orange": 1,
                }

                outline_path = workspace / "prewrite" / "outline.yaml"
                outline_before = outline_path.read_text(encoding="utf-8")
                outline_path.write_text(
                    outline_before.replace(f"- {key}", "- decoy_key"),
                    encoding="utf-8",
                    newline="\n",
                )
                revoked = await _call(
                    session,
                    "finalize_slot_audit",
                    {"slot_id": "discussion_1", "content_hash": content_hash},
                )
                assert revoked["ok"] is False
                assert revoked["error_code"] == "ERR_REF_NOT_WHITELISTED"
                assert key in revoked["unauthorized_citations"]
                outline_path.write_text(outline_before, encoding="utf-8", newline="\n")

                stale = await _call(
                    session,
                    "finalize_slot_audit",
                    {"slot_id": "discussion_1", "content_hash": "a" * 64},
                )
                assert stale["ok"] is False
                assert stale["error_code"] == "ERR_STALE_CONTENT"

                draft = workspace / "draft_md" / "draft.md"
                original = draft.read_text(encoding="utf-8")
                draft.write_text(
                    original.replace(f"[@{key}]", f"[@{key}; @decoy_key]"),
                    encoding="utf-8",
                    newline="\n",
                )
                changed = read_slot_body(workspace, "discussion_1")
                assert changed.content_hash != content_hash

                old_hash = await _call(
                    session,
                    "finalize_slot_audit",
                    {"slot_id": "discussion_1", "content_hash": content_hash},
                )
                assert old_hash["ok"] is False
                assert old_hash["error_code"] == "ERR_STALE_CONTENT"

                unauthorized = await _call(
                    session,
                    "finalize_slot_audit",
                    {"slot_id": "discussion_1", "content_hash": changed.content_hash},
                )
                assert unauthorized["ok"] is False
                assert unauthorized["error_code"] == "ERR_REF_NOT_WHITELISTED"
                assert "decoy_key" in unauthorized["unauthorized_citations"]

                # Restore the body before testing BibTeX synchronization.
                draft.write_text(original, encoding="utf-8", newline="\n")

                bib = await _call(
                    session,
                    "sync_bibtex",
                    {"cite_keys": [key], "target_bib": "draft_md/references.bib"},
                )
                assert bib["ok"] is True
                assert bib["added_keys"] == [key]
                assert (workspace / "draft_md" / "references.bib").is_file()

                bib_again = await _call(
                    session,
                    "sync_bibtex",
                    {"cite_keys": [key], "target_bib": "draft_md/references.bib"},
                )
                assert bib_again["added_keys"] == []
                assert bib_again["skipped_existing_keys"] == [key]

                bib_denied = await _call(
                    session,
                    "sync_bibtex",
                    {"cite_keys": ["decoy_key"], "target_bib": "draft_md/references.bib"},
                )
                assert bib_denied["ok"] is False
                assert bib_denied["error_code"] == "ERR_REF_NOT_WHITELISTED"

                asset = await _call(session, "get_asset_fact", {})
                assert asset["ok"] is False
                assert asset["error_code"] == "ERR_MANIFEST_NOT_LOCKED"

    asyncio.run(exercise())


def test_mcp_without_slot_reports_context_error(workspace: Path) -> None:
    init_workspace(workspace)
    env = os.environ.copy()
    env["PYTHONUTF8"] = "1"
    env["PYTHONIOENCODING"] = "utf-8"
    params = StdioServerParameters(
        command=sys.executable,
        args=["-m", "paperflow", "mcp", "serve", "--workspace", str(workspace)],
        cwd=str(REPO),
        env=env,
    )

    async def exercise() -> None:
        async with stdio_client(params) as (read, write), ClientSession(read, write) as session:
            await session.initialize()
            result = await _call(
                session, "search_library", {"query": "anything"}
            )
            assert result["ok"] is False
            assert result["error_code"] == "ERR_SLOT_CONTEXT"

            asset = await _call(session, "get_asset_fact", {})
            assert asset["ok"] is False
            assert asset["error_code"] == "ERR_SLOT_CONTEXT"

    asyncio.run(exercise())
