# PaperFlow 贡献指南

本指南面向第一次参与 PaperFlow 的开发者和智能体协作者，说明环境搭建、分支与 PR、分级验证、Windows 打包发布、数据保护和必读文档。工程治理与调用规则以 [AGENTS.md](AGENTS.md) 为准，后续目标与顺序以 [产品执行计划](docs/specs/07_paperflow_product_roadmap.md) 为准；P1–P7 仍是计划，不代表已实现或已授权开工。

开工前先确认本次授权终点（只读、本地修改、开发分支与 PR、合并、发布或升级），不同任务不要跨越授权范围。

## 1. 环境要求与安装

| 组件 | 要求 | 用途 |
| --- | --- | --- |
| Python | 3.12+ | 核心后端、CLI、MCP 与测试 |
| uv | 随仓库 `uv.lock` 使用 | Python 环境与依赖管理 |
| Node.js | >=22.12.0 | Web 与 Desktop 构建、测试 |
| npm | 随 Node.js 安装 | 安装前端锁定依赖 |
| Git | 2.x | GitHub Flow、Worktree Diff 与版本追溯 |
| Pandoc | 3.x（可选） | Word 导出、LaTeX 迁徙 |
| TeX 发行版 | 可选 | `latexmk`、`pdflatex`/`xelatex` 与期刊文档类编译 |
| Papilot | 可选外部工具 | 旧版迁徙交接验证与后续 P4 可选编辑器目标 |

Pandoc、TeX 和 Papilot 仅在对应导出、编译或交接流程中需要；缺失时相关功能应给出可操作的提示，不应阻塞核心写作与大多数测试。P4 解耦目标落地前，Papilot 交接仍按旧迁徙契约核验。

在仓库根目录安装开发环境：

```powershell
uv sync --extra web
cd web
npm ci
cd ..
cd desktop
npm ci
cd ..
uv run pf --help
```

需要 Docling PDF 解析时，可额外执行 `uv sync --extra docling`。首次运行检索相关测试或功能时，可能需要本机预置的 FastEmbed 模型缓存；缺失时按实际跳过项如实记录。

## 2. 分支规范

采用 GitHub Flow，`main` 为长期稳定分支并受保护：

- 禁止直接在 `main` 上开发、提交或推送，禁止强推 `main`。
- 新任务从已同步的 `main` 建立短期分支，开工前核对工作树、远端、完整提交 SHA、标签和 Release，保护无关未提交改动。
- 分支前缀：`feat/`、`fix/`、`refactor/`、`docs/`、`ci/`、`hotfix/`、`release/`。
- 不同任务分开提交；续修已有分支时先核对既有分支与交接基线。
- 用户只要求本地修改或先看文件时，停在提交前，不自动推送、创建 PR、合并、发布或升级。

```powershell
git fetch origin
git switch main
git pull --ff-only origin main
git switch -c feat/<主题>
```

## 3. Issue → 分支 → Draft PR → 审查 → Squash Merge

1. **Issue**：明确问题、范围、非目标、验收标准和授权终点；涉及界面改造时先提供高保真可点击原型与同尺寸前后对照，获确认后再改产品代码。
2. **分支**：基于同步后的 `main` 建立短分支，保留工作区中的无关文件，不把其他任务改动带入本次提交。
3. **实现与自测**：缺陷先复现并补可识别旧问题的回归，再修复并验证成功路径、失败反馈和数据保护；按第 5 节选择测试等级并留证。
4. **提交与推送**：逐文件检查暂存差异，确认无凭据、个人路径、论文、数据库、缓存或安装包后再提交。首次有效提交后推送开发分支，并用 `git ls-remote` 核对远端完整 SHA 与本地 `HEAD` 一致。

   ```powershell
   git push origin HEAD:refs/heads/<分支>
   git ls-remote origin refs/heads/<分支>
   ```

5. **Draft PR**：创建指向 `main` 的 Draft PR 并关联 Issue（后续更新同一 PR）。正文写明范围、验收清单与当前结果、测试等级与证据、未覆盖项、风险、回退方式和停止点。
6. **审查与验收**：等待所需 CI 检查和独立 GPT 验收。修复以新提交追加，新快照需要重新验证和复核；验收者主持修复时必须换干净 GPT 复核。禁止自批。
7. **Ready 与合并**：所需检查和独立验收均通过后可转为 Ready（如用户明确指定停在 Draft 则遵从）；仅在取得合并授权后才实际执行合并。默认使用 Squash Merge；合并后核对远端 `main` 完整 SHA、合并内容与批准快照是否一致，仅清理已合并且获授权的分支。
8. **main 失败处理**：`main` 上出现失败时暂停发布，另开修复或回退 PR，不绕过保护或跳过必需检查。

## 4. 角色与智能体调用规范

| 角色 | 责任与边界 |
| --- | --- |
| 用户 | 产品取舍、界面原型确认、交付范围、发布与升级授权；决定授权停止点 |
| GPT | 架构指导、任务拆分、证据审查、独立验收，可直接主持开发；独立验收优先使用 GPT-6.3 Astra（以能力目录为准） |
| Gemini | 方案细化、指导执行、集成检查、组织修复和向 GPT 送验 |
| DeepSeek（OpenCode Go） | 按 T3 Code 原生委派完成实现、修复、测试编写、自测与证据整理，不批准自己的成果 |
| GitHub Actions | 执行可复现的检查、受控打包和授权发布，不能代替独立验收 |

- 开发、修复与测试执行统一指定 OpenCode Go DeepSeek V4.1 Flash 1214 Max：模型 `opencode-go/deepseek-v4.1-flash`，默认 `options.variant=max`，用户明确指定时可用 `high`。通过 T3 Code 原生委派并显式传参，委派前核对能力目录，回收时核对实际模型、思考度、改动与证据。
- **禁止渠道与变体**：禁止使用 WorkBuddy、`magpie/workbuddy/deepseek-v4.1-flash`、免费版 DeepSeek、Fast 变体及其他未授权渠道/模型，不得自行替换。渠道、型号或允许的思考度不可用时暂停该委派并报告。
- **禁止反向委派**：GPT 禁止直接或间接调用 Gemini；向发起验收的 Gemini 返回结论不构成反向委派。DeepSeek 禁止继续委派。
- **禁止自批**：实施者和修复者不得批准自己的成果；初验与最终独立复核须由未参与本轮实现或修复的干净会话执行。开发自测不能代替独立 `APPROVE`。
- 只读任务可并行，同一工作区串行写入；独立复核期间主会话暂停写入。纯规划、治理文档、审查和 Git 协调由主会话直接处理。
- 遇到架构冲突、必需外部依赖不可用或测试失败超过两轮，停止相关修改，报告复现证据、影响与两个备选方案，不删测试、不绕过保护、不降级能力。

## 5. 分级测试与证据

| 等级 | 适用范围 | 必需证据 |
| --- | --- | --- |
| L0 只读 | 讨论、答疑、方案分析 | 核对相关事实，不跑代码测试 |
| L1 轻量 | 纯文档、文案、非行为样式 | 差异检查、`git diff --check`、链接与规则一致性；界面改动另查布局和适用类型检查 |
| L2 专项回归 | 日常功能、缺陷修复、交互或模块逻辑 | 受影响端静态检查与相关测试、真实调用链验证、有效用例数 |
| L3 完整回归 | 产品合并、架构变更、里程碑、正式发布或用户明确要求 | 全量清单及适用的真实流程；候选包另按第 6 节验证 |

纯文档 PR 按实际影响分级（L1），但已有必需检查仍须通过。

仓库根目录：

```powershell
uv run ruff check src tests
uv run mypy src
uv run pytest -q
```

`web/`：

```powershell
npm run typecheck
npm test
npm run build
```

`desktop/`：

```powershell
npm run typecheck
npm test
```

- L2 后端执行根目录三条命令，其中 pytest 可先跑相关测试路径并记录有效用例数；Web 和 Desktop 改动分别在对应目录执行类型检查和相关测试。跨端改动需验证调用链。权限、外发、数据写入或行为配置改动至少按 L2。
- L3 执行上表的完整清单。涉及前端/界面或产品发布时检查生产 CSP、控制台错误、`1440×900` 与 `760×550` 布局；涉及数据写入时核对磁盘、数据库、Git 或最终导出物，不仅看接口返回成功。
- 证据口径：记录命令、环境、退出码、通过/跳过数、警告与未覆盖项；零用例、取消或未运行的检查不得算通过，L1/L2 通过不得表述为全量通过。仅当源码、测试、锁文件、配置、环境和命令均可核对一致且有通过日志时复用同一快照结果；变更后重跑受影响检查，复用不替代独立批准。

**CI 建设进展**：P0.2（PR 与 main CI）和 P0.3（Windows 受控构建与发布）尚在计划建设。完成前，贡献者在本地执行对应检查并在 PR 中附可核实的命令与结果。P0.2/P0.3 完成后，PR 更新由 GitHub Actions 自动执行分级检查，合并后 `main` 执行完整回归，候选包采用受控 Windows 工作流；未部署或托管环境无法覆盖的检查仍须补本地或真实设备证据，不得把未执行写成通过。

## 6. Windows 构建与受控发布

Windows 安装包只能由受信 Windows x64 工作流，或在明确授权下由维护者在固定提交上构建。禁止在未授权时公开发布安装包、创建公开 Release 或替换已批准产物。

```powershell
$env:PAPERFLOW_BUILD_ID = "b-<唯一标识>"
.\desktop\build-windows.ps1 -Target nsis
```

构建要点：

- 在固定且已批准的提交上设置唯一 `PAPERFLOW_BUILD_ID`，脚本会归档到 `desktop/release/PaperFlow-Setup-<版本>-x64-<构建标识>.exe`。
- 保留原安装包与历史记录，记录构建基线、依赖版本、构建清单、字节数、签名状态和 SHA-256；构建基线与归档提交不同时要如实区分。
- 使用生产 Chrome 和打包后的 Electron 实测关键链路与真实写盘；在隔离环境验证旧版安装、覆盖升级、配置与稿件保留、卸载和清理。同一 Windows 用户的不同目录不构成隔离，禁止用真实安装做隔离试验。
- 候选包须经未参与实现或修复的干净 GPT 独立验收，覆盖同一份源码、证据和安装包；产品、测试或安装包变化后重新验证和复核。
- 获授权发布时，先创建 GitHub Release 草稿并上传原 EXE、`SHA256SUMS.txt` 和脱敏构建清单，核对服务端 SHA-256 或无服务端摘要时下载回验；校验失败立即停止，禁止临时重打包替换。预发布不占用 `Latest`，正式公开与 `Latest` 核对均须在授权范围内执行。
- 禁止把 EXE 提交到源码历史，禁止移动或覆盖已发布标签，禁止忽略同名发布检查而重复发布或静默替换附件。

## 7. 数据保护与安全红线

- 仓库只存放工具源码、脱敏夹具、文档和适合公开的证据。禁止提交真实论文、私人稿件、真实账号信息、凭据/密钥、`.paperflow` 数据库、索引或缓存、安装包、私人备份和个人本机路径。
- 测试使用临时工作区和虚构凭据；不得把真实论文、工作区数据或密钥发送给外部服务或 CI，不得擅自外发稿件、修改真实账号或复制浏览器登录状态。
- 禁止写入 Zotero 数据库，只读使用 Better BibTeX 导出或指定 PDF 目录。
- 未定稿的界面原型（包括未跟踪的 `docs/specs/ui_*.html`）属于设计草稿，未经明确确认不得提交、删除、覆盖或暂存。
- 提交前检查 `git status --short` 与逐文件差异，警惕把 `node_modules/`、构建产物、测试缓存或临时文件带入暂存区。
- 生产前端遵守严格 CSP：`style-src 'self'`、`font-src 'self'`，禁止内联样式、外链字体 CDN、运行时样式注入、`unsafe-inline` 与 `unsafe-eval`；上传、压缩包解析和只读核验沙箱按 AGENTS.md 与接口契约执行。

## 8. 必读文档索引

| 文档 | 作用 |
| --- | --- |
| [AGENTS.md](AGENTS.md) | 开发与交付总纲：治理、角色与调用权限、GitHub Flow、分级测试、发布与数据保护 |
| [产品执行计划（07）](docs/specs/07_paperflow_product_roadmap.md) | 从当前版本到 1.0 的目标、P0–P7 顺序与验收标准；未获授权的阶段仍为计划 |
| [v2.0 重构方案（05）](docs/specs/05_paperflow_v2_redesign.md) | v2.0/v2.1 既有架构与 UI 行为基线；顶部说明历史分工与旧规划的适用范围 |
| [冻结接口契约](docs/specs/v2_api_contract.md) | 既有 API、Schema、错误码、SSE 与 Worktree 契约；顶部注明旧 AGENTS 章节映射 |
| [发布记录](docs/发布记录.md) | 仓库维护的变更日志、版本与构建身份、验收和发布记录 |

历史资料：[六批稳定性计划](docs/specs/06_paperflow_stability_plan.md)、[M4 收口与 M5 前置计划](docs/specs/M4-收口优化与M5前置计划.md)、[执行计划](docs/执行计划.md)。这些文档用于追溯历史批次与阶段记录，不重启已完成的历史批次，也不覆盖现行总纲与 GitHub Flow。

<!-- temporary P0.2 docs-only CI verification (do not merge) -->
