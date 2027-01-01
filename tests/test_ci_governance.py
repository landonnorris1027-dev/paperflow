from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / "scripts" / "ci"

CLEAN_WORKFLOW = """\
name: CI
on: pull_request
permissions:
  contents: read
jobs:
  test:
    runs-on: ubuntu-latest
    timeout-minutes: 5
    steps:
      - uses: actions/checkout@3d3c42e5aac5ba805825da76410c181273ba90b1
"""

VALID_RELEASE_WORKFLOW = (
    """\
name: Controlled Release
on:
  workflow_dispatch:
    inputs:
      dry_run:
        required: false
        type: boolean
        default: true
      confirm_publish:
        required: false
        type: string
        default: ""
      tag_name:
        required: true
        type: string
permissions:
  contents: read
  actions: read
jobs:
  verify-candidate:
    runs-on: ubuntu-latest
    timeout-minutes: 10
    steps:
      - uses: actions/checkout@3d3c42e5aac5ba805825da76410c181273ba90b1
  publish-release:
    runs-on: ubuntu-latest
    timeout-minutes: 10
    needs: verify-candidate
    if: ${{ inputs.dry_run == false && inputs.confirm_publish == 'PUBLISH_RELEASE' """
    """&& github.ref == 'refs/heads/main' }}
    environment: release
    permissions:
      contents: write
      actions: read
    steps:
      - uses: actions/checkout@3d3c42e5aac5ba805825da76410c181273ba90b1
"""
)

VALID_READONLY_RELEASE_WORKFLOW = """\
name: Release
on:
  workflow_dispatch:
    inputs:
      dry_run:
        required: false
        type: boolean
        default: true
      confirm_publish:
        required: false
        type: string
        default: ""
permissions:
  contents: read
  actions: read
jobs:
  test:
    runs-on: ubuntu-latest
    timeout-minutes: 5
    steps:
      - uses: actions/checkout@3d3c42e5aac5ba805825da76410c181273ba90b1
"""


def _run_script(
    script: str,
    *args: str,
    input_text: str | None = None,
    cwd: Path | None = None,
) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, str(SCRIPTS / script), *args],
        cwd=str(cwd or ROOT),
        input=input_text,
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


def _run_classify(files: list[str]) -> tuple[subprocess.CompletedProcess[str], dict[str, Any]]:
    result = _run_script("classify_changes.py", "--files-json", json.dumps(files))
    assert result.returncode == 0, result.stdout + result.stderr
    return result, json.loads(result.stdout)


@pytest.mark.parametrize(
    ("files", "expected"),
    [
        (["docs/foo.md", "README.md", "AGENTS.md"], "docs_only"),
        (["README.md", "src/paperflow/cli.py"], "product_full"),
        ([".github/workflows/pr-ci.yml"], "workflow_full"),
        (["scripts/ci/foo.py"], "workflow_full"),
        (["tests/fixtures/e1/draft_md/draft.md"], "product_full"),
        (["src/paperflow/cli.py"], "product_full"),
        ([], "fallback_full"),
    ],
)
def test_classify_changes(files: list[str], expected: str) -> None:
    _, data = _run_classify(files)
    assert data["classification"] == expected
    assert data["changed_count"] == len(files)
    if expected == "docs_only":
        assert data["docs_only"] is True
        assert data["run_full_l3"] is False
    elif expected == "fallback_full":
        assert data["docs_only"] is False
        assert data["run_full_l3"] is True
    else:
        assert data["docs_only"] is False
        assert data["run_full_l3"] is True


def test_classify_writes_github_output_and_summary(tmp_path: Path) -> None:
    output_file = tmp_path / "github-output.txt"
    summary_file = tmp_path / "summary.md"
    result = _run_script(
        "classify_changes.py",
        "--files-json",
        json.dumps(["docs/guide.md", "CHANGELOG.md"]),
        "--github-output",
        str(output_file),
        "--summary-file",
        str(summary_file),
    )
    assert result.returncode == 0, result.stdout + result.stderr
    data = json.loads(result.stdout)
    assert data["classification"] == "docs_only"
    output_text = output_file.read_text(encoding="utf-8")
    for expected_line in (
        "classification=docs_only",
        "docs_only=true",
        "run_full_l3=false",
        "changed_count=2",
        "reason=only documentation files changed",
    ):
        assert expected_line in output_text.splitlines()
    summary_text = summary_file.read_text(encoding="utf-8")
    assert "| classification | `docs_only` |" in summary_text
    assert "| run_full_l3 | `false` |" in summary_text


def test_classify_fail_closed_for_errors_and_stdin() -> None:
    git_error = _run_script(
        "classify_changes.py",
        "--base",
        "0000000000000000000000000000000000000000",
        "--head",
        "1111111111111111111111111111111111111111",
    )
    assert git_error.returncode == 0, git_error.stdout + git_error.stderr
    git_data = json.loads(git_error.stdout)
    assert git_data["classification"] == "fallback_full"
    assert git_data["docs_only"] is False
    assert git_data["run_full_l3"] is True

    missing = _run_script("classify_changes.py")
    assert missing.returncode == 0
    assert json.loads(missing.stdout)["classification"] == "fallback_full"

    invalid = _run_script("classify_changes.py", "--files-json", "[broken")
    assert invalid.returncode == 0
    invalid_data = json.loads(invalid.stdout)
    assert invalid_data["classification"] == "fallback_full"
    assert invalid_data["run_full_l3"] is True

    empty = _run_script("classify_changes.py", "--stdin", input_text="")
    assert empty.returncode == 0
    assert json.loads(empty.stdout)["classification"] == "fallback_full"

    from_stdin = _run_script(
        "classify_changes.py",
        "--stdin",
        input_text='["docs/a.md"]\n',
    )
    assert from_stdin.returncode == 0
    assert json.loads(from_stdin.stdout)["classification"] == "docs_only"


def _git(repo: Path, *args: str) -> str:
    completed = subprocess.run(
        ["git", "-C", str(repo), *args],
        check=True,
        capture_output=True,
        encoding="utf-8",
        text=True,
    )
    return completed.stdout.strip()


def _git_commit(repo: Path, message: str) -> str:
    subprocess.run(
        ["git", "-C", str(repo), "add", "-A"],
        check=True,
        capture_output=True,
        encoding="utf-8",
        text=True,
    )
    subprocess.run(
        [
            "git",
            "-C",
            str(repo),
            "-c",
            "user.name=PaperFlow CI",
            "-c",
            "user.email=ci@example.invalid",
            "commit",
            "-q",
            "-m",
            message,
        ],
        check=True,
        capture_output=True,
        encoding="utf-8",
        text=True,
    )
    revision = subprocess.run(
        ["git", "-C", str(repo), "rev-parse", "HEAD"],
        check=True,
        capture_output=True,
        encoding="utf-8",
        text=True,
    )
    return revision.stdout.strip()


def _init_git_repo(root: Path) -> None:
    subprocess.run(
        ["git", "init", "-q", str(root)],
        check=True,
        capture_output=True,
        encoding="utf-8",
        text=True,
    )
    subprocess.run(
        ["git", "-C", str(root), "add", "-A"],
        check=True,
        capture_output=True,
        encoding="utf-8",
        text=True,
    )


def test_classify_git_diff_mode(tmp_path: Path) -> None:
    repo = tmp_path / "git-repo"
    repo.mkdir()
    _write_text(repo / "README.md", "# Base\n")
    _write_text(repo / "src/paperflow/cli.py", "VALUE = 1\n")
    _init_git_repo(repo)
    base = _git_commit(repo, "base")
    _write_text(repo / "docs/guide.md", "# Guide\n")
    _write_text(repo / "README.md", "# Base updated\n")
    head = _git_commit(repo, "docs update")

    result = _run_script(
        "classify_changes.py",
        "--base",
        base,
        "--head",
        head,
        "--repo",
        str(repo),
    )
    assert result.returncode == 0, result.stdout + result.stderr
    data = json.loads(result.stdout)
    assert data["classification"] == "docs_only"
    assert data["changed_count"] == 2


def test_classify_git_diff_move_fixture_to_docs_is_product_full(tmp_path: Path) -> None:
    repo = tmp_path / "rename-fixture"
    repo.mkdir()
    old_rel = "tests/fixtures/e1/draft_md/draft.md"
    _write_text(repo / old_rel, "# Draft\n")
    _init_git_repo(repo)
    base = _git_commit(repo, "base")
    new_path = repo / "docs" / "archive" / "draft.md"
    new_path.parent.mkdir(parents=True, exist_ok=True)
    (repo / old_rel).rename(new_path)
    head = _git_commit(repo, "move fixture draft into docs archive")

    result = _run_script(
        "classify_changes.py",
        "--base",
        base,
        "--head",
        head,
        "--repo",
        str(repo),
    )
    assert result.returncode == 0, result.stdout + result.stderr
    data = json.loads(result.stdout)
    assert data["classification"] == "product_full"
    assert data["run_full_l3"] is True
    assert data["docs_only"] is False
    assert old_rel in data["files"]
    assert "docs/archive/draft.md" in data["files"]


def test_classify_git_diff_move_workflow_to_docs_is_workflow_full(tmp_path: Path) -> None:
    repo = tmp_path / "rename-workflow"
    repo.mkdir()
    old_rel = ".github/workflows/foo.yml"
    _write_text(repo / old_rel, "name: Foo\n")
    _init_git_repo(repo)
    base = _git_commit(repo, "base")
    new_path = repo / "docs" / "archive" / "foo.yml"
    new_path.parent.mkdir(parents=True, exist_ok=True)
    (repo / old_rel).rename(new_path)
    head = _git_commit(repo, "move workflow yaml into docs archive")

    result = _run_script(
        "classify_changes.py",
        "--base",
        base,
        "--head",
        head,
        "--repo",
        str(repo),
    )
    assert result.returncode == 0, result.stdout + result.stderr
    data = json.loads(result.stdout)
    assert data["classification"] == "workflow_full"
    assert data["run_full_l3"] is True
    assert data["docs_only"] is False
    assert old_rel in data["files"]
    assert "docs/archive/foo.yml" in data["files"]


def test_classify_git_diff_diverged_base_uses_merge_base(tmp_path: Path) -> None:
    repo = tmp_path / "diverged-base"
    repo.mkdir()
    _write_text(repo / "README.md", "# Base\n")
    _write_text(repo / "src/paperflow/cli.py", "VALUE = 1\n")
    _init_git_repo(repo)
    base_branch = _git(repo, "symbolic-ref", "--short", "HEAD")
    _git_commit(repo, "base")
    _git(repo, "checkout", "-q", "-b", "feature")
    docs_rel = "docs/中文 笔记.md"
    _write_text(repo / docs_rel, "# Notes\n")
    head = _git_commit(repo, "docs on feature branch")
    _git(repo, "checkout", "-q", base_branch)
    _write_text(repo / "src/paperflow/product.py", "VALUE = 2\n")
    new_base = _git_commit(repo, "base advances with product change")

    result = _run_script(
        "classify_changes.py",
        "--base",
        new_base,
        "--head",
        head,
        "--repo",
        str(repo),
    )
    assert result.returncode == 0, result.stdout + result.stderr
    data = json.loads(result.stdout)
    assert data["classification"] == "docs_only"
    assert data["docs_only"] is True
    assert data["run_full_l3"] is False
    assert data["files"] == [docs_rel]


def test_classify_git_diff_empty_diff_falls_back_full(tmp_path: Path) -> None:
    repo = tmp_path / "empty-diff"
    repo.mkdir()
    _write_text(repo / "README.md", "# Base\n")
    _init_git_repo(repo)
    base = _git_commit(repo, "base")

    result = _run_script(
        "classify_changes.py",
        "--base",
        base,
        "--head",
        base,
        "--repo",
        str(repo),
    )
    assert result.returncode == 0, result.stdout + result.stderr
    data = json.loads(result.stdout)
    assert data["classification"] == "fallback_full"
    assert data["docs_only"] is False
    assert data["run_full_l3"] is True


def _write_version_fixture(root: Path, version: str = "1.2.3") -> None:
    _write_text(
        root / "pyproject.toml",
        f'[project]\nname = "paperflow"\nversion = "{version}"\n',
    )
    _write_text(
        root / "src" / "paperflow" / "__init__.py",
        f'__version__ = "{version}"\n',
    )
    for rel_dir, package_name in (("web", "paperflow-web"), ("desktop", "paperflow-desktop")):
        _write_text(
            root / rel_dir / "package.json",
            json.dumps({"name": package_name, "version": version}, indent=2) + "\n",
        )
        lock = {
            "name": package_name,
            "version": version,
            "lockfileVersion": 3,
            "packages": {"": {"name": package_name, "version": version}},
        }
        _write_text(
            root / rel_dir / "package-lock.json",
            json.dumps(lock, indent=2) + "\n",
        )
    _write_text(
        root / "uv.lock",
        f'version = 1\n\n[[package]]\nname = "paperflow"\nversion = "{version}"\n',
    )


def test_check_versions_real_repo_passes() -> None:
    result = _run_script("check_versions.py")
    assert result.returncode == 0, result.stdout + result.stderr


def test_check_versions_detects_mismatch(tmp_path: Path) -> None:
    _write_version_fixture(tmp_path)
    ok = _run_script("check_versions.py", cwd=tmp_path)
    assert ok.returncode == 0, ok.stdout + ok.stderr
    ok_root = _run_script("check_versions.py", "--root", str(tmp_path))
    assert ok_root.returncode == 0, ok_root.stdout + ok_root.stderr

    lock_path = tmp_path / "desktop" / "package-lock.json"
    lock = json.loads(lock_path.read_text(encoding="utf-8"))
    lock["packages"][""]["version"] = "1.2.4"
    _write_text(lock_path, json.dumps(lock, indent=2) + "\n")

    bad = _run_script("check_versions.py", cwd=tmp_path)
    assert bad.returncode != 0
    assert "1.2.4" in bad.stdout


def _write_governance_fixture(root: Path) -> None:
    _write_text(root / "README.md", "# Test\n\nSee [CONTRIBUTING](CONTRIBUTING.md).\n")
    _write_text(root / "AGENTS.md", "# Agents\n")
    _write_text(
        root / "CONTRIBUTING.md",
        "# Contributing\n\nSee [roadmap](docs/specs/07_paperflow_product_roadmap.md).\n",
    )
    for rel in (
        "docs/specs/07_paperflow_product_roadmap.md",
        "docs/specs/05_paperflow_v2_redesign.md",
        "docs/specs/v2_api_contract.md",
    ):
        _write_text(root / rel, "# Spec\n\nSee [AGENTS](../../AGENTS.md).\n")
    _write_text(
        root / "uv.lock",
        'version = 1\n\n[[package]]\nname = "paperflow"\nversion = "0.3.2"\n',
    )
    for rel in ("web", "desktop"):
        _write_text(
            root / rel / "package-lock.json",
            '{"name": "x", "version": "0.3.2", "packages": {}}\n',
        )
    _write_text(
        root / "src/paperflow/api/errors.py",
        "_CONTENT_SECURITY_POLICY = (\n"
        "    \"default-src 'none'; script-src 'self'; style-src 'self'; \"\n"
        "    \"img-src 'self' data:; font-src 'self'; connect-src 'self'; \"\n"
        "    \"base-uri 'none'; frame-ancestors 'none'; form-action 'self'\"\n"
        ")\n",
    )
    _write_text(root / "web/index.html", "<!doctype html><html><body></body></html>\n")
    _write_text(root / "web/src/app.tsx", "export const App = () => <div>PaperFlow</div>;\n")
    _write_text(root / ".github/workflows/ci.yml", CLEAN_WORKFLOW)
    _write_text(
        root / ".github/ISSUE_TEMPLATE/bug_report.yml",
        "name: Bug\ndescription: Test template\nbody:\n"
        "  - type: textarea\n    attributes:\n      label: Details\n",
    )


def _make_governance_repo(tmp_path: Path) -> Path:
    root = tmp_path / "repo"
    root.mkdir()
    _write_governance_fixture(root)
    _init_git_repo(root)
    return root


def test_check_docs_and_repo_real_repo_passes() -> None:
    result = _run_script("check_docs_and_repo.py")
    assert result.returncode == 0, result.stdout + result.stderr


def test_check_docs_and_repo_rejects_unsafe_workflows(tmp_path: Path) -> None:
    root = _make_governance_repo(tmp_path)
    baseline = _run_script("check_docs_and_repo.py", "--root", str(root))
    assert baseline.returncode == 0, baseline.stdout + baseline.stderr
    workflow = root / ".github" / "workflows" / "ci.yml"

    _write_text(
        workflow,
        CLEAN_WORKFLOW.replace("on: pull_request", "on: pull_request_target"),
    )
    target_result = _run_script("check_docs_and_repo.py", "--root", str(root))
    assert target_result.returncode != 0
    assert "pull_request_target" in target_result.stdout

    _write_text(
        workflow,
        CLEAN_WORKFLOW.replace(
            "actions/checkout@3d3c42e5aac5ba805825da76410c181273ba90b1",
            "actions/checkout@v7",
        ),
    )
    unpinned_result = _run_script("check_docs_and_repo.py", "--root", str(root))
    assert unpinned_result.returncode != 0
    assert "40-character" in unpinned_result.stdout

    coe_workflow = CLEAN_WORKFLOW.replace(
        "      - uses: actions/checkout@3d3c42e5aac5ba805825da76410c181273ba90b1\n",
        "      - uses: actions/checkout@3d3c42e5aac5ba805825da76410c181273ba90b1\n"
        "        continue-on-error: true\n",
    )
    _write_text(workflow, coe_workflow)
    coe_result = _run_script("check_docs_and_repo.py", "--root", str(root))
    assert coe_result.returncode != 0
    assert "continue-on-error" in coe_result.stdout

    _write_text(
        workflow,
        CLEAN_WORKFLOW.replace("permissions:\n  contents: read\n", ""),
    )
    permissions_result = _run_script("check_docs_and_repo.py", "--root", str(root))
    assert permissions_result.returncode != 0
    assert "permissions" in permissions_result.stdout

    _write_text(workflow, CLEAN_WORKFLOW.replace("    timeout-minutes: 5\n", ""))
    timeout_result = _run_script("check_docs_and_repo.py", "--root", str(root))
    assert timeout_result.returncode != 0
    assert "timeout-minutes" in timeout_result.stdout


def test_check_docs_and_repo_rejects_unsafe_permissions(tmp_path: Path) -> None:
    root = _make_governance_repo(tmp_path)
    workflow = root / ".github" / "workflows" / "ci.yml"

    def run_with(content: str) -> subprocess.CompletedProcess[str]:
        _write_text(workflow, content)
        return _run_script("check_docs_and_repo.py", "--root", str(root))

    top_write_all = run_with(
        CLEAN_WORKFLOW.replace(
            "permissions:\n  contents: read\n",
            "permissions: write-all\n",
        )
    )
    assert top_write_all.returncode != 0
    assert "permissions" in top_write_all.stdout
    assert "write-all" in top_write_all.stdout

    top_read_all = run_with(
        CLEAN_WORKFLOW.replace(
            "permissions:\n  contents: read\n",
            "permissions: read-all\n",
        )
    )
    assert top_read_all.returncode != 0
    assert "permissions" in top_read_all.stdout
    assert "read-all" in top_read_all.stdout

    top_write = run_with(
        CLEAN_WORKFLOW.replace(
            "permissions:\n  contents: read\n",
            "permissions:\n  contents: write\n",
        )
    )
    assert top_write.returncode != 0
    assert "top-level permissions" in top_write.stdout
    assert "contents" in top_write.stdout

    job_write = run_with(
        CLEAN_WORKFLOW.replace(
            "  test:\n    runs-on: ubuntu-latest\n",
            "  test:\n    permissions:\n      contents: write\n    runs-on: ubuntu-latest\n",
        )
    )
    assert job_write.returncode != 0
    assert "job 'test' permissions" in job_write.stdout
    assert "contents" in job_write.stdout

    job_read_ok = run_with(
        CLEAN_WORKFLOW.replace(
            "  test:\n    runs-on: ubuntu-latest\n",
            "  test:\n    permissions:\n      pull-requests: read\n"
            "    runs-on: ubuntu-latest\n",
        )
    )
    assert job_read_ok.returncode == 0, job_read_ok.stdout + job_read_ok.stderr


def test_check_docs_and_repo_rejects_release_workflow_write_permissions(
    tmp_path: Path,
) -> None:
    root = _make_governance_repo(tmp_path)
    workflow = root / ".github" / "workflows" / "release.yml"
    clean_release = VALID_READONLY_RELEASE_WORKFLOW

    def run_with(content: str) -> subprocess.CompletedProcess[str]:
        _write_text(workflow, content)
        return _run_script("check_docs_and_repo.py", "--root", str(root))

    top_write = run_with(
        clean_release.replace(
            "permissions:\n  contents: read\n  actions: read\n",
            "permissions:\n  contents: write\n  actions: read\n",
        )
    )
    assert top_write.returncode != 0
    assert "top-level permissions" in top_write.stdout
    assert "contents" in top_write.stdout

    job_write = run_with(
        clean_release.replace(
            "  test:\n    runs-on: ubuntu-latest\n",
            "  test:\n    permissions:\n      issues: write\n    runs-on: ubuntu-latest\n",
        )
    )
    assert job_write.returncode != 0
    assert "job 'test' permissions" in job_write.stdout
    assert "issues" in job_write.stdout

    write_all = run_with(
        clean_release.replace(
            "permissions:\n  contents: read\n  actions: read\n",
            "permissions: write-all\n",
        )
    )
    assert write_all.returncode != 0
    assert "permissions" in write_all.stdout
    assert "write-all" in write_all.stdout

    read_none_ok = run_with(
        clean_release.replace(
            "  contents: read\n  actions: read\n",
            "  contents: none\n  actions: read\n",
        ).replace(
            "  test:\n    runs-on: ubuntu-latest\n",
            "  test:\n    permissions:\n      issues: read\n    runs-on: ubuntu-latest\n",
        )
    )
    assert read_none_ok.returncode == 0, read_none_ok.stdout + read_none_ok.stderr


def test_check_docs_and_repo_release_workflow_protected_write_policy(
    tmp_path: Path,
) -> None:
    root = _make_governance_repo(tmp_path)
    workflow = root / ".github" / "workflows" / "release.yml"

    def run_with(content: str) -> subprocess.CompletedProcess[str]:
        _write_text(workflow, content)
        return _run_script("check_docs_and_repo.py", "--root", str(root))

    valid = run_with(VALID_RELEASE_WORKFLOW)
    assert valid.returncode == 0, valid.stdout + valid.stderr

    pull_request_trigger = run_with(
        VALID_RELEASE_WORKFLOW.replace(
            "on:\n  workflow_dispatch:\n",
            "on:\n  pull_request:\n  workflow_dispatch:\n",
        )
    )
    assert pull_request_trigger.returncode != 0
    assert "workflow_dispatch" in pull_request_trigger.stdout
    assert "protected release policy" in pull_request_trigger.stdout

    push_trigger = run_with(
        VALID_RELEASE_WORKFLOW.replace(
            "on:\n  workflow_dispatch:\n",
            "on:\n  push:\n  workflow_dispatch:\n",
        )
    )
    assert push_trigger.returncode != 0
    assert "protected release policy" in push_trigger.stdout

    missing_environment = run_with(
        VALID_RELEASE_WORKFLOW.replace("    environment: release\n", "")
    )
    assert missing_environment.returncode != 0
    assert "environment" in missing_environment.stdout

    environment_mapping_ok = run_with(
        VALID_RELEASE_WORKFLOW.replace(
            "    environment: release\n",
            "    environment:\n      name: release\n",
        )
    )
    assert environment_mapping_ok.returncode == 0, (
        environment_mapping_ok.stdout + environment_mapping_ok.stderr
    )

    missing_guard = run_with(
        VALID_RELEASE_WORKFLOW.replace(
            "    if: ${{ inputs.dry_run == false && inputs.confirm_publish == "
            "'PUBLISH_RELEASE' && github.ref == 'refs/heads/main' }}\n",
            "",
        )
    )
    assert missing_guard.returncode != 0
    assert "inputs.dry_run == false" in missing_guard.stdout

    partial_guard = run_with(
        VALID_RELEASE_WORKFLOW.replace(
            "    if: ${{ inputs.dry_run == false && inputs.confirm_publish == "
            "'PUBLISH_RELEASE' && github.ref == 'refs/heads/main' }}",
            "    if: ${{ inputs.dry_run == false }}",
        )
    )
    assert partial_guard.returncode != 0
    assert "PUBLISH_RELEASE" in partial_guard.stdout

    top_write = run_with(
        VALID_RELEASE_WORKFLOW.replace(
            "  contents: read\n  actions: read\njobs:",
            "  contents: write\n  actions: read\njobs:",
        )
    )
    assert top_write.returncode != 0
    assert "top-level permissions" in top_write.stdout

    job_issues_write = run_with(
        VALID_RELEASE_WORKFLOW.replace(
            "      contents: write\n      actions: read\n",
            "      contents: write\n      actions: read\n      issues: write\n",
        )
    )
    assert job_issues_write.returncode != 0
    assert "issues" in job_issues_write.stdout

    verify_job_write = run_with(
        VALID_RELEASE_WORKFLOW.replace(
            "  verify-candidate:\n    runs-on: ubuntu-latest\n",
            "  verify-candidate:\n    permissions:\n      contents: write\n"
            "    runs-on: ubuntu-latest\n",
        )
    )
    assert verify_job_write.returncode != 0
    assert "verify-candidate" in verify_job_write.stdout

    write_all = run_with(
        VALID_RELEASE_WORKFLOW.replace(
            "permissions:\n  contents: read\n  actions: read\n",
            "permissions: write-all\n",
        )
    )
    assert write_all.returncode != 0
    assert "write-all" in write_all.stdout

    read_all = run_with(
        VALID_RELEASE_WORKFLOW.replace(
            "permissions:\n  contents: read\n  actions: read\n",
            "permissions: read-all\n",
        )
    )
    assert read_all.returncode != 0
    assert "read-all" in read_all.stdout


def test_check_docs_and_repo_release_workflow_strict_policy_regressions(
    tmp_path: Path,
) -> None:
    root = _make_governance_repo(tmp_path)
    workflow = root / ".github" / "workflows" / "release.yml"

    def run_with(content: str) -> subprocess.CompletedProcess[str]:
        _write_text(workflow, content)
        return _run_script("check_docs_and_repo.py", "--root", str(root))

    valid = run_with(VALID_RELEASE_WORKFLOW)
    assert valid.returncode == 0, valid.stdout + valid.stderr

    missing_ref = run_with(
        VALID_RELEASE_WORKFLOW.replace(
            " && github.ref == 'refs/heads/main' }}",
            " }}",
        )
    )
    assert missing_ref.returncode != 0
    assert "github.ref == 'refs/heads/main'" in missing_ref.stdout

    double_quoted_confirm = run_with(
        VALID_RELEASE_WORKFLOW.replace(
            "inputs.confirm_publish == 'PUBLISH_RELEASE'",
            'inputs.confirm_publish == "PUBLISH_RELEASE"',
        )
    )
    assert double_quoted_confirm.returncode != 0
    assert "double" in double_quoted_confirm.stdout.lower()

    double_quoted_ref = run_with(
        VALID_RELEASE_WORKFLOW.replace(
            "github.ref == 'refs/heads/main'",
            'github.ref == "refs/heads/main"',
        )
    )
    assert double_quoted_ref.returncode != 0
    assert "double" in double_quoted_ref.stdout.lower()

    real_release_text = (ROOT / ".github" / "workflows" / "release.yml").read_text(
        encoding="utf-8"
    )
    real_release = run_with(real_release_text)
    assert real_release.returncode == 0, real_release.stdout + real_release.stderr

    or_guard = run_with(
        VALID_RELEASE_WORKFLOW.replace(
            "inputs.dry_run == false && inputs.confirm_publish == 'PUBLISH_RELEASE'",
            "inputs.dry_run == false || inputs.confirm_publish == 'PUBLISH_RELEASE'",
        )
    )
    assert or_guard.returncode != 0
    assert "protected release policy" in or_guard.stdout

    negated_guard = run_with(
        VALID_RELEASE_WORKFLOW.replace(
            "inputs.dry_run == false && inputs.confirm_publish == 'PUBLISH_RELEASE'",
            "!(inputs.dry_run == false) && "
            "inputs.confirm_publish == 'PUBLISH_RELEASE'",
        )
    )
    assert negated_guard.returncode != 0
    assert "protected release policy" in negated_guard.stdout

    unknown_atom = run_with(
        VALID_RELEASE_WORKFLOW.replace(
            "github.ref == 'refs/heads/main' }}",
            "github.ref == 'refs/heads/main' && inputs.extra == true }}",
        )
    )
    assert unknown_atom.returncode != 0
    assert "unknown" in unknown_atom.stdout

    renamed_write_job = run_with(
        VALID_RELEASE_WORKFLOW.replace("  publish-release:\n", "  other-job:\n")
    )
    assert renamed_write_job.returncode != 0
    assert "publish-release" in renamed_write_job.stdout

    missing_needs = run_with(
        VALID_RELEASE_WORKFLOW.replace("    needs: verify-candidate\n", "")
    )
    assert missing_needs.returncode != 0
    assert "needs" in missing_needs.stdout

    dry_run_default_false = run_with(
        VALID_RELEASE_WORKFLOW.replace(
            "        type: boolean\n        default: true\n",
            "        type: boolean\n        default: false\n",
        )
    )
    assert dry_run_default_false.returncode != 0
    assert "dry_run" in dry_run_default_false.stdout

    dry_run_type_string = run_with(
        VALID_RELEASE_WORKFLOW.replace(
            "        type: boolean\n        default: true\n",
            "        type: string\n        default: true\n",
        )
    )
    assert dry_run_type_string.returncode != 0
    assert "dry_run" in dry_run_type_string.stdout

    confirm_default = run_with(
        VALID_RELEASE_WORKFLOW.replace(
            '        default: ""\n',
            "        default: PUBLISH_RELEASE\n",
        )
    )
    assert confirm_default.returncode != 0
    assert "confirm_publish" in confirm_default.stdout

    extra_write = run_with(
        VALID_RELEASE_WORKFLOW.replace(
            "      contents: write\n      actions: read\n",
            "      contents: write\n      actions: read\n      issues: write\n",
        )
    )
    assert extra_write.returncode != 0
    assert "issues" in extra_write.stdout

    missing_environment = run_with(
        VALID_RELEASE_WORKFLOW.replace("    environment: release\n", "")
    )
    assert missing_environment.returncode != 0
    assert "environment" in missing_environment.stdout

    push_trigger = run_with(
        VALID_RELEASE_WORKFLOW.replace(
            "on:\n  workflow_dispatch:\n",
            "on:\n  push:\n  workflow_dispatch:\n",
        )
    )
    assert push_trigger.returncode != 0
    assert "protected release policy" in push_trigger.stdout


def test_check_docs_and_repo_git_diff_check_exit_code_two(tmp_path: Path) -> None:
    root = tmp_path / "repo"
    root.mkdir()
    _write_governance_fixture(root)
    _init_git_repo(root)
    base = _git_commit(root, "base")
    conflict_file = root / "docs" / "conflict.md"
    _write_text(conflict_file, "<<<<<<< HEAD\nours\n=======\ntheirs\n>>>>>>> branch\n")
    head = _git_commit(root, "add conflict marker")
    # Keep the working tree clean so only git diff --check sees the committed marker.
    _write_text(conflict_file, "clean working copy\n")

    result = _run_script(
        "check_docs_and_repo.py",
        "--root",
        str(root),
        "--base",
        base,
        "--head",
        head,
    )
    assert result.returncode != 0
    assert "git diff --check" in result.stdout
    assert "exit code 2" in result.stdout
    assert "leftover conflict marker" in result.stdout


def test_check_docs_and_repo_git_diff_check_nonzero_exit_fails(tmp_path: Path) -> None:
    root = _make_governance_repo(tmp_path)
    result = _run_script(
        "check_docs_and_repo.py",
        "--root",
        str(root),
        "--base",
        "0000000000000000000000000000000000000000",
        "--head",
        "1111111111111111111111111111111111111111",
    )
    assert result.returncode != 0
    assert "git diff --check" in result.stdout
    assert "exit code 128" in result.stdout


def test_check_docs_and_repo_rejects_tracked_sqlite(tmp_path: Path) -> None:
    root = _make_governance_repo(tmp_path)
    (root / "private.sqlite").write_bytes(b"")
    subprocess.run(
        ["git", "-C", str(root), "add", "-A"],
        check=True,
        capture_output=True,
        encoding="utf-8",
        text=True,
    )
    result = _run_script("check_docs_and_repo.py", "--root", str(root))
    assert result.returncode != 0
    assert "private.sqlite" in result.stdout


def _write_pytest_xml(
    path: Path,
    *,
    tests: int,
    failures: int = 0,
    errors: int = 0,
    skipped: int = 0,
) -> None:
    _write_text(
        path,
        '<?xml version="1.0" encoding="utf-8"?>\n'
        "<testsuites><testsuite name=\"pytest\" "
        f'tests="{tests}" failures="{failures}" errors="{errors}" skipped="{skipped}">'
        "</testsuite></testsuites>\n",
    )


@pytest.mark.parametrize(
    ("attributes", "expected_ok"),
    [
        ({"tests": 3, "failures": 0, "errors": 0, "skipped": 0}, True),
        ({"tests": 0}, False),
        ({"tests": 2, "skipped": 2}, False),
        ({"tests": 2, "failures": 1}, False),
        ({"tests": 2, "errors": 1}, False),
    ],
)
def test_check_junit_pytest_modes(
    tmp_path: Path,
    attributes: dict[str, int],
    expected_ok: bool,
) -> None:
    junit = tmp_path / "junit.xml"
    _write_pytest_xml(junit, **attributes)
    result = _run_script("check_junit_nonzero.py", "--pytest", str(junit))
    assert (result.returncode == 0) is expected_ok


def _write_vitest_json(
    path: Path,
    *,
    total: int = 2,
    passed: int = 2,
    failed: int = 0,
    pending: int = 0,
    success: bool = True,
) -> None:
    _write_text(
        path,
        json.dumps(
            {
                "numTotalTests": total,
                "numPassedTests": passed,
                "numFailedTests": failed,
                "numPendingTests": pending,
                "success": success,
            },
            indent=2,
        )
        + "\n",
    )


@pytest.mark.parametrize(
    ("payload", "expected_ok"),
    [
        ({"total": 2, "passed": 2, "failed": 0, "pending": 0, "success": True}, True),
        ({"total": 0, "passed": 0, "failed": 0, "pending": 0, "success": True}, False),
        ({"total": 2, "passed": 1, "failed": 1, "pending": 0, "success": False}, False),
    ],
)
def test_check_junit_vitest_modes(
    tmp_path: Path,
    payload: dict[str, Any],
    expected_ok: bool,
) -> None:
    vitest = tmp_path / "vitest.json"
    _write_vitest_json(vitest, **payload)
    result = _run_script("check_junit_nonzero.py", "--vitest", str(vitest))
    assert (result.returncode == 0) is expected_ok


def _write_node_tap(
    path: Path,
    *,
    tests: int = 2,
    passed: int = 2,
    failed: int = 0,
    cancelled: int = 0,
    skipped: int = 0,
) -> None:
    _write_text(
        path,
        "TAP version 13\n"
        "ok 1 - example\n"
        f"# tests {tests}\n"
        f"# pass {passed}\n"
        f"# fail {failed}\n"
        f"# cancelled {cancelled}\n"
        f"# skipped {skipped}\n",
    )


@pytest.mark.parametrize(
    ("payload", "expected_ok"),
    [
        ({"tests": 2, "passed": 2}, True),
        ({"tests": 0, "passed": 0}, False),
        ({"tests": 2, "passed": 1, "failed": 1}, False),
        ({"tests": 2, "passed": 1, "cancelled": 1}, False),
    ],
)
def test_check_junit_node_tap_modes(
    tmp_path: Path,
    payload: dict[str, int],
    expected_ok: bool,
) -> None:
    tap = tmp_path / "node-tap.txt"
    _write_node_tap(tap, **payload)
    result = _run_script("check_junit_nonzero.py", "--node-tap", str(tap))
    assert (result.returncode == 0) is expected_ok


def test_check_junit_nonzero_summary_and_combined_modes(tmp_path: Path) -> None:
    junit = tmp_path / "junit.xml"
    vitest = tmp_path / "vitest.json"
    tap = tmp_path / "node-tap.txt"
    summary = tmp_path / "summary.md"
    _write_pytest_xml(junit, tests=2)
    _write_vitest_json(vitest)
    _write_node_tap(tap)
    result = _run_script(
        "check_junit_nonzero.py",
        "--pytest",
        str(junit),
        "--vitest",
        str(vitest),
        "--node-tap",
        str(tap),
        "--summary-file",
        str(summary),
    )
    assert result.returncode == 0, result.stdout + result.stderr
    summary_text = summary.read_text(encoding="utf-8")
    assert "| 模式 | 指标 | 结果 | 说明 |" in summary_text
    assert "| pytest |" in summary_text
    assert "| vitest |" in summary_text
    assert "| node-tap |" in summary_text


RELEASE_WORKFLOW_PATH = ROOT / ".github" / "workflows" / "release.yml"
WINDOWS_BUILD_WORKFLOW_PATH = ROOT / ".github" / "workflows" / "windows-build.yml"


def _release_workflow_data() -> dict[str, Any]:
    data = yaml.safe_load(RELEASE_WORKFLOW_PATH.read_text(encoding="utf-8"))
    assert isinstance(data, dict)
    return data


def _find_release_step(job_id: str, step_name: str) -> dict[str, Any]:
    data = _release_workflow_data()
    jobs = data.get("jobs")
    assert isinstance(jobs, dict)
    job = jobs.get(job_id)
    assert isinstance(job, dict)
    steps = job.get("steps")
    assert isinstance(steps, list)
    for step in steps:
        if isinstance(step, dict) and step.get("name") == step_name:
            return step
    raise AssertionError(f"step {step_name!r} not found in job {job_id!r}")


def _find_bash() -> str | None:
    candidates: list[str | None] = [shutil.which("bash")]
    if os.name == "nt":
        candidates.extend(
            [
                r"C:\Program Files\Git\bin\bash.exe",
                r"C:\Program Files\Git\usr\bin\bash.exe",
            ]
        )
    for candidate in candidates:
        if candidate and Path(candidate).is_file():
            return candidate
    return None


def _run_workflow_bash_step(
    job_id: str,
    step_name: str,
    env_values: dict[str, str],
) -> subprocess.CompletedProcess[str]:
    bash = _find_bash()
    if bash is None:
        pytest.skip("bash is required to execute workflow validation steps")
    step = _find_release_step(job_id, step_name)
    script = step.get("run")
    assert isinstance(script, str)
    env = os.environ.copy()
    env.update(env_values)
    return subprocess.run(
        [bash, "-s"],
        input=script,
        capture_output=True,
        check=False,
        encoding="utf-8",
        errors="replace",
        shell=False,
        env=env,
        timeout=60,
    )


def _dispatch_validation_env(**overrides: str) -> dict[str, str]:
    env = {
        "BUILD_RUN_ID": "123456789",
        "EXPECTED_SHA": "0" * 40,
        "EXPECTED_INSTALLER_SHA256": "1" * 64,
        "TAG_NAME": "v0.3.2",
        "PRERELEASE": "false",
        "MAKE_LATEST": "false",
        "DRY_RUN": "true",
        "CONFIRM_PUBLISH": "",
    }
    env.update(overrides)
    return env


@pytest.mark.parametrize(
    ("job_id", "step_name"),
    [
        ("verify-candidate", "Validate dispatch inputs"),
        ("publish-release", "Validate publish authorization"),
    ],
)
def test_release_workflow_real_publish_requires_confirmation(
    job_id: str,
    step_name: str,
) -> None:
    step = _find_release_step(job_id, step_name)
    env_spec = step.get("env")
    assert isinstance(env_spec, dict)
    assert env_spec.get("DRY_RUN") == "${{ inputs.dry_run }}"
    assert env_spec.get("CONFIRM_PUBLISH") == "${{ inputs.confirm_publish }}"
    base = _dispatch_validation_env(
        DRY_RUN="false",
        CONFIRM_PUBLISH="PUBLISH_RELEASE",
    )
    for bad_confirm in ("", "publish_release", "PUBLISH_RELEASE "):
        rejected = _run_workflow_bash_step(
            job_id,
            step_name,
            {**base, "CONFIRM_PUBLISH": bad_confirm},
        )
        assert rejected.returncode != 0, rejected.stdout + rejected.stderr
    accepted = _run_workflow_bash_step(job_id, step_name, base)
    assert accepted.returncode == 0, accepted.stdout + accepted.stderr
    drill = _run_workflow_bash_step(
        job_id,
        step_name,
        _dispatch_validation_env(DRY_RUN="true", CONFIRM_PUBLISH=""),
    )
    if job_id == "verify-candidate":
        assert drill.returncode == 0, drill.stdout + drill.stderr
    else:
        assert drill.returncode != 0


@pytest.mark.parametrize(
    ("tag_name", "prerelease", "make_latest", "expected_ok"),
    [
        ("dryrun-p03-verify", "false", "false", True),
        ("dryrun-p03-verify", "false", "true", True),
        ("0.3.2-rc.1", "false", "false", False),
        ("0.3.2-rc.1", "false", "true", False),
        ("0.3.2-rc.1", "true", "true", False),
        ("0.3.2-rc.1", "true", "false", True),
        ("v0.3.2-rc.1", "false", "false", False),
        ("v0.3.2-rc.1", "false", "true", False),
        ("v0.3.2-rc.1", "true", "true", False),
        ("v0.3.2-rc.1", "true", "false", True),
    ],
)
@pytest.mark.parametrize(
    ("job_id", "step_name"),
    [
        ("verify-candidate", "Validate dispatch inputs"),
        ("publish-release", "Validate publish authorization"),
    ],
)
def test_release_workflow_prerelease_tag_input_validation(
    job_id: str,
    step_name: str,
    tag_name: str,
    prerelease: str,
    make_latest: str,
    expected_ok: bool,
) -> None:
    base = _dispatch_validation_env()
    if job_id == "publish-release":
        base.update({"DRY_RUN": "false", "CONFIRM_PUBLISH": "PUBLISH_RELEASE"})
    result = _run_workflow_bash_step(
        job_id,
        step_name,
        {
            **base,
            "TAG_NAME": tag_name,
            "PRERELEASE": prerelease,
            "MAKE_LATEST": make_latest,
        },
    )
    if expected_ok:
        assert result.returncode == 0, result.stdout + result.stderr
    else:
        assert result.returncode != 0, result.stdout + result.stderr


def _run_bundle_python_tag_validation(
    tmp_path: Path,
    *,
    tag_name: str,
    prerelease: bool,
    make_latest: bool,
) -> subprocess.CompletedProcess[str]:
    return _run_script(
        "verify_release_bundle.py",
        "--bundle-dir",
        str(tmp_path / "candidate-bundle"),
        "--expected-sha",
        "0" * 40,
        "--expected-installer-sha256",
        "1" * 64,
        "--tag",
        tag_name,
        "--prerelease",
        "true" if prerelease else "false",
        "--make-latest",
        "true" if make_latest else "false",
        "--dry-run",
        "--expected-run-id",
        "123456789",
        "--expected-repository",
        "example/paperflow",
    )


@pytest.mark.parametrize(
    ("tag_name", "prerelease", "make_latest", "expected_tag_error"),
    [
        ("dryrun-p03-verify", False, False, None),
        ("dryrun-p03-verify", False, True, None),
        ("0.3.2-rc.1", False, False, "E_TAG_PRERELEASE_MISMATCH"),
        ("0.3.2-rc.1", False, True, "E_TAG_PRERELEASE_MISMATCH"),
        ("0.3.2-rc.1", True, True, "E_TAG_PRERELEASE_LATEST_CONFLICT"),
        ("0.3.2-rc.1", True, False, None),
        ("v0.3.2-rc.1", False, False, "E_TAG_PRERELEASE_MISMATCH"),
        ("v0.3.2-rc.1", False, True, "E_TAG_PRERELEASE_MISMATCH"),
        ("v0.3.2-rc.1", True, True, "E_TAG_PRERELEASE_LATEST_CONFLICT"),
        ("v0.3.2-rc.1", True, False, None),
    ],
)
def test_verify_release_bundle_python_prerelease_tag_validation(
    tmp_path: Path,
    tag_name: str,
    prerelease: bool,
    make_latest: bool,
    expected_tag_error: str | None,
) -> None:
    result = _run_bundle_python_tag_validation(
        tmp_path,
        tag_name=tag_name,
        prerelease=prerelease,
        make_latest=make_latest,
    )
    if expected_tag_error is None:
        # Tag/prerelease validation passes; fail-closed verification then stops
        # at the next missing-evidence stage without reporting a tag error.
        assert "E_TAG_" not in result.stdout, result.stdout
        assert "E_RUN_META_MISSING" in result.stdout, result.stdout
    else:
        assert result.returncode != 0
        assert expected_tag_error in result.stdout, result.stdout


def test_release_workflow_generates_notes_before_tag_creation() -> None:
    data = _release_workflow_data()
    jobs = data.get("jobs")
    assert isinstance(jobs, dict)
    publish = jobs.get("publish-release")
    assert isinstance(publish, dict)
    steps = publish.get("steps")
    assert isinstance(steps, list)
    notes_index: int | None = None
    tag_index: int | None = None
    for index, step in enumerate(steps):
        if not isinstance(step, dict):
            continue
        run = step.get("run")
        if (
            isinstance(run, str)
            and "release-notes.md" in run
            and "write_text" in run
        ):
            notes_index = index
        if step.get("name") == "Create annotated release tag":
            tag_index = index
    assert notes_index is not None
    assert tag_index is not None
    assert notes_index < tag_index
    draft_step = _find_release_step(
        "publish-release",
        "Create draft release and upload verified assets",
    )
    draft_run = draft_step.get("run")
    assert isinstance(draft_run, str)
    assert "--notes-file release-notes.md" in draft_run
    assert "write_text" not in draft_run


def test_windows_build_workflow_hardening() -> None:
    text = WINDOWS_BUILD_WORKFLOW_PATH.read_text(encoding="utf-8")
    assert "Upload build log on failure" not in text
    assert "windows-build-log-" not in text
    assert "--build-log" not in text
    assert "windows-build.log" not in text
    assert '$env:WORKFLOW_REF -cne "refs/heads/main"' in text
    assert '"$env:REQUIRE_MAIN_CI" -cne "true"' in text
    assert "default: true" in text
    assert "isolated governance drills" in text
    assert "release still verifies Main CI" in text
