"""Freeze the Batch 6 Gemini snapshot manifests and snapshot.json.

Evidence-only script; runs after the final product files and build artifacts exist.
"""

from __future__ import annotations

import hashlib
import json
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parents[4]
EVID = Path(__file__).resolve().parent
REPORT = ROOT / "docs" / "验收" / "稳定性改进-第6批.md"
INSTALLER = ROOT / "desktop" / "release" / "PaperFlow-Setup-0.1.0-x64-b6-20261216-02.exe"
BACKEND_EXE = ROOT / "desktop" / "build" / "runtime" / "pf" / "pf.exe"
BUILD_MANIFEST = ROOT / "desktop" / "build" / "package" / "build-manifest.json"

EXPECTED_DIST_COUNT = 9


def sha_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def sha_file(path: Path) -> str:
    return sha_bytes(path.read_bytes())


def git_out(*args: str) -> bytes:
    return subprocess.check_output(
        ["git", "-c", "core.quotePath=false", *args],
        cwd=ROOT,
        stderr=subprocess.DEVNULL,
        shell=False,
    )


def main() -> None:
    tracked = git_out("ls-files").decode("utf-8").splitlines()
    untracked = git_out("ls-files", "--others", "--exclude-standard").decode("utf-8").splitlines()
    all_paths = sorted(set(tracked) | set(untracked))
    excluded_prefixes = (
        "docs/验收/",
        "web/dist/",
        "desktop/dist/",
        "desktop/build/",
        "desktop/release/",
    )
    product = [
        rel
        for rel in all_paths
        if not any(rel.startswith(prefix) for prefix in excluded_prefixes)
        and (ROOT / rel).is_file()
    ]
    product_text = "".join(f"{sha_file(ROOT / rel)}  {rel}\n" for rel in product)
    product_path = EVID / "product.sha256"
    product_path.write_text(product_text, encoding="utf-8", newline="\n")

    dist_files = sorted(
        [
            p
            for folder in ("web/dist", "desktop/dist")
            for p in (ROOT / folder).rglob("*")
            if p.is_file()
        ],
        key=lambda p: p.relative_to(ROOT).as_posix(),
    )
    dist_text = "".join(
        f"{sha_file(p)}  {p.relative_to(ROOT).as_posix()}\n" for p in dist_files
    )
    dist_path = EVID / "dist.sha256"
    dist_path.write_text(dist_text, encoding="utf-8", newline="\n")

    installer_line = (
        f"{sha_file(INSTALLER)}  {INSTALLER.relative_to(ROOT).as_posix()}\n"
        if INSTALLER.is_file()
        else ""
    )
    installer_manifest = EVID / "installer.sha256"
    installer_manifest.write_text(installer_line, encoding="utf-8", newline="\n")

    diff = git_out("diff", "--binary", "HEAD")
    diff_sha = sha_bytes(diff)

    assert len(dist_files) == EXPECTED_DIST_COUNT, len(dist_files)

    evidence_files = [
        p
        for p in EVID.rglob("*")
        if p.is_file() and p.name not in {"snapshot.json", "evidence.sha256"}
    ]
    if REPORT.is_file():
        evidence_files.append(REPORT)
    evidence_files = sorted(
        evidence_files, key=lambda p: p.relative_to(ROOT).as_posix()
    )
    evidence_text = "".join(
        f"{sha_file(p)}  {p.relative_to(ROOT).as_posix()}\n" for p in evidence_files
    )
    evidence_path = EVID / "evidence.sha256"
    evidence_path.write_text(evidence_text, encoding="utf-8", newline="\n")

    data = {
        "batch": 6,
        "audit_items": ["21", "22", "24", "28"],
        "status": "gemini_self_test_complete_pending_codex_independent_acceptance",
        "branch": git_out("branch", "--show-current").decode().strip(),
        "head": git_out("rev-parse", "HEAD").decode().strip(),
        "base_head": "beb64f16b7c24693f2ec46b068c4d3ca5ed9c7cf",
        "inherited_from_batch5": {
            "approval_archive": "docs/验收/稳定性改进-第5批-证据/Codex-APPROVE.sha256",
            "approval_archive_sha256": "5e339731bf17422434f5e677fdb2a357a0dfba853a6c1561911624f7937725ee",
            "snapshot_json_sha256": "3f84d6a28c913c5653715b142f86b8ba68834bce6456c14c8efa352061d48f5b",
            "product_manifest_sha256": "c2a984eb0d82ff7e634ed4f575a8e8d6e9bc2e7a82bebc039ce3c45441dbed7c",
            "dist_manifest_sha256": "57f4f8068339220a3f12112cf607beb5cfb6bef9cbe6f35cc80d6ba77e3bb683",
            "evidence_manifest_sha256": "6407bcf0d36df8bbabb5f8236f576cec257c337a29f98bcc8bcb39e616634e20",
        },
        "git_diff_binary_head_bytes": len(diff),
        "git_diff_binary_head_sha256": diff_sha,
        "product_file_count": len(product),
        "product_manifest_path": "docs/验收/稳定性改进-第6批-证据/Gemini/product.sha256",
        "product_manifest_sha256": sha_file(product_path),
        "dist_file_count": len(dist_files),
        "dist_manifest_path": "docs/验收/稳定性改进-第6批-证据/Gemini/dist.sha256",
        "dist_manifest_sha256": sha_file(dist_path),
        "installer_manifest_path": "docs/验收/稳定性改进-第6批-证据/Gemini/installer.sha256",
        "installer_manifest_sha256": sha_file(installer_manifest),
        "evidence_file_count": len(evidence_files),
        "evidence_manifest_path": "docs/验收/稳定性改进-第6批-证据/Gemini/evidence.sha256",
        "evidence_manifest_sha256": sha_file(evidence_path),
        "built_artifacts_sha256": {
            p.relative_to(ROOT).as_posix(): sha_file(p) for p in dist_files
        },
        "installer": {
            "path": INSTALLER.relative_to(ROOT).as_posix(),
            "bytes": INSTALLER.stat().st_size if INSTALLER.is_file() else None,
            "sha256": sha_file(INSTALLER) if INSTALLER.is_file() else None,
        },
        "backend_runtime_exe": {
            "path": BACKEND_EXE.relative_to(ROOT).as_posix(),
            "bytes": BACKEND_EXE.stat().st_size if BACKEND_EXE.is_file() else None,
            "sha256": sha_file(BACKEND_EXE) if BACKEND_EXE.is_file() else None,
        },
        "build_manifest": {
            "path": BUILD_MANIFEST.relative_to(ROOT).as_posix(),
            "sha256": sha_file(BUILD_MANIFEST) if BUILD_MANIFEST.is_file() else None,
        },
        "build_identity": {
            "version": "0.1.0",
            "build_id": "b6-20261216-02",
            "git_commit": "beb64f16b7c24693f2ec46b068c4d3ca5ed9c7cf",
            "product_snapshot_sha256": "3d1f706381a00b1b059c6b5fac1a5b2c9c35de03025d82ba79c6363dbfe62faf",
            "product_file_count": 396,
            "built_at_utc": "2026-12-16T14:10:40Z",
        },
    }
    snapshot_path = EVID / "snapshot.json"
    snapshot_text = json.dumps(data, ensure_ascii=False, indent=2) + "\n"
    snapshot_path.write_text(snapshot_text, encoding="utf-8", newline="\n")
    print(sha_file(snapshot_path))


if __name__ == "__main__":
    main()
