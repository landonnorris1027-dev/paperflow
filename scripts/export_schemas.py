"""Regenerate the checked-in JSON Schemas."""

from __future__ import annotations

from paperflow.core.schemas import export_schemas


def main() -> None:
    for path in export_schemas():
        print(path)


if __name__ == "__main__":
    main()
