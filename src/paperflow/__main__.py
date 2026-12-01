"""Allow `python -m paperflow` to behave like the `pf` entry point."""

from __future__ import annotations

import multiprocessing
import sys

from paperflow.core.runtime import (
    AGENT_LAUNCH_ARGUMENT,
    launch_owned_agent,
    prepare_frozen_runtime,
)

if __name__ == "__main__":  # pragma: no cover - exercised through the CLI entry point
    multiprocessing.freeze_support()
    prepare_frozen_runtime()
    if sys.argv[1:2] == [AGENT_LAUNCH_ARGUMENT]:
        raise SystemExit(launch_owned_agent(sys.argv[2:]))

    from paperflow.cli import main

    main()
