"""Freeze the Batch 5 Gemini snapshot manifests and snapshot.json."""

from __future__ import annotations

import hashlib
import json
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parents[4]
EVID = Path(__file__).resolve().parent
REPORT = ROOT / "docs" / "验收" / "稳定性改进-第5批.md"

EXPECTED_DIFF_BYTES = 468303
EXPECTED_DIFF_SHA = "b2ce12bb0ee29b5493a3dc35ab0a0fe11a1f3084d9e1380013762c461320e968"
EXPECTED_PRODUCT_COUNT = 389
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
    excluded_prefixes = ("docs/验收/", "web/dist/", "desktop/dist/")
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

    diff = git_out("diff", "--binary", "HEAD")
    diff_sha = sha_bytes(diff)
    diff_hash_path = EVID / "git_diff_binary_head.sha256"
    diff_hash_path.write_text(
        f"{diff_sha}  git_diff_binary_head.patch\n", encoding="utf-8", newline="\n"
    )

    assert len(diff) == EXPECTED_DIFF_BYTES, len(diff)
    assert diff_sha == EXPECTED_DIFF_SHA, diff_sha
    assert len(product) == EXPECTED_PRODUCT_COUNT, len(product)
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
        "batch": 5,
        "audit_items": ["15", "16", "20"],
        "branch": git_out("branch", "--show-current").decode().strip(),
        "head": git_out("rev-parse", "HEAD").decode().strip(),
        "base_head": "a30f946383ecbb8bdccc43b145e50bac0f3b2db9",
        "inherited_from_batch4": {
            "approval_archive": "docs/验收/稳定性改进-第4批-证据/Codex-APPROVE.sha256",
            "approval_archive_sha256": "0b3d6b6041160672ac38c71dabe0a7a720748493757db025bdbbca6f2ce369a2",
            "snapshot_json_sha256": "eb03ae6f96633358f0db19149ac7e8cda1b7931c2f95c5b79b094c2a332361a0",
            "product_manifest_sha256": "5767e1ff8c7f644413c7d5799709d3ad88f1de3f08428f1164a159fffa43f753",
            "dist_manifest_sha256": "8ccafe114f31c964810c2c7e8df2019007e884e6e3b6206c3008ac4859f9236b",
            "evidence_manifest_sha256": "d3199c66e08eef57799482f55d3dbd046356096c6cf88a91043f0fd662b84d0a",
        },
        "git_diff_binary_head_bytes": len(diff),
        "git_diff_binary_head_sha256": diff_sha,
        "product_file_count": len(product),
        "product_manifest_path": "docs/验收/稳定性改进-第5批-证据/Gemini/product.sha256",
        "product_manifest_sha256": sha_file(product_path),
        "dist_file_count": len(dist_files),
        "dist_manifest_path": "docs/验收/稳定性改进-第5批-证据/Gemini/dist.sha256",
        "dist_manifest_sha256": sha_file(dist_path),
        "evidence_file_count": len(evidence_files),
        "evidence_manifest_path": "docs/验收/稳定性改进-第5批-证据/Gemini/evidence.sha256",
        "evidence_manifest_sha256": sha_file(evidence_path),
        "built_artifacts_sha256": {
            p.relative_to(ROOT).as_posix(): sha_file(p) for p in dist_files
        },
    }
    snapshot_path = EVID / "snapshot.json"
    snapshot_text = json.dumps(data, ensure_ascii=False, indent=2) + "\n"
    snapshot_path.write_text(snapshot_text, encoding="utf-8", newline="\n")
    snapshot_sha = sha_file(snapshot_path)
    parent_hash_file = EVID.parent / "Gemini-snapshot.sha256"
    parent_hash_file.write_text(
        f"{snapshot_sha}  Gemini/snapshot.json\n", encoding="utf-8", newline="\n"
    )
    print(json.dumps(data, ensure_ascii=False, indent=2))
    print(f"snapshot_sha256={snapshot_sha}")


if __name__ == "__main__":
    main()
