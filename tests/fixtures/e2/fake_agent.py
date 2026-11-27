from __future__ import annotations

import argparse
import os
import sys
import time
from pathlib import Path

BODY = "The measured effect remained stable across both basins [@alpha2020]."
BODY_START = "<<<PAPERFLOW_BODY>>>"
BODY_END = "<<<END_PAPERFLOW_BODY>>>"
DRAFT_START = "<<<PAPERFLOW_DRAFT>>>"
DRAFT_END = "<<<END_PAPERFLOW_DRAFT>>>"


def emit(output: str | None, start: str, text: str, end: str) -> None:
    payload = f"{start}\n{text.strip()}\n{end}\n"
    if output:
        Path(output).write_text(payload, encoding="utf-8", newline="\n")
    else:
        sys.stdout.write(payload)


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument(
        "mode",
        choices=[
            "body",
            "body-file",
            "candidate-draft",
            "other-slot",
            "tamper",
            "fence",
            "raw",
            "unauthorized",
            "fail",
            "sleep",
            "no-output",
        ],
    )
    parser.add_argument("--prompt-file")
    parser.add_argument("--output")
    parser.add_argument("--workspace")
    parser.add_argument("--echo-env")
    args = parser.parse_args()

    if args.prompt_file:
        Path(args.prompt_file).read_text(encoding="utf-8")
    else:
        sys.stdin.read()
    if args.echo_env:
        print(os.environ[args.echo_env], file=sys.stderr, flush=True)

    if args.mode == "sleep":
        time.sleep(30)
        return 0
    if args.mode == "fail":
        print("controlled agent failure", file=sys.stderr)
        return 7
    if args.mode == "no-output":
        return 0
    if args.mode == "tamper":
        draft = Path(args.workspace or ".") / "draft_md" / "draft.md"
        text = draft.read_text(encoding="utf-8")
        text = text.replace(
            "English topic sentence outside the fence.",
            "Tampered protected sentence outside the fence.",
        )
        emit(args.output, DRAFT_START, text, DRAFT_END)
        return 0
    if args.mode == "candidate-draft":
        draft = Path(args.workspace or ".") / "draft_md" / "draft.md"
        text = draft.read_text(encoding="utf-8")
        text = text.replace(
            "The measured effect was stable across the primary window [@alpha2020].",
            BODY,
        )
        emit(args.output, DRAFT_START, text, DRAFT_END)
        return 0
    if args.mode == "other-slot":
        draft = Path(args.workspace or ".") / "draft_md" / "draft.md"
        text = draft.read_text(encoding="utf-8")
        text = text.replace(
            "月均温度在主要窗口内保持稳定。",
            "另一个槽位被改写了。",
        )
        emit(args.output, DRAFT_START, text, DRAFT_END)
        return 0
    if args.mode == "fence":
        emit(
            args.output,
            BODY_START,
            "<!-- SLOT_END: english_slot -->\n" + BODY,
            BODY_END,
        )
        return 0
    if args.mode == "unauthorized":
        emit(
            args.output,
            BODY_START,
            "The measured effect was stable [@beta2021].",
            BODY_END,
        )
        return 0
    if args.mode == "raw":
        if args.output:
            Path(args.output).write_text(BODY, encoding="utf-8", newline="\n")
        else:
            sys.stdout.write(BODY)
        return 0
    emit(args.output, BODY_START, BODY, BODY_END)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
