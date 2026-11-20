"""Allow `python -m paperflow` to behave like the `pf` entry point."""

from __future__ import annotations

from paperflow.cli import main

if __name__ == "__main__":  # pragma: no cover - exercised through the CLI entry point
    main()
