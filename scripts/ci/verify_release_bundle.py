#!/usr/bin/env python3
"""Verify a downloaded Windows release candidate bundle before any release action.

The verifier is shared by dry-run drills and the protected publish job in
``.github/workflows/release.yml``. It fails closed on hash, size, provenance,
signature, tag, or overwrite conflicts and never repackages the installer.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import re
import sys
from collections.abc import Sequence
from pathlib import Path
from typing import Any

SHA40_RE = re.compile(r"^[0-9a-f]{40}$")
SHA64_RE = re.compile(r"^[0-9a-f]{64}$")
RELEASE_TAG_RE = re.compile(r"^v\d+\.\d+\.\d+(?:-(?:alpha|beta|rc)\.\d+)?$")
DRILL_TAG_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$")
CONFIRM_PUBLISH = "PUBLISH_RELEASE"
EXPECTED_RUN_PATH = ".github/workflows/windows-build.yml"
REQUIRED_SUPPORT_FILES = (
    "SHA256SUMS.txt",
    "build-manifest.sanitized.json",
    "release-metadata.json",
)


class BundleError(RuntimeError):
    """A deterministic validation failure with a stable error code."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(f"{code}: {message}")
        self.code = code
        self.message = message


def _configure_stdio() -> None:
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8", errors="replace")


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _require_text(value: Any, label: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise BundleError("E_METADATA_INVALID", f"{label} must be a non-empty string")
    return value.strip()


def _read_json_object(path: Path, label: str, code: str) -> dict[str, Any]:
    if not path.is_file():
        raise BundleError(code, f"{label} does not exist: {path}")
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise BundleError(code, f"cannot parse {label}: {exc}") from exc
    if not isinstance(data, dict):
        raise BundleError(code, f"{label} must be a JSON object")
    return data


def _load_json_any(path: Path, label: str, code: str) -> Any:
    if not path.is_file():
        raise BundleError(code, f"{label} JSON file does not exist: {path}")
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise BundleError(code, f"cannot parse {label} JSON: {exc}") from exc


def _entry_exists(data: Any, label: str) -> bool:
    if isinstance(data, bool):
        return data
    if isinstance(data, list):
        return len(data) > 0
    if isinstance(data, dict):
        exists = data.get("exists")
        if exists is True:
            return True
        if exists is False:
            return False
        for key in ("ref", "object", "tag_name", "id", "assets", "html_url"):
            if key in data:
                return True
        message = data.get("message")
        if isinstance(message, str) and message.strip().lower() in {"not found", "404"}:
            return False
        return bool(data)
    raise BundleError("E_EXISTING_QUERY_INVALID", f"{label} JSON must be an object, array, or bool")


def _validate_signatures(value: Any, label: str) -> dict[str, Any]:
    if not isinstance(value, dict) or not value:
        raise BundleError("E_SIGNATURE_INVALID", f"{label} must be a non-empty object")
    for name, entry in value.items():
        status = entry.get("status") if isinstance(entry, dict) else entry
        if status != "Valid":
            raise BundleError(
                "E_SIGNATURE_INVALID",
                f"{label}[{name!r}].status must be 'Valid', got {status!r}",
            )
    return value


def _extract_signatures(metadata: dict[str, Any]) -> Any:
    signatures = metadata.get("python_embed_signatures")
    if signatures is None:
        versions = metadata.get("versions")
        if isinstance(versions, dict):
            signatures = versions.get("python_embed_signatures")
    return signatures


def _verify_sha256sums(bundle_dir: Path, installer_name: str, actual_sha: str) -> None:
    sums_path = bundle_dir / "SHA256SUMS.txt"
    try:
        raw = sums_path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as exc:
        raise BundleError("E_SHA256SUMS_INVALID", f"cannot read SHA256SUMS.txt: {exc}") from exc
    lines = raw.splitlines()
    if not lines:
        raise BundleError("E_SHA256SUMS_INVALID", "SHA256SUMS.txt is empty")
    if len(lines) != 1:
        raise BundleError(
            "E_SHA256SUMS_INVALID",
            f"SHA256SUMS.txt must contain exactly one installer entry, found {len(lines)} line(s)",
        )
    expected_line = f"{actual_sha}  {installer_name}"
    if lines[0] != expected_line:
        raise BundleError(
            "E_SHA256SUMS_MISMATCH",
            f"SHA256SUMS.txt entry does not match the installer: got {lines[0]!r}, "
            f"expected {expected_line!r}",
        )


def verify_bundle(
    bundle_dir: Path,
    expected_sha: str,
    expected_installer_sha256: str,
    tag: str,
    dry_run: bool,
    confirm_publish: str,
    existing_tags: Path | None,
    existing_release: Path | None,
    run_meta: Path | None,
) -> dict[str, Any]:
    if not SHA40_RE.fullmatch(expected_sha):
        raise BundleError(
            "E_INPUT_SHA",
            f"--expected-sha must be 40 lowercase hex characters, got {expected_sha!r}",
        )
    if not SHA64_RE.fullmatch(expected_installer_sha256):
        raise BundleError(
            "E_INPUT_SHA256",
            "--expected-installer-sha256 must be 64 lowercase hex characters, "
            f"got {expected_installer_sha256!r}",
        )
    if not isinstance(tag, str) or not tag.strip():
        raise BundleError("E_TAG_INVALID", "--tag is required")
    tag = tag.strip()
    if any(ch.isspace() for ch in tag):
        raise BundleError("E_TAG_INVALID", f"--tag must not contain whitespace: {tag!r}")

    if not bundle_dir.is_dir():
        raise BundleError("E_BUNDLE_MISSING", f"bundle directory does not exist: {bundle_dir}")
    exe_files = sorted(
        entry
        for entry in bundle_dir.iterdir()
        if entry.is_file() and entry.suffix.lower() == ".exe"
    )
    if len(exe_files) != 1:
        raise BundleError(
            "E_BUNDLE_EXE_COUNT",
            "bundle directory must contain exactly one PaperFlow-Setup-*.exe, "
            f"found {len(exe_files)}",
        )
    installer_path = exe_files[0]
    if not (
        installer_path.name.startswith("PaperFlow-Setup-")
        and installer_path.name.endswith(".exe")
    ):
        raise BundleError(
            "E_BUNDLE_EXE_NAME",
            f"unexpected installer filename: {installer_path.name}",
        )
    for required in REQUIRED_SUPPORT_FILES:
        if not (bundle_dir / required).is_file():
            raise BundleError("E_BUNDLE_FILES", f"bundle is missing required file: {required}")

    installer_name = installer_path.name
    actual_bytes = installer_path.stat().st_size
    actual_sha = _sha256_file(installer_path)
    if actual_sha != expected_installer_sha256:
        raise BundleError(
            "E_INSTALLER_SHA256_MISMATCH",
            f"installer sha256 {actual_sha} does not match "
            f"--expected-installer-sha256 {expected_installer_sha256}",
        )

    metadata = _read_json_object(
        bundle_dir / "release-metadata.json",
        "release-metadata.json",
        "E_METADATA_INVALID",
    )
    manifest = _read_json_object(
        bundle_dir / "build-manifest.sanitized.json",
        "build-manifest.sanitized.json",
        "E_MANIFEST_INVALID",
    )

    if metadata.get("schema_version") != 1:
        raise BundleError(
            "E_METADATA_INVALID",
            f"release-metadata.schema_version must be 1, got {metadata.get('schema_version')!r}",
        )
    meta_version = _require_text(metadata.get("version"), "release-metadata.version")
    meta_build_id = _require_text(metadata.get("build_id"), "release-metadata.build_id")
    meta_source = _require_text(metadata.get("source_sha"), "release-metadata.source_sha")
    if meta_source != expected_sha:
        raise BundleError(
            "E_SOURCE_SHA_MISMATCH",
            f"release-metadata.source_sha {meta_source} does not match {expected_sha}",
        )
    if metadata.get("installer_name") != installer_name:
        raise BundleError(
            "E_INSTALLER_NAME_MISMATCH",
            f"release-metadata.installer_name {metadata.get('installer_name')!r} "
            f"does not match bundle installer {installer_name!r}",
        )
    meta_bytes = metadata.get("installer_bytes")
    if isinstance(meta_bytes, bool) or not isinstance(meta_bytes, int):
        raise BundleError(
            "E_INSTALLER_BYTES",
            f"release-metadata.installer_bytes must be an integer, got {meta_bytes!r}",
        )
    if meta_bytes != actual_bytes:
        raise BundleError(
            "E_INSTALLER_BYTES",
            f"release-metadata.installer_bytes {meta_bytes} does not match "
            f"installer bytes {actual_bytes}",
        )
    if metadata.get("installer_sha256") != actual_sha:
        raise BundleError(
            "E_INSTALLER_SHA256_MISMATCH",
            f"release-metadata.installer_sha256 {metadata.get('installer_sha256')!r} "
            f"does not match installer sha256 {actual_sha}",
        )

    _verify_sha256sums(bundle_dir, installer_name, actual_sha)

    if "build_directory" in manifest or "artifact_directory" in manifest:
        raise BundleError(
            "E_MANIFEST_NOT_SANITIZED",
            "build-manifest.sanitized.json still contains local absolute path fields",
        )
    manifest_installer = manifest.get("installer")
    if not isinstance(manifest_installer, dict):
        raise BundleError(
            "E_MANIFEST_INVALID",
            "build-manifest.sanitized.json installer must be an object",
        )
    if "full_path" in manifest_installer or "archived_path" in manifest_installer:
        raise BundleError(
            "E_MANIFEST_NOT_SANITIZED",
            "build-manifest.sanitized.json installer still contains local absolute path fields",
        )
    if manifest.get("source_commit") != expected_sha:
        raise BundleError(
            "E_SOURCE_SHA_MISMATCH",
            f"build-manifest.source_commit {manifest.get('source_commit')!r} "
            f"does not match {expected_sha}",
        )
    if manifest.get("version") != meta_version:
        raise BundleError(
            "E_VERSION_MISMATCH",
            f"build-manifest.version {manifest.get('version')!r} "
            f"does not match release-metadata.version {meta_version!r}",
        )
    identity = manifest.get("build_identity")
    if not isinstance(identity, dict):
        raise BundleError(
            "E_MANIFEST_INVALID",
            "build-manifest.sanitized.json build_identity must be an object",
        )
    if identity.get("build_id") != meta_build_id:
        raise BundleError(
            "E_BUILD_ID_MISMATCH",
            f"build-manifest.build_identity.build_id {identity.get('build_id')!r} "
            f"does not match release-metadata.build_id {meta_build_id!r}",
        )
    manifest_bytes = manifest_installer.get("bytes")
    if isinstance(manifest_bytes, bool) or not isinstance(manifest_bytes, int):
        raise BundleError(
            "E_INSTALLER_BYTES",
            f"build-manifest.installer.bytes must be an integer, got {manifest_bytes!r}",
        )
    if manifest_bytes != actual_bytes:
        raise BundleError(
            "E_INSTALLER_BYTES",
            f"build-manifest.installer.bytes {manifest_bytes} does not match "
            f"installer bytes {actual_bytes}",
        )
    if manifest_installer.get("sha256") != actual_sha:
        raise BundleError(
            "E_INSTALLER_SHA256_MISMATCH",
            f"build-manifest.installer.sha256 {manifest_installer.get('sha256')!r} "
            f"does not match installer sha256 {actual_sha}",
        )
    if manifest_installer.get("path") != installer_name:
        raise BundleError(
            "E_INSTALLER_NAME_MISMATCH",
            f"build-manifest.installer.path {manifest_installer.get('path')!r} "
            f"does not match installer {installer_name!r}",
        )

    meta_signatures = _validate_signatures(
        _extract_signatures(metadata),
        "release-metadata.python_embed_signatures",
    )
    manifest_versions = manifest.get("versions")
    if not isinstance(manifest_versions, dict):
        raise BundleError(
            "E_MANIFEST_INVALID",
            "build-manifest.sanitized.json versions must be an object",
        )
    _validate_signatures(
        manifest_versions.get("python_embed_signatures"),
        "build-manifest.versions.python_embed_signatures",
    )

    run_meta_status = "not provided"
    if run_meta is not None:
        run_data = _read_json_object(run_meta, "run-meta.json", "E_RUN_META_INVALID")
        event = run_data.get("event")
        if event != "workflow_dispatch":
            raise BundleError(
                "E_RUN_META_EVENT",
                f"build run event must be 'workflow_dispatch', got {event!r}",
            )
        conclusion = run_data.get("conclusion")
        if conclusion != "success":
            raise BundleError(
                "E_RUN_META_CONCLUSION",
                f"build run conclusion must be 'success', got {conclusion!r}",
            )
        run_path = run_data.get("path")
        if run_path != EXPECTED_RUN_PATH:
            raise BundleError(
                "E_RUN_META_PATH",
                f"build run path must be {EXPECTED_RUN_PATH!r}, got {run_path!r}",
            )
        run_meta_status = "verified"

    if not dry_run:
        if confirm_publish != CONFIRM_PUBLISH:
            raise BundleError(
                "E_CONFIRM_PUBLISH",
                f"--confirm-publish must equal {CONFIRM_PUBLISH!r} for a real release",
            )
        if not RELEASE_TAG_RE.fullmatch(tag):
            raise BundleError(
                "E_TAG_INVALID",
                f"release tag {tag!r} must match "
                "^v\\d+\\.\\d+\\.\\d+(?:-(?:alpha|beta|rc)\\.\\d+)?$",
            )
        version_prefix = f"v{meta_version}"
        if tag != version_prefix and not tag.startswith(f"{version_prefix}-"):
            raise BundleError(
                "E_TAG_VERSION_MISMATCH",
                f"release tag {tag!r} does not match version {meta_version!r}",
            )
        mode = "publish"
    else:
        if not DRILL_TAG_RE.fullmatch(tag):
            raise BundleError(
                "E_TAG_INVALID",
                f"drill tag {tag!r} contains unsupported characters",
            )
        mode = "dry-run"

    conflict_status = "not provided"
    checked_any = False
    for label, path, code in (
        ("tag", existing_tags, "E_TAG_ALREADY_EXISTS"),
        ("release", existing_release, "E_RELEASE_ALREADY_EXISTS"),
    ):
        if path is None:
            continue
        checked_any = True
        data = _load_json_any(path, f"existing {label}", "E_EXISTING_QUERY_INVALID")
        if _entry_exists(data, f"existing {label}"):
            raise BundleError(
                code,
                f"a {label} named {tag!r} already exists; refusing to overwrite",
            )
    if checked_any:
        conflict_status = "clear"

    return {
        "mode": mode,
        "tag": tag,
        "source_sha": expected_sha,
        "version": meta_version,
        "build_id": meta_build_id,
        "installer_name": installer_name,
        "installer_bytes": actual_bytes,
        "installer_sha256": actual_sha,
        "signature_count": len(meta_signatures),
        "run_meta": run_meta_status,
        "conflict_check": conflict_status,
    }


def _write_github_output(path: Path, result: dict[str, Any]) -> None:
    lines = [
        f"installer_name={result['installer_name']}",
        f"installer_bytes={result['installer_bytes']}",
        f"installer_sha256={result['installer_sha256']}",
        f"build_id={result['build_id']}",
        f"version={result['version']}",
        f"source_sha={result['source_sha']}",
    ]
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8", newline="\n") as handle:
        handle.write("\n".join(lines) + "\n")


def _append_summary(path: Path, result: dict[str, Any]) -> None:
    lines = [
        "### Release Bundle Verification",
        "",
        "| Field | Value |",
        "| --- | --- |",
        "| verdict | `PASS` |",
        f"| mode | `{result['mode']}` |",
        f"| tag | `{result['tag']}` |",
        f"| version | `{result['version']}` |",
        f"| build_id | `{result['build_id']}` |",
        f"| source_sha | `{result['source_sha']}` |",
        f"| installer_name | `{result['installer_name']}` |",
        f"| installer_bytes | `{result['installer_bytes']}` |",
        f"| installer_sha256 | `{result['installer_sha256']}` |",
        f"| python_embed_signatures | `{result['signature_count']} valid` |",
        f"| run_meta | `{result['run_meta']}` |",
        f"| conflict_check | `{result['conflict_check']}` |",
        "",
    ]
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8", newline="\n") as handle:
        handle.write("\n".join(lines) + "\n")


def main(argv: Sequence[str] | None = None) -> int:
    _configure_stdio()
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--bundle-dir", required=True, help="Downloaded candidate bundle directory")
    parser.add_argument("--expected-sha", required=True, help="Expected 40-character source SHA")
    parser.add_argument(
        "--expected-installer-sha256",
        required=True,
        help="Expected 64-character installer SHA-256",
    )
    parser.add_argument("--tag", required=True, help="Release tag or drill tag")
    parser.add_argument("--dry-run", action="store_true", help="Run in drill mode")
    parser.add_argument("--confirm-publish", default="", help="Must equal PUBLISH_RELEASE")
    parser.add_argument("--existing-tags-json", default=None, help="Existing tag query JSON")
    parser.add_argument("--existing-release-json", default=None, help="Existing release query JSON")
    parser.add_argument("--run-meta-json", default=None, help="GitHub Actions run metadata JSON")
    parser.add_argument("--summary-file", default=None, help="Append a Markdown summary table")
    parser.add_argument("--github-output", default=None, help="Append key=value outputs")
    args = parser.parse_args(argv)

    try:
        result = verify_bundle(
            bundle_dir=Path(args.bundle_dir),
            expected_sha=args.expected_sha,
            expected_installer_sha256=args.expected_installer_sha256,
            tag=args.tag,
            dry_run=bool(args.dry_run),
            confirm_publish=args.confirm_publish,
            existing_tags=Path(args.existing_tags_json) if args.existing_tags_json else None,
            existing_release=(
                Path(args.existing_release_json) if args.existing_release_json else None
            ),
            run_meta=Path(args.run_meta_json) if args.run_meta_json else None,
        )
        if args.github_output:
            _write_github_output(Path(args.github_output), result)
        if args.summary_file:
            _append_summary(Path(args.summary_file), result)
    except BundleError as exc:
        print(f"[FAIL] {exc.code}: {exc.message}")
        return 1
    except Exception as exc:  # pragma: no cover - defensive fail-closed path
        print(f"[FAIL] E_INTERNAL: {type(exc).__name__}: {exc}")
        return 1

    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
