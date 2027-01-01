"""Local read-path validation for native Agent permission requests."""

from __future__ import annotations

import ctypes
import errno
import os
import stat
import sys
import threading
import time
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from paperflow.core import agent_protocol
from paperflow.core.agent_protocol import (
    _is_link_or_reparse,
    _local_path_form,
    _local_read_paths,
    _Stdio,
)
from paperflow.core.models import (
    AgentPermissionChoice,
    AgentPermissionPrompt,
    ProtocolAgent,
)


def _make_directory_link(link: Path, target: Path) -> None:
    if sys.platform == "win32":
        import _winapi

        _winapi.CreateJunction(str(target), str(link))
        return
    link.symlink_to(target, target_is_directory=True)


def _make_file_link(link: Path, target: Path) -> None:
    try:
        if sys.platform == "win32":
            os.symlink(str(target), str(link))
        else:
            link.symlink_to(target)
    except NotImplementedError as exc:
        pytest.skip(f"file symlinks are not supported: {exc}")
    except OSError as exc:
        winerror = getattr(exc, "winerror", None)
        if winerror in {1314, 1, 5} or exc.errno in {
            errno.EPERM,
            errno.EACCES,
            errno.ENOSYS,
        }:
            pytest.skip(f"file symlink creation requires privileges: {exc}")
        raise


def _windows_short_path(path: Path) -> str | None:
    if sys.platform != "win32":
        return None
    from ctypes import wintypes

    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    get_short = kernel32.GetShortPathNameW
    get_short.argtypes = [wintypes.LPCWSTR, wintypes.LPWSTR, wintypes.DWORD]
    get_short.restype = wintypes.DWORD
    buffer = ctypes.create_unicode_buffer(32_768)
    length = get_short(str(path), buffer, len(buffer))
    if not length or length >= len(buffer):
        return None
    return str(buffer.value)


def _synthetic_windows_component_escapes(root: Path) -> list[str]:
    root_text = str(root)
    root_drive = root_text[:2].upper()
    other_drive = "C" if root_drive != "C:" else "D"
    values = [
        f"{root_text}\\D:\\secret.txt",
        f"{root_text}\\C:secret.txt",
        f"{root_text}\\note.md:stream",
        f"{root_text}\\C:",
        f"{root_text}\\{other_drive}:\\secret.txt",
        f"{root_text}\\{other_drive}:secret.txt",
    ]
    return list(dict.fromkeys(values))


def _noncanonical_absolute_variants(root: Path, relative: str) -> list[str]:
    base = str(root)
    separators = ("/", "\\") if sys.platform == "win32" else ("/",)
    variants: list[str] = []
    for separator in separators:
        rel = relative.replace("/", separator)
        variants.extend(
            [
                f"{base}{separator}.{separator}{rel}",
                f"{base}{separator}{separator}{rel}",
                f"{base}{separator}{rel}{separator}",
            ]
        )
        parts = relative.split("/")
        for index in range(1, len(parts)):
            prefix = separator.join(parts[:index])
            suffix = separator.join(parts[index:])
            variants.append(f"{base}{separator}{prefix}{separator}.{separator}{suffix}")
            variants.append(f"{base}{separator}{prefix}{separator}{separator}{suffix}")
    return list(dict.fromkeys(variants))


def _noncanonical_relative_variants(relative: str) -> list[str]:
    normalized = relative.replace("\\", "/")
    parts = normalized.split("/")
    separators = ("/", "\\") if sys.platform == "win32" else ("/",)
    variants: list[str] = []
    for separator in separators:
        rel = separator.join(parts)
        variants.extend(
            [
                f".{separator}{rel}",
                f"{rel}{separator}",
                f"{separator}{rel}",
                f"..{separator}{rel}",
                f".{separator}{separator}{rel}",
            ]
        )
        for index in range(1, len(parts)):
            prefix = separator.join(parts[:index])
            suffix = separator.join(parts[index:])
            variants.extend(
                [
                    f"{prefix}{separator}.{separator}{suffix}",
                    f"{prefix}{separator}{separator}{suffix}",
                    f"{prefix}{separator}..{separator}{suffix}",
                ]
            )
    variants.extend([f"C:{normalized}", f"{normalized}:stream"])
    return list(dict.fromkeys(variants))


def _allow_once_client(root: Path) -> tuple[_Stdio, list[AgentPermissionPrompt]]:
    client = object.__new__(_Stdio)
    client.cwd = root
    client.session_id = "session"
    client.tool_titles = {}
    client.cancellation = threading.Event()
    client.deadline = time.monotonic() + 10
    client.agent = ProtocolAgent.OPENCODE
    client.progress = lambda _message: None
    prompts: list[AgentPermissionPrompt] = []

    def permission(
        prompt: AgentPermissionPrompt, _deadline: float
    ) -> AgentPermissionChoice:
        prompts.append(prompt)
        return AgentPermissionChoice.ALLOW_ONCE

    client.permission = permission
    return client, prompts


def test_local_read_paths_accepts_regular_files_inside_root(tmp_path: Path) -> None:
    root = tmp_path / "Workspace"
    root.mkdir()
    note = root / "note.txt"
    note.write_text("fixture", encoding="utf-8")
    nested = root / "chapters" / "intro.md"
    nested.parent.mkdir()
    nested.write_text("# Intro\n", encoding="utf-8")

    assert _local_read_paths([str(note), str(nested)], root) == ["note.txt", "chapters/intro.md"]
    if sys.platform == "win32":
        assert _local_read_paths([str(note)], root) == ["note.txt"]
        assert _local_read_paths([str(note).upper()], root) == ["note.txt"]


def test_local_read_paths_rejects_relative_escaping_and_malformed_inputs(tmp_path: Path) -> None:
    root = tmp_path / "Workspace"
    root.mkdir()
    note = root / "note.txt"
    note.write_text("fixture", encoding="utf-8")
    outside = tmp_path / "outside.txt"
    outside.write_text("outside", encoding="utf-8")

    for value in (
        "",
        "note.txt",
        ".",
        "..",
        "../outside.txt",
        str(root / ".." / "outside.txt"),
        str(root / "chapters" / ".." / "note.txt"),
        str(outside),
        "\x00bad",
    ):
        assert _local_read_paths([value], root) == []
    assert _local_read_paths([str(root)], root) == []
    assert _local_read_paths([str(root / "missing.txt")], root) == []
    assert _local_read_paths([str(note), str(root / "missing.txt")], root) == []
    assert _local_read_paths([], root) == []
    assert _local_read_paths([str(note)] * 21, root) == []
    assert _local_read_paths([123], root) == []
    assert _local_read_paths("not-a-list", root) == []
    assert _local_read_paths([str(note)], root / "missing-root") == []


def test_local_read_paths_rejects_symlinked_file_inside_root(tmp_path: Path) -> None:
    root = tmp_path / "Workspace"
    root.mkdir()
    target = root / "note.txt"
    target.write_text("fixture", encoding="utf-8")
    link = root / "link.txt"
    _make_file_link(link, target)

    assert _local_read_paths([str(link)], root) == []
    assert _local_read_paths([str(target)], root) == ["note.txt"]


def test_local_read_paths_rejects_symlinked_parent_directory(tmp_path: Path) -> None:
    root = tmp_path / "Workspace"
    real = root / "real"
    real.mkdir(parents=True)
    note = real / "note.txt"
    note.write_text("fixture", encoding="utf-8")
    alias = root / "alias"
    _make_directory_link(alias, real)

    assert _local_read_paths([str(alias / "note.txt")], root) == []
    assert _local_read_paths([str(note)], root) == ["real/note.txt"]


def test_local_read_paths_rejects_directory_links_outside_root(tmp_path: Path) -> None:
    root = tmp_path / "Workspace"
    root.mkdir()
    note = root / "note.txt"
    note.write_text("fixture", encoding="utf-8")
    outside = tmp_path / "Outside"
    outside.mkdir()
    secret = outside / "secret.txt"
    secret.write_text("secret", encoding="utf-8")

    link_dir = root / "escape"
    _make_directory_link(link_dir, outside)
    assert _local_read_paths([str(link_dir / "secret.txt")], root) == []

    alias_root = tmp_path / "WorkspaceAlias"
    _make_directory_link(alias_root, root)
    assert _local_read_paths([str(alias_root / "note.txt")], alias_root) == []
    assert _local_read_paths([str(note)], alias_root) == ["note.txt"]


def test_local_read_paths_rejects_file_link_outside_root(tmp_path: Path) -> None:
    root = tmp_path / "Workspace"
    root.mkdir()
    outside = tmp_path / "Outside"
    outside.mkdir()
    secret = outside / "secret.txt"
    secret.write_text("secret", encoding="utf-8")

    link_file = root / "escape.txt"
    _make_file_link(link_file, secret)
    assert _local_read_paths([str(link_file)], root) == []


def test_is_link_or_reparse_detects_windows_reparse_attributes() -> None:
    regular = SimpleNamespace(
        st_mode=stat.S_IFREG | 0o666,
        st_file_attributes=0x80,
        st_reparse_tag=0,
    )
    reparse = SimpleNamespace(
        st_mode=stat.S_IFREG | 0o666,
        st_file_attributes=0x0400,
        st_reparse_tag=0xA000000C,
    )
    tagged = SimpleNamespace(st_mode=stat.S_IFDIR | 0o777, st_file_attributes=0, st_reparse_tag=1)
    symlink = SimpleNamespace(st_mode=stat.S_IFLNK | 0o777, st_file_attributes=0, st_reparse_tag=0)

    assert _is_link_or_reparse(regular) is False  # type: ignore[arg-type]
    assert _is_link_or_reparse(reparse) is True  # type: ignore[arg-type]
    assert _is_link_or_reparse(tagged) is True  # type: ignore[arg-type]
    assert _is_link_or_reparse(symlink) is True  # type: ignore[arg-type]


def test_local_read_paths_rejects_reparse_attributes_from_lstat(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    root = tmp_path / "Workspace"
    root.mkdir()
    note = root / "note.txt"
    note.write_text("fixture", encoding="utf-8")
    real_lstat = os.lstat
    target_key = os.path.normcase(str(note))

    class ReparseStat(SimpleNamespace):
        def __init__(self, result: os.stat_result) -> None:
            super().__init__(
                st_mode=result.st_mode,
                st_file_attributes=0x0400,
                st_reparse_tag=0xA000000C,
            )

    def fake_lstat(path: Any) -> os.stat_result:
        result = real_lstat(path)
        if os.path.normcase(str(path)) == target_key:
            return ReparseStat(result)  # type: ignore[return-value]
        return result

    monkeypatch.setattr(agent_protocol.os, "lstat", fake_lstat)
    assert _local_read_paths([str(note)], root) == []


@pytest.mark.skipif(sys.platform != "win32", reason="Windows 8.3 short paths are Windows-specific")
def test_local_read_paths_accepts_real_windows_8_3_short_path(tmp_path: Path) -> None:
    root = tmp_path / "Long Workspace Name"
    root.mkdir()
    note = root / "Long Note File.txt"
    note.write_text("fixture", encoding="utf-8")
    short_root = _windows_short_path(root)
    short_note = _windows_short_path(note)
    if (
        not short_root
        or not short_note
        or (
            short_root.lower() == str(root).lower()
            and short_note.lower() == str(note).lower()
        )
    ):
        pytest.skip("8.3 short names are disabled on this volume")

    assert short_root.lower() != str(root).lower()
    assert short_note.lower() != str(note).lower()
    assert _local_read_paths([short_note], root) == ["Long Note File.txt"]
    assert _local_read_paths([str(note)], Path(short_root)) == ["Long Note File.txt"]
    assert _local_path_form(Path(short_note), root=root) == _local_path_form(note, root=root)


def test_local_path_form_mocked_windows_short_name_expansion(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    long_dir = tmp_path / "Long Workspace Name"
    long_dir.mkdir()
    long_note = long_dir / "note.txt"
    long_note.write_text("fixture", encoding="utf-8")
    short = tmp_path / "LONGWO~1" / "note.txt"
    long = long_note
    real_lstat = os.lstat

    def fake_lstat(path: Any) -> os.stat_result:
        text = str(path)
        if "LONGWO~1" in text:
            text = text.replace("LONGWO~1", "Long Workspace Name")
        return real_lstat(text)

    def fake_long(path: Path) -> str | None:
        return str(path).replace("LONGWO~1", "Long Workspace Name")

    monkeypatch.setattr(agent_protocol.os, "lstat", fake_lstat)
    monkeypatch.setattr(agent_protocol, "_windows_long_path", fake_long)
    assert _local_path_form(short, windows=True, root=tmp_path) == _local_path_form(
        long, windows=True, root=tmp_path
    )
    assert _local_path_form(short, windows=True, root=tmp_path) is not None
    monkeypatch.setattr(agent_protocol, "_windows_long_path", lambda _path: None)
    assert _local_path_form(short, windows=True, root=tmp_path) is None
    assert _local_path_form(Path("relative"), windows=True, root=tmp_path) is None
    assert _local_path_form(tmp_path / ".." / "other", windows=True, root=tmp_path) is None


def test_out_of_scope_paths_never_trigger_windows_long_path_expansion(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    root = tmp_path / "Workspace"
    root.mkdir()
    note = root / "note.txt"
    note.write_text("fixture", encoding="utf-8")
    calls: list[Path] = []

    def fake_long(path: Path) -> str | None:
        calls.append(path)
        return str(path)

    monkeypatch.setattr(agent_protocol, "_windows_long_path", fake_long)
    same_drive_outside = str(root.anchor) + str(Path("other") / "secret.txt")
    for value in (
        "C:\\other\\secret.txt",
        same_drive_outside,
        "\\\\evil\\share\\a",
        "//evil/share/a",
        "\\\\.\\pipe\\foo",
        "\\\\?\\C:\\other\\secret.txt",
        "\\??\\C:\\other\\secret.txt",
        str(root / ".." / "outside.txt"),
        str(note) + "\x00",
    ):
        calls.clear()
        assert _local_read_paths([value], root) == []
        assert calls == []
    for value in ("C:\\other\\secret.txt", "\\\\evil\\share\\a", "\\\\.\\pipe\\foo"):
        calls.clear()
        assert _local_path_form(Path(value), root=root) is None
        assert calls == []
    assert _local_read_paths([str(note)], root) == ["note.txt"]
    if sys.platform == "win32":
        assert calls and all(call == note for call in calls)
    else:
        assert calls == []


@pytest.mark.parametrize(
    "value",
    [
        "C:\\Workspace\\D:\\secret.txt",
        "C:\\Workspace\\C:secret.txt",
        "C:\\Workspace\\note.md:stream",
        "C:\\Workspace\\D:",
        "C:\\\\Workspace\\\\double\\separator.txt",
        "\\\\server\\share\\D:\\secret.txt",
        "\\\\server\\share\\note.md:$DATA",
    ],
)
def test_windows_lexical_parts_rejects_drive_colon_and_anchor_components(value: str) -> None:
    assert agent_protocol._windows_lexical_parts(value) is None


def test_windows_direct_child_requires_safe_single_component() -> None:
    current = Path("C:\\Workspace")
    for expanded in (
        "C:\\Workspace\\D:\\secret.txt",
        "C:\\Workspace\\C:secret.txt",
        "C:\\Workspace\\note.md:stream",
        "C:\\Workspace\\D:",
        "D:",
        "C:\\Workspace\\..\\secret.txt",
        "C:\\Workspace\\\\secret.txt",
    ):
        assert agent_protocol._windows_direct_child(current, expanded) is None
    unc_current = Path("\\\\server\\share\\root")
    assert (
        agent_protocol._windows_direct_child(unc_current, "\\\\server\\share\\root\\C:secret.txt")
        is None
    )
    assert agent_protocol._windows_direct_child(current, "C:\\Workspace\\note.md") == (
        current / "note.md"
    )
    assert agent_protocol._windows_lexical_parts("C:\\Workspace\\note.md") == (
        "C:",
        ("Workspace", "note.md"),
    )


def test_local_read_paths_rejects_windows_drive_colon_and_anchor_components(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = tmp_path / "Workspace"
    root.mkdir()
    note = root / "note.md"
    note.write_text("fixture", encoding="utf-8")
    real_lstat = os.lstat
    lstat_calls: list[str] = []
    long_calls: list[Path] = []

    def recording_lstat(path: Any) -> os.stat_result:
        lstat_calls.append(str(path))
        return real_lstat(path)

    def recording_long(path: Path) -> str | None:
        long_calls.append(Path(path))
        return str(path)

    monkeypatch.setattr(agent_protocol.os, "lstat", recording_lstat)
    monkeypatch.setattr(agent_protocol, "_windows_long_path", recording_long)
    assert agent_protocol._local_path_boundary(root) is not None
    baseline_lstat = list(lstat_calls)
    for value in _synthetic_windows_component_escapes(root):
        lstat_calls.clear()
        long_calls.clear()
        assert _local_read_paths([value], root) == []
        assert lstat_calls == baseline_lstat
        assert long_calls == []
    lstat_calls.clear()
    long_calls.clear()
    assert _local_read_paths([str(note)], root) == ["note.md"]


def test_acp_permission_rejects_drive_colon_and_anchor_components_without_probes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = tmp_path / "Workspace"
    root.mkdir()
    (root / "note.md").write_text("fixture", encoding="utf-8")
    real_lstat = os.lstat
    lstat_calls: list[str] = []
    long_calls: list[Path] = []

    def recording_lstat(path: Any) -> os.stat_result:
        lstat_calls.append(str(path))
        return real_lstat(path)

    def recording_long(path: Path) -> str | None:
        long_calls.append(Path(path))
        return str(path)

    monkeypatch.setattr(agent_protocol.os, "lstat", recording_lstat)
    monkeypatch.setattr(agent_protocol, "_windows_long_path", recording_long)
    assert agent_protocol._local_path_boundary(root) is not None
    baseline_lstat = list(lstat_calls)
    client = object.__new__(_Stdio)
    client.cwd = root
    client.session_id = "session"
    client.tool_titles = {}
    client.cancellation = threading.Event()
    client.deadline = time.monotonic() + 10
    seen: list[list[object]] = []

    def decide(_title: object, paths: list[object]) -> bool:
        seen.append(paths)
        return False

    monkeypatch.setattr(client, "_decide", decide)
    rejected = {"outcome": {"outcome": "selected", "optionId": "reject-one"}}
    for value in _synthetic_windows_component_escapes(root):
        lstat_calls.clear()
        long_calls.clear()
        accepted, result = client._acp_permission({
            "sessionId": "session",
            "toolCall": {
                "toolCallId": "tool",
                "name": "read",
                "title": "Read secret",
                "kind": "read",
                "rawInput": {"path": value},
                "locations": [{"path": value}],
            },
            "options": [
                {"kind": "allow_once", "optionId": "allow-one"},
                {"kind": "reject_once", "optionId": "reject-one"},
            ],
        })
        assert accepted is False
        assert result == rejected
        assert seen[-1] == []
        assert lstat_calls == baseline_lstat
        assert long_calls == []


def test_acp_permission_prechecks_paths_before_windows_long_path(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    root = tmp_path / "Workspace"
    root.mkdir()
    outside = tmp_path / "Outside" / "secret.txt"
    outside.parent.mkdir()
    outside.write_text("secret", encoding="utf-8")
    calls: list[Path] = []

    def fake_long(path: Path) -> str | None:
        calls.append(path)
        return str(path)

    monkeypatch.setattr(agent_protocol, "_windows_long_path", fake_long)
    client = object.__new__(_Stdio)
    client.cwd = root
    client.session_id = "session"
    client.tool_titles = {}
    client.cancellation = threading.Event()
    client.deadline = time.monotonic() + 10
    seen: list[list[object]] = []

    def decide(_title: object, paths: list[object]) -> bool:
        seen.append(paths)
        return False

    monkeypatch.setattr(client, "_decide", decide)
    accepted, result = client._acp_permission({
        "sessionId": "session",
        "toolCall": {
            "toolCallId": "tool",
            "name": "read",
            "title": "Read secret",
            "kind": "read",
            "rawInput": {"path": str(outside)},
            "locations": [{"path": str(outside)}],
        },
        "options": [
            {"kind": "allow_once", "optionId": "allow-one"},
            {"kind": "reject_once", "optionId": "reject-one"},
        ],
    })
    assert accepted is False
    assert result == {"outcome": {"outcome": "selected", "optionId": "reject-one"}}
    assert seen == [[]]
    assert calls == []


def test_local_read_paths_fails_closed_when_file_check_raises(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    root = tmp_path / "Workspace"
    root.mkdir()
    note = root / "note.txt"
    note.write_text("fixture", encoding="utf-8")

    def raise_permission_error(_self: Path) -> bool:
        raise PermissionError("denied")

    monkeypatch.setattr(Path, "is_file", raise_permission_error)
    assert _local_read_paths([str(note)], root) == []


def test_acp_permission_matches_request_path_through_local_path_form(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    root = tmp_path / "Long Workspace Name"
    root.mkdir()
    note = root / "note.txt"
    note.write_text("fixture", encoding="utf-8")
    original_form = agent_protocol._local_path_form
    original_precheck = agent_protocol._local_path_precheck

    def fake_precheck(path: Path, boundary: object) -> bool:
        if "LONGWO~1" in str(path):
            return True
        return original_precheck(path, boundary)  # type: ignore[arg-type]

    def fake_form(path: Path, **kwargs: object) -> str | None:
        text = str(path)
        if "LONGWO~1" in text:
            path = Path(text.replace("LONGWO~1", "Long Workspace Name"))
        return original_form(path, **kwargs)  # type: ignore[arg-type]

    monkeypatch.setattr(agent_protocol, "_local_path_precheck", fake_precheck)
    monkeypatch.setattr(agent_protocol, "_local_path_form", fake_form)
    client = object.__new__(_Stdio)
    client.cwd = root
    client.session_id = "session"
    client.tool_titles = {}
    client.cancellation = threading.Event()
    client.deadline = time.monotonic() + 10
    seen: list[list[object]] = []

    def decide(_title: object, paths: list[object]) -> bool:
        seen.append(paths)
        return bool(paths)

    monkeypatch.setattr(client, "_decide", decide)

    def permission(location: str) -> tuple[bool, dict[str, object]]:
        return client._acp_permission({
            "sessionId": "session",
            "toolCall": {
                "toolCallId": "tool",
                "name": "read",
                "title": "Read note",
                "kind": "read",
                "rawInput": {"path": "note.txt"},
                "locations": [{"path": location}],
            },
            "options": [
                {"kind": "allow_once", "optionId": "allow-one"},
                {"kind": "reject_once", "optionId": "reject-one"},
            ],
        })

    accepted, result = permission(str(tmp_path / "LONGWO~1" / "note.txt"))
    assert accepted is True
    assert result == {"outcome": {"outcome": "selected", "optionId": "allow-one"}}
    assert seen == [[str(note)]]

    accepted, result = permission(str(tmp_path / "Other Workspace" / "note.txt"))
    assert accepted is False
    assert result == {"outcome": {"outcome": "selected", "optionId": "reject-one"}}
    assert seen[-1] == []


def test_windows_expansion_waits_for_reparse_point_lstat(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    root = tmp_path / "Workspace"
    root.mkdir()
    outside = tmp_path / "Outside"
    outside.mkdir()
    (outside / "secret.txt").write_text("secret", encoding="utf-8")
    root_resolved = root.resolve()
    direct_junction = root_resolved / "direct-junction"
    _make_directory_link(direct_junction, outside)
    safe = root_resolved / "safe"
    safe.mkdir()
    nested_junction = safe / "nested-junction"
    _make_directory_link(nested_junction, outside)
    real_lstat = os.lstat
    calls: list[Path] = []
    events: list[tuple[str, Path]] = []

    def recording_lstat(path: Any) -> os.stat_result:
        recorded = Path(path)
        events.append(("lstat", recorded))
        return real_lstat(path)

    def recording_long(path: Path) -> str | None:
        recorded = Path(path)
        calls.append(recorded)
        events.append(("long", recorded))
        return str(recorded)

    monkeypatch.setattr(agent_protocol.os, "lstat", recording_lstat)
    monkeypatch.setattr(agent_protocol, "_windows_long_path", recording_long)

    direct_candidate = direct_junction / "secret.txt"
    assert _local_read_paths([str(direct_candidate)], root) == []
    assert calls == []
    assert any(kind == "lstat" and path == direct_junction for kind, path in events)
    assert not any(kind == "long" for kind, _path in events)

    if sys.platform == "win32":
        events.clear()
        calls.clear()
        nested_candidate = nested_junction / "secret.txt"
        assert _local_read_paths([str(nested_candidate)], root) == []
        assert calls == [safe]
        junction_index = next(
            index
            for index, (kind, path) in enumerate(events)
            if kind == "lstat" and path == nested_junction
        )
        long_indexes = [index for index, (kind, _path) in enumerate(events) if kind == "long"]
        assert long_indexes and max(long_indexes) < junction_index
        assert all(
            call == safe
            and call != nested_junction
            and call != nested_candidate
            and nested_junction not in call.parents
            for call in calls
        )

    calls.clear()
    events.clear()
    nested_candidate = nested_junction / "secret.txt"
    assert _local_path_form(nested_candidate, windows=True, root=root) is None
    assert calls == [safe]
    junction_index = next(
        index
        for index, (kind, path) in enumerate(events)
        if kind == "lstat" and path == nested_junction
    )
    long_indexes = [index for index, (kind, _path) in enumerate(events) if kind == "long"]
    assert long_indexes and max(long_indexes) < junction_index
    assert all(
        call == safe
        and call != nested_junction
        and call != nested_candidate
        and nested_junction not in call.parents
        for call in calls
    )


def test_acp_permission_rejects_junction_without_long_path_expansion(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    root = tmp_path / "Workspace"
    root.mkdir()
    outside = tmp_path / "Outside"
    outside.mkdir()
    secret = outside / "secret.txt"
    secret.write_text("secret", encoding="utf-8")
    junction = root.resolve() / "junction"
    _make_directory_link(junction, outside)
    candidate = junction / "secret.txt"
    calls: list[Path] = []
    events: list[tuple[str, Path]] = []
    real_lstat = os.lstat

    def recording_lstat(path: Any) -> os.stat_result:
        recorded = Path(path)
        events.append(("lstat", recorded))
        return real_lstat(path)

    def recording_long(path: Path) -> str | None:
        recorded = Path(path)
        calls.append(recorded)
        events.append(("long", recorded))
        return str(recorded)

    monkeypatch.setattr(agent_protocol.os, "lstat", recording_lstat)
    monkeypatch.setattr(agent_protocol, "_windows_long_path", recording_long)
    client = object.__new__(_Stdio)
    client.cwd = root
    client.session_id = "session"
    client.tool_titles = {}
    client.cancellation = threading.Event()
    client.deadline = time.monotonic() + 10
    seen: list[list[object]] = []

    def decide(_title: object, paths: list[object]) -> bool:
        seen.append(paths)
        return False

    monkeypatch.setattr(client, "_decide", decide)
    accepted, result = client._acp_permission({
        "sessionId": "session",
        "toolCall": {
            "toolCallId": "tool",
            "name": "read",
            "title": "Read secret",
            "kind": "read",
            "rawInput": {"path": str(candidate)},
            "locations": [{"path": str(candidate)}],
        },
        "options": [
            {"kind": "allow_once", "optionId": "allow-one"},
            {"kind": "reject_once", "optionId": "reject-one"},
        ],
    })
    assert accepted is False
    assert result == {"outcome": {"outcome": "selected", "optionId": "reject-one"}}
    assert seen == [[]]
    assert calls == []
    assert not any(kind == "long" for kind, _path in events)
    assert any(kind == "lstat" and path == junction for kind, path in events)


def test_windows_alias_match_does_not_casefold_unicode(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    root = tmp_path / "multiprocessing"
    root.mkdir()
    note = root / "note.txt"
    note.write_text("fixture", encoding="utf-8")
    calls: list[Path] = []

    def fake_long(path: Path) -> str | None:
        calls.append(path)
        return str(path)

    monkeypatch.setattr(agent_protocol, "_windows_long_path", fake_long)
    candidate = tmp_path / "multiproceßing" / "note.txt"
    assert _local_read_paths([str(candidate)], root) == []
    assert calls == []
    assert agent_protocol._windows_component_equal("multiprocessing", "multiproceßing") is False
    is_windows = sys.platform == "win32"
    assert agent_protocol._windows_component_equal("Users", "users") is is_windows
    assert agent_protocol._windows_prefix_equal("C:", "c:") is is_windows
    assert agent_protocol._windows_prefix_equal("C:\\Users", "c:\\users") is is_windows
    if is_windows:
        assert _local_read_paths(
            [str(tmp_path / "MULTIPROCESSING" / "NOTE.TXT")], root
        ) == ["note.txt"]
        lowered_drive = str(note)[0].lower() + str(note)[1:]
        assert _local_read_paths([lowered_drive], root) == ["note.txt"]
    else:
        calls.clear()
        assert _local_read_paths(
            [str(tmp_path / "MULTIPROCESSING" / "note.txt")], root
        ) == []
        assert calls == []


@pytest.mark.skipif(sys.platform != "win32", reason="Windows 8.3 short paths are Windows-specific")
def test_local_read_paths_accepts_all_16_windows_8_3_combinations(tmp_path: Path) -> None:
    root = tmp_path / "Long Workspace Name"
    chapter = root / "Long Chapter Folder"
    chapter.mkdir(parents=True)
    note = chapter / "Long Note File.txt"
    note.write_text("fixture", encoding="utf-8")
    short_root = _windows_short_path(root)
    short_chapter = _windows_short_path(chapter)
    short_note = _windows_short_path(note)
    if (
        not short_root
        or not short_chapter
        or not short_note
        or short_root.lower() == str(root).lower()
        or short_chapter.lower() == str(chapter).lower()
        or short_note.lower() == str(note).lower()
    ):
        pytest.skip("8.3 short names are disabled for part of this temporary volume")
    expected = ["Long Chapter Folder/Long Note File.txt"]
    expected_form = _local_path_form(note, root=root)
    assert expected_form is not None
    chapter_names = ("Long Chapter Folder", Path(short_chapter).name)
    file_names = ("Long Note File.txt", Path(short_note).name)
    combinations = 0
    for root_arg in (root, Path(short_root)):
        for root_prefix in (str(root), short_root):
            for chapter_name in chapter_names:
                for file_name in file_names:
                    candidate = Path(root_prefix) / chapter_name / file_name
                    assert _local_read_paths([str(candidate)], root_arg) == expected
                    assert _local_path_form(candidate, root=root_arg) == expected_form
                    combinations += 1
    assert combinations == 16


def test_local_read_paths_fails_closed_when_boundary_form_path_raises(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    root = tmp_path / "Workspace"
    root.mkdir()
    note = root / "note.txt"
    note.write_text("fixture", encoding="utf-8")
    boundary = agent_protocol._local_path_boundary(root)
    assert boundary is not None
    real_path = agent_protocol.Path
    raised = False

    def raising_path(value: object, *args: object, **kwargs: object) -> Path:
        nonlocal raised
        if not args and not kwargs and value == boundary.form:
            raised = True
            raise ValueError("simulated boundary form failure")
        return real_path(value, *args, **kwargs)  # type: ignore[arg-type]

    monkeypatch.setattr(agent_protocol, "_local_path_boundary", lambda _root: boundary)
    monkeypatch.setattr(agent_protocol, "Path", raising_path)
    assert _local_read_paths([str(note)], root) == []
    assert raised is True


def test_acp_permission_fails_closed_when_path_construction_raises(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    root = tmp_path / "Workspace"
    root.mkdir()
    note = root / "note.txt"
    note.write_text("fixture", encoding="utf-8")
    client = object.__new__(_Stdio)
    client.cwd = root
    client.session_id = "session"
    client.tool_titles = {}
    client.cancellation = threading.Event()
    client.deadline = time.monotonic() + 10
    seen: list[list[object]] = []

    def decide(_title: object, paths: list[object]) -> bool:
        seen.append(paths)
        return False

    monkeypatch.setattr(client, "_decide", decide)

    def permission(raw_path: str, location: str) -> tuple[bool, dict[str, object]]:
        return client._acp_permission({
            "sessionId": "session",
            "toolCall": {
                "toolCallId": "tool",
                "name": "read",
                "title": "Read note",
                "kind": "read",
                "rawInput": {"path": raw_path},
                "locations": [{"path": location}],
            },
            "options": [
                {"kind": "allow_once", "optionId": "allow-one"},
                {"kind": "reject_once", "optionId": "reject-one"},
            ],
        })

    real_path = agent_protocol.Path
    rejected = {"outcome": {"outcome": "selected", "optionId": "reject-one"}}

    def make_raising_path(bad: str) -> Any:
        def raising_path(value: object, *args: object, **kwargs: object) -> Path:
            if not args and not kwargs and value == bad:
                raise ValueError("simulated ACP path failure")
            return real_path(value, *args, **kwargs)  # type: ignore[arg-type]

        return raising_path

    for bad_value in (str(note), str(root / "LONGWO~1" / "note.txt")):
        monkeypatch.setattr(agent_protocol, "Path", make_raising_path(bad_value))
        seen.clear()
        accepted, result = permission(str(note), bad_value)
        assert accepted is False
        assert result == rejected
        assert seen == [[]]

    monkeypatch.setattr(agent_protocol, "Path", real_path)

    def raising_precheck(_path: Path, _boundary: object) -> bool:
        raise ValueError("simulated precheck failure")

    monkeypatch.setattr(agent_protocol, "_local_path_precheck", raising_precheck)
    seen.clear()
    accepted, result = permission(str(note), str(note))
    assert accepted is False
    assert result == rejected
    assert seen == [[]]


def test_local_read_paths_rejects_noncanonical_raw_paths_before_expansion(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = tmp_path / "Workspace"
    (root / "notes").mkdir(parents=True)
    for relative in ("AGENTS.md", "notes/a.md"):
        (root / relative).write_text("fixture", encoding="utf-8")
    real_lstat = os.lstat
    lstat_calls: list[str] = []
    long_calls: list[Path] = []

    def recording_lstat(path: Any) -> os.stat_result:
        lstat_calls.append(str(path))
        return real_lstat(path)

    def recording_long(path: Path) -> str | None:
        long_calls.append(Path(path))
        return str(path)

    monkeypatch.setattr(agent_protocol.os, "lstat", recording_lstat)
    monkeypatch.setattr(agent_protocol, "_windows_long_path", recording_long)
    assert agent_protocol._local_path_boundary(root) is not None
    baseline_lstat = list(lstat_calls)
    for relative in ("AGENTS.md", "notes/a.md"):
        for value in _noncanonical_absolute_variants(root, relative):
            lstat_calls.clear()
            long_calls.clear()
            assert _local_read_paths([value], root) == []
            assert lstat_calls == baseline_lstat
            assert long_calls == []
    assert _local_read_paths([str(root / "AGENTS.md")], root) == ["AGENTS.md"]


@pytest.mark.parametrize("relative", ["AGENTS.md", "src/a.py"])
@pytest.mark.parametrize("absolute", [False, True])
def test_acp_permission_allows_clean_targets_with_real_decide(
    tmp_path: Path, relative: str, absolute: bool
) -> None:
    root = tmp_path / "Workspace"
    target = root / relative
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text("fixture", encoding="utf-8")
    client, prompts = _allow_once_client(root)
    raw_path = str(target) if absolute else relative

    accepted, result = client._acp_permission({
        "sessionId": "session",
        "toolCall": {
            "toolCallId": "tool",
            "name": "read",
            "title": "Read note",
            "kind": "read",
            "rawInput": {"path": raw_path},
            "locations": [{"path": str(target)}],
        },
        "options": [
            {"kind": "allow_once", "optionId": "allow-one"},
            {"kind": "reject_once", "optionId": "reject-one"},
        ],
    })
    assert accepted is True
    assert result == {"outcome": {"outcome": "selected", "optionId": "allow-one"}}
    assert prompts and prompts[-1].read_paths == [relative]


@pytest.mark.parametrize("mode", ["both", "raw_input", "location"])
def test_acp_permission_rejects_noncanonical_raw_paths_with_real_allow_once(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, mode: str
) -> None:
    root = tmp_path / "Workspace"
    (root / "notes").mkdir(parents=True)
    targets = {
        "AGENTS.md": root / "AGENTS.md",
        "notes/a.md": root / "notes" / "a.md",
    }
    for target in targets.values():
        target.write_text("fixture", encoding="utf-8")
    real_lstat = os.lstat
    lstat_calls: list[str] = []
    long_calls: list[Path] = []

    def recording_lstat(path: Any) -> os.stat_result:
        lstat_calls.append(str(path))
        return real_lstat(path)

    def recording_long(path: Path) -> str | None:
        long_calls.append(Path(path))
        return str(path)

    monkeypatch.setattr(agent_protocol.os, "lstat", recording_lstat)
    monkeypatch.setattr(agent_protocol, "_windows_long_path", recording_long)
    assert agent_protocol._local_path_boundary(root) is not None
    baseline_lstat = list(lstat_calls)
    client, prompts = _allow_once_client(root)
    rejected = {"outcome": {"outcome": "selected", "optionId": "reject-one"}}
    for relative, target in targets.items():
        for malformed in _noncanonical_absolute_variants(root, relative):
            if mode == "both":
                raw_path, location = malformed, malformed
            elif mode == "raw_input":
                raw_path, location = malformed, str(target)
            else:
                raw_path, location = relative, malformed
            lstat_calls.clear()
            long_calls.clear()
            prompts.clear()
            accepted, result = client._acp_permission({
                "sessionId": "session",
                "toolCall": {
                    "toolCallId": "tool",
                    "name": "read",
                    "title": "Read note",
                    "kind": "read",
                    "rawInput": {"path": raw_path},
                    "locations": [{"path": location}],
                },
                "options": [
                    {"kind": "allow_once", "optionId": "allow-one"},
                    {"kind": "reject_once", "optionId": "reject-one"},
                ],
            })
            assert accepted is False
            assert result == rejected
            assert prompts and prompts[-1].read_paths == []
            assert lstat_calls == baseline_lstat
            assert long_calls == []


@pytest.mark.parametrize("relative", ["AGENTS.md", "notes/a.md"])
def test_acp_permission_rejects_noncanonical_relative_raw_inputs_with_real_allow_once(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, relative: str
) -> None:
    root = tmp_path / "Workspace"
    target = root / relative
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text("fixture", encoding="utf-8")
    real_lstat = os.lstat
    lstat_calls: list[str] = []
    long_calls: list[Path] = []

    def recording_lstat(path: Any) -> os.stat_result:
        lstat_calls.append(str(path))
        return real_lstat(path)

    def recording_long(path: Path) -> str | None:
        long_calls.append(Path(path))
        return str(path)

    monkeypatch.setattr(agent_protocol.os, "lstat", recording_lstat)
    monkeypatch.setattr(agent_protocol, "_windows_long_path", recording_long)
    assert agent_protocol._local_path_boundary(root) is not None
    baseline_lstat = list(lstat_calls)
    client, prompts = _allow_once_client(root)
    rejected = {"outcome": {"outcome": "selected", "optionId": "reject-one"}}
    for malformed in _noncanonical_relative_variants(relative):
        lstat_calls.clear()
        long_calls.clear()
        prompts.clear()
        accepted, result = client._acp_permission({
            "sessionId": "session",
            "toolCall": {
                "toolCallId": "tool",
                "name": "read",
                "title": "Read note",
                "kind": "read",
                "rawInput": {"path": malformed},
                "locations": [{"path": str(target)}],
            },
            "options": [
                {"kind": "allow_once", "optionId": "allow-one"},
                {"kind": "reject_once", "optionId": "reject-one"},
            ],
        })
        assert accepted is False
        assert result == rejected
        assert prompts and prompts[-1].read_paths == []
        assert lstat_calls == baseline_lstat
        assert long_calls == []
