from __future__ import annotations

import hashlib
import json
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / "scripts" / "ci"
SOURCE_SHA = "0123456789abcdef0123456789abcdef01234567"
OTHER_SHA = "fedcba9876543210fedcba9876543210fedcba98"
BUILD_ID = "b7-test-20270101"
VERSION = "0.3.2"
RUN_ID = "123456789"
RUN_URL = "https://github.com/example/paperflow/actions/runs/123456789"
WINDOWS_RUN_META = {
    "event": "workflow_dispatch",
    "conclusion": "success",
    "path": ".github/workflows/windows-build.yml",
}


def _run_script(script: str, *args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, str(SCRIPTS / script), *args],
        cwd=str(ROOT),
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
    signature_names = (
        "python.exe",
        "python312.dll",
        "python3.dll",
        "vcruntime140.dll",
        "vcruntime140_1.dll",
    )
    signatures = {
        name: {"status": signature_status, "subject": "CN=Test", "thumbprint": "abc"}
        for name in signature_names
    }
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
            "python_embed_sha256": (
                "4acbed6dd1c744b0376e3b1cf57ce906f9dc9e95e68824584c8099a63025a3c3"
            ),
            "python_embed_signatures": signatures,
            "uv": "uv 0.13.7",
            "node": "v22.0.0",
            "npm": "10.0.0",
            "electron": "45.5.0",
            "electron_builder": "26.18.0",
        },
        "commands": ["uv sync --locked", "desktop: npm.cmd run pack:nsis"],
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
    build_log = tmp_path / "build-output.log"
    _write_text(build_log, "building PaperFlow candidate\n")
    return {
        "manifest": manifest,
        "manifest_path": manifest_path,
        "archived": archived,
        "exe_name": exe_name,
        "exe_sha": exe_sha,
        "exe_bytes": exe_bytes,
        "out_dir": tmp_path / "bundle",
        "build_log": build_log,
        "summary": tmp_path / "prepare-summary.md",
    }


def _run_prepare(
    fixture: dict[str, Any],
    *,
    source_sha: str = SOURCE_SHA,
    build_id: str = BUILD_ID,
    out_dir: Path | None = None,
    use_log: bool = True,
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
        RUN_URL,
    ]
    if use_log:
        args += ["--build-log", str(fixture["build_log"])]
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
    run_meta: dict[str, Any] | None = None,
    existing_tags: Any = None,
    existing_release: Any = None,
    github_output: Path | None = None,
    summary_file: Path | None = None,
) -> subprocess.CompletedProcess[str]:
    if expected_installer_sha256 is None:
        exes = sorted(bundle_dir.glob("PaperFlow-Setup-*.exe"))
        assert len(exes) == 1
        expected_installer_sha256 = hashlib.sha256(exes[0].read_bytes()).hexdigest()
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
    ]
    if dry_run:
        args.append("--dry-run")
    if run_meta is not None:
        run_meta_path = tmp_path / "run-meta.json"
        _write_json(run_meta_path, run_meta)
        args += ["--run-meta-json", str(run_meta_path)]
    if existing_tags is not None:
        tags_path = tmp_path / "existing-tags.json"
        _write_json(tags_path, existing_tags)
        args += ["--existing-tags-json", str(tags_path)]
    if existing_release is not None:
        release_path = tmp_path / "existing-release.json"
        _write_json(release_path, existing_release)
        args += ["--existing-release-json", str(release_path)]
    if github_output is not None:
        args += ["--github-output", str(github_output)]
    if summary_file is not None:
        args += ["--summary-file", str(summary_file)]
    return _run_script("verify_release_bundle.py", *args)


def test_prepare_release_bundle_success_and_sanitizes(tmp_path: Path) -> None:
    fixture = _prepare_ok(tmp_path)
    bundle = fixture["out_dir"]
    exe_name = fixture["exe_name"]
    exe_sha = fixture["exe_sha"]

    names = {entry.name for entry in bundle.iterdir() if entry.is_file()}
    assert exe_name in names
    assert "SHA256SUMS.txt" in names
    assert "build-manifest.sanitized.json" in names
    assert "release-metadata.json" in names
    assert "windows-build.log" in names
    assert (bundle / exe_name).read_bytes() == fixture["exe_bytes"]
    assert (bundle / "SHA256SUMS.txt").read_text(encoding="utf-8") == (
        f"{exe_sha}  {exe_name}\n"
    )
    assert (bundle / "windows-build.log").read_text(encoding="utf-8") == (
        "building PaperFlow candidate\n"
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

    metadata = json.loads((bundle / "release-metadata.json").read_text(encoding="utf-8"))
    assert metadata["schema_version"] == 1
    assert metadata["version"] == VERSION
    assert metadata["build_id"] == BUILD_ID
    assert metadata["source_sha"] == SOURCE_SHA
    assert metadata["github_run_id"] == RUN_ID
    assert metadata["github_run_url"] == RUN_URL
    assert metadata["installer_name"] == exe_name
    assert metadata["installer_bytes"] == len(fixture["exe_bytes"])
    assert metadata["installer_sha256"] == exe_sha
    assert metadata["signing_status"] == "unsigned-shell-signed-embedded-python"
    assert len(metadata["python_embed_signatures"]) == 5
    assert metadata["versions"] == fixture["manifest"]["versions"]
    assert metadata["locks"] == fixture["manifest"]["locks"]

    summary_text = fixture["summary"].read_text(encoding="utf-8")
    assert "### Windows Release Candidate Bundle" in summary_text
    assert f"| build_id | `{BUILD_ID}` |" in summary_text
    assert f"| installer_sha256 | `{exe_sha}` |" in summary_text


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


def test_verify_release_bundle_dry_run_success(tmp_path: Path) -> None:
    fixture = _prepare_ok(tmp_path)
    github_output = tmp_path / "github-output.txt"
    summary = tmp_path / "verify-summary.md"
    result = _run_verify(
        fixture["out_dir"],
        tmp_path=tmp_path,
        run_meta=WINDOWS_RUN_META,
        existing_tags={"exists": False},
        existing_release={"exists": False},
        github_output=github_output,
        summary_file=summary,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    data = json.loads(result.stdout)
    assert data["mode"] == "dry-run"
    assert data["tag"] == "dryrun-p03-verify"
    output_lines = github_output.read_text(encoding="utf-8").splitlines()
    assert f"installer_name={fixture['exe_name']}" in output_lines
    assert f"installer_bytes={len(fixture['exe_bytes'])}" in output_lines
    assert f"installer_sha256={fixture['exe_sha']}" in output_lines
    assert f"build_id={BUILD_ID}" in output_lines
    assert f"version={VERSION}" in output_lines
    assert f"source_sha={SOURCE_SHA}" in output_lines
    summary_text = summary.read_text(encoding="utf-8")
    assert "### Release Bundle Verification" in summary_text
    assert "| mode | `dry-run` |" in summary_text
    assert f"| installer_name | `{fixture['exe_name']}` |" in summary_text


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
    metadata = json.loads(metadata_path.read_text(encoding="utf-8"))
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
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    manifest["versions"]["python_embed_signatures"]["vcruntime140.dll"]["status"] = "NotSigned"
    _write_json(manifest_path, manifest)
    manifest_bad = _run_verify(
        fixture["out_dir"],
        tmp_path=tmp_path,
        expected_installer_sha256=fixture["exe_sha"],
        run_meta=WINDOWS_RUN_META,
    )
    assert manifest_bad.returncode != 0
    assert "Valid" in manifest_bad.stdout


@pytest.mark.parametrize(
    ("run_meta", "expected_code"),
    [
        (
            {
                "event": "workflow_dispatch",
                "conclusion": "success",
                "path": ".github/workflows/pr-ci.yml",
            },
            "E_RUN_META_PATH",
        ),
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
    ],
)
def test_verify_release_bundle_rejects_untrusted_run_meta(
    tmp_path: Path,
    run_meta: dict[str, Any],
    expected_code: str,
) -> None:
    fixture = _prepare_ok(tmp_path)
    result = _run_verify(
        fixture["out_dir"],
        tmp_path=tmp_path,
        expected_installer_sha256=fixture["exe_sha"],
        run_meta=run_meta,
    )
    assert result.returncode != 0
    assert expected_code in result.stdout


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


@pytest.mark.parametrize("tag", ["v0.3.2", "v0.3.2-rc.1"])
def test_verify_release_bundle_publish_mode_success(tmp_path: Path, tag: str) -> None:
    fixture = _prepare_ok(tmp_path)
    github_output = tmp_path / "publish-output.txt"
    summary = tmp_path / "publish-summary.md"
    result = _run_verify(
        fixture["out_dir"],
        tmp_path=tmp_path,
        dry_run=False,
        tag=tag,
        confirm_publish="PUBLISH_RELEASE",
        expected_installer_sha256=fixture["exe_sha"],
        run_meta=WINDOWS_RUN_META,
        existing_tags={"exists": False},
        existing_release={"exists": False},
        github_output=github_output,
        summary_file=summary,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    data = json.loads(result.stdout)
    assert data["mode"] == "publish"
    assert data["tag"] == tag
    assert "| mode | `publish` |" in summary.read_text(encoding="utf-8")
    assert f"build_id={BUILD_ID}" in github_output.read_text(encoding="utf-8")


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
        run_meta=WINDOWS_RUN_META,
        existing_tags={"exists": False},
        existing_release={"exists": False},
    )
    assert result.returncode != 0
    assert "E_TAG_" in result.stdout


def test_verify_release_bundle_rejects_existing_tag_or_release(tmp_path: Path) -> None:
    fixture = _prepare_ok(tmp_path)
    tag_conflict = _run_verify(
        fixture["out_dir"],
        tmp_path=tmp_path,
        expected_installer_sha256=fixture["exe_sha"],
        run_meta=WINDOWS_RUN_META,
        existing_tags={"exists": True},
        existing_release={"exists": False},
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
        run_meta=WINDOWS_RUN_META,
        existing_tags={"exists": False},
        existing_release={"exists": True},
    )
    assert release_conflict.returncode != 0
    assert "E_RELEASE_ALREADY_EXISTS" in release_conflict.stdout

    raw_tag_response = _run_verify(
        fixture["out_dir"],
        tmp_path=tmp_path,
        dry_run=False,
        tag="v0.3.2",
        confirm_publish="PUBLISH_RELEASE",
        expected_installer_sha256=fixture["exe_sha"],
        run_meta=WINDOWS_RUN_META,
        existing_tags={"ref": "refs/tags/v0.3.2"},
        existing_release={"message": "Not Found"},
    )
    assert raw_tag_response.returncode != 0
    assert "E_TAG_ALREADY_EXISTS" in raw_tag_response.stdout


def test_verify_release_bundle_rejects_invalid_inputs_and_bundle_layout(tmp_path: Path) -> None:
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
