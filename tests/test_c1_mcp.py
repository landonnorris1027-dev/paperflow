from __future__ import annotations

import asyncio
import json
import os
import shutil
import sys
import tempfile
from contextlib import closing
from pathlib import Path
from typing import Any

import pytest
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

from paperflow.core.db import connect_database, init_workspace
from paperflow.engines.assets import register_results_manifest
from paperflow.engines.outline import read_slot_body
from paperflow.engines.refs import import_library
from paperflow.engines.search import FastEmbedBackend, index_library

REPO = Path(__file__).resolve().parents[1]
VERIFIER_FIXTURE = REPO / "tests" / "fixtures" / "verifier"
B4_FIXTURE = REPO / "tests" / "fixtures" / "b4"
C1_FIXTURE = REPO / "tests" / "fixtures" / "c1"
CACHE = Path(
    os.environ.get(
        "FASTEMBED_CACHE_PATH",
        str(Path(tempfile.gettempdir()) / "fastembed_cache"),
    )
)
HAS_INDEX_CACHE = (CACHE / "models--intfloat--multilingual-e5-small").is_dir()
STAT_METHOD = "OLS monthly composite (n=240, p<0.001)"


def prepare_workspace(workspace: Path, *, index: bool) -> tuple[str, str]:
    init_workspace(workspace)
    shutil.copytree(VERIFIER_FIXTURE, workspace / "refs", dirs_exist_ok=True)
    shutil.copytree(B4_FIXTURE, workspace, dirs_exist_ok=True)
    shutil.copytree(
        C1_FIXTURE / "artifacts",
        workspace / "artifacts",
        dirs_exist_ok=True,
    )
    import_library(workspace)
    key = json.loads(
        (workspace / "refs" / "library.json").read_text(encoding="utf-8")
    )["items"][0]["citationKey"]

    draft = workspace / "draft_md" / "draft.md"
    draft.write_text(
        "<!-- SLOT_START: discussion_1 -->\n"
        f"The temperature R2 was 0.68 dimensionless, {STAT_METHOD}. "
        "The precipitation was 12 g (annual mean). "
        f"The measured increase was 1.2% in the primary window [@{key}].\n"
        "<!-- SLOT_END: discussion_1 -->\n",
        encoding="utf-8",
        newline="\n",
    )
    register_results_manifest(workspace)
    content_hash = read_slot_body(workspace, "discussion_1").content_hash

    if index:
        backend = FastEmbedBackend(offline=True)
        try:
            index_library(workspace, backend=backend)
        finally:
            backend.close()
    return key, content_hash


def artifact_card(
    content_hash: str,
    *,
    metric_key: str = "temp_r2_monthly",
    claimed_value: float = 0.68,
    claimed_unit: str = "dimensionless",
    claimed_stat_method: str = STAT_METHOD,
    claim_text: str = f"The temperature R2 was 0.68 dimensionless, {STAT_METHOD}.",
) -> dict[str, Any]:
    return {
        "slot_id": "discussion_1",
        "content_hash": content_hash,
        "basis_type": "artifact",
        "status": "green",
        "error_category": "none",
        "claim_text": claim_text,
        "claim_judgment": {
            "supports_claim": True,
            "reasoning": "The locked manifest reports the same value and aggregation.",
        },
        "artifact_input": {
            "asset_id": "tbl_threshold_metrics",
            "metric_key": metric_key,
            "claimed_value": claimed_value,
            "claimed_unit": claimed_unit,
            "claimed_stat_method": claimed_stat_method,
        },
    }


def literature_card(key: str, content_hash: str) -> dict[str, Any]:
    return {
        "slot_id": "discussion_1",
        "content_hash": content_hash,
        "basis_type": "literature",
        "status": "green",
        "error_category": "none",
        "claim_text": "The measured increase was positive in the primary window.",
        "claim_judgment": {
            "supports_claim": True,
            "reasoning": "The matched excerpt reports the measured value.",
        },
        "literature_input": {
            "cite_key": key,
            "page_num": 1,
            "verbatim_quote": "The measured increase was 1.2% in the primary window.",
        },
    }


def synthesis_card(content_hash: str) -> dict[str, Any]:
    return {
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
            "reviewer_question": "Which other basins were sampled in this study?",
            "suggested_fix": "Restrict the claim to the sampled basin.",
        },
    }


def server_params(workspace: Path) -> StdioServerParameters:
    env = os.environ.copy()
    env["PYTHONUTF8"] = "1"
    env["PYTHONIOENCODING"] = "utf-8"
    env["HF_HUB_OFFLINE"] = "1"
    env["TRANSFORMERS_OFFLINE"] = "1"
    env.setdefault("FASTEMBED_CACHE_PATH", str(CACHE))
    return StdioServerParameters(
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


async def _call(
    session: ClientSession,
    name: str,
    arguments: dict[str, object],
) -> dict[str, Any]:
    result = await session.call_tool(name, arguments)
    assert result.content, f"{name} returned no content"
    return json.loads(result.content[0].text)


def metric_map(payload: dict[str, Any]) -> dict[str, dict[str, Any]]:
    return {
        metric["metric_key"]: metric
        for asset in payload["assets"]
        for metric in asset["metrics"]
    }


def test_real_mcp_asset_fact_artifact_and_finalize_flow(workspace: Path) -> None:
    key, content_hash = prepare_workspace(workspace, index=False)

    async def exercise() -> None:
        params = server_params(workspace)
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

            by_id = await _call(
                session,
                "get_asset_fact",
                {"asset_id": "tbl_threshold_metrics"},
            )
            by_query = await _call(
                session,
                "get_asset_fact",
                {"query": "monthly composite temperature"},
            )
            assert by_id["ok"] is True
            assert by_query["ok"] is True
            assert by_id["manifest_locked"] is True
            assert by_query["manifest_locked"] is True
            assert metric_map(by_id)["temp_r2_monthly"] == metric_map(by_query)["temp_r2_monthly"]
            assert metric_map(by_id)["temp_r2_monthly"]["value"] == 0.68

            page = await _call(
                session,
                "read_ref_page",
                {"cite_key": key, "page": 1, "render_image": True},
            )
            assert page["ok"] is True
            assert Path(page["image_path"]).is_file()

            artifact = await _call(
                session,
                "emit_evidence_card",
                {"card": artifact_card(content_hash)},
            )
            assert artifact["ok"] is True
            assert artifact["basis_type"] == "artifact"
            assert artifact["artifact_ref"]["manifest_value"] == 0.68
            assert artifact["artifact_ref"]["source_file"] == "artifacts/threshold_summary.csv"

            wrong_unit = await _call(
                session,
                "emit_evidence_card",
                {"card": artifact_card(content_hash, claimed_unit="percent")},
            )
            assert wrong_unit["ok"] is False
            assert wrong_unit["error_code"] == "ERR_ARTIFACT_VALUE_CONFLICT"
            assert wrong_unit["conflict_fields"] == ["claimed_unit"]

            wrong_stat = await _call(
                session,
                "emit_evidence_card",
                {"card": artifact_card(content_hash, claimed_stat_method="annual mean")},
            )
            assert wrong_stat["ok"] is False
            assert wrong_stat["error_code"] == "ERR_ARTIFACT_VALUE_CONFLICT"
            assert wrong_stat["conflict_fields"] == ["claimed_stat_method"]

            for excerpt, fields in (
                ("The precipitation was 12 mg (monthly mean).", ["claim_text"]),
                ("The precipitation was 12 g (annual mean).",
                 ["claimed_unit", "claimed_stat_method"]),
            ):
                forged = await _call(
                    session,
                    "emit_evidence_card",
                    {"card": artifact_card(
                        content_hash,
                        metric_key="precip_mean_monthly",
                        claimed_value=12,
                        claimed_unit="mg",
                        claimed_stat_method="monthly mean",
                        claim_text=excerpt,
                    )},
                )
                assert forged["error_code"] == "ERR_ARTIFACT_VALUE_CONFLICT"
                assert forged["conflict_fields"] == fields

            incomplete = artifact_card(content_hash)
            del incomplete["artifact_input"]["claimed_stat_method"]
            missing = await _call(session, "emit_evidence_card", {"card": incomplete})
            assert missing["error_code"] == "ERR_ARTIFACT_VALUE_CONFLICT"
            assert missing["conflict_fields"] == ["claimed_stat_method"]

            literature = await _call(
                session,
                "emit_evidence_card",
                {"card": literature_card(key, content_hash)},
            )
            assert literature["ok"] is True

            orange = await _call(
                session,
                "emit_evidence_card",
                {"card": synthesis_card(content_hash)},
            )
            assert orange["ok"] is True

            finalized = await _call(
                session,
                "finalize_slot_audit",
                {"slot_id": "discussion_1", "content_hash": content_hash},
            )
            assert finalized["ok"] is True
            assert finalized["audit_status"] == "passed"
            assert finalized["summary"] == {
                "green": 2,
                "yellow": 0,
                "red": 0,
                "orange": 1,
            }

            bib = await _call(
                session,
                "sync_bibtex",
                {"cite_keys": [key], "target_bib": "draft_md/references.bib"},
            )
            assert bib["ok"] is True
            assert bib["added_keys"] == [key]

            manifest = workspace / "artifacts" / "results_manifest.json"
            original = manifest.read_text(encoding="utf-8")
            manifest.write_text(
                original.replace('"value": 0.68', '"value": 0.69'),
                encoding="utf-8",
                newline="\n",
            )
            try:
                changed = await _call(
                    session,
                    "get_asset_fact",
                    {"asset_id": "tbl_threshold_metrics"},
                )
                assert changed["ok"] is False
                assert changed["error_code"] == "ERR_MANIFEST_CHANGED"

                denied = await _call(
                    session,
                    "emit_evidence_card",
                    {
                        "card": artifact_card(
                            content_hash,
                            metric_key="precip_rmse_annual",
                            claimed_value=12,
                            claimed_unit="mg",
                            claimed_stat_method="annual mean",
                            claim_text="The annual precipitation RMSE was 12 mg.",
                        )
                    },
                )
                assert denied["ok"] is False
                assert denied["error_code"] == "ERR_MANIFEST_CHANGED"
            finally:
                manifest.write_text(original, encoding="utf-8", newline="\n")

            restored = await _call(
                session,
                "get_asset_fact",
                {"asset_id": "tbl_threshold_metrics"},
            )
            assert restored["ok"] is True

            with closing(
                connect_database(workspace / ".paperflow" / "state.sqlite")
            ) as connection:
                count = connection.execute(
                    "SELECT count(*) FROM evidence_cards "
                    "WHERE basis_type = 'artifact' AND content_hash = ?",
                    (content_hash,),
                ).fetchone()
            assert count is not None and int(count[0]) == 1

    asyncio.run(exercise())


@pytest.mark.skipif(
    not HAS_INDEX_CACHE,
    reason="FastEmbed E5-small cache is not pre-populated.",
)
def test_real_mcp_all_six_tools_have_backends(workspace: Path) -> None:
    key, content_hash = prepare_workspace(workspace, index=True)

    async def exercise() -> None:
        params = server_params(workspace)
        async with stdio_client(params) as (read, write), ClientSession(read, write) as session:
            await session.initialize()

            search = await _call(
                session,
                "search_library",
                {"query": "composite temperature", "top_k": 5},
            )
            assert search["ok"] is True
            assert search["applied_whitelist"] == [key]
            assert any(hit["cite_key"] == key for hit in search["hits"])

            page = await _call(
                session,
                "read_ref_page",
                {"cite_key": key, "page": 1},
            )
            assert page["ok"] is True

            asset = await _call(
                session,
                "get_asset_fact",
                {"asset_id": "tbl_threshold_metrics"},
            )
            assert asset["ok"] is True

            artifact = await _call(
                session,
                "emit_evidence_card",
                {"card": artifact_card(content_hash)},
            )
            assert artifact["ok"] is True

            literature = await _call(
                session,
                "emit_evidence_card",
                {"card": literature_card(key, content_hash)},
            )
            assert literature["ok"] is True

            orange = await _call(
                session,
                "emit_evidence_card",
                {"card": synthesis_card(content_hash)},
            )
            assert orange["ok"] is True

            finalized = await _call(
                session,
                "finalize_slot_audit",
                {"slot_id": "discussion_1", "content_hash": content_hash},
            )
            assert finalized["ok"] is True
            assert finalized["summary"] == {
                "green": 2,
                "yellow": 0,
                "red": 0,
                "orange": 1,
            }

            bib = await _call(
                session,
                "sync_bibtex",
                {"cite_keys": [key], "target_bib": "draft_md/references.bib"},
            )
            assert bib["ok"] is True

    asyncio.run(exercise())
