"""Reproduce W9 over HTTP with actual Git, Pandoc, TeX and Papilot on Windows."""

from __future__ import annotations

import argparse
import hashlib
import json
import shutil
import socket
import subprocess
import tempfile
import time
from pathlib import Path
from urllib.error import URLError
from urllib.request import ProxyHandler, Request, build_opener

FIXTURE = Path(__file__).resolve().parent
OPENER = build_opener(ProxyHandler({}))
TOOLS = {name: shutil.which(name) for name in ("pf", "git", "latexmk", "pdflatex", "node")}


def command(name: str, *args: str, cwd: Path) -> str:
    binary = TOOLS[name]
    assert binary, name
    return subprocess.check_output(
        [binary, *args], cwd=cwd, encoding="utf-8", errors="replace", stderr=subprocess.STDOUT,
        timeout=60,
    ).strip()


def fetch(port: int, path: str, body: dict | None = None) -> bytes:
    request = Request(
        f"http://127.0.0.1:{port}{path}",
        data=json.dumps(body).encode("utf-8") if body is not None else None,
        headers={"Content-Type": "application/json"} if body is not None else {},
    )
    with OPENER.open(request, timeout=5) as response:
        return response.read()


def scenario(folder: Path, case: str, papilot: Path) -> dict:
    root = folder / case
    shutil.copytree(FIXTURE / "workspace", root)
    command("pf", "init", "--workspace", str(root), cwd=root)
    template = root / "templates" / "elsarticle.tex"
    template.parent.mkdir()
    shutil.copyfile(FIXTURE / "elsarticle-pandoc.tex", template)
    draft = root / "draft_md" / "draft.md"
    branch = f"submission/w9-{case}"
    destination = root / "submissions" / branch.replace("/", "-")
    if case == "unresolved":
        with draft.open("ab") as stream:
            stream.write(b"\nFigure \\ref{fig:independent_missing} is intentionally unresolved.\n")
    command("git", "init", "-b", "main", cwd=root)
    exclude = root / ".git" / "info" / "exclude"
    with exclude.open("a", encoding="utf-8") as stream:
        stream.write("\n.paperflow/\n")
    command("git", "add", ".", cwd=root)
    command(
        "git", "-c", "user.name=W9", "-c", "user.email=w9@localhost", "-c",
        "commit.gpgsign=false", "commit", "-m", "W9 baseline", cwd=root,
    )
    original_head = command("git", "rev-parse", "HEAD", cwd=root)
    case_errors = {
        "dirty": "ERR_MIGRATION_DIRTY",
        "existing": "ERR_MIGRATION_OUTPUT_EXISTS",
        "missing": "ERR_MIGRATION_TEMPLATE",
    }
    if case == "dirty":
        with draft.open("ab") as stream:
            stream.write(b"\nTracked edit.\n")
    if case == "existing":
        destination.mkdir(parents=True)
        (destination / "sentinel.txt").write_bytes(b"keep")
    before = draft.read_bytes()
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    pf = TOOLS["pf"]
    assert pf
    with (folder / f"{case}-server.log").open("wb") as log, subprocess.Popen(
        [pf, "web", "serve", "--workspace", str(root), "--port", str(port),
         "--offline", "--papilot-source", str(papilot)],
        cwd=root, stdout=log, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL,
    ) as server:
        try:
            for _ in range(100):
                try:
                    fetch(port, "/api/health")
                    break
                except URLError:
                    assert server.poll() is None
                    time.sleep(0.1)
            assert b"/assets/" in fetch(port, "/submission"), "Build the production SPA first."
            options = json.loads(fetch(port, "/api/migrations/options"))
            assert options["templates"] == [template.name] and options["papilot_source_bound"]
            job = json.loads(fetch(port, "/api/migrations", {
                "branch": branch, "template": "missing.tex" if case == "missing" else template.name,
            }))["job"]
            reads = []
            deadline = time.monotonic() + 180
            while job["status"] in {"queued", "running"}:
                assert time.monotonic() < deadline, job
                job = json.loads(fetch(port, f"/api/jobs/{job['job_id']}"))["job"]
                if job["status"] == "running" and not reads:
                    started = time.monotonic()
                    fetch(port, "/")
                    fetch(port, "/library")
                    assert json.loads(fetch(port, "/api/workspace"))["ok"]
                    still_running = json.loads(fetch(port, f"/api/jobs/{job['job_id']}"))["job"]
                    if still_running["status"] == "running":
                        reads.append(round(time.monotonic() - started, 3))
                time.sleep(0.05)
            history = json.loads(fetch(port, "/api/migrations"))["migrations"]
            result = {
                "job": job, "read_only_requests_seconds_while_running": reads,
                "draft_sha256_before": hashlib.sha256(before).hexdigest(),
                "draft_sha256_after": hashlib.sha256(draft.read_bytes()).hexdigest(),
                "git_before": original_head,
                "git_after": command("git", "rev-parse", "HEAD", cwd=root),
            }
            assert draft.read_bytes() == before
            if case in case_errors:
                assert job["status"] == "failed" and job["error"]["error_code"] == case_errors[case]
                assert not history and result["git_after"] == original_head
                if case == "existing":
                    assert (destination / "sentinel.txt").read_bytes() == b"keep"
                return result
            assert len(history) == 1
            detail = json.loads(fetch(port, f"/api/migrations/{history[0]['migration_id']}"))
            report = detail["report"]
            result["report"] = report
            assert report["template_sha256"] == hashlib.sha256(template.read_bytes()).hexdigest()
            class_sha = hashlib.sha256(Path(report["class_path"]).read_bytes()).hexdigest()
            assert report["class_sha256"] == class_sha
            if case == "unresolved":
                assert job["status"] == "failed" and report == job["error"]["details"]["report"]
                assert report["markdown_source_of_truth"] and not report["latex_source_of_truth"]
                assert report["handoff_commit"] is None and result["git_after"] == original_head
                assert not (destination / "SOURCE_OF_TRUTH").exists()
                assert report["papilot"]["method"] == "not-run"
                issue, = [issue for issue in report["compile"]["undefined_references"]
                          if issue["key"] == "fig:independent_missing"]
                assert issue["file"].endswith("main.tex") and issue["line"] > 0
                lines = (destination / "main.tex").read_text(encoding="utf-8").splitlines()
                assert issue["key"] in lines[issue["line"] - 1]
            else:
                assert job["status"] == "succeeded" and report == job["result"]["report"]
                assert report["handoff_commit"] == result["git_after"] != original_head
                for key in ("formulas", "figures", "tables", "citations", "cross_references"):
                    assert report["source"][key] == report["latex"][key]
                assert not report["differences"]
                assert report["compile"]["ok"] and report["compile"]["exit_code"] == 0
                assert report["latex_source_of_truth"] and not report["markdown_source_of_truth"]
                assert report["papilot"]["ok"] and report["papilot"]["project_id"] and reads
                assert report["papilot"]["method"] == "http-open"
                assert (destination / "SOURCE_OF_TRUTH").is_file()
            return result
        finally:
            server.terminate()
            server.wait(timeout=15)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--papilot-source", required=True, type=Path)
    args = parser.parse_args()
    papilot = args.papilot_source.resolve(strict=True)
    folder = Path(tempfile.mkdtemp(prefix="PaperFlow W9 \u9a8c\u6536 "))
    print(folder, flush=True)
    status = command("git", "status", "--porcelain", cwd=papilot)
    assert not status, "Use a clean original Papilot checkout."
    launcher = papilot / "bin" / "papilot.mjs"
    versions = {
        "papilot_git_head": command("git", "rev-parse", "HEAD", cwd=papilot),
        "papilot_launcher_sha256": hashlib.sha256(launcher.read_bytes()).hexdigest(),
        **{name: command(name, "--version", cwd=folder)
           for name in ("git", "latexmk", "pdflatex", "node")},
    }
    (folder / "versions.json").write_text(json.dumps(versions, indent=2), encoding="utf-8")
    for case in ("ok", "unresolved", "dirty", "existing", "missing"):
        result = scenario(folder, case, papilot)
        (folder / f"{case}.json").write_text(
            json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8",
        )
        print(case, result["job"]["status"], flush=True)
    assert command("git", "status", "--porcelain", cwd=papilot) == status


if __name__ == "__main__":
    main()
