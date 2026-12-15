"""Configurable local CLI test-double for PaperFlow M2 lifecycle tests.

Behavior controlled via CLI arg ``--mode`` or env ``M2_FAKE_CLI_MODE``:
- ``worktree_edit``: inspects stdin prompt for section/target and rewrites target file inside cwd.
- ``stdout_candidate``: prints prompt summary + <<<PAPERFLOW_BODY>>> candidate block.
- ``fail``: emits stderr diagnostics (including fake secret that must be redacted) and exits 7.
- ``hang_tree``: spawns a detached/child sleeper holding pipes and waits so timeout/abort tests
  can verify Windows/POSIX process-tree reclamation and worktree cleanup.
"""

from __future__ import annotations

import os
import subprocess
import sys
import time
from pathlib import Path


def main() -> int:
    mode = os.environ.get("M2_FAKE_CLI_MODE", "worktree_edit")
    if len(sys.argv) > 1:
        mode = sys.argv[1]

    prompt = sys.stdin.read()
    cwd = Path.cwd()
    marker_file = os.environ.get("M2_CHILD_PID_FILE")

    if mode == "fail":
        print("Authorization: Bearer super-secret-should-be-redacted", file=sys.stderr, flush=True)
        print("sk-1234567890abcdef1234567890", file=sys.stderr, flush=True)
        print('{"Authorization":"Basic onlyFakeQuotedAuth"}', file=sys.stderr, flush=True)
        print('{"refreshToken":"onlyFakeRefresh"}', file=sys.stderr, flush=True)
        print("fatal: simulated CLI runner failure", file=sys.stderr, flush=True)
        return 7

    if mode == "stdout_diagnostic":
        print("The worktree is read-only. I could not edit the manuscript.")
        return 0

    if mode == "selection_candidate":
        print("<<<PAPERFLOW_BODY>>>")
        print(os.environ["M2_REPLACE_NEW"])
        print("<<<END_PAPERFLOW_BODY>>>")
        return 0

    if mode in {"hang_tree", "fail_tree"}:
        child = subprocess.Popen(
            [sys.executable, "-c", "import time; time.sleep(30)"],
            stdout=sys.stdout,
            stderr=sys.stderr,
        )
        if marker_file:
            Path(marker_file).write_text(f"{os.getpid()},{child.pid}\n", encoding="utf-8")
        if mode == "fail_tree":
            return 7
        print("running long synthesis...", flush=True)
        try:
            time.sleep(30)
        finally:
            if child.poll() is None:
                child.kill()
        return 0

    target_rel = os.environ.get("M2_TARGET_FILE", "manuscript/paper.md")
    if mode == "stdout_candidate":
        print(f"Prompt bytes={len(prompt)}", flush=True)
        print("<<<PAPERFLOW_BODY>>>")
        print("## 1. Introduction\n\nDrafted from stdout candidate with @Hulse2009.")
        print("<<<END_PAPERFLOW_BODY>>>")
        return 0

    # Default: worktree_edit directly modifies the checked-out worktree file
    target = cwd / target_rel
    old_text = target.read_text(encoding="utf-8")
    search = os.environ.get("M2_REPLACE_OLD", "")
    replace = os.environ.get("M2_REPLACE_NEW", "")
    if search and search in old_text:
        new_text = old_text.replace(search, replace, 1)
    else:
        new_text = old_text.rstrip() + "\n\nGenerated candidate paragraph by local CLI.\n"
    target.write_text(new_text, encoding="utf-8", newline="\n")
    if os.environ.get("M2_RECORD_PROMPT_PATH"):
        Path(os.environ["M2_RECORD_PROMPT_PATH"]).write_text(prompt, encoding="utf-8")
    print("worktree edit completed cleanly", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
