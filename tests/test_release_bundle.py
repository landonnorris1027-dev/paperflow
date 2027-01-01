from __future__ import annotations

import contextlib
import hashlib
import http.server
import importlib.util
import json
import os
import re
import shutil
import subprocess
import sys
import threading
import urllib.parse
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

import pytest

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / "scripts" / "ci"
SOURCE_SHA = "0123456789abcdef0123456789abcdef01234567"
OTHER_SHA = "fedcba9876543210fedcba9876543210fedcba98"
EXECUTION_SHA = "1111222233334444555566667777888899990000"
BUILD_ID = "b7-test-20270101"
VERSION = "0.3.2"
RUN_ID = "123456789"
ARTIFACT_ID = 987654321
REPOSITORY = "example/paperflow"
RUN_URL = "https://github.com/example/paperflow/actions/runs/123456789"
EXPECTED_PYTHON_EMBED_SHA256 = (
    "4acbed6dd1c744b0376e3b1cf57ce906f9dc9e95e68824584c8099a63025a3c3"
)
SIGNATURE_NAMES = (
    "python.exe",
    "python312.dll",
    "python3.dll",
    "vcruntime140.dll",
    "vcruntime140_1.dll",
)
WINDOWS_RUN_META = {
    "id": int(RUN_ID),
    "event": "workflow_dispatch",
    "status": "completed",
    "conclusion": "success",
    "path": ".github/workflows/windows-build.yml",
    "head_branch": "main",
    "head_sha": EXECUTION_SHA,
    "repository": {"full_name": REPOSITORY},
    "head_repository": {"full_name": REPOSITORY},
}
DEFAULT_RUN_ARTIFACTS = {
    "total_count": 1,
    "artifacts": [
        {
            "id": ARTIFACT_ID,
            "name": f"paperflow-windows-candidate-{BUILD_ID}",
            "expired": False,
            "workflow_run": {"id": int(RUN_ID)},
        }
    ],
}
DEFAULT = object()


def _valid_signatures(status: str = "Valid") -> dict[str, dict[str, str]]:
    subjects = {
        "python.exe": "CN=Python Software Foundation, O=Python Software Foundation",
        "python312.dll": "CN=Python Software Foundation, O=Python Software Foundation",
        "python3.dll": "CN=Python Software Foundation, O=Python Software Foundation",
        "vcruntime140.dll": "CN=Microsoft Corporation, O=Microsoft Corporation",
        "vcruntime140_1.dll": "CN=Microsoft Corporation, O=Microsoft Corporation",
    }
    return {
        name: {
            "status": status,
            "subject": subjects[name],
            "thumbprint": f"{index + 1:040X}",
        }
        for index, name in enumerate(SIGNATURE_NAMES)
    }


def _clear_conflict_report(
    *,
    tag: str,
    draft_releases_visible: bool = True,
    token_present: bool = True,
    pages_checked: int = 1,
    releases_checked: int = 1,
) -> dict[str, Any]:
    return {
        "tag": tag,
        "pages_checked": pages_checked,
        "releases_checked": releases_checked,
        "draft_releases_visible": draft_releases_visible,
        "token_present": token_present,
        "tag_exists": False,
        "matching_releases": [],
        "api_errors": [],
    }


def _run_script(
    script: str,
    *args: str,
    env: dict[str, str] | None = None,
) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, str(SCRIPTS / script), *args],
        cwd=str(ROOT),
        env=env,
        capture_output=True,
        check=False,
        encoding="utf-8",
        errors="replace",
        shell=False,
        text=True,
        timeout=120,
    )


def _write_text(path: Path, content: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content, encoding="utf-8", newline="\n")


def _write_json(path: Path, data: Any) -> None:
    _write_text(path, json.dumps(data, ensure_ascii=False, indent=2) + "\n")


def _read_json(path: Path) -> Any:
    return json.loads(path.read_text(encoding="utf-8"))


def _create_build_fixture(
    tmp_path: Path,
    *,
    source_sha: str = SOURCE_SHA,
    build_id: str = BUILD_ID,
    version: str = VERSION,
    signature_status: str = "Valid",
) -> dict[str, Any]:
    release_dir = tmp_path / "release"
    release_dir.mkdir(parents=True, exist_ok=True)
    exe_name = f"PaperFlow-Setup-{version}-x64-{build_id}.exe"
    archived = release_dir / exe_name
    exe_bytes = b"MZ" + b"synthetic-paperflow-installer" * 128
    archived.write_bytes(exe_bytes)
    exe_sha = hashlib.sha256(exe_bytes).hexdigest()
    signatures = _valid_signatures(signature_status)
    manifest: dict[str, Any] = {
        "version": version,
        "build_identity": {
            "schema_version": 1,
            "product": "PaperFlow",
            "version": version,
            "build_id": build_id,
            "git_commit": source_sha,
            "git_branch": "",
            "product_snapshot_sha256": "0" * 64,
            "product_file_count": 2,
            "built_at_utc": "2027-01-01T00:00:00Z",
        },
        "target": "windows-x64-dir-and-nsis",
        "built_at_utc": "2027-01-01T00:00:00Z",
        "source_commit": source_sha,
        "source_status": [],
        "build_directory": r"C:\Users\runneradmin\work\paperflow\desktop\build",
        "artifact_directory": (
            r"C:\Users\runneradmin\work\paperflow\desktop\build\package\win-unpacked"
        ),
        "installer": {
            "path": f"PaperFlow-Setup-{version}-x64.exe",
            "full_path": (
                r"C:\Users\runneradmin\work\paperflow\desktop\build\package"
                f"\\PaperFlow-Setup-{version}-x64.exe"
            ),
            "bytes": len(exe_bytes),
            "sha256": exe_sha,
            "archived_path": str(archived),
            "archived_sha256": exe_sha,
        },
        "versions": {
            "python": "Python 3.12.10",
            "python_embed_sha256": EXPECTED_PYTHON_EMBED_SHA256,
            "python_embed_signatures": signatures,
            "uv": "uv 0.13.7",
            "node": "v22.0.0",
            "npm": "10.0.0",
            "electron": "45.5.0",
            "electron_builder": "26.18.0",
        },
        "commands": [
            "uv sync --locked",
            "web: npm.cmd ci",
            "web: npm.cmd run build",
            (
                "python-embed: https://www.python.org/ftp/python/3.12.10/"
                f"python-3.12.10-embed-amd64.zip (sha256:{EXPECTED_PYTHON_EMBED_SHA256})"
            ),
            "desktop: npm.cmd ci",
            "desktop: ELECTRON_INSTALL_PLATFORM=win32 npm.cmd run pack:nsis",
        ],
        "locks": [
            {"path": "uv.lock", "sha256": "1" * 64},
            {"path": "web/package-lock.json", "sha256": "2" * 64},
        ],
        "files": [
            {"path": "PaperFlow.exe", "bytes": 100, "sha256": "a" * 64},
            {"path": "resources/backend/python.exe", "bytes": 200, "sha256": "b" * 64},
        ],
    }
    manifest_path = tmp_path / "desktop" / "build" / "package" / "build-manifest.json"
    _write_json(manifest_path, manifest)
    return {
        "manifest": manifest,
        "manifest_path": manifest_path,
        "archived": archived,
        "exe_name": exe_name,
        "exe_sha": exe_sha,
        "exe_bytes": exe_bytes,
        "out_dir": tmp_path / "bundle",
        "summary": tmp_path / "prepare-summary.md",
    }


def _write_fixture_manifest(fixture: dict[str, Any]) -> None:
    _write_json(fixture["manifest_path"], fixture["manifest"])


def _run_prepare(
    fixture: dict[str, Any],
    *,
    source_sha: str = SOURCE_SHA,
    build_id: str = BUILD_ID,
    workflow_execution_ref: str = "refs/heads/main",
    workflow_execution_sha: str = EXECUTION_SHA,
    github_repository: str = REPOSITORY,
    github_workflow_path: str = ".github/workflows/windows-build.yml",
    run_url: str = RUN_URL,
    out_dir: Path | None = None,
    summary: bool = True,
) -> subprocess.CompletedProcess[str]:
    args = [
        "--manifest",
        str(fixture["manifest_path"]),
        "--out-dir",
        str(out_dir or fixture["out_dir"]),
        "--source-sha",
        source_sha,
        "--build-id",
        build_id,
        "--run-id",
        RUN_ID,
        "--run-url",
        run_url,
        "--workflow-execution-ref",
        workflow_execution_ref,
        "--workflow-execution-sha",
        workflow_execution_sha,
        "--github-repository",
        github_repository,
        "--github-workflow-path",
        github_workflow_path,
    ]
    if summary:
        args += ["--summary-file", str(fixture["summary"])]
    return _run_script("prepare_release_bundle.py", *args)


def _prepare_ok(tmp_path: Path) -> dict[str, Any]:
    fixture = _create_build_fixture(tmp_path)
    result = _run_prepare(fixture)
    assert result.returncode == 0, result.stdout + result.stderr
    fixture["out_dir"].exists()
    return fixture


def _run_verify(
    bundle_dir: Path,
    *,
    tmp_path: Path,
    expected_sha: str = SOURCE_SHA,
    expected_installer_sha256: str | None = None,
    tag: str = "dryrun-p03-verify",
    dry_run: bool = True,
    confirm_publish: str = "",
    prerelease: bool = False,
    make_latest: bool = False,
    expected_run_id: str | None = RUN_ID,
    expected_repository: str | None = REPOSITORY,
    expected_artifact_id: Any = DEFAULT,
    run_meta: Any = DEFAULT,
    run_artifacts: Any = DEFAULT,
    conflict_report: Any = DEFAULT,
    github_output: Path | None = None,
    summary_file: Path | None = None,
) -> subprocess.CompletedProcess[str]:
    if expected_installer_sha256 is None:
        exes = sorted(bundle_dir.glob("PaperFlow-Setup-*.exe"))
        assert len(exes) == 1
        expected_installer_sha256 = hashlib.sha256(exes[0].read_bytes()).hexdigest()
    if expected_artifact_id is DEFAULT:
        expected_artifact_id = None if dry_run else str(ARTIFACT_ID)
    if run_meta is DEFAULT:
        run_meta = WINDOWS_RUN_META
    if run_artifacts is DEFAULT:
        run_artifacts = DEFAULT_RUN_ARTIFACTS
    if conflict_report is DEFAULT:
        conflict_report = _clear_conflict_report(tag=tag, draft_releases_visible=True)
    args = [
        "--bundle-dir",
        str(bundle_dir),
        "--expected-sha",
        expected_sha,
        "--expected-installer-sha256",
        expected_installer_sha256,
        "--tag",
        tag,
        "--confirm-publish",
        confirm_publish,
        "--prerelease",
        "true" if prerelease else "false",
        "--make-latest",
        "true" if make_latest else "false",
    ]
    if dry_run:
        args.append("--dry-run")
    if expected_run_id is not None:
        args += ["--expected-run-id", expected_run_id]
    if expected_repository is not None:
        args += ["--expected-repository", expected_repository]
    if expected_artifact_id is not None:
        args += ["--expected-artifact-id", expected_artifact_id]
    if run_meta is not None:
        run_meta_path = tmp_path / "run-meta.json"
        _write_json(run_meta_path, run_meta)
        args += ["--run-meta-json", str(run_meta_path)]
    if run_artifacts is not None:
        artifacts_path = tmp_path / "run-artifacts.json"
        _write_json(artifacts_path, run_artifacts)
        args += ["--run-artifacts-json", str(artifacts_path)]
    if conflict_report is not None:
        conflict_path = tmp_path / "conflict-report.json"
        _write_json(conflict_path, conflict_report)
        args += ["--conflict-report", str(conflict_path)]
    if github_output is not None:
        args += ["--github-output", str(github_output)]
    if summary_file is not None:
        args += ["--summary-file", str(summary_file)]
    return _run_script("verify_release_bundle.py", *args)


def _iter_strings(value: Any) -> Iterator[str]:
    if isinstance(value, str):
        yield value
    elif isinstance(value, dict):
        for key, item in value.items():
            if isinstance(key, str):
                yield key
            yield from _iter_strings(item)
    elif isinstance(value, list | tuple):
        for item in value:
            yield from _iter_strings(item)


def _assert_no_absolute_path_leak(data: Any, forbidden_paths: list[str]) -> None:
    forbidden_normalized = [
        path.replace("\\", "/").casefold() for path in forbidden_paths
    ]
    for text in _iter_strings(data):
        normalized = text.replace("\\", "/").casefold()
        assert not re.search(r"(?<![a-z0-9+.-])[a-z]:/", normalized), text
        assert "\\\\" not in text, text
        assert "/users/" not in normalized, text
        assert "/home/" not in normalized, text
        for forbidden in forbidden_normalized:
            assert forbidden not in normalized, (forbidden, text)


def test_prepare_release_bundle_success_and_sanitizes(tmp_path: Path) -> None:
    fixture = _prepare_ok(tmp_path)
    bundle = fixture["out_dir"]
    exe_name = fixture["exe_name"]
    exe_sha = fixture["exe_sha"]

    names = {entry.name for entry in bundle.iterdir()}
    assert names == {
        exe_name,
        "SHA256SUMS.txt",
        "build-manifest.sanitized.json",
        "release-metadata.json",
    }
    assert "windows-build.log" not in names
    assert (bundle / exe_name).read_bytes() == fixture["exe_bytes"]
    assert (bundle / "SHA256SUMS.txt").read_text(encoding="utf-8") == (
        f"{exe_sha}  {exe_name}\n"
    )

    sanitized_text = (bundle / "build-manifest.sanitized.json").read_text(encoding="utf-8")
    sanitized = json.loads(sanitized_text)
    assert "build_directory" not in sanitized
    assert "artifact_directory" not in sanitized
    assert "full_path" not in sanitized["installer"]
    assert "archived_path" not in sanitized["installer"]
    assert "files" not in sanitized
    assert sanitized["installer"] == {
        "path": exe_name,
        "bytes": len(fixture["exe_bytes"]),
        "sha256": exe_sha,
    }
    assert sanitized["source_commit"] == SOURCE_SHA
    assert sanitized["version"] == VERSION
    assert sanitized["file_count"] == 2
    expected_lines = sorted(
        [
            f"{'a' * 64}  PaperFlow.exe\n",
            f"{'b' * 64}  resources/backend/python.exe\n",
        ]
    )
    expected_manifest_sha = hashlib.sha256(
        "".join(expected_lines).encode("utf-8")
    ).hexdigest()
    assert sanitized["files_manifest_sha256"] == expected_manifest_sha
    assert "C:\\Users\\runneradmin" not in sanitized_text
    assert str(fixture["archived"]) not in sanitized_text
    assert sanitized["versions"]["python_embed_signatures"] == (
        fixture["manifest"]["versions"]["python_embed_signatures"]
    )
    assert any(
        command.startswith("python-embed: https://www.python.org/")
        for command in sanitized["commands"]
    )
    _assert_no_absolute_path_leak(
        sanitized,
        [
            fixture["manifest"]["build_directory"],
            fixture["manifest"]["artifact_directory"],
            fixture["manifest"]["installer"]["full_path"],
            fixture["manifest"]["installer"]["archived_path"],
        ],
    )

    metadata = _read_json(bundle / "release-metadata.json")
    assert metadata["schema_version"] == 1
    assert metadata["version"] == VERSION
    assert metadata["build_id"] == BUILD_ID
    assert metadata["source_sha"] == SOURCE_SHA
    assert metadata["source_commit"] == SOURCE_SHA
    assert metadata["github_run_id"] == RUN_ID
    assert metadata["github_run_url"] == RUN_URL
    assert metadata["github_repository"] == REPOSITORY
    assert metadata["github_workflow_path"] == ".github/workflows/windows-build.yml"
    assert metadata["workflow_execution_ref"] == "refs/heads/main"
    assert metadata["workflow_execution_sha"] == EXECUTION_SHA
    assert metadata["installer_name"] == exe_name
    assert metadata["installer_bytes"] == len(fixture["exe_bytes"])
    assert metadata["installer_sha256"] == exe_sha
    assert metadata["signing_status"] == "unsigned-shell-signed-embedded-python"
    assert len(metadata["python_embed_signatures"]) == 5
    assert metadata["python_embed_sha256"] == EXPECTED_PYTHON_EMBED_SHA256
    assert metadata["versions"] == fixture["manifest"]["versions"]
    assert metadata["locks"] == fixture["manifest"]["locks"]
    _assert_no_absolute_path_leak(
        metadata,
        [fixture["manifest"]["build_directory"], str(fixture["archived"])],
    )

    summary_text = fixture["summary"].read_text(encoding="utf-8")
    assert "### Windows Release Candidate Bundle" in summary_text
    assert f"| build_id | `{BUILD_ID}` |" in summary_text
    assert f"| installer_sha256 | `{exe_sha}` |" in summary_text


def test_prepare_release_bundle_rejects_invalid_provenance_inputs(tmp_path: Path) -> None:
    fixture = _create_build_fixture(tmp_path)
    bad_ref = _run_prepare(fixture, workflow_execution_ref="refs/heads/feature")
    assert bad_ref.returncode != 0
    assert "E_WORKFLOW_REF" in bad_ref.stdout
    bad_sha = _run_prepare(fixture, workflow_execution_sha="not-a-sha")
    assert bad_sha.returncode != 0
    assert "E_WORKFLOW_SHA" in bad_sha.stdout
    bad_repo = _run_prepare(fixture, github_repository="not-a-repo")
    assert bad_repo.returncode != 0
    assert "E_REPOSITORY" in bad_repo.stdout
    bad_path = _run_prepare(fixture, github_workflow_path=".github/workflows/other.yml")
    assert bad_path.returncode != 0
    assert "E_WORKFLOW_PATH" in bad_path.stdout


@pytest.mark.parametrize(
    "run_url",
    [
        "file:///tmp/dummy/x",
        f"https://github.com/other/repo/actions/runs/{RUN_ID}",
        f"https://github.com/{REPOSITORY}/actions/runs/{int(RUN_ID) + 1}",
        f"https://example.com/{REPOSITORY}/actions/runs/{RUN_ID}",
        f"https://github.com/{REPOSITORY}/actions/runs/{RUN_ID}/attempts/1",
    ],
)
def test_prepare_release_bundle_rejects_untrusted_run_url(
    tmp_path: Path,
    run_url: str,
) -> None:
    fixture = _create_build_fixture(tmp_path)
    result = _run_prepare(fixture, run_url=run_url)
    assert result.returncode != 0
    assert "E_RUN_META_INVALID" in result.stdout
    assert not fixture["out_dir"].exists()


@pytest.mark.parametrize(
    "bad_lock_path",
    [
        "/var/tmp/dummy/x",
        "/absolute/uv.lock",
        "../outside/uv.lock",
        "web/../uv.lock",
        r"web\package-lock.json",
        r"C:relative\uv.lock",
        "C:/absolute/uv.lock",
    ],
)
def test_prepare_release_bundle_rejects_non_relative_lock_paths(
    tmp_path: Path,
    bad_lock_path: str,
) -> None:
    fixture = _create_build_fixture(tmp_path)
    fixture["manifest"]["locks"][0]["path"] = bad_lock_path
    _write_fixture_manifest(fixture)
    result = _run_prepare(fixture)
    assert result.returncode != 0
    assert "E_MANIFEST_INVALID" in result.stdout
    assert "locks" in result.stdout
    assert not fixture["out_dir"].exists()


def test_prepare_release_bundle_rejects_source_sha_mismatch(tmp_path: Path) -> None:
    fixture = _create_build_fixture(tmp_path)
    result = _run_prepare(fixture, source_sha=OTHER_SHA)
    assert result.returncode != 0
    assert "source_commit" in result.stdout


def test_prepare_release_bundle_rejects_build_id_mismatch(tmp_path: Path) -> None:
    fixture = _create_build_fixture(tmp_path)
    result = _run_prepare(fixture, build_id="b7-other-9999")
    assert result.returncode != 0
    assert "build_id" in result.stdout


def test_prepare_release_bundle_rejects_tampered_installer(tmp_path: Path) -> None:
    fixture = _create_build_fixture(tmp_path)
    tampered = bytearray(fixture["exe_bytes"])
    tampered[2] ^= 0xFF
    fixture["archived"].write_bytes(bytes(tampered))
    result = _run_prepare(fixture)
    assert result.returncode != 0
    assert "E_INSTALLER_SHA256" in result.stdout


def test_prepare_release_bundle_rejects_invalid_signature(tmp_path: Path) -> None:
    fixture = _create_build_fixture(tmp_path, signature_status="HashMismatch")
    result = _run_prepare(fixture)
    assert result.returncode != 0
    assert "python_embed_signatures" in result.stdout
    assert "Valid" in result.stdout


def test_prepare_release_bundle_rejects_invalid_manifest_json(tmp_path: Path) -> None:
    fixture = _create_build_fixture(tmp_path)
    _write_text(fixture["manifest_path"], "{not valid json")
    result = _run_prepare(fixture)
    assert result.returncode != 0
    assert "cannot parse" in result.stdout


@pytest.mark.parametrize(
    ("mutation", "expected_code"),
    [
        ("only_one", "E_EMBED_SIGNATURE_INVALID"),
        ("extra", "E_EMBED_SIGNATURE_INVALID"),
        ("wrong_subject", "E_EMBED_SIGNATURE_INVALID"),
        ("bad_thumbprint", "E_EMBED_SIGNATURE_INVALID"),
    ],
)
def test_prepare_release_bundle_rejects_signature_policy_violations(
    tmp_path: Path,
    mutation: str,
    expected_code: str,
) -> None:
    fixture = _create_build_fixture(tmp_path)
    signatures = fixture["manifest"]["versions"]["python_embed_signatures"]
    if mutation == "only_one":
        fixture["manifest"]["versions"]["python_embed_signatures"] = {
            "python.exe": signatures["python.exe"]
        }
    elif mutation == "extra":
        signatures["extra.dll"] = signatures["python.exe"]
    elif mutation == "wrong_subject":
        signatures["python.exe"]["subject"] = "CN=Unknown Publisher"
    elif mutation == "bad_thumbprint":
        signatures["python312.dll"]["thumbprint"] = "not-a-thumbprint"
    _write_fixture_manifest(fixture)
    result = _run_prepare(fixture)
    assert result.returncode != 0
    assert expected_code in result.stdout


def test_prepare_release_bundle_rejects_python_embed_sha_mismatch(tmp_path: Path) -> None:
    fixture = _create_build_fixture(tmp_path)
    fixture["manifest"]["versions"]["python_embed_sha256"] = "0" * 64
    _write_fixture_manifest(fixture)
    result = _run_prepare(fixture)
    assert result.returncode != 0
    assert "E_PYTHON_EMBED_SHA256" in result.stdout


@pytest.mark.parametrize(
    ("field", "value", "expected_code"),
    [
        ("git_commit", OTHER_SHA, "E_SOURCE_SHA_MISMATCH"),
        ("version", "9.9.9", "E_VERSION_MISMATCH"),
        ("build_id", "other-build-id", "E_BUILD_ID_MISMATCH"),
    ],
)
def test_prepare_release_bundle_rejects_build_identity_mismatches(
    tmp_path: Path,
    field: str,
    value: str,
    expected_code: str,
) -> None:
    fixture = _create_build_fixture(tmp_path)
    fixture["manifest"]["build_identity"][field] = value
    _write_fixture_manifest(fixture)
    result = _run_prepare(fixture)
    assert result.returncode != 0
    assert expected_code in result.stdout


def test_prepare_release_bundle_rejects_installer_name_mismatches(tmp_path: Path) -> None:
    fixture = _create_build_fixture(tmp_path)
    fixture["manifest"]["installer"]["path"] = fixture["exe_name"]
    _write_fixture_manifest(fixture)
    result = _run_prepare(fixture)
    assert result.returncode != 0
    assert "E_INSTALLER_NAME_INVALID" in result.stdout

    fixture = _create_build_fixture(tmp_path / "second")
    wrong_archived = fixture["archived"].with_name(
        f"PaperFlow-Setup-{VERSION}-x64.exe"
    )
    fixture["archived"].rename(wrong_archived)
    fixture["archived"] = wrong_archived
    fixture["manifest"]["installer"]["archived_path"] = str(wrong_archived)
    _write_fixture_manifest(fixture)
    second_result = _run_prepare(fixture)
    assert second_result.returncode != 0
    assert "E_INSTALLER_NAME_INVALID" in second_result.stdout


@pytest.mark.parametrize(
    ("leak_kind", "leak_value"),
    [
        ("build_dir", r"C:\Users\runneradmin\work\paperflow\desktop\build"),
        ("unc", r"\\server\share\paperflow\secret.txt"),
        ("drive", r"D:\Temp\secret\paperflow.txt"),
        ("users", "/Users/runner/work/paperflow/secret.txt"),
        ("home", "/home/runner/work/paperflow/secret.txt"),
        ("tmp", "/tmp/dummy/x"),
        ("var_tmp", "/var/tmp/dummy/x"),
        ("mnt", "/mnt/c/Users/example/log"),
        ("opt", "/opt/example/log"),
        ("root", "/root/example/log"),
        ("etc", "/etc/passwd"),
    ],
)
def test_prepare_release_bundle_rejects_absolute_path_leaks_in_commands(
    tmp_path: Path,
    leak_kind: str,
    leak_value: str,
) -> None:
    fixture = _create_build_fixture(tmp_path)
    if leak_kind == "build_dir":
        leak_value = fixture["manifest"]["build_directory"]
    fixture["manifest"]["commands"] = [
        f"echo {leak_value}",
        *fixture["manifest"]["commands"],
    ]
    _write_fixture_manifest(fixture)
    result = _run_prepare(fixture)
    assert result.returncode != 0
    assert "E_SANITIZE_LEAK" in result.stdout


@pytest.mark.parametrize(
    "leak_command",
    [
        'echo "/tmp"',
        "cp /tmp ./cache",
        "/srv/资料/log",
        "/数据/example/log",
        "/private.log",
        "-I/opt/include",
        'cc "-I/opt/include"',
        'cc "-I/Users/example/Research Data/include"',
        "cc '-I/Users/example/Research Data/include'",
        'cc "--sysroot/opt/sdk"',
        'cc "-I/数据/include"',
    ],
)
def test_prepare_release_bundle_rejects_posix_path_regression_commands(
    tmp_path: Path,
    leak_command: str,
) -> None:
    fixture = _create_build_fixture(tmp_path)
    fixture["manifest"]["commands"] = [
        leak_command,
        *fixture["manifest"]["commands"],
    ]
    _write_fixture_manifest(fixture)
    result = _run_prepare(fixture)
    assert result.returncode != 0
    assert "E_SANITIZE_LEAK" in result.stdout
    assert "POSIX absolute path" in result.stdout
    assert not fixture["out_dir"].exists()


@pytest.mark.parametrize(
    ("value", "allowed"),
    [
        (r"C:\dummy\log", False),
        (r"\\server\share\log", False),
        ("/home/example/log", False),
        ("//server/share/x", False),
        ("/tmp/dummy/x", False),
        ("/var/tmp/dummy/x", False),
        ("/mnt/c/Users/example/log", False),
        ("/opt/example/log", False),
        ("/root/example/log", False),
        ("/etc/passwd", False),
        ("/tmp", False),
        ('echo "/tmp"', False),
        ("cp /tmp ./cache", False),
        ("/srv/资料/log", False),
        ("/数据/example/log", False),
        ("/private.log", False),
        ("-I/opt/include", False),
        ('cc "-I/opt/include"', False),
        ('cc "-I/Users/example/Research Data/include"', False),
        ("cc '-I/Users/example/Research Data/include'", False),
        ('cc "--sysroot/opt/sdk"', False),
        ('cc "-I/数据/include"', False),
        ("file:///C:/dummy/log", False),
        ("file://server/share/x", False),
        ("file:///home/example/log", False),
        ("file:///tmp/dummy/x", False),
        (r"-IC:\sdk\include", False),
        ("web/home/app.js", True),
        ('cc "my-dir/app.js"', True),
        ("web/package-lock.json", True),
        ("desktop/package-lock.json", True),
        ("refs/heads/main", True),
        (".github/workflows/windows-build.yml", True),
        ("CN=Python Software Foundation, O=Python Software Foundation", True),
        ("uv sync --locked --python 3.12", True),
        ("2027-01-01T00:00:00Z", True),
        (
            "https://www.python.org/ftp/python/3.12.10/"
            "python-3.12.10-embed-amd64.zip",
            True,
        ),
        ("http://example.invalid/python-embed.zip", True),
    ],
)
def test_prepare_release_bundle_sanitization_boundaries(
    tmp_path: Path,
    value: str,
    allowed: bool,
) -> None:
    fixture = _create_build_fixture(tmp_path)
    fixture["manifest"]["commands"] = [*fixture["manifest"]["commands"], value]
    _write_fixture_manifest(fixture)
    result = _run_prepare(fixture)
    if allowed:
        assert result.returncode == 0, result.stdout + result.stderr
    else:
        assert result.returncode != 0
        assert "E_SANITIZE_LEAK" in result.stdout


def test_prepare_release_bundle_sanitization_walker_covers_keys_and_tuples() -> None:
    spec = importlib.util.spec_from_file_location(
        "prepare_release_bundle_module",
        SCRIPTS / "prepare_release_bundle.py",
    )
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)

    violations = module.find_sanitization_violations(
        {
            r"C:\secret\key": ["ok", ("web/home/app.js", "/tmp/leak/x")],
            "nested": {"safe": "https://www.python.org/ftp/x.zip"},
        },
        "root",
    )
    reasons = [reason for _, reason in violations]
    assert any("Windows drive" in reason for reason in reasons)
    assert any("POSIX absolute" in reason for reason in reasons)
    assert not any("home directory" in reason for reason in reasons)


def test_prepare_release_bundle_posix_absolute_path_reasons() -> None:
    spec = importlib.util.spec_from_file_location(
        "prepare_release_bundle_module",
        SCRIPTS / "prepare_release_bundle.py",
    )
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)

    for value in (
        "/var/tmp/dummy/x",
        "/mnt/c/Users/example/log",
        "/opt/example/log",
        "/root/example/log",
        "/tmp/dummy/x",
        "/etc/passwd",
        "/tmp",
        "/VAR/TMP/dummy/x",
        'echo "/tmp"',
        "cp /tmp ./cache",
        "/srv/资料/log",
        "/数据/example/log",
        "/private.log",
        "-I/opt/include",
        'cc "-I/opt/include"',
        'cc "-I/Users/example/Research Data/include"',
        "cc '-I/Users/example/Research Data/include'",
        'cc "--sysroot/opt/sdk"',
        'cc "-I/数据/include"',
    ):
        assert module.forbidden_path_reason(value) == "POSIX absolute path", value
    for value in (
        "web/home/app.js",
        'cc "my-dir/app.js"',
        "web/package-lock.json",
        "desktop/package-lock.json",
        "refs/heads/main",
        ".github/workflows/windows-build.yml",
        "https://www.python.org/ftp/python/3.12.10/python-3.12.10-embed-amd64.zip",
        "http://example.com/python-embed.zip",
        "CN=Python Software Foundation, O=Python Software Foundation",
        "uv sync --locked --python 3.12",
        "2027-01-01T00:00:00Z",
    ):
        assert module.forbidden_path_reason(value) is None, value


def test_prepare_release_bundle_file_uri_rejection_reason() -> None:
    spec = importlib.util.spec_from_file_location(
        "prepare_release_bundle_module",
        SCRIPTS / "prepare_release_bundle.py",
    )
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)

    for uri in (
        "file:///C:/dummy/log",
        "file://server/share/x",
        "file:///home/example/log",
        "file:///tmp/dummy/x",
        "FILE:///C:/dummy/log",
    ):
        assert module.forbidden_path_reason(uri) == "file URI local path"
    assert module.forbidden_path_reason("https://www.python.org/ftp/python/x.zip") is None
    assert module.forbidden_path_reason("http://example.invalid/x.zip") is None
    assert module.forbidden_path_reason("web/home/app.js") is None


def test_bundle_accepts_distinct_build_identity_and_manifest_built_at(
    tmp_path: Path,
) -> None:
    fixture = _create_build_fixture(tmp_path)
    fixture["manifest"]["build_identity"]["built_at_utc"] = "2026-12-31T23:57:30Z"
    assert (
        fixture["manifest"]["build_identity"]["built_at_utc"]
        != fixture["manifest"]["built_at_utc"]
    )
    _write_fixture_manifest(fixture)
    prepare_result = _run_prepare(fixture)
    assert prepare_result.returncode == 0, prepare_result.stdout + prepare_result.stderr
    sanitized = _read_json(fixture["out_dir"] / "build-manifest.sanitized.json")
    metadata = _read_json(fixture["out_dir"] / "release-metadata.json")
    assert sanitized["build_identity"]["built_at_utc"] == "2026-12-31T23:57:30Z"
    assert sanitized["built_at_utc"] == "2027-01-01T00:00:00Z"
    assert metadata["built_at_utc"] == sanitized["built_at_utc"]
    verify_result = _run_verify(
        fixture["out_dir"],
        tmp_path=tmp_path,
        expected_installer_sha256=fixture["exe_sha"],
    )
    assert verify_result.returncode == 0, verify_result.stdout + verify_result.stderr


@pytest.mark.parametrize("unexpected_kind", ["file", "directory", "symlink"])
def test_prepare_release_bundle_rejects_preexisting_entries_before_writing(
    tmp_path: Path,
    unexpected_kind: str,
) -> None:
    fixture = _create_build_fixture(tmp_path)
    out_dir = fixture["out_dir"]
    out_dir.mkdir(parents=True, exist_ok=True)
    if unexpected_kind == "file":
        entry = out_dir / "windows-build.log"
        _write_text(entry, "stale log\n")
    elif unexpected_kind == "directory":
        entry = out_dir / "nested"
        entry.mkdir()
    else:
        target = tmp_path / "outside.txt"
        _write_text(target, "outside\n")
        entry = out_dir / "SHA256SUMS.txt"
        try:
            entry.symlink_to(target)
        except (OSError, NotImplementedError):
            pytest.skip("symlink creation is not permitted on this platform")
    result = _run_prepare(fixture)
    assert result.returncode != 0
    assert "E_UNEXPECTED_BUNDLE_FILE" in result.stdout
    assert {item.name for item in out_dir.iterdir()} == {entry.name}
    assert not (out_dir / fixture["exe_name"]).exists()
    assert not (out_dir / "build-manifest.sanitized.json").exists()
    assert not (out_dir / "release-metadata.json").exists()


def test_verify_release_bundle_dry_run_success(tmp_path: Path) -> None:
    fixture = _prepare_ok(tmp_path)
    github_output = tmp_path / "github-output.txt"
    summary = tmp_path / "verify-summary.md"
    result = _run_verify(
        fixture["out_dir"],
        tmp_path=tmp_path,
        run_meta=WINDOWS_RUN_META,
        github_output=github_output,
        summary_file=summary,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    data = json.loads(result.stdout)
    assert data["mode"] == "dry-run"
    assert data["tag"] == "dryrun-p03-verify"
    assert data["source_commit"] == SOURCE_SHA
    assert data["workflow_execution_sha"] == EXECUTION_SHA
    assert data["artifact_id"] == str(ARTIFACT_ID)
    assert data["artifact_name"] == f"paperflow-windows-candidate-{BUILD_ID}"
    assert data["draft_releases_visible"] is True
    output_lines = github_output.read_text(encoding="utf-8").splitlines()
    assert f"installer_name={fixture['exe_name']}" in output_lines
    assert f"installer_bytes={len(fixture['exe_bytes'])}" in output_lines
    assert f"installer_sha256={fixture['exe_sha']}" in output_lines
    assert f"build_id={BUILD_ID}" in output_lines
    assert f"version={VERSION}" in output_lines
    assert f"source_sha={SOURCE_SHA}" in output_lines
    assert f"source_commit={SOURCE_SHA}" in output_lines
    assert f"artifact_id={ARTIFACT_ID}" in output_lines
    assert f"artifact_name=paperflow-windows-candidate-{BUILD_ID}" in output_lines
    summary_text = summary.read_text(encoding="utf-8")
    assert "### Release Bundle Verification" in summary_text
    assert "| mode | `dry-run` |" in summary_text
    assert f"| installer_name | `{fixture['exe_name']}` |" in summary_text


@pytest.mark.parametrize(
    ("tag", "prerelease"),
    [
        ("dryrun-p03-verify", False),
        ("0.3.2-rc.1", True),
        ("v0.3.2-rc.1", True),
    ],
)
def test_verify_release_bundle_dry_run_prerelease_tag_success(
    tmp_path: Path,
    tag: str,
    prerelease: bool,
) -> None:
    fixture = _prepare_ok(tmp_path)
    result = _run_verify(
        fixture["out_dir"],
        tmp_path=tmp_path,
        tag=tag,
        dry_run=True,
        prerelease=prerelease,
        make_latest=False,
        expected_installer_sha256=fixture["exe_sha"],
    )
    assert result.returncode == 0, result.stdout + result.stderr
    data = json.loads(result.stdout)
    assert data["mode"] == "dry-run"
    assert data["tag"] == tag
    assert data["prerelease"] is prerelease


def test_verify_release_bundle_dry_run_accepts_readonly_conflict_report(
    tmp_path: Path,
) -> None:
    fixture = _prepare_ok(tmp_path)
    result = _run_verify(
        fixture["out_dir"],
        tmp_path=tmp_path,
        conflict_report=_clear_conflict_report(
            tag="dryrun-p03-verify",
            draft_releases_visible=False,
            token_present=False,
        ),
    )
    assert result.returncode == 0, result.stdout + result.stderr
    assert json.loads(result.stdout)["draft_releases_visible"] is False


@pytest.mark.parametrize(
    "extra_kind",
    ["windows-build.log", "extra.txt", "notes.md", "subdir"],
)
def test_verify_release_bundle_rejects_unexpected_bundle_files(
    tmp_path: Path,
    extra_kind: str,
) -> None:
    fixture = _prepare_ok(tmp_path)
    extra_path = fixture["out_dir"] / extra_kind
    if extra_kind == "subdir":
        extra_path.mkdir()
    else:
        _write_text(extra_path, "unexpected\n")
    result = _run_verify(
        fixture["out_dir"],
        tmp_path=tmp_path,
        expected_installer_sha256=fixture["exe_sha"],
    )
    assert result.returncode != 0
    assert "E_UNEXPECTED_BUNDLE_FILE" in result.stdout


def test_verify_release_bundle_rejects_unsanitized_bundle_json(tmp_path: Path) -> None:
    fixture = _prepare_ok(tmp_path)
    bundle = fixture["out_dir"]
    manifest_path = bundle / "build-manifest.sanitized.json"
    manifest_original = manifest_path.read_text(encoding="utf-8")
    manifest = json.loads(manifest_original)
    manifest["commands"].append(r"C:\leak\absolute\path.txt")
    _write_json(manifest_path, manifest)
    manifest_result = _run_verify(
        bundle,
        tmp_path=tmp_path,
        expected_installer_sha256=fixture["exe_sha"],
    )
    assert manifest_result.returncode != 0
    assert "E_UNSANITIZED_PATH" in manifest_result.stdout
    _write_text(manifest_path, manifest_original)

    metadata_path = bundle / "release-metadata.json"
    metadata_original = metadata_path.read_text(encoding="utf-8")
    metadata = json.loads(metadata_original)
    metadata["locks"] = [{"path": "/tmp/leak/x", "sha256": "3" * 64}]
    _write_json(metadata_path, metadata)
    metadata_result = _run_verify(
        bundle,
        tmp_path=tmp_path,
        expected_installer_sha256=fixture["exe_sha"],
    )
    assert metadata_result.returncode != 0
    assert "E_UNSANITIZED_PATH" in metadata_result.stdout
    _write_text(metadata_path, metadata_original)


@pytest.mark.parametrize(
    "uri",
    [
        "file:///C:/dummy/log",
        "file://server/share/x",
        "file:///home/example/log",
        "file:///tmp/dummy/x",
    ],
)
def test_verify_release_bundle_rejects_file_uri_leaks(
    tmp_path: Path,
    uri: str,
) -> None:
    fixture = _prepare_ok(tmp_path)
    bundle = fixture["out_dir"]
    manifest_path = bundle / "build-manifest.sanitized.json"
    manifest_original = manifest_path.read_text(encoding="utf-8")
    manifest = json.loads(manifest_original)
    manifest["commands"].append(f"echo {uri}")
    _write_json(manifest_path, manifest)
    manifest_result = _run_verify(
        bundle,
        tmp_path=tmp_path,
        expected_installer_sha256=fixture["exe_sha"],
    )
    assert manifest_result.returncode != 0
    assert "E_UNSANITIZED_PATH" in manifest_result.stdout
    _write_text(manifest_path, manifest_original)

    metadata_path = bundle / "release-metadata.json"
    metadata_original = metadata_path.read_text(encoding="utf-8")
    metadata = json.loads(metadata_original)
    metadata["locks"] = [{"path": uri, "sha256": "3" * 64}]
    _write_json(metadata_path, metadata)
    metadata_result = _run_verify(
        bundle,
        tmp_path=tmp_path,
        expected_installer_sha256=fixture["exe_sha"],
    )
    assert metadata_result.returncode != 0
    assert "E_UNSANITIZED_PATH" in metadata_result.stdout
    _write_text(metadata_path, metadata_original)


@pytest.mark.parametrize(
    "leak_value",
    [
        "/var/tmp/dummy/x",
        "/mnt/c/Users/example/log",
        "/opt/example/log",
        "/root/example/log",
        "/etc/passwd",
        "/tmp/dummy/x",
    ],
)
def test_verify_release_bundle_rejects_posix_absolute_path_leaks(
    tmp_path: Path,
    leak_value: str,
) -> None:
    fixture = _prepare_ok(tmp_path)
    bundle = fixture["out_dir"]
    manifest_path = bundle / "build-manifest.sanitized.json"
    metadata_path = bundle / "release-metadata.json"
    manifest_original = manifest_path.read_text(encoding="utf-8")
    metadata_original = metadata_path.read_text(encoding="utf-8")

    def assert_rejected() -> None:
        result = _run_verify(
            bundle,
            tmp_path=tmp_path,
            expected_installer_sha256=fixture["exe_sha"],
        )
        assert result.returncode != 0
        assert "E_UNSANITIZED_PATH" in result.stdout, result.stdout

    manifest = json.loads(manifest_original)
    manifest["commands"].append(f"echo {leak_value}")
    _write_json(manifest_path, manifest)
    assert_rejected()
    _write_text(manifest_path, manifest_original)

    manifest = json.loads(manifest_original)
    manifest["locks"][0]["path"] = leak_value
    _write_json(manifest_path, manifest)
    assert_rejected()
    _write_text(manifest_path, manifest_original)

    metadata = json.loads(metadata_original)
    metadata["commands"] = [f"echo {leak_value}"]
    _write_json(metadata_path, metadata)
    assert_rejected()
    _write_text(metadata_path, metadata_original)

    metadata = json.loads(metadata_original)
    metadata["locks"][0]["path"] = leak_value
    _write_json(metadata_path, metadata)
    assert_rejected()
    _write_text(metadata_path, metadata_original)


@pytest.mark.parametrize(
    "leak_command",
    [
        'echo "/tmp"',
        "cp /tmp ./cache",
        "/srv/资料/log",
        "/数据/example/log",
        "/private.log",
        "-I/opt/include",
        'cc "-I/opt/include"',
        'cc "-I/Users/example/Research Data/include"',
        "cc '-I/Users/example/Research Data/include'",
        'cc "--sysroot/opt/sdk"',
        'cc "-I/数据/include"',
    ],
)
def test_verify_release_bundle_rejects_posix_path_regression_commands(
    tmp_path: Path,
    leak_command: str,
) -> None:
    fixture = _prepare_ok(tmp_path)
    bundle = fixture["out_dir"]
    manifest_path = bundle / "build-manifest.sanitized.json"
    metadata_path = bundle / "release-metadata.json"
    manifest_original = manifest_path.read_text(encoding="utf-8")
    metadata_original = metadata_path.read_text(encoding="utf-8")

    def assert_rejected() -> None:
        result = _run_verify(
            bundle,
            tmp_path=tmp_path,
            expected_installer_sha256=fixture["exe_sha"],
        )
        assert result.returncode != 0
        assert "E_UNSANITIZED_PATH" in result.stdout, result.stdout
        assert "POSIX absolute path" in result.stdout

    manifest = json.loads(manifest_original)
    manifest["commands"].append(leak_command)
    _write_json(manifest_path, manifest)
    assert_rejected()
    _write_text(manifest_path, manifest_original)

    metadata = json.loads(metadata_original)
    metadata["commands"] = [leak_command]
    _write_json(metadata_path, metadata)
    assert_rejected()
    _write_text(metadata_path, metadata_original)


@pytest.mark.parametrize(
    "bad_lock_path",
    [
        "/absolute/uv.lock",
        "../outside/uv.lock",
        "web/../uv.lock",
        r"web\package-lock.json",
        r"C:relative\uv.lock",
    ],
)
@pytest.mark.parametrize(
    "json_name",
    ["build-manifest.sanitized.json", "release-metadata.json"],
)
def test_verify_release_bundle_rejects_non_relative_lock_paths(
    tmp_path: Path,
    json_name: str,
    bad_lock_path: str,
) -> None:
    fixture = _prepare_ok(tmp_path)
    bundle = fixture["out_dir"]
    json_path = bundle / json_name
    original = json_path.read_text(encoding="utf-8")
    data = json.loads(original)
    data["locks"][0]["path"] = bad_lock_path
    _write_json(json_path, data)
    result = _run_verify(
        bundle,
        tmp_path=tmp_path,
        expected_installer_sha256=fixture["exe_sha"],
    )
    assert result.returncode != 0
    assert "E_UNSANITIZED_PATH" in result.stdout, result.stdout
    _write_text(json_path, original)


def test_verify_release_bundle_accepts_safe_path_like_strings(tmp_path: Path) -> None:
    fixture = _prepare_ok(tmp_path)
    manifest_path = fixture["out_dir"] / "build-manifest.sanitized.json"
    manifest = _read_json(manifest_path)
    manifest["commands"] = [
        *manifest["commands"],
        "web/home/app.js",
        'cc "my-dir/app.js"',
        "web/package-lock.json",
        "desktop/package-lock.json",
        "refs/heads/main",
        ".github/workflows/windows-build.yml",
        (
            "https://www.python.org/ftp/python/3.12.10/"
            "python-3.12.10-embed-amd64.zip"
        ),
        "http://example.com/python-embed.zip",
        "CN=Python Software Foundation, O=Python Software Foundation",
        "uv sync --locked --python 3.12",
        "2027-01-01T00:00:00Z",
    ]
    _write_json(manifest_path, manifest)
    result = _run_verify(
        fixture["out_dir"],
        tmp_path=tmp_path,
        expected_installer_sha256=fixture["exe_sha"],
    )
    assert result.returncode == 0, result.stdout + result.stderr


def test_verify_release_bundle_rejects_cross_file_built_at_mismatch(
    tmp_path: Path,
) -> None:
    fixture = _prepare_ok(tmp_path)
    bundle = fixture["out_dir"]
    metadata_path = bundle / "release-metadata.json"
    metadata_original = metadata_path.read_text(encoding="utf-8")
    manifest_path = bundle / "build-manifest.sanitized.json"
    manifest_original = manifest_path.read_text(encoding="utf-8")

    metadata = json.loads(metadata_original)
    metadata["built_at_utc"] = "2027-01-01T00:00:01Z"
    assert metadata["built_at_utc"] != json.loads(manifest_original)["built_at_utc"]
    _write_json(metadata_path, metadata)
    metadata_result = _run_verify(
        bundle,
        tmp_path=tmp_path,
        expected_installer_sha256=fixture["exe_sha"],
    )
    assert metadata_result.returncode != 0
    assert "E_BUILT_AT_MISMATCH" in metadata_result.stdout
    _write_text(metadata_path, metadata_original)

    manifest = json.loads(manifest_original)
    manifest.pop("built_at_utc", None)
    _write_json(manifest_path, manifest)
    manifest_result = _run_verify(
        bundle,
        tmp_path=tmp_path,
        expected_installer_sha256=fixture["exe_sha"],
    )
    assert manifest_result.returncode != 0
    assert "E_BUILT_AT_MISMATCH" in manifest_result.stdout
    _write_text(manifest_path, manifest_original)

    ok_result = _run_verify(
        bundle,
        tmp_path=tmp_path,
        expected_installer_sha256=fixture["exe_sha"],
    )
    assert ok_result.returncode == 0, ok_result.stdout + ok_result.stderr


def test_verify_release_bundle_rejects_hash_mismatch(tmp_path: Path) -> None:
    fixture = _prepare_ok(tmp_path)
    wrong = "0" * 64
    result = _run_verify(
        fixture["out_dir"],
        tmp_path=tmp_path,
        expected_installer_sha256=wrong,
        run_meta=WINDOWS_RUN_META,
    )
    assert result.returncode != 0
    assert "sha256" in result.stdout.lower()

    exe = fixture["out_dir"] / fixture["exe_name"]
    changed = bytearray(fixture["exe_bytes"])
    changed[2] ^= 0xFF
    exe.write_bytes(bytes(changed))
    tampered = _run_verify(
        fixture["out_dir"],
        tmp_path=tmp_path,
        run_meta=WINDOWS_RUN_META,
    )
    assert tampered.returncode != 0
    assert "E_INSTALLER_SHA256" in tampered.stdout


def test_verify_release_bundle_rejects_bytes_mismatch(tmp_path: Path) -> None:
    fixture = _prepare_ok(tmp_path)
    metadata_path = fixture["out_dir"] / "release-metadata.json"
    metadata = _read_json(metadata_path)
    metadata["installer_bytes"] += 1
    _write_json(metadata_path, metadata)
    result = _run_verify(
        fixture["out_dir"],
        tmp_path=tmp_path,
        expected_installer_sha256=fixture["exe_sha"],
        run_meta=WINDOWS_RUN_META,
    )
    assert result.returncode != 0
    assert "bytes" in result.stdout.lower()


def test_verify_release_bundle_rejects_sha256sums_mismatch(tmp_path: Path) -> None:
    fixture = _prepare_ok(tmp_path)
    sums_path = fixture["out_dir"] / "SHA256SUMS.txt"

    _write_text(sums_path, f"{'0' * 64}  {fixture['exe_name']}\n")
    wrong_hash = _run_verify(
        fixture["out_dir"],
        tmp_path=tmp_path,
        expected_installer_sha256=fixture["exe_sha"],
        run_meta=WINDOWS_RUN_META,
    )
    assert wrong_hash.returncode != 0
    assert "SHA256SUMS" in wrong_hash.stdout

    _write_text(sums_path, "*.exe\n")
    wildcard = _run_verify(
        fixture["out_dir"],
        tmp_path=tmp_path,
        expected_installer_sha256=fixture["exe_sha"],
        run_meta=WINDOWS_RUN_META,
    )
    assert wildcard.returncode != 0
    assert "SHA256SUMS" in wildcard.stdout

    _write_text(sums_path, "")
    empty = _run_verify(
        fixture["out_dir"],
        tmp_path=tmp_path,
        expected_installer_sha256=fixture["exe_sha"],
        run_meta=WINDOWS_RUN_META,
    )
    assert empty.returncode != 0
    assert "SHA256SUMS" in empty.stdout


def test_verify_release_bundle_rejects_invalid_signatures(tmp_path: Path) -> None:
    fixture = _prepare_ok(tmp_path)
    metadata_path = fixture["out_dir"] / "release-metadata.json"
    original_metadata = metadata_path.read_text(encoding="utf-8")
    metadata = json.loads(original_metadata)
    metadata["python_embed_signatures"]["python.exe"]["status"] = "HashMismatch"
    _write_json(metadata_path, metadata)
    meta_bad = _run_verify(
        fixture["out_dir"],
        tmp_path=tmp_path,
        expected_installer_sha256=fixture["exe_sha"],
        run_meta=WINDOWS_RUN_META,
    )
    assert meta_bad.returncode != 0
    assert "Valid" in meta_bad.stdout
    _write_text(metadata_path, original_metadata)

    manifest_path = fixture["out_dir"] / "build-manifest.sanitized.json"
    manifest = _read_json(manifest_path)
    manifest["versions"]["python_embed_signatures"]["vcruntime140.dll"]["status"] = (
        "NotSigned"
    )
    _write_json(manifest_path, manifest)
    manifest_bad = _run_verify(
        fixture["out_dir"],
        tmp_path=tmp_path,
        expected_installer_sha256=fixture["exe_sha"],
        run_meta=WINDOWS_RUN_META,
    )
    assert manifest_bad.returncode != 0
    assert "Valid" in manifest_bad.stdout


def test_verify_release_bundle_rejects_build_identity_and_signature_tampering(
    tmp_path: Path,
) -> None:
    fixture = _prepare_ok(tmp_path)
    bundle = fixture["out_dir"]
    metadata_path = bundle / "release-metadata.json"
    manifest_path = bundle / "build-manifest.sanitized.json"
    metadata_original = metadata_path.read_text(encoding="utf-8")
    manifest_original = manifest_path.read_text(encoding="utf-8")

    def reset() -> None:
        _write_text(metadata_path, metadata_original)
        _write_text(manifest_path, manifest_original)

    def assert_rejected(expected_code: str) -> None:
        result = _run_verify(
            bundle,
            tmp_path=tmp_path,
            expected_installer_sha256=fixture["exe_sha"],
        )
        assert result.returncode != 0
        assert expected_code in result.stdout, result.stdout

    metadata = json.loads(metadata_original)
    metadata["python_embed_signatures"] = {
        "python.exe": metadata["python_embed_signatures"]["python.exe"]
    }
    _write_json(metadata_path, metadata)
    assert_rejected("E_SIGNATURE_INVALID")
    reset()

    metadata = json.loads(metadata_original)
    metadata["python_embed_signatures"]["python.exe"]["subject"] = "CN=Unknown"
    _write_json(metadata_path, metadata)
    assert_rejected("E_SIGNATURE_INVALID")
    reset()

    metadata = json.loads(metadata_original)
    metadata["python_embed_signatures"]["python.exe"]["thumbprint"] = "F" * 40
    _write_json(metadata_path, metadata)
    assert_rejected("E_SIGNATURE_MISMATCH")
    reset()

    metadata = json.loads(metadata_original)
    metadata["versions"]["python_embed_sha256"] = "0" * 64
    _write_json(metadata_path, metadata)
    assert_rejected("E_PYTHON_EMBED_SHA256")
    reset()

    metadata = json.loads(metadata_original)
    metadata["python_embed_sha256"] = "0" * 64
    _write_json(metadata_path, metadata)
    assert_rejected("E_PYTHON_EMBED_SHA256")
    reset()

    manifest = json.loads(manifest_original)
    manifest["versions"]["python_embed_sha256"] = "0" * 64
    _write_json(manifest_path, manifest)
    assert_rejected("E_PYTHON_EMBED_SHA256")
    reset()

    manifest = json.loads(manifest_original)
    manifest["build_identity"]["git_commit"] = OTHER_SHA
    _write_json(manifest_path, manifest)
    assert_rejected("E_BUILD_COMMIT_MISMATCH")
    reset()

    manifest = json.loads(manifest_original)
    manifest["build_identity"]["version"] = "9.9.9"
    _write_json(manifest_path, manifest)
    assert_rejected("E_BUILD_VERSION_MISMATCH")
    reset()

    manifest = json.loads(manifest_original)
    manifest["build_identity"]["build_id"] = "other-build-id"
    _write_json(manifest_path, manifest)
    assert_rejected("E_BUILD_ID_MISMATCH")
    reset()

    metadata = json.loads(metadata_original)
    metadata["installer_name"] = f"PaperFlow-Setup-{VERSION}-x64.exe"
    _write_json(metadata_path, metadata)
    assert_rejected("E_INSTALLER_NAME_MISMATCH")
    reset()

    manifest = json.loads(manifest_original)
    manifest["installer"]["path"] = f"PaperFlow-Setup-{VERSION}-x64.exe"
    _write_json(manifest_path, manifest)
    assert_rejected("E_INSTALLER_NAME_MISMATCH")
    reset()


def test_verify_release_bundle_rejects_wrong_bundle_installer_filename(
    tmp_path: Path,
) -> None:
    fixture = _prepare_ok(tmp_path)
    bundle = fixture["out_dir"]
    wrong_name = f"PaperFlow-Setup-{VERSION}-x64.exe"
    (bundle / fixture["exe_name"]).rename(bundle / wrong_name)
    result = _run_verify(
        bundle,
        tmp_path=tmp_path,
        expected_installer_sha256=fixture["exe_sha"],
    )
    assert result.returncode != 0
    assert "E_INSTALLER_NAME_MISMATCH" in result.stdout


@pytest.mark.parametrize(
    ("override", "expected_code"),
    [
        ({"head_branch": "feature"}, "E_RUN_META_HEAD_BRANCH"),
        ({"head_sha": "not-a-sha"}, "E_RUN_META_HEAD_SHA"),
        ({"head_sha": None}, "E_RUN_META_HEAD_SHA"),
        ({"repository": {"full_name": "other/repo"}}, "E_RUN_META_REPOSITORY"),
        (
            {"head_repository": {"full_name": "other/repo"}},
            "E_RUN_META_HEAD_REPOSITORY",
        ),
        ({"id": int(RUN_ID) + 1}, "E_RUN_META_ID"),
        ({"status": "in_progress"}, "E_RUN_META_STATUS"),
        (
            {"path": ".github/workflows/windows-build.yml@refs/heads/feature"},
            "E_RUN_META_PATH",
        ),
    ],
)
def test_verify_release_bundle_rejects_untrusted_run_meta(
    tmp_path: Path,
    override: dict[str, Any],
    expected_code: str,
) -> None:
    fixture = _prepare_ok(tmp_path)
    run_meta = {**WINDOWS_RUN_META, **override}
    if override.get("head_sha", "missing") is None:
        run_meta.pop("head_sha", None)
    result = _run_verify(
        fixture["out_dir"],
        tmp_path=tmp_path,
        expected_installer_sha256=fixture["exe_sha"],
        run_meta=run_meta,
    )
    assert result.returncode != 0
    assert expected_code in result.stdout


@pytest.mark.parametrize(
    ("override", "expected_code"),
    [
        (
            {
                "event": "pull_request",
                "conclusion": "success",
                "path": ".github/workflows/windows-build.yml",
            },
            "E_RUN_META_EVENT",
        ),
        (
            {
                "event": "workflow_dispatch",
                "conclusion": "failure",
                "path": ".github/workflows/windows-build.yml",
            },
            "E_RUN_META_CONCLUSION",
        ),
        (
            {
                "event": "workflow_dispatch",
                "conclusion": None,
                "path": ".github/workflows/windows-build.yml",
            },
            "E_RUN_META_CONCLUSION",
        ),
        (
            {
                "event": "workflow_dispatch",
                "conclusion": "success",
                "path": ".github/workflows/pr-ci.yml",
            },
            "E_RUN_META_PATH",
        ),
    ],
)
def test_verify_release_bundle_rejects_legacy_run_meta_mismatches(
    tmp_path: Path,
    override: dict[str, Any],
    expected_code: str,
) -> None:
    fixture = _prepare_ok(tmp_path)
    run_meta = {**WINDOWS_RUN_META, **override}
    result = _run_verify(
        fixture["out_dir"],
        tmp_path=tmp_path,
        expected_installer_sha256=fixture["exe_sha"],
        run_meta=run_meta,
    )
    assert result.returncode != 0
    assert expected_code in result.stdout


def test_verify_release_bundle_accepts_main_suffixed_run_path(tmp_path: Path) -> None:
    fixture = _prepare_ok(tmp_path)
    result = _run_verify(
        fixture["out_dir"],
        tmp_path=tmp_path,
        run_meta={
            **WINDOWS_RUN_META,
            "path": ".github/workflows/windows-build.yml@refs/heads/main",
        },
    )
    assert result.returncode == 0, result.stdout + result.stderr


@pytest.mark.parametrize(
    ("field", "value", "expected_code"),
    [
        ("github_run_id", str(int(RUN_ID) + 1), "E_METADATA_RUN_ID"),
        ("github_run_id", "not-numeric", "E_METADATA_RUN_ID"),
        ("github_repository", "other/repo", "E_METADATA_REPOSITORY"),
        ("workflow_execution_ref", "refs/heads/feature", "E_METADATA_WORKFLOW_REF"),
        ("workflow_execution_sha", OTHER_SHA, "E_METADATA_WORKFLOW_SHA_MISMATCH"),
        ("source_commit", OTHER_SHA, "E_SOURCE_SHA_MISMATCH"),
        ("source_sha", OTHER_SHA, "E_SOURCE_SHA_MISMATCH"),
        (
            "github_workflow_path",
            ".github/workflows/other.yml",
            "E_METADATA_WORKFLOW_PATH",
        ),
    ],
)
def test_verify_release_bundle_rejects_metadata_provenance_mismatches(
    tmp_path: Path,
    field: str,
    value: Any,
    expected_code: str,
) -> None:
    fixture = _prepare_ok(tmp_path)
    metadata_path = fixture["out_dir"] / "release-metadata.json"
    metadata = _read_json(metadata_path)
    metadata[field] = value
    _write_json(metadata_path, metadata)
    result = _run_verify(
        fixture["out_dir"],
        tmp_path=tmp_path,
        expected_installer_sha256=fixture["exe_sha"],
    )
    assert result.returncode != 0
    assert expected_code in result.stdout


def test_verify_release_bundle_rejects_artifact_problems(tmp_path: Path) -> None:
    fixture = _prepare_ok(tmp_path)
    base_artifact = DEFAULT_RUN_ARTIFACTS["artifacts"][0]

    ambiguous = {
        "total_count": 2,
        "artifacts": [
            base_artifact,
            {
                **base_artifact,
                "id": ARTIFACT_ID + 1,
                "name": f"paperflow-windows-candidate-{BUILD_ID}-2",
            },
        ],
    }
    result = _run_verify(
        fixture["out_dir"],
        tmp_path=tmp_path,
        run_artifacts=ambiguous,
    )
    assert result.returncode != 0
    assert "E_ARTIFACT_AMBIGUOUS" in result.stdout

    expired = {
        "total_count": 1,
        "artifacts": [{**base_artifact, "expired": True}],
    }
    result = _run_verify(
        fixture["out_dir"],
        tmp_path=tmp_path,
        run_artifacts=expired,
    )
    assert result.returncode != 0
    assert "E_ARTIFACT_NOT_FOUND" in result.stdout

    result = _run_verify(
        fixture["out_dir"],
        tmp_path=tmp_path,
        run_artifacts={"total_count": 0, "artifacts": []},
    )
    assert result.returncode != 0
    assert "E_ARTIFACT_NOT_FOUND" in result.stdout

    result = _run_verify(
        fixture["out_dir"],
        tmp_path=tmp_path,
        expected_artifact_id=str(ARTIFACT_ID + 1),
    )
    assert result.returncode != 0
    assert "E_ARTIFACT_ID_MISMATCH" in result.stdout

    mismatched_run = {
        "total_count": 1,
        "artifacts": [
            {**base_artifact, "workflow_run": {"id": int(RUN_ID) + 1}}
        ],
    }
    result = _run_verify(
        fixture["out_dir"],
        tmp_path=tmp_path,
        run_artifacts=mismatched_run,
    )
    assert result.returncode != 0
    assert "E_ARTIFACT_WORKFLOW_RUN_MISMATCH" in result.stdout

    wrong_name = {
        "total_count": 1,
        "artifacts": [
            {**base_artifact, "name": "paperflow-windows-candidate-other-build"}
        ],
    }
    result = _run_verify(
        fixture["out_dir"],
        tmp_path=tmp_path,
        run_artifacts=wrong_name,
    )
    assert result.returncode != 0
    assert "E_ARTIFACT_NAME_MISMATCH" in result.stdout


def test_verify_release_bundle_requires_fail_closed_files(tmp_path: Path) -> None:
    fixture = _prepare_ok(tmp_path)
    missing_run_meta = _run_verify(
        fixture["out_dir"],
        tmp_path=tmp_path,
        run_meta=None,
    )
    assert missing_run_meta.returncode != 0
    assert "E_RUN_META_MISSING" in missing_run_meta.stdout

    missing_artifacts = _run_verify(
        fixture["out_dir"],
        tmp_path=tmp_path,
        run_artifacts=None,
    )
    assert missing_artifacts.returncode != 0
    assert "E_RUN_ARTIFACTS_MISSING" in missing_artifacts.stdout

    missing_conflict = _run_verify(
        fixture["out_dir"],
        tmp_path=tmp_path,
        conflict_report=None,
    )
    assert missing_conflict.returncode != 0
    assert "E_CONFLICT_REPORT_MISSING" in missing_conflict.stdout


def test_verify_release_bundle_provenance_mode(tmp_path: Path) -> None:
    run_meta_path = tmp_path / "run-meta.json"
    artifacts_path = tmp_path / "run-artifacts.json"
    github_output = tmp_path / "provenance-output.txt"
    _write_json(run_meta_path, WINDOWS_RUN_META)
    _write_json(artifacts_path, DEFAULT_RUN_ARTIFACTS)
    result = _run_script(
        "verify_release_bundle.py",
        "--mode",
        "provenance",
        "--run-meta-json",
        str(run_meta_path),
        "--run-artifacts-json",
        str(artifacts_path),
        "--expected-run-id",
        RUN_ID,
        "--expected-repository",
        REPOSITORY,
        "--expected-artifact-id",
        str(ARTIFACT_ID),
        "--expected-artifact-name",
        f"paperflow-windows-candidate-{BUILD_ID}",
        "--github-output",
        str(github_output),
    )
    assert result.returncode == 0, result.stdout + result.stderr
    data = json.loads(result.stdout)
    assert data["artifact_id"] == str(ARTIFACT_ID)
    assert data["artifact_name"] == f"paperflow-windows-candidate-{BUILD_ID}"
    assert data["head_sha"] == EXECUTION_SHA
    output_lines = github_output.read_text(encoding="utf-8").splitlines()
    assert f"artifact_id={ARTIFACT_ID}" in output_lines
    assert f"head_sha={EXECUTION_SHA}" in output_lines

    mismatch = _run_script(
        "verify_release_bundle.py",
        "--mode",
        "provenance",
        "--run-meta-json",
        str(run_meta_path),
        "--run-artifacts-json",
        str(artifacts_path),
        "--expected-run-id",
        RUN_ID,
        "--expected-repository",
        REPOSITORY,
        "--expected-artifact-id",
        str(ARTIFACT_ID + 1),
    )
    assert mismatch.returncode != 0
    assert "E_ARTIFACT_ID_MISMATCH" in mismatch.stdout


def test_verify_release_bundle_requires_publish_confirmation(tmp_path: Path) -> None:
    fixture = _prepare_ok(tmp_path)
    missing = _run_verify(
        fixture["out_dir"],
        tmp_path=tmp_path,
        dry_run=False,
        tag="v0.3.2",
        confirm_publish="",
        expected_installer_sha256=fixture["exe_sha"],
        run_meta=WINDOWS_RUN_META,
    )
    assert missing.returncode != 0
    assert "PUBLISH_RELEASE" in missing.stdout

    wrong = _run_verify(
        fixture["out_dir"],
        tmp_path=tmp_path,
        dry_run=False,
        tag="v0.3.2",
        confirm_publish="publish_release",
        expected_installer_sha256=fixture["exe_sha"],
        run_meta=WINDOWS_RUN_META,
    )
    assert wrong.returncode != 0
    assert "PUBLISH_RELEASE" in wrong.stdout


@pytest.mark.parametrize(
    ("tag", "prerelease"),
    [("v0.3.2", False), ("v0.3.2-rc.1", True)],
)
def test_verify_release_bundle_publish_mode_success(
    tmp_path: Path,
    tag: str,
    prerelease: bool,
) -> None:
    fixture = _prepare_ok(tmp_path)
    github_output = tmp_path / "publish-output.txt"
    summary = tmp_path / "publish-summary.md"
    result = _run_verify(
        fixture["out_dir"],
        tmp_path=tmp_path,
        dry_run=False,
        tag=tag,
        confirm_publish="PUBLISH_RELEASE",
        prerelease=prerelease,
        make_latest=False,
        expected_installer_sha256=fixture["exe_sha"],
        run_meta=WINDOWS_RUN_META,
        github_output=github_output,
        summary_file=summary,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    data = json.loads(result.stdout)
    assert data["mode"] == "publish"
    assert data["tag"] == tag
    assert data["prerelease"] is prerelease
    assert "| mode | `publish` |" in summary.read_text(encoding="utf-8")
    assert f"build_id={BUILD_ID}" in github_output.read_text(encoding="utf-8")


@pytest.mark.parametrize(
    ("tag", "prerelease", "make_latest", "expected_ok", "expected_code"),
    [
        ("v0.3.2-rc.1", False, True, False, "E_TAG_PRERELEASE_MISMATCH"),
        ("v0.3.2-rc.1", False, False, False, "E_TAG_PRERELEASE_MISMATCH"),
        ("v0.3.2-rc.1", True, True, False, "E_TAG_PRERELEASE_LATEST_CONFLICT"),
        ("v0.3.2-rc.1", True, False, True, ""),
        ("v0.3.2", False, True, True, ""),
    ],
)
def test_verify_release_bundle_prerelease_tag_consistency(
    tmp_path: Path,
    tag: str,
    prerelease: bool,
    make_latest: bool,
    expected_ok: bool,
    expected_code: str,
) -> None:
    fixture = _prepare_ok(tmp_path)
    result = _run_verify(
        fixture["out_dir"],
        tmp_path=tmp_path,
        dry_run=False,
        tag=tag,
        confirm_publish="PUBLISH_RELEASE",
        prerelease=prerelease,
        make_latest=make_latest,
        expected_installer_sha256=fixture["exe_sha"],
        run_meta=WINDOWS_RUN_META,
    )
    if expected_ok:
        assert result.returncode == 0, result.stdout + result.stderr
    else:
        assert result.returncode != 0
        assert expected_code in result.stdout


def test_verify_release_bundle_publish_mode_requires_artifact_id(tmp_path: Path) -> None:
    fixture = _prepare_ok(tmp_path)
    result = _run_verify(
        fixture["out_dir"],
        tmp_path=tmp_path,
        dry_run=False,
        tag="v0.3.2",
        confirm_publish="PUBLISH_RELEASE",
        expected_installer_sha256=fixture["exe_sha"],
        expected_artifact_id=None,
    )
    assert result.returncode != 0
    assert "E_ARTIFACT_ID_MISSING" in result.stdout


def test_verify_release_bundle_publish_mode_requires_token_present(
    tmp_path: Path,
) -> None:
    fixture = _prepare_ok(tmp_path)
    result = _run_verify(
        fixture["out_dir"],
        tmp_path=tmp_path,
        dry_run=False,
        tag="v0.3.2",
        confirm_publish="PUBLISH_RELEASE",
        expected_installer_sha256=fixture["exe_sha"],
        conflict_report=_clear_conflict_report(
            tag="v0.3.2",
            draft_releases_visible=True,
            token_present=False,
        ),
    )
    assert result.returncode != 0
    assert "E_DRAFT_VISIBILITY_TOKEN_MISSING" in result.stdout


def test_verify_release_bundle_rejects_incomplete_conflict_report(
    tmp_path: Path,
) -> None:
    fixture = _prepare_ok(tmp_path)
    for override, expected_code in (
        ({"pages_checked": 0}, "E_CONFLICT_REPORT_INVALID"),
        ({"releases_checked": True}, "E_CONFLICT_REPORT_INVALID"),
        ({"token_present": "yes"}, "E_CONFLICT_REPORT_INVALID"),
    ):
        result = _run_verify(
            fixture["out_dir"],
            tmp_path=tmp_path,
            conflict_report={
                **_clear_conflict_report(tag="dryrun-p03-verify"),
                **override,
            },
        )
        assert result.returncode != 0
        assert expected_code in result.stdout


def test_verify_release_bundle_rejects_release_notes_field_tampering(
    tmp_path: Path,
) -> None:
    fixture = _prepare_ok(tmp_path)
    metadata_path = fixture["out_dir"] / "release-metadata.json"
    metadata_original = metadata_path.read_text(encoding="utf-8")

    def reset() -> None:
        _write_text(metadata_path, metadata_original)

    def assert_rejected(expected_code: str) -> None:
        result = _run_verify(
            fixture["out_dir"],
            tmp_path=tmp_path,
            expected_installer_sha256=fixture["exe_sha"],
        )
        assert result.returncode != 0
        assert expected_code in result.stdout, result.stdout

    metadata = json.loads(metadata_original)
    metadata.pop("signing_status", None)
    _write_json(metadata_path, metadata)
    assert_rejected("E_SIGNING_STATUS")
    reset()

    metadata = json.loads(metadata_original)
    metadata["signing_status"] = "signed"
    _write_json(metadata_path, metadata)
    assert_rejected("E_SIGNING_STATUS")
    reset()

    metadata = json.loads(metadata_original)
    metadata.pop("github_run_url", None)
    _write_json(metadata_path, metadata)
    assert_rejected("E_METADATA_RUN_URL")
    reset()

    metadata = json.loads(metadata_original)
    metadata["github_run_url"] = (
        "https://github.com/other/repo/actions/runs/123456789"
    )
    _write_json(metadata_path, metadata)
    assert_rejected("E_METADATA_RUN_URL")
    reset()

    metadata = json.loads(metadata_original)
    metadata.pop("built_at_utc", None)
    _write_json(metadata_path, metadata)
    assert_rejected("E_METADATA_BUILT_AT")
    reset()

    metadata = json.loads(metadata_original)
    metadata["built_at_utc"] = "not-a-timestamp"
    _write_json(metadata_path, metadata)
    assert_rejected("E_METADATA_BUILT_AT")
    reset()

    metadata = json.loads(metadata_original)
    metadata["built_at_utc"] = "2027-01-01T00:00:00+08:00"
    _write_json(metadata_path, metadata)
    assert_rejected("E_METADATA_BUILT_AT")
    reset()

    metadata = json.loads(metadata_original)
    metadata["versions"].pop("python_embed_sha256", None)
    _write_json(metadata_path, metadata)
    assert_rejected("E_PYTHON_EMBED_SHA256")
    reset()

    metadata = json.loads(metadata_original)
    metadata.pop("python_embed_sha256", None)
    _write_json(metadata_path, metadata)
    assert_rejected("E_PYTHON_EMBED_SHA256")
    reset()


def test_verify_release_bundle_publish_mode_requires_draft_visibility(
    tmp_path: Path,
) -> None:
    fixture = _prepare_ok(tmp_path)
    result = _run_verify(
        fixture["out_dir"],
        tmp_path=tmp_path,
        dry_run=False,
        tag="v0.3.2",
        confirm_publish="PUBLISH_RELEASE",
        expected_installer_sha256=fixture["exe_sha"],
        conflict_report=_clear_conflict_report(
            tag="v0.3.2",
            draft_releases_visible=False,
        ),
    )
    assert result.returncode != 0
    assert "E_DRAFT_RELEASES_NOT_VISIBLE" in result.stdout


@pytest.mark.parametrize(
    "tag",
    [
        "0.3.2",
        "v0.3",
        "v0.3.2-other.1",
        "v0.3.2-rc",
        "v0.3.3",
        "v0.4.0-alpha.1",
    ],
)
def test_verify_release_bundle_rejects_invalid_tag_or_version(
    tmp_path: Path,
    tag: str,
) -> None:
    fixture = _prepare_ok(tmp_path)
    result = _run_verify(
        fixture["out_dir"],
        tmp_path=tmp_path,
        dry_run=False,
        tag=tag,
        confirm_publish="PUBLISH_RELEASE",
        expected_installer_sha256=fixture["exe_sha"],
    )
    assert result.returncode != 0
    assert "E_TAG_" in result.stdout


def test_verify_release_bundle_rejects_conflict_reports(tmp_path: Path) -> None:
    fixture = _prepare_ok(tmp_path)
    tag_conflict = _run_verify(
        fixture["out_dir"],
        tmp_path=tmp_path,
        expected_installer_sha256=fixture["exe_sha"],
        conflict_report={
            **_clear_conflict_report(tag="dryrun-p03-verify"),
            "tag_exists": True,
        },
    )
    assert tag_conflict.returncode != 0
    assert "already exists" in tag_conflict.stdout
    assert "E_TAG_ALREADY_EXISTS" in tag_conflict.stdout

    release_conflict = _run_verify(
        fixture["out_dir"],
        tmp_path=tmp_path,
        dry_run=False,
        tag="v0.3.2",
        confirm_publish="PUBLISH_RELEASE",
        expected_installer_sha256=fixture["exe_sha"],
        conflict_report={
            **_clear_conflict_report(tag="v0.3.2"),
            "matching_releases": [
                {
                    "id": 42,
                    "draft": True,
                    "prerelease": False,
                    "tag_name": "v0.3.2",
                }
            ],
        },
    )
    assert release_conflict.returncode != 0
    assert "E_RELEASE_ALREADY_EXISTS" in release_conflict.stdout

    api_error = _run_verify(
        fixture["out_dir"],
        tmp_path=tmp_path,
        conflict_report={
            **_clear_conflict_report(tag="dryrun-p03-verify"),
            "api_errors": ["GET releases page 1 returned HTTP 500"],
        },
    )
    assert api_error.returncode != 0
    assert "E_CONFLICT_API_ERROR" in api_error.stdout

    wrong_tag_report = _run_verify(
        fixture["out_dir"],
        tmp_path=tmp_path,
        conflict_report=_clear_conflict_report(tag="other-tag"),
    )
    assert wrong_tag_report.returncode != 0
    assert "E_CONFLICT_REPORT_MISMATCH" in wrong_tag_report.stdout


def test_verify_release_bundle_rejects_invalid_inputs_and_bundle_layout(
    tmp_path: Path,
) -> None:
    fixture = _prepare_ok(tmp_path)
    bad_sha = _run_verify(
        fixture["out_dir"],
        tmp_path=tmp_path,
        expected_sha="not-a-sha",
        expected_installer_sha256=fixture["exe_sha"],
        run_meta=WINDOWS_RUN_META,
    )
    assert bad_sha.returncode != 0
    assert "E_INPUT_SHA" in bad_sha.stdout

    bad_installer_sha = _run_verify(
        fixture["out_dir"],
        tmp_path=tmp_path,
        expected_installer_sha256="1234",
        run_meta=WINDOWS_RUN_META,
    )
    assert bad_installer_sha.returncode != 0
    assert "E_INPUT_SHA256" in bad_installer_sha.stdout

    duplicated = tmp_path / "bundle-two-exes"
    shutil.copytree(fixture["out_dir"], duplicated)
    (duplicated / "PaperFlow-Setup-0.3.2-x64-extra.exe").write_bytes(b"MZextra")
    two_exes = _run_verify(
        duplicated,
        tmp_path=tmp_path,
        expected_installer_sha256=fixture["exe_sha"],
        run_meta=WINDOWS_RUN_META,
    )
    assert two_exes.returncode != 0
    assert "E_BUNDLE_EXE_COUNT" in two_exes.stdout

    missing_sums = tmp_path / "bundle-missing-sums"
    shutil.copytree(fixture["out_dir"], missing_sums)
    (missing_sums / "SHA256SUMS.txt").unlink()
    missing = _run_verify(
        missing_sums,
        tmp_path=tmp_path,
        expected_installer_sha256=fixture["exe_sha"],
        run_meta=WINDOWS_RUN_META,
    )
    assert missing.returncode != 0
    assert "E_BUNDLE_FILES" in missing.stdout


class _MockGitHubHandler(http.server.BaseHTTPRequestHandler):
    def do_GET(self) -> None:
        parsed = urllib.parse.urlparse(self.path)
        query = urllib.parse.parse_qs(parsed.query)
        response_fn: Callable[[str, dict[str, list[str]]], tuple[int, Any]] = (
            self.server.response_fn  # type: ignore[attr-defined]
        )
        status, body = response_fn(parsed.path, query)
        payload = body if isinstance(body, bytes) else json.dumps(body).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(payload)))
        self.end_headers()
        self.wfile.write(payload)

    def log_message(self, format: str, *args: Any) -> None:
        return


@contextlib.contextmanager
def _mock_github(
    response_fn: Callable[[str, dict[str, list[str]]], tuple[int, Any]],
) -> Iterator[str]:
    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _MockGitHubHandler)
    server.response_fn = response_fn  # type: ignore[attr-defined]
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{server.server_port}"
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)


def _run_conflict_cli(
    base_url: str,
    *,
    tag: str,
    draft_releases_visible: bool,
    output: Path,
    token: str | None = "test-token",
) -> subprocess.CompletedProcess[str]:
    env = os.environ.copy()
    env.pop("GH_TOKEN", None)
    env.pop("GITHUB_TOKEN", None)
    if token is not None:
        env["GH_TOKEN"] = token
    return _run_script(
        "verify_release_bundle.py",
        "--mode",
        "conflicts",
        "--expected-repository",
        REPOSITORY,
        "--tag",
        tag,
        "--draft-releases-visible",
        "true" if draft_releases_visible else "false",
        "--output",
        str(output),
        "--api-base-url",
        base_url,
        "--timeout-seconds",
        "5",
        env=env,
    )


def test_conflict_check_rejects_draft_release_without_tag(tmp_path: Path) -> None:
    def response_fn(path: str, query: dict[str, list[str]]) -> tuple[int, Any]:
        if path == f"/repos/{REPOSITORY}/releases":
            return 200, [
                {
                    "id": 42,
                    "tag_name": "v0.3.2",
                    "draft": True,
                    "prerelease": False,
                }
            ]
        if path.startswith(f"/repos/{REPOSITORY}/git/ref/tags/"):
            return 404, {"message": "Not Found"}
        return 500, {"message": "unexpected path"}

    report_path = tmp_path / "conflict-report.json"
    with _mock_github(response_fn) as base_url:
        result = _run_conflict_cli(
            base_url,
            tag="v0.3.2",
            draft_releases_visible=True,
            output=report_path,
        )
    assert result.returncode != 0
    assert "E_RELEASE_ALREADY_EXISTS" in result.stdout
    report = _read_json(report_path)
    assert report["tag"] == "v0.3.2"
    assert report["pages_checked"] == 1
    assert report["releases_checked"] == 1
    assert report["draft_releases_visible"] is True
    assert report["token_present"] is True
    assert "test-token" not in report_path.read_text(encoding="utf-8")
    assert report["tag_exists"] is False
    assert report["matching_releases"] == [
        {"id": 42, "draft": True, "prerelease": False, "tag_name": "v0.3.2"}
    ]
    assert report["api_errors"] == []


@pytest.mark.parametrize("token", [None, "", "   "])
def test_conflict_check_requires_token_when_draft_visibility_claimed(
    tmp_path: Path,
    token: str | None,
) -> None:
    def fail_response(path: str, query: dict[str, list[str]]) -> tuple[int, Any]:
        return 500, {"message": "API must not be called without a token"}

    report_path = tmp_path / "conflict-report.json"
    with _mock_github(fail_response) as base_url:
        result = _run_conflict_cli(
            base_url,
            tag="v0.3.2",
            draft_releases_visible=True,
            output=report_path,
            token=token,
        )
    assert result.returncode != 0
    assert "E_DRAFT_VISIBILITY_TOKEN_MISSING" in result.stdout
    assert not report_path.exists()


def test_conflict_check_rejects_release_entries_without_tag_name(
    tmp_path: Path,
) -> None:
    def response_fn(path: str, query: dict[str, list[str]]) -> tuple[int, Any]:
        if path == f"/repos/{REPOSITORY}/releases":
            return 200, [
                {"id": 1, "draft": False},
                {"id": 2, "tag_name": "", "draft": False},
                {"id": 3, "tag_name": 123, "draft": False},
                "not-an-object",
            ]
        if path.startswith(f"/repos/{REPOSITORY}/git/ref/tags/"):
            return 404, {"message": "Not Found"}
        return 500, {"message": "unexpected path"}

    report_path = tmp_path / "conflict-report.json"
    with _mock_github(response_fn) as base_url:
        result = _run_conflict_cli(
            base_url,
            tag="v0.3.2",
            draft_releases_visible=True,
            output=report_path,
        )
    assert result.returncode != 0
    assert "E_CONFLICT_API_ERROR" in result.stdout
    report = _read_json(report_path)
    assert report["token_present"] is True
    assert report["pages_checked"] == 1
    assert report["releases_checked"] == 4
    assert len(report["api_errors"]) == 4
    assert any("tag_name" in item for item in report["api_errors"])


def test_conflict_check_rejects_second_page_conflict(tmp_path: Path) -> None:
    requested_pages: list[int] = []

    def response_fn(path: str, query: dict[str, list[str]]) -> tuple[int, Any]:
        if path == f"/repos/{REPOSITORY}/releases":
            page = int(query.get("page", ["1"])[0])
            requested_pages.append(page)
            if page == 1:
                return 200, [
                    {
                        "id": index,
                        "tag_name": f"other-{index}",
                        "draft": False,
                        "prerelease": False,
                    }
                    for index in range(100)
                ]
            return 200, [
                {
                    "id": 1001,
                    "tag_name": "v0.3.2",
                    "draft": False,
                    "prerelease": False,
                }
            ]
        if path.startswith(f"/repos/{REPOSITORY}/git/ref/tags/"):
            return 404, {"message": "Not Found"}
        return 500, {"message": "unexpected path"}

    report_path = tmp_path / "conflict-report.json"
    with _mock_github(response_fn) as base_url:
        result = _run_conflict_cli(
            base_url,
            tag="v0.3.2",
            draft_releases_visible=False,
            output=report_path,
        )
    assert result.returncode != 0
    assert "E_RELEASE_ALREADY_EXISTS" in result.stdout
    assert requested_pages == [1, 2]
    report = _read_json(report_path)
    assert report["pages_checked"] == 2
    assert report["releases_checked"] == 101
    assert report["draft_releases_visible"] is False
    assert report["matching_releases"] == [
        {"id": 1001, "draft": False, "prerelease": False, "tag_name": "v0.3.2"}
    ]


def test_conflict_check_rejects_release_and_tag_api_http_errors(
    tmp_path: Path,
) -> None:
    def release_500(path: str, query: dict[str, list[str]]) -> tuple[int, Any]:
        if path == f"/repos/{REPOSITORY}/releases":
            return 500, {"message": "server error"}
        return 404, {"message": "Not Found"}

    report_path = tmp_path / "releases-500.json"
    with _mock_github(release_500) as base_url:
        result = _run_conflict_cli(
            base_url,
            tag="v0.3.2",
            draft_releases_visible=True,
            output=report_path,
        )
    assert result.returncode != 0
    assert "E_CONFLICT_API_ERROR" in result.stdout
    report = _read_json(report_path)
    assert any("HTTP 500" in item for item in report["api_errors"])

    def tag_403(path: str, query: dict[str, list[str]]) -> tuple[int, Any]:
        if path == f"/repos/{REPOSITORY}/releases":
            return 200, []
        if path.startswith(f"/repos/{REPOSITORY}/git/ref/tags/"):
            return 403, {"message": "forbidden"}
        return 500, {"message": "unexpected path"}

    report_path = tmp_path / "tag-403.json"
    with _mock_github(tag_403) as base_url:
        result = _run_conflict_cli(
            base_url,
            tag="v0.3.2",
            draft_releases_visible=True,
            output=report_path,
        )
    assert result.returncode != 0
    assert "E_CONFLICT_API_ERROR" in result.stdout
    report = _read_json(report_path)
    assert any("HTTP 403" in item for item in report["api_errors"])

    def invalid_json(path: str, query: dict[str, list[str]]) -> tuple[int, Any]:
        if path == f"/repos/{REPOSITORY}/releases":
            return 200, b"not-json"
        return 404, {"message": "Not Found"}

    report_path = tmp_path / "invalid-json.json"
    with _mock_github(invalid_json) as base_url:
        result = _run_conflict_cli(
            base_url,
            tag="v0.3.2",
            draft_releases_visible=True,
            output=report_path,
        )
    assert result.returncode != 0
    assert "E_CONFLICT_API_ERROR" in result.stdout
    report = _read_json(report_path)
    assert any("invalid JSON" in item for item in report["api_errors"])


def test_conflict_check_passes_multiple_pages_without_conflict(tmp_path: Path) -> None:
    def response_fn(path: str, query: dict[str, list[str]]) -> tuple[int, Any]:
        if path == f"/repos/{REPOSITORY}/releases":
            page = int(query.get("page", ["1"])[0])
            if page == 1:
                return 200, [
                    {
                        "id": index,
                        "tag_name": f"other-{index}",
                        "draft": False,
                        "prerelease": False,
                    }
                    for index in range(100)
                ]
            return 200, [
                {"id": 200, "tag_name": "other-200", "draft": False, "prerelease": False},
                {"id": 201, "tag_name": "other-201", "draft": True, "prerelease": False},
            ]
        if path.startswith(f"/repos/{REPOSITORY}/git/ref/tags/"):
            return 404, {"message": "Not Found"}
        return 500, {"message": "unexpected path"}

    report_path = tmp_path / "conflict-report.json"
    with _mock_github(response_fn) as base_url:
        result = _run_conflict_cli(
            base_url,
            tag="v0.3.2",
            draft_releases_visible=True,
            output=report_path,
        )
    assert result.returncode == 0, result.stdout + result.stderr
    report = _read_json(report_path)
    assert report["tag"] == "v0.3.2"
    assert report["pages_checked"] == 2
    assert report["releases_checked"] == 102
    assert report["draft_releases_visible"] is True
    assert report["tag_exists"] is False
    assert report["matching_releases"] == []
    assert report["api_errors"] == []


def test_conflict_check_rejects_existing_tag(tmp_path: Path) -> None:
    def response_fn(path: str, query: dict[str, list[str]]) -> tuple[int, Any]:
        if path == f"/repos/{REPOSITORY}/releases":
            return 200, []
        if path.startswith(f"/repos/{REPOSITORY}/git/ref/tags/"):
            return 200, {"ref": "refs/tags/v0.3.2"}
        return 500, {"message": "unexpected path"}

    report_path = tmp_path / "conflict-report.json"
    with _mock_github(response_fn) as base_url:
        result = _run_conflict_cli(
            base_url,
            tag="v0.3.2",
            draft_releases_visible=True,
            output=report_path,
        )
    assert result.returncode != 0
    assert "E_TAG_ALREADY_EXISTS" in result.stdout
    report = _read_json(report_path)
    assert report["tag_exists"] is True


def test_conflict_check_records_timeouts_via_injected_transport(tmp_path: Path) -> None:
    spec = importlib.util.spec_from_file_location(
        "verify_release_bundle_module",
        SCRIPTS / "verify_release_bundle.py",
    )
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)

    def timeout_transport(
        url: str,
        headers: dict[str, str],
        timeout: float,
    ) -> tuple[int, bytes]:
        raise TimeoutError("timed out")

    report = module.check_conflicts(
        REPOSITORY,
        "v0.3.2",
        token="test",
        draft_releases_visible=True,
        transport=timeout_transport,
    )
    assert report["pages_checked"] == 0
    assert any("TimeoutError" in item for item in report["api_errors"])
    with pytest.raises(module.BundleError) as excinfo:
        module.validate_conflict_report(
            report,
            expected_tag="v0.3.2",
            require_draft_visibility=False,
        )
    assert excinfo.value.code == "E_CONFLICT_API_ERROR"
