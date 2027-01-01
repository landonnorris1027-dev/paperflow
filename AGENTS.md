# PaperFlow 开发与交付总纲

## 0. 开工和停止点

- 每个主会话、执行者和复核者先完整阅读本文件、[产品执行计划](docs/specs/07_paperflow_product_roadmap.md)和[Document-First 基础规格](docs/specs/05_paperflow_v2_redesign.md)。交接写明三条路径、阶段、Issue、基线、允许写入范围、验收标准和停止点。
- 用户当前指令决定授权终点。答疑只读，文档与原型只交付指定成果。开发默认到已验证的开发分支和 PR。合并、公开发布、本机升级、创建临时系统账号分别按授权执行。明确授权全程时无需逐步重复询问。
- 本总纲负责治理，07 负责后续目标和顺序，05 与[冻结契约](docs/specs/v2_api_contract.md)负责现有行为。旧批次的角色、推送时点、三切导航规划和强制 Papilot 的目标由本轮决定取代。现有接口在对应迁移 PR 通过前保持兼容。其余冲突按 §18。
- 历史 Phase、M0–M5、六批审计保留在 Git 与原文档。复查 M4/M5 时加读 [M4 收口与 M5 前置](docs/specs/M4-收口优化与M5前置计划.md)，复查稳定性批次再读[六批计划](docs/specs/06_paperflow_stability_plan.md)。不重新启动旧批次。

## 1. 产品目标

本地优先的单应用科研工作台。作者在整篇论文中写作、查证、处理导师意见，随后准备投稿，并对照真实送审版本返修。前期编辑 Markdown，后期编辑期刊 LaTeX 工程，复用资料、任务、证据和历史服务。Papilot 作为独立外部工具按需打开。

## 2. 架构边界

- 不做 Tab 自动续写，不复制或修改 Papilot 源码，不构建 LaTeX → Markdown 双向同步。通过独立目录及 Git 快照交接。
- PDF 解析使用 PyMuPDF 或 Docling，文档转换使用 Pandoc，修订对比 PDF 使用 latexdiff。本地索引使用 sqlite-vec、FTS5 和 fastembed ONNX。解析、切片、索引和检索零模型 Token。
- 真实接口接线，示例与真实工作区隔离。保留连续论文画布、正文原位修改和非阻塞证据提示。生产 UI 遵循 05 §1–2 的配色、图标、术语和严格 CSP，禁止内联样式、外链字体、运行时样式注入和 unsafe-eval。桌面右栏可收起，窄屏用抽屉。

## 3. 分工

| 角色 | 责任 |
|---|---|
| 用户 | 产品取舍、界面原型确认、交付范围与发布授权 |
| GPT | 架构指导、拆分、证据审查、独立验收，可直接主持开发 |
| Gemini | 方案细化、指导执行、集成检查、组织修复和向 GPT 送验 |
| DeepSeek | 按委派完成实现、修复、测试编写、自测及证据整理，不批准自己的成果 |
| GitHub Actions | 执行可复现的检查、打包和授权发布，不能代替独立验收 |

## 4. 调用权限

- Gemini → DeepSeek 开发测试，Gemini → 干净 GPT 验收。GPT → DeepSeek 开发测试，GPT → 另一干净 GPT 独立复核；GPT 独立验收优先使用 GPT-6.3 Astra（以能力目录为准）。**GPT 禁止直接或间接调用 Gemini**。向发起验收的 Gemini 返回结论不构成反向委派。DeepSeek 禁止继续委派。
- 通过 T3 Code 原生委派。开发、修复与测试执行统一指定 OpenCode Go 套餐的 DeepSeek V4.1 Flash 1214 Max（沿用本机 OpenCode 默认 max，用户指定 high 时可用 high）。任务显式传参，禁止使用 WorkBuddy、`magpie/workbuddy/deepseek-v4.1-flash`、免费版 DeepSeek、Fast 变体及其他未授权渠道/模型，不得以其他渠道或模型替换。

```json
{
  "target": {
    "providerInstanceId": "opencode",
    "model": "opencode-go/deepseek-v4.1-flash",
    "options": { "variant": "max" }
  }
}
```

- 委派前核对能力目录，回收时核对实际模型、思考度、改动与证据。渠道、型号或允许的思考度不可用时暂停该委派并报告，不得自行替换。只读可并行，同一工作区串行写入。纯规划、治理文档、审查和 Git 协调由主会话直接处理。

## 5. 数据保护

仓库只存工具、脱敏夹具、文档和适合公开的证据。真实论文、账号、密钥、数据库、缓存和私人路径不得提交或上传 CI。测试使用临时工作区。禁止写入 Zotero 数据库，只读使用 BBT 导出或指定 PDF 目录。不得未经授权外发稿件、修改真实账号或用真实安装做隔离试验。

## 6. 实现规范

沿用 Python 3.12+、uv、Typer、Rich、Pydantic v2、FastMCP、SQLite WAL、FastAPI 薄路由、python-docx 与 lxml，前端使用 React、TypeScript、Vite、Tailwind。核心数据变更先读 schemas，新增 JSON/YAML 契约字段同步模型、Schema、接口和兼容测试。文献或数据库先读[文献与 MCP](docs/specs/01_refs_and_mcp.md)，Word 先读[导师回流](docs/specs/02_word_bridge.md)。解析器回归必须有真实文件夹具。

Windows 优先，使用 pathlib.Path、显式 UTF-8，保留原文件换行。外部工具用 shutil.which 预检及 subprocess.run 参数数组、shell=False、超时与友好错误。长任务保留进程树控制。加载 sqlite-vec 仅在加载窗口开启扩展。pf doctor 分项检查 sqlite-vec、Pandoc、Git 和 Papilot。图片持久化 fig:<slug>，展示编号动态计算。所有 HTTP 上传（含图库、实验表等非压缩及压缩文件）与压缩包解析（如 XLSX）必须在路由读取与解压层执行显式字节数、条目数、解压量或尺寸上限。事实检查与审稿风险任务在只读沙箱运行，前后核对主稿哈希。

## 7. 稿件与接口契约

### 7.1 版本与迁徙

- 稿件快照、导师审阅轮次、投稿项目、实际提交版本分别记录。Git 保存可追踪的源码版本，SQLite 记录关联，送审 PDF、附件和回执在论文工作区按指纹留档。禁止用可变 HEAD 代替实际投稿版本。
- 导师回稿对照导出基线与作者当前稿处理，冲突和未定位内容保留人工确认。逐条采纳可恢复，结束轮次归档，禁止用回传文件覆盖当前整稿。
- Markdown → LaTeX 迁徙是单向闸门，转换前记录原稿、模板及依赖版本与指纹；P4 落地前保持旧迁徙契约兼容，并按以下清单核验，不伪报通过。**期刊模板迁徙验收清单**（旧 AGENTS.md §5 期刊模板迁徙验收清单现对应本节，P4 落地前继续作为迁徙门禁执行）：
  - 在候选投稿分支生成 LaTeX，记录 Pandoc 版本、期刊模板版本（如有）及模板文件哈希；
  - 自动核对迁徙前后的公式、图、表和引用数量，列出有差异的对象及位置；
  - 编译目标模板，检查退出状态及最终编译日志中的未定义引用、缺失文献键等警告，核对交叉引用已解析及资源完整性；
  - 记录交接 Git commit 和 Papilot 启动命令，实际验证 Papilot 能加载该分支；
  - 任一项失败或未验证，保留原 Markdown 草稿及其真源地位，逐项报告卡点。
- P4 目标为独立记录生成、校验、作者确认与可选编辑器打开结果，Papilot 为可选打开方式。校验通过且作者确认后仅该投稿工程以 TeX 为准。Papilot 打开失败不撤销校验。提交另行冻结，返修基于上一次实际提交创建副本，禁止写回早期 Markdown。

### 7.2 既有契约（以下 3.x 沿用原编号）

#### 3.1 仓库边界分离
- 本仓库（`paperflow/`）只包含工具源码与测试夹具（`tests/fixtures/`）。
- 用户论文数据全部位于目标论文目录的 `.paperflow/`、`artifacts/`、`prewrite/`、`draft_md/`、`manuscript/`、`submissions/`、`rebuttal/` 中。所有 CLI 命令接受 `--workspace <path>`（默认当前目录）。
- **主稿目录与旧稿只读兼容（v2.0）**：v2.0 Document-First 默认主稿目录为 `manuscript/`（`manuscript/paper.md` 或分章 `.md`）。若工作区仅存在 v1 的 `draft_md/draft.md`（及 `prewrite/outline.yaml`）而尚未创建 `manuscript/`，v2 工作台仅以只读/兼容审视模式识别旧稿，不自动改写 `draft_md/draft.md` 与 `prewrite/outline.yaml`；仅在用户显式触发迁徙后才复制到 `manuscript/` 并保留原 v1 文件以便回退。

#### 3.2 确定性校验围栏（核心护城河）
- **证据依据**使用 Pydantic v2 可辨识联合类型，按依据类型分别规定必填字段。
  - `literature` 定位到 `cite_key`、PDF 文件指纹与物理页码。`quote_match` 记录后端对摘录的匹配结果；`claim_judgment` 记录对草稿论断的判断及理由。匹配分只衡量摘录相似度，不得据此自动判绿。
  - `artifact` 与 **两份 Manifest 的所有权边界（M4 起）**：
    - `artifacts/results_manifest.json` 归属 v1 用户/CLI 工作流（`pf assets register` / `pf assets show`）；
    - `.paperflow/results_manifest.json` 归属 v2 工作台实验表系统（由 `POST /api/metrics/import` 与 `PATCH /api/metrics/tables/{table_id}` 独家维护，数据变更时自动重算哈希并生成受影响数值提示与同步 Diff，不再以 `ERR_MANIFEST_CHANGED` 阻断前端写作）；
    - M4 起，升级后的 MCP 按 SQLite 的 `metrics_manifest_state` 已提交记录识别 v2，并用新的只读事务读取该记录的 `manifest_json`。没有 v2 记录时使用锁定的 `artifacts/results_manifest.json` 及其 v1 门禁。磁盘镜像不参与模式判定。`pf assets` 始终面向 v1 清单。
  - `synthesis` 定位到本段被质疑的论证步骤，写明尺度错配、遗漏的局限性或推理跳跃等具体理由，使用 `status="orange"` 和 `error_category="synthesis_risk"`。
- **文献卡签发**由 `engines/verifier.py` 执行。用 `rapidfuzz` 将 `verbatim_quote` 与指定 PDF 页的解析文本做模糊子串匹配。匹配分低于阈值（默认 `85`）时拒签，并要求重新调用 `read_ref_page` 核实。
- **数字硬校验**在同一命中窗口内执行。用轻量正则提取完整数字串，逐项精确核对，必要时统一 Unicode 负号；禁止子串命中或借用同页其他位置的数值。例如将 `1.2%` 抄为 `12%`，即使匹配分超过 85 也必须拒签。单位与否定词差异只作复核提示。
- **原文展示**使用后端从实际命中窗口截取的 `matched_pdf_excerpt`。将其原样存入 SQLite，并作为 CLI 及后续 UI 展示的原文。Agent 提交的摘录与匹配时的归一化文本均不得覆盖它。
- **核验完成与非阻塞原则**：既有 CLI/MCP 槽位路径保留两步核验（逐张签发后调用 §7.3 `finalize_slot_audit`）；v2.0 工作台（见 `docs/specs/05_paperflow_v2_redesign.md` §3.3 与 `docs/specs/v2_api_contract.md` §7）将核验收敛为基于论断绑定 `fact_fingerprint` 语义容错的后台非阻塞异步批注（`audit_annotations`，状态 `verified | warning | mismatch | risk`），**严禁阻断保存、起草、接受 Diff 或导出**。

#### 3.3 人类控制权与反疲劳熔断（v1 槽位路径适用范围）
> **适用范围边界**：本节槽位预算、首尾句锁死围栏与 `allowed_refs` 白名单强约束仅适用于 **v1 槽位模式工作区及 CLI/MCP 槽位命令**（`pf outline compile`、`pf agent expand`、`pf mcp serve --slot <slot_id>`）。在 **v2.0 Document-First 模式**（`manuscript/`）下，不实行切片预算与围栏锁定，人类控制权通过 Git Worktree 沙箱、块级视觉 Diff 与三方合并（`Accept / Reject / Undo`）保障。

- **槽位预算**只计围栏内扩写正文，排除锁定的首尾句。校验器按槽位语言自动选用配置口径：英文按空白分词，上限 280 词；中文按去除空白后的字符数，上限 450 字。中英混写按槽位声明的主语言计数。配置的 `word_budget` 高于对应上限，或正文超过该槽位预算，均拒绝编译。
- **首尾句锁死围栏**：人类在 `outline.yaml` 中写定的 `topic_sentence` 与 `closing_bridge` 位于 `% SLOT_START` / `% SLOT_END`（或 Markdown 注释围栏 `<!-- SLOT_START: id -->`）之外，Agent 扩写脚本与校验器必须检查围栏外文本哈希，**一旦篡改直接报错拦截**。
- **基线哈希**以人类批准的围栏外文本为准。计算前将 CRLF、CR 统一为 LF，保留其余字符。只有人类显式采纳保护区修改后才刷新基线；Agent 扩写或导入 Word 时不得自动刷新。
- **文献入口与出口**共用 `outline.yaml` 中该槽位的 `allowed_refs`。扩写后确定性提取正文中的 Pandoc 引用键（含 `[@citekey]` 和组合引用），与本版本已签发卡片中的文献键取并集。任一键越界即退回任务，列明违规键。Phase 1A 通过 MCP 授权与此项出口检查执行约束，不引入操作系统级 Agent 读盘沙箱。

---

### 7.3 共享本地 MCP 工具契约（`src/paperflow/mcp_server/server.py`）

MCP Server 同时服务于引擎 A 与原版 Papilot 中的本机 Agent CLI，必须稳定提供以下原子工具：

槽位任务由服务端绑定工作区和当前 `slot_id`，从该工作区的 `outline.yaml` 读取白名单。检索、读页、渲染页图、签发文献卡、同步 BibTeX 均须先校验权限。调用方提供的筛选条件只能缩小范围。槽位上下文缺失时应报错，空白名单表示未授权任何文献。（注：以上槽位绑定与白名单约束适用于 v1 槽位上下文与 `finalize_slot_audit`；v2 Worktree 文档起草任务使用工作区级只读检索能力时不受 `slot_id` 围栏限制。）

1. `search_library(query: str, allowed_refs: list[str] | None = None, top_k: int = 5)`：本地 FTS5 + sqlite-vec 混合检索，返回片段、cite_key、精确页码及相关性得分。
2. `read_ref_page(cite_key: str, page: int, render_image: bool = False)`：返回指定文献该页的完整清洗文本；若 `render_image=True`，懒渲染 PNG 并返回本地路径供多模态 Agent 查看图表。
3. `get_asset_fact(asset_id: str | None = None, query: str | None = None)`：升级后的 MCP 按 SQLite 的 `metrics_manifest_state` 已提交记录识别 v2，并用新的只读事务读取该记录的 `manifest_json`。没有 v2 记录时使用锁定的 `artifacts/results_manifest.json` 及其 v1 门禁。磁盘镜像不参与模式判定。`pf assets` 始终面向 v1 清单。
4. `emit_evidence_card(card: EvidenceCardInput)`：经 `verifier.py` 硬校验后写入 `.paperflow/state.sqlite` 并返回签发结果或拒签原因。
5. `sync_bibtex(cite_keys: list[str], target_bib: str)`：从 Zotero/BBT 源库精准同步引用条目到指定 `.bib` 文件。
6. `finalize_slot_audit(slot_id: str, content_hash: str)`：核对绑定槽位并由服务端从当前正文重算哈希。仅当版本一致、§7.2 原 3.3 白名单检查通过、正文所有引用均有本版本已签发的对应文献卡，且至少有一张本版本已签发的橙卡时，才标记本轮核验完成。失败时返回具体原因和缺项；正文变更后旧版完成记录不得沿用。

---

### 7.4 本机 Agent CLI 与多 Runner 调度规范（`core/agent_runner.py` / `agents/`）
- **严禁引入任何云端大模型直连官方 SDK 包**（如 `openai`、`anthropic`、`google-genai`），不得强制要求用户配置云端 API Key。
- 必须优先通过配置文件（`.paperflow/runtime.yaml`）中可切换的本地命令模板调用本机已登录的 Agent CLI（例如 `codex exec`、`claude -p`、Cursor CLI 等），通过 `stdin` 或临时提示词文件传参，捕获标准输出与退出码，并支持超时与进程树中止控制；按 `docs/specs/05_paperflow_v2_redesign.md` §3.5 与 `docs/specs/v2_api_contract.md` §1，允许通过轻量 HTTP 客户端（如 `httpx` 或标准库）提供可选的 `OpenAICompatibleApiRunner` 作为 CLI 环境不稳定时的用户自选备选。
- **前端构建安全红线**：`web/` 构建产物（含后续引入的 `shadcn/ui` 与 `Tiptap`）必须始终满足 `src/paperflow/api/errors.py` 的严格 CSP（`style-src 'self'`，禁止 `'unsafe-inline'` 与 `'unsafe-eval'`）。

### 7.5 核心枚举与字段锁死（未写入 `schemas/` 前以此为准）
- **证据卡 `status` 枚举**：严格限定为 `"green" | "yellow" | "red" | "orange"`。
- **事实错误维度 `error_category` 枚举**：`"numeric" | "polarity" | "causality" | "target" | "scope" | "definition" | "synthesis_risk" | "none"`。
- **Word 导出锚点（`engines/word_bridge.py`，v1 槽位路径）**：导出导师审阅版 `.docx` 时，在 v1 槽位工作区使用 OOXML `w:bookmarkStart` / `w:bookmarkEnd`（书签名 `pf_slot_<slot_id>`）包裹每个槽位段落，严禁将槽位 ID 印在正文中，Document-First 工作区使用文档锚点与导出快照。
- **Word 回流**：将批注（`comments.xml` 及正文中的范围标记）和修订（`w:ins` / `w:del`）提取为待审批提案。按书签范围关联所有受影响槽位，包括跨段批注和合并段落。书签丢失时，使用导出版本的文本做模糊定位；无法可靠定位或有多个歧义候选时标记 `unmapped`，原样保留意见和修订内容供人工处理。
- **提案采纳**：人类确认后才更新草稿。涉及锁定首尾句时，同步更新 `outline.yaml` 的对应句子，并按 §7.2 原 3.3 显式刷新基线哈希。

## 8. GitHub Flow

核对工作树、origin、main 完整 SHA、标签和 Release，保护无关文件。授权开发时建立关联 Issue，从同步的 main 建立短分支。使用 feat/、fix/、refactor/、docs/、ci/、hotfix/、release/。续修沿用已核实的分支。禁止直接开发或强推 main。

逐文件检查暂存差异。首次有效提交后推送并创建指向 main 的 Draft PR，后续更新同一 PR。使用 git push origin HEAD:refs/heads/<分支> 并以 git ls-remote 核对完整 SHA。PR 包含范围、关联 Issue、验收清单、证据、风险与回退。用户要求先看本地文件时停在提交前。

## 9. A–E 工作流程

| 阶段 | 完成条件 |
|---|---|
| A 设计 | 明确需求、非目标、风险和可复现标准。界面改造提交高保真可点击原型及同尺寸前后对照，获用户确认后改产品 |
| B 开发 | 按 §8 建分支与 Draft PR，缺陷先复现、补失败用例再修复，接通真实接口 |
| C 集成 | 验证跨模块成功、冲突、失败恢复和数据保护，提交最终候选 |
| D 验收 | PR CI 与独立 GPT 均通过后转 Ready。仅获合并授权才按 §13 合并 |
| E 发布 | main 验证后按 §14–17 执行授权范围，分别记录发布和升级状态 |

## 10. 分级测试

| 等级 | 范围 | 必需证据 |
|---|---|---|
| L0 | 只读讨论 | 核实事实，不跑代码测试 |
| L1 | 纯文档、文案、非行为样式 | 差异、git diff --check、链接和规则一致性，界面另查布局与适用类型 |
| L2 | 功能与修复 | 运行受影响端静态检查和相关测试，验证真实调用链，记录有效用例数 |
| L3 | 产品合并、架构变更、里程碑、发布或明确要求 | 全量清单及适用真实流程，候选包另按 §15 |

- L2 后端执行 uv run ruff check src tests、uv run mypy src、uv run pytest -q 加相关路径。Web 和 Desktop 分别在对应目录执行 npm run typecheck 和相关测试。权限、外发、写入或行为配置至少 L2。工作流需真实触发对应检查。影响不明取 L3。
- L3 根目录依次运行 uv run ruff check src tests、uv run mypy src、uv run pytest -q。web/ 运行 npm run typecheck、npm test、npm run build。desktop/ 运行 npm run typecheck、npm test。涉及前端/界面或产品发布时检查生产 CSP、控制台、1440×900 和 760×550；涉及数据写入时核对实际写盘。纯后端、CI 或治理改动按其适用项取证，不要求无关浏览器检查。
- 记录命令、环境、退出码、通过/跳过数、警告及缺口。零用例、取消和未运行不得算通过。仅当源码、测试、锁文件、配置、环境和命令均可核对一致且有通过日志时逐项复用。变更后重跑受影响检查。复用不替代批准。

## 11. 独立验收

固定 PR 头提交和合并基线，暂停写入。由不继承实施对话、未参与实现与修复的 GPT 复核需求、差异、测试及实物。逐项记录 PR、完整 SHA、快照、CI 链接、缺口和 APPROVE 或 REQUEST_CHANGES。脱敏回执绑定原提交，存入 PR 或可信验收记录，避免为附加回执改变受审提交。

发现问题返回复现步骤，由主持者派 DeepSeek 修复。若验收者主持修复，换干净 GPT 复核。新提交重新验收，基线变化重新核实合并结果。安装包变化重新验证和批准。禁止自批。

## 12. CI

按 07 P0 建设。PR 更新触发分级检查，合并后 main 触发完整回归。未部署的检查明确标记，启动期提供等价本地证据，禁止跳过已有必需检查。仅受信任的发布任务获得最小写权限。外部 PR 不接触发布凭据、真实工作区或特权运行器。缺少 Windows、外部工具或真实交互证据时明确补验。

## 13. 合并

保护 main，要求 PR、必要检查、问题解决及最新独立验收。GPT 文本回执与 GitHub 原生审批分开核实，不用 PR 作者自行批准或可编辑勾选框代替受信检查。默认 Squash Merge。核实远端 main 完整 SHA、本地同步、合并内容与批准快照。获授权后只清理已合并分支。main 失败暂停发布，开修复或回退 PR。

## 14. 版本管理

遵守 MAJOR.MINOR.PATCH，按需使用 alpha、beta、rc。多个 PR 汇成一个版本。发布准备 PR 同步 Python、Web、Desktop、锁文件、断言、变更记录（当前仓库维护 `docs/发布记录.md`，若后续引入 `CHANGELOG.md` 再同步）、指南与契约。按 §13 合并并等待 main CI。标签 vX.Y.Z 仅指向已核实发布提交，检查本地和远端冲突，禁止移动已发布标签。

## 15. Windows 候选包

由受信 Windows 工作流在固定提交设置唯一 PAPERFLOW_BUILD_ID，执行 desktop/build-windows.ps1 -Target nsis。保留原包，记录构建基线、依赖、构建清单、字节数、签名状态与 SHA-256。生产 Chrome、打包 Electron 实测核心链路，在隔离环境验证旧版安装、覆盖升级、稿件配置保留、卸载和清理。同一 Windows 用户不同目录不能证明隔离。验收者核对同一候选包及证据。

## 16. 发布

获授权且 §15 通过后创建并核实目标标签。GitHub Release 先建草稿，上传原 EXE、SHA256SUMS.txt 和脱敏构建清单，不重新打包。核对服务端摘要或下载回验，失败停止。中文说明覆盖升级方式、变化、兼容性、已知问题、签名、构建号和校验值。预发布不占 Latest。正式发布后核对 Latest 和公开下载。重复执行先查已有状态，不覆盖旧附件。

## 17. 本机升级

1. 先核对当前版本、安装路径、卸载登记和活跃工作区。使用应用保存退出流程，未保存或退出受阻时不得强杀。备份论文工作区、Git 历史、文献索引、运行配置与桌面用户数据，逐文件校验并保留可回退的旧安装包。私人备份仅保存在本机。
2. 安装前复核备份后有无新编辑，使用与发布附件哈希一致的安装包原目录升级。首次启动前比对数据和程序文件。启动后核对版本、构建标识、原工作区、正文、配置、索引和历史。区分正常启动新增记录与内容丢失。若异常，停止进一步写入，保留现场和备份，不擅自覆盖新稿或降级数据库。
3. 交付说明包括实际完成步骤、测试与独立批准、分支和完整提交 SHA、GitHub 提交及发布链接、安装包 SHA-256、备份位置、本机核验结果和剩余风险。按实际状态区分已推送、已合并、已发布、已安装。任何一步失败均报告已完成部分和安全续接点，不自动进入下一阶段。

## 18. 阻塞与恢复

架构冲突、必需外部依赖不可用或测试失败超过两轮，停止相关修改，报告 REQUEST_CHANGES、复现证据、影响及两个备选方案。不得删测试、绕过保护或降级能力。保留已完成成果，明确恢复点。

## 19. 证据与归档

保留历史验收、标签与原包。长期证据放在 docs/验收/ 或可追溯的受信归档中，记录原始 SHA、运行链接、批准和产物指纹。归档提交不得冒充构建提交。禁止提交凭据、个人论文、缓存、安装包或私人备份。

## 20. 完成交付

逐项说明实际交付范围、分工、测试等级、结果、未验证项、回退方式和停止点。区分本地修改、已推送、已合并、已发布与已升级。未获授权的后续步骤保持未执行。
