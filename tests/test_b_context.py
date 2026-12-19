"""B: author-approved selection context must never become a write target."""

from pathlib import Path
from typing import Any

import pytest

from paperflow.agents.tasks import _outbound, _validate_direct_selection
from paperflow.core.agent_runner import AgentRunError
from paperflow.core.db import init_workspace
from paperflow.core.models import AgentRunnerKind, AgentSkill, AgentTaskScope
from paperflow.drafting import load_document

_FILE = "manuscript/paper.md"
_BODY = (
    "# FirstHeading\n\nFarSecret\n\nLeftMarker 中文😀\n\nTarget\n\nRightMarker"
    "\n\nMoreText\n\n## NextHeading\n\nEndSecret\n"
)


@pytest.fixture
def paper(tmp_path: Path) -> Path:
    init_workspace(tmp_path)
    path = tmp_path / _FILE
    path.parent.mkdir(exist_ok=True)
    path.write_bytes(_BODY.replace("\n", "\r\n").encode("utf-8"))
    (path.parent / "notes.md").write_text("PrivateNotes\n", encoding="utf-8")
    return tmp_path


def _preview(
    root: Path, *sources: str, enabled: bool = True, saved: AgentTaskScope | None = None
) -> dict[str, Any]:
    doc = load_document(root)
    start = doc.file_contents[_FILE].index("Target")
    scope = saved or AgentTaskScope.model_validate({
        "file_path": _FILE,
        "selection": {"start": start, "end": start + 6},
        "materials": {"include_context": enabled, "context_sources": list(sources)},
    })
    return _outbound(
        root, doc, AgentSkill.CUSTOM, "Polish", scope, AgentRunnerKind.OPENAI_COMPAT,
        "test-model", [], [], None,
    )


def test_legacy_and_disabled_selection_exclude_context(paper: Path) -> None:
    for result in (_preview(paper), _preview(paper, "document", "neighbors", enabled=False)):
        assert "Target" in result["prompt"]
        assert not result["automatic"]
        for word in ("LeftMarker", "EndSecret", "PrivateNotes", "FirstHeading"):
            assert word not in result["prompt"]


def test_neighbors_preview_replay_and_bounds(paper: Path) -> None:
    plain = _preview(paper)
    result = _preview(paper, "neighbors", "neighbors")
    assert result["preview_sha256"] != plain["preview_sha256"]
    assert len(result["automatic"]) == 1
    assert result["target_files"] == [_FILE]
    assert result["selection"] == plain["selection"]
    for word in ("LeftMarker 中文😀", "RightMarker"):
        assert result["prompt"].count(word) == 1
    for word in ("FarSecret", "EndSecret", "MoreText", "PrivateNotes", "FirstHeading"):
        assert word not in result["prompt"]
    replay = _preview(paper, saved=result["resolved_scope"])
    assert replay["prompt"] == result["prompt"]
    path = paper / _FILE
    path.write_text(_BODY.replace("EndSecret", "Changed"), encoding="utf-8")
    with pytest.raises(AgentRunError, match="选区外"):
        _validate_direct_selection(path, _BODY, *result["selection"])


def test_sources_are_individually_scoped(paper: Path) -> None:
    outline = _preview(paper, "outline")
    assert "NextHeading" in outline["prompt"]
    assert "EndSecret" not in outline["prompt"]
    assert "PrivateNotes" not in outline["prompt"]
    section = _preview(paper, "section")
    assert "FirstHeading" in section["prompt"]
    assert "EndSecret" not in section["prompt"]
    assert "PrivateNotes" not in section["prompt"]
    terms = _preview(paper, "terms")
    assert "LeftMarker" in terms["prompt"] and "PrivateNotes" not in terms["prompt"]
    full = _preview(paper, "document")
    assert "EndSecret" in full["prompt"] and "PrivateNotes" in full["prompt"]
    assert full["target_files"] == [_FILE]
    assert full["scope"]["selection"]["selected_text"] == "Target"


def test_preview_reports_truncated_and_missing_sources(paper: Path) -> None:
    (paper / _FILE).write_text("Target\n\n" + "长" * 6500, encoding="utf-8")
    full = _preview(paper, "document")
    assert full["prompt"].count("长") <= 4000
    assert full["omitted"]
    neighbors = _preview(paper, "neighbors")
    assert neighbors["prompt"].count("长") == 1000 and neighbors["omitted"]
    outline = _preview(paper, "outline")
    assert not outline["automatic"] and outline["omitted"]


def test_effort_and_read_policy_are_bound_to_preview(
    paper: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from paperflow.core import model_catalog
    from paperflow.core.models import AgentRunnerKind as Kind

    doc = load_document(paper)
    start = doc.file_contents[_FILE].index("Target")
    monkeypatch.setattr(model_catalog, "validate_effort", lambda *_args: True)
    scope = AgentTaskScope.model_validate({
        "file_path": _FILE,
        "selection": {"start": start, "end": start + 6},
    })

    def digest(effort: str | None, deny: bool = False) -> str:
        item = scope.model_copy(update={"effort": effort, "deny_extra_reads": deny})
        result = _outbound(
            paper, doc, AgentSkill.POLISH, "Polish", item, Kind.OPENCODE,
            "relay/alpha", [], [], None,
        )
        return str(result["preview_sha256"])

    assert len({digest(None), digest("none"), digest("high"), digest("high", True)}) == 4
