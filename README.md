# PaperFlow

PaperFlow 是全流程本地优先 AI 科研写作系统的引擎 A（上游伴侣与下游 Rebuttal 工作台）。

当前实现进度：Phase 1A · A2（工作区与数据库）。文献导入、检索、证据卡签发、MCP 服务与前端属于后续模块。

## 环境

- Python 3.12+
- [uv](https://docs.astral.sh/uv/)

```powershell
uv sync
uv run pf --help
```

## 工作区初始化

```powershell
uv run pf init --workspace "D:\Papers\我的 论文"
uv run pf doctor --workspace "D:\Papers\我的 论文"
```

`pf init` 创建 `.paperflow/state.sqlite` 及工作区目录，重复执行不会清空已有数据。
`pf doctor` 会实际加载并查询 SQLite FTS5、sqlite-vec，实际运行 `pandoc`、`git`、`papilot`
并如实报告工具缺失或无法运行。

## 开发检查

```powershell
uv run ruff check src tests
uv run mypy src
uv run pytest -q
```
