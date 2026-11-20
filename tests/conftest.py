from __future__ import annotations

from pathlib import Path

import pytest


@pytest.fixture
def workspace(tmp_path: Path) -> Path:
    """A workspace path that exercises Windows Unicode and space handling."""

    return tmp_path / "中文 路径" / "论文 项目"
