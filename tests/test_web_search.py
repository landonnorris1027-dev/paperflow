"""W4 HTTP contracts for index jobs and slot-bound hybrid search."""

from __future__ import annotations

import json
import math
import os
import re
import shutil
import sqlite3
import tempfile
import threading
import time
from contextlib import closing
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from typer.testing import CliRunner

from paperflow.api import search_runtime
from paperflow.api.app import create_app
from paperflow.cli import app as cli_app
from paperflow.core.db import DEFAULT_EMBEDDING_MODEL, database_path, init_workspace
from paperflow.engines.refs import import_library
from paperflow.engines.search import SearchError

FIXTURE = Path(__file__).parent / "fixtures" / "bbt_export"
CITE_KEY = json.loads((FIXTURE / "library.json").read_text(encoding="utf-8"))["items"][0][
    "citationKey"
]
CACHE = Path(
    os.environ.get(
        "FASTEMBED_CACHE_PATH",
        str(Path(tempfile.gettempdir()) / "fastembed_cache"),
    )
)
SEARCH_STATUS = "/api/search/status"
SEARCH = "/api/search"
INDEX = "/api/search/index"
TERMINAL = {"succeeded", "failed"}
KEYWORDS = ("temperature", "composite", "monthly", "wind", "mixing", "events", "aggregation")


class FakeEmbeddingBackend:
    """Deterministic 384-dimension backend used instead of the ONNX model."""

    dimension = 384

    def __init__(
        self,
        model_name: str = DEFAULT_EMBEDDING_MODEL,
        *,
        offline: bool = False,
        **_kwargs: object,
    ) -> None:
        self.model_name = model_name
        self.offline = offline
        self.closed = False
        self.model_loaded = False

    def _vector(self, text: str) -> list[float]:
        tokens = set(re.findall(r"[a-z0-9]+", text.lower()))
        vector = [0.0] * self.dimension
        for index, keyword in enumerate(KEYWORDS):
            if keyword in tokens:
                vector[index] += 1.0
        if not any(vector):
            vector[-1] = 1.0
        norm = math.sqrt(sum(value * value for value in vector))
        return [value / norm for value in vector]

    def embed_documents(self, texts: list[str]) -> list[list[float]]:
        self.model_loaded = True
        return [self._vector(text) for text in texts]

    def embed_query(self, text: str) -> list[float]:
        self.model_loaded = True
        return self._vector(text)

    def maybe_unload(self, idle_seconds: float = 300.0) -> None:
        return

    def close(self) -> None:
        self.closed = True
        self.model_loaded = False


@pytest.fixture
def search_workspace(workspace: Path) -> Path:
    init_workspace(workspace)
    shutil.copytree(FIXTURE, workspace / "refs", dirs_exist_ok=True)
    import_library(workspace)
    draft = workspace / "draft_md" / "draft.md"
    draft.parent.mkdir(parents=True, exist_ok=True)
    draft.write_text(
        "# Results\n\n"
        "Opening context outside the fence.\n\n"
        "<!-- SLOT_START: intro -->\n"
        f"The measured effect was stable across the primary window [@{CITE_KEY}].\n"
        "<!-- SLOT_END: intro -->\n\n"
        "Closing bridge outside the fence.\n",
        encoding="utf-8",
    )
    outline = workspace / "prewrite" / "outline.yaml"
    outline.parent.mkdir(parents=True, exist_ok=True)
    outline.write_text(
        "version: 1\n"
        "draft_file: draft_md/draft.md\n"
        "slots:\n"
        "  intro:\n"
        "    language: en\n"
        "    allowed_refs:\n"
        f"      - {CITE_KEY}\n"
        "    topic_sentence: Opening context outside the fence.\n"
        "    closing_bridge: Closing bridge outside the fence.\n"
        "  restricted:\n"
        "    language: en\n"
        "    allowed_refs: []\n",
        encoding="utf-8",
    )
    return workspace


@pytest.fixture
def fake_backend(monkeypatch: pytest.MonkeyPatch) -> list[FakeEmbeddingBackend]:
    created: list[FakeEmbeddingBackend] = []

    class RecordingBackend(FakeEmbeddingBackend):
        def __init__(
            self,
            model_name: str = DEFAULT_EMBEDDING_MODEL,
            *,
            offline: bool = False,
            **kwargs: object,
        ) -> None:
            super().__init__(model_name, offline=offline, **kwargs)
            created.append(self)

    monkeypatch.setattr(search_runtime, "FastEmbedBackend", RecordingBackend)
    return created


def _client(root: Path, *, offline: bool = False) -> TestClient:
    return TestClient(
        create_app(root, port=8765, offline=offline),
        base_url="http://127.0.0.1:8765",
    )


def _wait_job(client: TestClient, job_id: str, timeout: float = 20.0) -> dict[str, object]:
    deadline = time.monotonic() + timeout
    last: dict[str, object] | None = None
    while time.monotonic() < deadline:
        response = client.get(f"/api/jobs/{job_id}")
        assert response.status_code == 200, response.text
        last = response.json()["job"]
        if last["status"] in TERMINAL:
            return last
        time.sleep(0.02)
    raise AssertionError(f"Job {job_id} did not finish; last state {last!r}")


def _run_index(client: TestClient) -> dict[str, object]:
    response = client.post(INDEX, json={"force": False})
    assert response.status_code == 202, response.text
    job = response.json()["job"]
    assert job["status"] in {"queued", "running"}
    return _wait_job(client, str(job["job_id"]))


def _search(client: TestClient, **overrides: object) -> object:
    payload: dict[str, object] = {
        "slot_id": "intro",
        "query": "composite temperature",
        "top_k": 5,
    }
    payload.update(overrides)
    return client.post(SEARCH, json=payload)


def test_index_job_and_hybrid_search(
    search_workspace: Path, fake_backend: list[FakeEmbeddingBackend]
) -> None:
    with _client(search_workspace) as client:
        status = client.get(SEARCH_STATUS).json()
        assert status["ok"] is True
        assert status["offline"] is False
        assert status["model_loaded"] is False
        assert status["index"]["state"] == "empty"
        assert status["index"]["chunks"] == 0
        assert status["index"]["pages"] == 2
        assert status["index"]["references"] == 1

        empty = _search(client)
        assert empty.status_code == 409
        assert empty.json()["error_code"] == "ERR_INDEX_NOT_BUILT"

        finished = _run_index(client)
        assert finished["status"] == "succeeded"
        report = finished["result"]
        assert isinstance(report, dict)
        assert (report["chunks_written"], report["vectors_written"]) == (2, 2)
        assert report["pages_processed"] == 2
        assert fake_backend and fake_backend[-1].offline is False

        status = client.get(SEARCH_STATUS).json()
        assert status["index"]["state"] == "ready"
        assert status["index"]["chunks"] == 2
        assert status["index"]["vectors"] == 2
        assert status["index"]["model_name"] == DEFAULT_EMBEDDING_MODEL
        assert status["index"]["dimension"] == 384
        assert status["index"]["updated_at"]
        assert status["model_loaded"] is True
        assert status["last_job"]["job_id"] == finished["job_id"]

        exact = _search(client)
        assert exact.status_code == 200, exact.text
        exact_payload = exact.json()
        assert exact_payload["applied_whitelist"] == [CITE_KEY]
        assert exact_payload["narrowed_by_client"] is False
        assert exact_payload["vector_candidates"] == 2
        assert exact_payload["fts_candidates"] >= 1
        top = exact_payload["hits"][0]
        assert top["cite_key"] == CITE_KEY
        assert top["page_num"] == 1
        assert top["vector_rank"] is not None
        assert top["fts_rank"] is not None
        assert top["rrf_score"] > 0
        assert "composite temperature" in top["snippet"].lower()

        paraphrase = _search(
            client, query="short wind events hidden by monthly averaging"
        )
        assert paraphrase.status_code == 200, paraphrase.text
        paraphrase_payload = paraphrase.json()
        assert paraphrase_payload["hits"][0]["page_num"] == 2
        assert paraphrase_payload["hits"][0]["vector_rank"] == 1
        assert paraphrase_payload["vector_candidates"] == 2


def test_whitelist_only_narrows_and_top_k_is_bounded(
    search_workspace: Path, fake_backend: list[FakeEmbeddingBackend]
) -> None:
    with _client(search_workspace) as client:
        assert _run_index(client)["status"] == "succeeded"

        narrowed = _search(client, allowed_refs=[CITE_KEY, "outside_key"])
        assert narrowed.status_code == 200
        payload = narrowed.json()
        assert payload["slot_whitelist"] == [CITE_KEY]
        assert payload["requested_allowed_refs"] == [CITE_KEY, "outside_key"]
        assert payload["ignored_allowed_refs"] == ["outside_key"]
        assert payload["applied_whitelist"] == [CITE_KEY]
        assert payload["narrowed_by_client"] is True
        assert {hit["cite_key"] for hit in payload["hits"]} == {CITE_KEY}

        outside_only = _search(client, allowed_refs=["outside_key"])
        assert outside_only.status_code == 200
        outside_payload = outside_only.json()
        assert outside_payload["applied_whitelist"] == []
        assert outside_payload["ignored_allowed_refs"] == ["outside_key"]
        assert outside_payload["hits"] == []

        restricted = _search(client, slot_id="restricted", query="composite temperature")
        assert restricted.status_code == 200
        assert restricted.json()["applied_whitelist"] == []
        assert restricted.json()["hits"] == []

        for top_k in (0, 16):
            invalid = _search(client, top_k=top_k)
            assert invalid.status_code == 422
            assert invalid.json()["error_code"] == "ERR_REQUEST_INVALID"
        assert _search(client, top_k=15).status_code == 200

        extra = _search(client, workspace=str(search_workspace), offline=False)
        assert extra.status_code == 422
        bad_slot = _search(client, slot_id="intro/../escape")
        assert bad_slot.status_code == 422
        missing_slot = _search(client, slot_id="not_declared")
        assert missing_slot.status_code == 404
        assert missing_slot.json()["error_code"] == "ERR_SLOT_NOT_FOUND"
        cross_origin = client.post(
            SEARCH,
            json={"slot_id": "intro", "query": "temperature", "top_k": 5},
            headers={"Origin": "http://127.0.0.1:9999"},
        )
        assert cross_origin.status_code == 403
        assert cross_origin.json()["error_code"] == "ERR_ORIGIN_FORBIDDEN"


def test_job_lifecycle_is_queued_running_succeeded(
    search_workspace: Path,
    fake_backend: list[FakeEmbeddingBackend],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    real_index = search_runtime.index_library
    entered = threading.Event()
    release = threading.Event()

    def gated_index(*args: object, **kwargs: object) -> object:
        entered.set()
        if not release.wait(timeout=10):
            raise AssertionError("The test did not release the index job.")
        return real_index(*args, **kwargs)

    monkeypatch.setattr(search_runtime, "index_library", gated_index)
    with _client(search_workspace) as client:
        first = client.post(INDEX, json={}).json()["job"]
        assert entered.wait(timeout=5)
        running = client.get(f"/api/jobs/{first['job_id']}").json()["job"]
        assert running["status"] == "running"

        second = client.post(INDEX, json={}).json()["job"]
        queued = client.get(f"/api/jobs/{second['job_id']}").json()["job"]
        assert queued["status"] == "queued"

        release.set()
        first_done = _wait_job(client, str(first["job_id"]))
        second_done = _wait_job(client, str(second["job_id"]))
        assert first_done["status"] == "succeeded"
        assert second_done["status"] == "succeeded"
        first_report = first_done["result"]
        second_report = second_done["result"]
        assert isinstance(first_report, dict) and isinstance(second_report, dict)
        assert second_report["chunks_written"] == 0
        assert second_report["chunks_reused"] == 2
        assert second_report["vectors_written"] == 0
        assert second_report["vectors_reused"] == 2


def test_failed_index_job_leaves_existing_index_usable(
    search_workspace: Path,
    fake_backend: list[FakeEmbeddingBackend],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    with _client(search_workspace) as client:
        assert _run_index(client)["status"] == "succeeded"
        assert _search(client).status_code == 200

        def explode(*_args: object, **_kwargs: object) -> object:
            raise SearchError("simulated index failure")

        monkeypatch.setattr(search_runtime, "index_library", explode)
        response = client.post(INDEX, json={"force": True})
        assert response.status_code == 202
        failed = _wait_job(client, response.json()["job"]["job_id"])
        assert failed["status"] == "failed"
        error = failed["error"]
        assert isinstance(error, dict)
        assert error["error_code"] == "ERR_SEARCH_FAILED"

        status = client.get(SEARCH_STATUS).json()
        assert status["index"]["state"] == "ready"
        still_works = _search(client)
        assert still_works.status_code == 200
        assert still_works.json()["hits"][0]["page_num"] == 1


def test_model_dimension_mismatch_is_explicit(
    search_workspace: Path, fake_backend: list[FakeEmbeddingBackend]
) -> None:
    with _client(search_workspace) as client:
        assert _run_index(client)["status"] == "succeeded"
        with closing(sqlite3.connect(database_path(search_workspace))) as connection, connection:
            connection.execute(
                "UPDATE system_meta SET value = '999' WHERE key = 'embedding_dim'"
            )
        status = client.get(SEARCH_STATUS).json()
        assert status["index"]["state"] == "model_mismatch"
        assert status["index"]["ready"] is False
        response = _search(client)
        assert response.status_code == 409
        assert response.json()["error_code"] == "ERR_INDEX_MODEL_MISMATCH"


def test_offline_is_fixed_by_server_start(
    search_workspace: Path, fake_backend: list[FakeEmbeddingBackend]
) -> None:
    with _client(search_workspace, offline=True) as client:
        status = client.get(SEARCH_STATUS).json()
        assert status["offline"] is True
        assert _run_index(client)["status"] == "succeeded"
        assert fake_backend and fake_backend[-1].offline is True
        assert client.get(SEARCH_STATUS).json()["model_loaded"] is True
        rejected = _search(client, offline=False)
        assert rejected.status_code == 422
        assert rejected.json()["error_code"] == "ERR_REQUEST_INVALID"


def test_web_serve_passes_startup_options_to_the_app(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import paperflow.api

    captured: dict[str, object] = {}

    def fake_serve(
        workspace: str | Path | None = None,
        *,
        port: int = 8765,
        offline: bool = False,
        papilot_source: Path | None = None,
    ) -> None:
        captured.update({
            "workspace": workspace, "port": port, "offline": offline,
            "papilot_source": papilot_source,
        })

    monkeypatch.setattr(paperflow.api, "serve", fake_serve)
    source = tmp_path / "original Papilot"
    result = CliRunner().invoke(
        cli_app,
        [
            "web", "serve", "--workspace", str(tmp_path), "--port", "8799", "--offline",
            "--papilot-source", str(source),
        ],
    )
    assert result.exit_code == 0, result.output
    assert captured["offline"] is True
    assert captured["port"] == 8799
    assert captured["papilot_source"] == source


@pytest.mark.skipif(
    not (CACHE / "models--intfloat--multilingual-e5-small").is_dir(),
    reason="FastEmbed E5-small cache is not pre-populated.",
)
def test_offline_web_search_uses_the_real_fastembed_model(
    search_workspace: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("HF_HUB_OFFLINE", "1")
    monkeypatch.setenv("TRANSFORMERS_OFFLINE", "1")
    with _client(search_workspace, offline=True) as client:
        assert _search(client).json()["error_code"] == "ERR_INDEX_NOT_BUILT"
        assert client.get(SEARCH_STATUS).json()["model_loaded"] is False
        finished = _run_index(client)
        assert finished["status"] == "succeeded", finished
        status = client.get(SEARCH_STATUS).json()
        assert status["offline"] is True
        assert status["index"]["model_name"] == DEFAULT_EMBEDDING_MODEL
        assert status["index"]["dimension"] == 384

        exact = _search(client)
        assert exact.status_code == 200, exact.text
        assert exact.json()["hits"][0]["page_num"] == 1
        assert exact.json()["hits"][0]["fts_rank"] is not None
        assert exact.json()["hits"][0]["vector_rank"] is not None

        paraphrase = _search(
            client,
            query="summaries of extended periods obscure transient gusts",
        )
        assert paraphrase.status_code == 200, paraphrase.text
        assert paraphrase.json()["hits"][0]["page_num"] == 2
        assert paraphrase.json()["hits"][0]["vector_rank"] == 1

        runtime = client.app.state.search_runtime
        runtime.idle_seconds = 0.05
        deadline = time.monotonic() + 10
        unloaded = client.get(SEARCH_STATUS).json()
        while unloaded["model_loaded"] and time.monotonic() < deadline:
            time.sleep(0.05)
            unloaded = client.get(SEARCH_STATUS).json()
        assert unloaded["model_loaded"] is False
        assert unloaded["loaded_model"] is None
        runtime.idle_seconds = 300
        assert _search(client).status_code == 200
        assert client.get(SEARCH_STATUS).json()["model_loaded"] is True
