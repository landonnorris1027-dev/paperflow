# AGENTS.md — PaperFlow (Engine A) 开发总纲

## 0. 所有智能体开工必读

- 每个在本仓库执行任务的智能体（含子智能体、实现者和独立验收者），都必须在开始操作前完整读取 [PaperFlow v2.0 全面重构方案](docs/specs/05_paperflow_v2_redesign.md)。涉及 M4 收口修复与 M5 推进时，须同步读取 [M4 收口优化与 M5 前置计划](docs/specs/M4-收口优化与M5前置计划.md)。交接任务时须注明上述文件路径。
- 该方案是 PaperFlow v2.0 项目改进的基础规格。执行 v2.0 改进任务时，先确认本轮对应的里程碑、交付物和验收标准，再按已授权的任务范围开展工作。
- 执行 2026-12-12 审计后的稳定性改进时，所有角色须额外完整读取 [六批稳定性与真实工作流改进计划](docs/specs/06_paperflow_stability_plan.md) 和 [M4 收口优化与 M5 前置计划](docs/specs/M4-收口优化与M5前置计划.md)。按下方第 10 节执行，交接时写明全部必读路径。
- 如方案与本总纲的架构红线或既有模块契约有明确冲突，列明双方条款及受影响范围，请负责人确认后再实施相关改动。
- 原 M0–M5 沿用 Gemini 实施、GPT 验收。六批稳定性改进自第二批收口起统一由 Gemini 整批实施和自测，Codex 独立验收并直接修复。已完成的实施工作保留，第二批由 Codex 接续验收。历史交接中的旧分工不再适用。
- 初验由未参与本轮实施的干净会话执行。验收包括逐项复现、验证、直接修复本阶段规格明确的问题、补回归和复测。修改后重跑受影响测试、完整 DoD 和适用真实流程，固定最终快照，由未参与实施与修复的干净会话独立复核。禁止自批。只有全部通过并获得独立 `APPROVE` 才交接下一阶段。架构冲突按第 9 节处理。

## 1. 项目定位与架构红线

**PaperFlow** 是全流程本地优先 AI 科研写作系统的 **引擎 A（上游伴侣与下游 Rebuttal 工作台）**。
它与原版 **Papilot（引擎 B，负责后期 LaTeX 可视化精修与排版级 Diff）** 构成双引擎协作体系，并通过 **共享本地 MCP Server** 打通本机 Agent CLI（Codex、Antigravity、Claude Code 等）的文献与数据核验能力。

### 绝对禁止事项（Non-Goals / Hard Constraints）
1. **严禁实现 Tab 补全**：系统是纯异步、意图驱动的工作台（v1 为段落槽位级交付，v2 为 Document-First 整章/文档级 Worktree Diff 交付），不做打字时毫秒级续写。
2. **严禁魔改或复制 Papilot 源码**：Papilot 作为外部独立二进制/服务通过目录与 Git 分支交接，绝不侵入其代码库。
3. **严禁手搓底层解析/转换引擎**：
   - 学术 PDF 解析必须调用 `PyMuPDF` / `Docling`；
   - 文档格式转换（MD ↔ DOCX / MD → TEX）必须调用 `Pandoc`；
   - 修订对比 PDF 必须调用 `latexdiff`；
   - 向量索引必须使用 `sqlite-vec` + `FTS5`。
4. **严禁构建双向 LaTeX → Markdown 同步**：期刊模板迁徙是**单向闸门**。仅在第 5 节的迁徙清单全部通过后，该期刊分支的 `.tex` 才成为真源。
5. **严禁在检索与索引层消耗大模型 Token**：PDF 解析、切片、ONNX 本地 Embedding（`fastembed`）和混合检索必须 100% 零 Token 在本地完成。
6. **严禁直接以写入模式打开 Zotero 的 `zotero.sqlite`**：文献同步必须只读读取 Better BibTeX 导出的 `.bib` / JSON 或指定本地 PDF 目录，避免 Windows 文件锁冲突。

---

## 2. 技术栈与编码规范

- **核心后端 / CLI / MCP**：Python 3.12+，使用 `uv` 管理环境与依赖。
  - CLI：`Typer` + `Rich`
  - 模型与契约：`Pydantic v2`（所有核心数据结构必须与 `schemas/` 下的 JSON Schema 保持一致）
  - 数据库：`sqlite3`（开启 `WAL` 模式）+ `FTS5` + `sqlite-vec`
  - MCP：`FastMCP`（`mcp` 官方 Python SDK）
  - 确定性文本校验：`rapidfuzz`
  - Word OOXML 解析：`python-docx` + `lxml`
  - Web API（阶段 1B）：`FastAPI`（薄封装，禁止在路由层写核心业务逻辑）
- **前端（阶段 1B）**：TypeScript + React + Vite + Tailwind CSS。工作台使用浅灰分层、白色正文与蓝色交互强调色。
- **Windows-First 兼容性红线**：
  - 所有文件读写必须显式指定 `encoding="utf-8"`（严禁依赖系统默认编码）。
  - 路径处理一律使用 `pathlib.Path`，严禁硬编码 `/` 拼接或依赖 POSIX 专属符号链接/Shell 命令。
  - 调用外部命令（`pandoc`、`papilot`、`git`、`latexdiff`）必须使用 `subprocess.run([...], shell=False)` 并先通过 `shutil.which` 做明确的可执行文件检查与友好报错。

---

## 3. 核心业务契约与防幻觉机制

### 3.1 仓库边界分离
- 本仓库（`paperflow/`）只包含工具源码与测试夹具（`tests/fixtures/`）。
- 用户论文数据全部位于目标论文目录的 `.paperflow/`、`artifacts/`、`prewrite/`、`draft_md/`、`manuscript/`、`submissions/`、`rebuttal/` 中。所有 CLI 命令接受 `--workspace <path>`（默认当前目录）。
- **主稿目录与旧稿只读兼容（v2.0）**：v2.0 Document-First 默认主稿目录为 `manuscript/`（`manuscript/paper.md` 或分章 `.md`）。若工作区仅存在 v1 的 `draft_md/draft.md`（及 `prewrite/outline.yaml`）而尚未创建 `manuscript/`，v2 工作台仅以只读/兼容审视模式识别旧稿，不自动改写 `draft_md/draft.md` 与 `prewrite/outline.yaml`；仅在用户显式触发迁徙后才复制到 `manuscript/` 并保留原 v1 文件以便回退。

### 3.2 确定性校验围栏（核心护城河）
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
- **核验完成与非阻塞原则**：既有 CLI/MCP 槽位路径保留两步核验（逐张签发后调用第 4 节 `finalize_slot_audit`）；v2.0 工作台（见 `docs/specs/05_paperflow_v2_redesign.md` §3.3 与 `docs/specs/v2_api_contract.md` §7）将核验收敛为基于论断绑定 `fact_fingerprint` 语义容错的后台非阻塞异步批注（`audit_annotations`，状态 `verified | warning | mismatch | risk`），**严禁阻断保存、起草、接受 Diff 或导出**。

### 3.3 人类控制权与反疲劳熔断（v1 槽位路径适用范围）
> **适用范围边界**：本节槽位预算、首尾句锁死围栏与 `allowed_refs` 白名单强约束仅适用于 **v1 槽位模式工作区及 CLI/MCP 槽位命令**（`pf outline compile`、`pf agent expand`、`pf mcp serve --slot <slot_id>`）。在 **v2.0 Document-First 模式**（`manuscript/`）下，不实行切片预算与围栏锁定，人类控制权通过 Git Worktree 沙箱、块级视觉 Diff 与三方合并（`Accept / Reject / Undo`）保障。

- **槽位预算**只计围栏内扩写正文，排除锁定的首尾句。校验器按槽位语言自动选用配置口径：英文按空白分词，上限 280 词；中文按去除空白后的字符数，上限 450 字。中英混写按槽位声明的主语言计数。配置的 `word_budget` 高于对应上限，或正文超过该槽位预算，均拒绝编译。
- **首尾句锁死围栏**：人类在 `outline.yaml` 中写定的 `topic_sentence` 与 `closing_bridge` 位于 `% SLOT_START` / `% SLOT_END`（或 Markdown 注释围栏 `<!-- SLOT_START: id -->`）之外，Agent 扩写脚本与校验器必须检查围栏外文本哈希，**一旦篡改直接报错拦截**。
- **基线哈希**以人类批准的围栏外文本为准。计算前将 CRLF、CR 统一为 LF，保留其余字符。只有人类显式采纳保护区修改后才刷新基线；Agent 扩写或导入 Word 时不得自动刷新。
- **文献入口与出口**共用 `outline.yaml` 中该槽位的 `allowed_refs`。扩写后确定性提取正文中的 Pandoc 引用键（含 `[@citekey]` 和组合引用），与本版本已签发卡片中的文献键取并集。任一键越界即退回任务，列明违规键。Phase 1A 通过 MCP 授权与此项出口检查执行约束，不引入操作系统级 Agent 读盘沙箱。

---

## 4. 共享本地 MCP 工具契约（`src/paperflow/mcp_server/server.py`）

MCP Server 同时服务于引擎 A 与原版 Papilot 中的本机 Agent CLI，必须稳定提供以下原子工具：

槽位任务由服务端绑定工作区和当前 `slot_id`，从该工作区的 `outline.yaml` 读取白名单。检索、读页、渲染页图、签发文献卡、同步 BibTeX 均须先校验权限。调用方提供的筛选条件只能缩小范围。槽位上下文缺失时应报错，空白名单表示未授权任何文献。（注：以上槽位绑定与白名单约束适用于 v1 槽位上下文与 `finalize_slot_audit`；v2 Worktree 文档起草任务使用工作区级只读检索能力时不受 `slot_id` 围栏限制。）

1. `search_library(query: str, allowed_refs: list[str] | None = None, top_k: int = 5)`：本地 FTS5 + sqlite-vec 混合检索，返回片段、cite_key、精确页码及相关性得分。
2. `read_ref_page(cite_key: str, page: int, render_image: bool = False)`：返回指定文献该页的完整清洗文本；若 `render_image=True`，懒渲染 PNG 并返回本地路径供多模态 Agent 查看图表。
3. `get_asset_fact(asset_id: str | None = None, query: str | None = None)`：升级后的 MCP 按 SQLite 的 `metrics_manifest_state` 已提交记录识别 v2，并用新的只读事务读取该记录的 `manifest_json`。没有 v2 记录时使用锁定的 `artifacts/results_manifest.json` 及其 v1 门禁。磁盘镜像不参与模式判定。`pf assets` 始终面向 v1 清单。
4. `emit_evidence_card(card: EvidenceCardInput)`：经 `verifier.py` 硬校验后写入 `.paperflow/state.sqlite` 并返回签发结果或拒签原因。
5. `sync_bibtex(cite_keys: list[str], target_bib: str)`：从 Zotero/BBT 源库精准同步引用条目到指定 `.bib` 文件。
6. `finalize_slot_audit(slot_id: str, content_hash: str)`：核对绑定槽位并由服务端从当前正文重算哈希。仅当版本一致、第 3.3 节白名单检查通过、正文所有引用均有本版本已签发的对应文献卡，且至少有一张本版本已签发的橙卡时，才标记本轮核验完成。失败时返回具体原因和缺项；正文变更后旧版完成记录不得沿用。

---

## 5. 分阶段开发纪律（严格按序推进，禁止越级）

- **Phase 1A（当前唯一聚焦目标 — 无界面 CLI 内核 + 共享 MCP）**：
  1. `pf init` 与 `schemas/` + `core/db.py` 建表；
  2. `engines/refs.py` + `engines/verifier.py` + `mcp_server/`（Zotero/PDF 本地库与硬校验）；
  3. `engines/assets.py`（实验数据注册清单）；
  4. `engines/word_bridge.py`（带段落书签的 Word 导出，批注与修订按第 7.2 节回流为待审批提案）；
  5. `engines/outline.py` + `engines/migrator.py`（槽位起草校验、Pandoc 期刊模板迁徙与 Papilot 分支交接）。

  **期刊模板迁徙验收清单**（第 5 步，针对实际目标模板逐项执行）

  - 在候选投稿分支生成 LaTeX，记录 Pandoc 版本、期刊模板版本（如有）及模板文件哈希。
  - 自动核对迁徙前后的公式、图、表和引用数量，列出有差异的对象及位置。
  - 编译目标模板，检查退出状态及最终编译日志中的未定义引用、缺失文献键等警告，核对交叉引用已解析。
  - 记录交接 Git commit 和 Papilot 启动命令，实际验证 Papilot 能加载该分支。任一项失败或未验证，保留原 Markdown 草稿及其真源地位，逐项报告卡点。

  *注意：在 Phase 1A 的所有核心测试在 `tests/fixtures/` 上全部跑绿前，严禁开始编写 `web/` 前端代码！*
- **Phase 1B**：补齐 `src/paperflow/api/`（FastAPI）与 `web/`（本地工作台）。
- **Phase 2**：实现 `engines/rebuttal.py`（审稿意见任务板、`latexdiff` 对比稿、SyncTeX 行号刷新）。
- **Phase 3**：实现 `desktop/` 极薄外壳，集成 `web/` 与原版 `Papilot`。

---

## 6. 任务交付与验收标准（Definition of Done）

每次完成一个模块或任务，Agent 在汇报完成前**必须**本地执行并全部通过：
```bash
uv run ruff check src tests
uv run mypy src
uv run pytest -q
```

### Codex 验收通过后必须提交并推送

- 每次 Codex 验收通过后，由负责交接的 Codex 主会话在交接或收尾前执行 `git commit` 和 `git push origin HEAD:refs/heads/<当前分支>`。需要独立复核时，先取得同一快照的独立 `APPROVE` 并归档。此规则也适用于最后一批。Gemini 自测、只读复核及 `REQUEST_CHANGES` 阶段不触发推送。
- 核对分支、远端、批准快照及暂存差异，只提交本次验收范围内的改动、测试、文档和脱敏证据。保留无关工作，不提交凭据、私人稿件或本机缓存。已提交的快照不重复创建空提交。
- 推送后用 `git ls-remote origin refs/heads/<当前分支>` 核对远端完整 SHA 与本地 `git rev-parse HEAD` 一致。交接给出分支、GitHub 提交链接、完整 SHA、工作区状态与批准证据路径，下一阶段基于已推送提交。历史快照保留验收时的原始 HEAD 与差异。
- 推送失败时保留本地提交，说明原因与未同步状态，核验成功后再交接。禁止强推、自动合并或发布 Release。用户当次明确另有指示时按其指示执行。

### 提交规范
- 保持单次改动聚焦单一模块；新增任何 JSON/YAML 字段必须同步更新 `schemas/` 与 `core/models.py`。
- 涉及解析器（PDF、Word OOXML、BibTeX）的逻辑，必须在 `tests/fixtures/` 中编写对应的回归测试，不得仅用 Mock 字符串糊弄通过。
## 7. 关键实现红线（防 AI 自由发挥）

### 7.1 本机 Agent CLI 与多 Runner 调度规范（`core/agent_runner.py` / `agents/`）
- **严禁引入任何云端大模型直连官方 SDK 包**（如 `openai`、`anthropic`、`google-genai`），不得强制要求用户配置云端 API Key。
- 必须优先通过配置文件（`.paperflow/runtime.yaml`）中可切换的本地命令模板调用本机已登录的 Agent CLI（例如 `codex exec`、`claude -p`、Cursor CLI 等），通过 `stdin` 或临时提示词文件传参，捕获标准输出与退出码，并支持超时与进程树中止控制；按 `docs/specs/05_paperflow_v2_redesign.md` §3.5 与 `docs/specs/v2_api_contract.md` §1，允许在 Milestone 4 通过轻量 HTTP 客户端（如 `httpx` 或标准库）提供可选的 `OpenAICompatibleApiRunner` 作为 CLI 环境不稳定时的用户自选备选。
- **前端构建安全红线**：`web/` 构建产物（含后续引入的 `shadcn/ui` 与 `Tiptap`）必须始终满足 `src/paperflow/api/errors.py` 的严格 CSP（`style-src 'self'`，禁止 `'unsafe-inline'` 与 `'unsafe-eval'`）。

### 7.2 核心枚举与字段锁死（未写入 `schemas/` 前以此为准）
- **证据卡 `status` 枚举**：严格限定为 `"green" | "yellow" | "red" | "orange"`。
- **事实错误维度 `error_category` 枚举**：`"numeric" | "polarity" | "causality" | "target" | "scope" | "definition" | "synthesis_risk" | "none"`。
- **Word 导出锚点（`engines/word_bridge.py`，v1 槽位路径）**：导出导师审阅版 `.docx` 时，在 v1 槽位工作区使用 OOXML `w:bookmarkStart` / `w:bookmarkEnd`（书签名 `pf_slot_<slot_id>`）包裹每个槽位段落，严禁将槽位 ID 印在正文中（Milestone 5 将接入 Document-First Markdown 锚点并入统一 Diff 视图）。
- **Word 回流**：将批注（`comments.xml` 及正文中的范围标记）和修订（`w:ins` / `w:del`）提取为待审批提案。按书签范围关联所有受影响槽位，包括跨段批注和合并段落。书签丢失时，使用导出版本的文本做模糊定位；无法可靠定位或有多个歧义候选时标记 `unmapped`，原样保留意见和修订内容供人工处理。
- **提案采纳**：人类确认后才更新草稿。涉及锁定首尾句时，同步更新 `outline.yaml` 的对应句子，并按第 3.3 节显式刷新基线哈希。

### 7.3 Windows + SQLite 坑点防呆
- 加载 `sqlite-vec` 前必须显式调用 `conn.enable_load_extension(True)`，加载完毕后立即 `conn.enable_load_extension(False)`；启动自检命令 `pf doctor` 需验证 `sqlite-vec`、`pandoc`、`git` 与 `papilot` 可用性。

## 8. 模块详细规范索引（按需阅读，禁止盲写）
开发对应模块前，**必须先读取**以下文档与契约文件：
- 数据结构变更 → 先读 `schemas/*.schema.json`
- 数据库与本地文献引擎 → 先读 `docs/specs/01_refs_and_mcp.md`（若尚不存在，先起草简短设计方案请用户确认后再写代码）
- Word 导师双向回流 → 先读 `docs/specs/02_word_bridge.md`

## 9. 不确定性处理规则
- 遇到架构边界模糊、外部依赖在当前 Windows 环境不可用、或测试失败超过 2 轮时，**立即停止修改**，清晰列出阻塞点与 2 个备选方案交由用户拍板，禁止私自降级功能或删改测试用例以强行通过 `pytest`。

## 10. 审计后稳定性改进与逐批交接

优先把已有能力打磨到真实用户能够稳定使用，暂缓扩展科研功能。以 [改进计划](docs/specs/06_paperflow_stability_plan.md) §3 的 28 项为验收清单，沿用 v2.0 基础规格、M0 契约和本总纲红线。下列批次独立于 M0–M5 编号。

| 批次 | 主要任务 | 审计编号 |
|---|---|---|
| 第一批 | 稿件保护、凭据安全、核验可信度 | 01–05 |
| 第二批 | Agent 管理中心、自动发现、登录复用和浏览器授权 | 06–11、23、26、27 |
| 第三批 | 全文写作、上下文、重试及任务管理 | 12–14、25 |
| 第四批 | 文献检索、实验数据、图片多模态 | 17–19 |
| 第五批 | Word、LaTeX、审稿回复 | 15、16、20 |
| 第六批 | 新建论文、Demo、使用指南与正式发布验收 | 21、22、24、28 |

- **一次任务只执行一批。** 开工核对分支、快照、未提交改动和上一批验收记录。保留作者已有工作，按编号复现并补回归，禁止跨批顺带实现。测试使用临时论文与脱敏材料，不擅自变更真实账号或外发稿件。
- **Gemini 整批实施，Codex 验收到可推进。** Gemini 负责计划 §2 两列全部交付物、自测与留证。Codex 独立验证整批，直接修改本批前后端、契约、测试、构建和文档，补齐缺失能力并解决发现的问题。不得仅列问题或将可自行修复的缺陷退回 Gemini。禁止并发写同一工作区。
- **独立复核与真实证据。** Codex 修复后按 §0 复测，优先在当前窗口调度不继承对话的干净 Codex 子智能体复核同一快照。主会话暂停写入。复核发现可修问题，由 Codex 继续修复、复测并重新独立复核。无隔离能力时才另交干净窗口。按计划 §2 留证，区分程序发现、账号授权与实际调用，核验写盘、证据来源和最终导出物。
- **每次对外交接只贴一个完整可复制提示词。** Gemini 完成交本批 Codex 验收与修复。整批独立 `APPROVE` 并完成第 6 节 GitHub 同步核验后按计划 §6 贴出下一批 Gemini 整批实施提示词，写明批次、编号、职责、实际快照、证据路径、验收和停止条件。贴完停止，不自动进入下一批。第六批按下条收尾。
- **阻塞与收尾。** 阻塞时给出 `REQUEST_CHANGES`、复现证据、待决事项和本批续修提示词，遵守第 9 节。第六批通过后汇总 28 项结论、版本、安装包哈希、实测覆盖与遗留风险，停止交接。

## PaperFlow v2.0 重构强制约束（All Agents Must Follow）

1. **唯一权威入口**。重构计划见 `docs/specs/05_paperflow_v2_redesign.md`，UI 像素与交互基线见 `docs/specs/ui_prototype_v2.html`。已冻结接口和数据契约按计划引用的 M0 技术契约执行。
2. **视觉铁律**。仅使用 Papilot 式浅色三层中性灰 `#F5F6F8` / `#FAFAFB` / `#FFFFFF` 与单主蓝 `#2563EB`。v2.0 不提供深色模式。图标全部使用 `lucide-react` 单色线性图标，禁止系统 Emoji。禁止左侧 PDF 垂直悬浮工具条，连续论文章节内的段落无卡片边框。
3. **CSP 红线**。严格遵守 `src/paperflow/api/errors.py` 的 `style-src 'self'`、`font-src 'self'`。生产前端禁止 `style={{...}}`、外链字体 CDN 和运行时 `<style>` 注入。样式通过构建期 CSS 发布。
4. **术语红线**。主界面禁止出现 `slot`、槽位、`E1`、`E2`、`manifest`、`ERR_MANIFEST_CHANGED`、`pf doctor`、`MCP`、`sqlite-vec`、`FastEmbed` 等内部术语。面向写作者的文案以计划 §1.2 的映射表为准。
5. **真实接口与零 Mock**。当前阶段已有的能力必须真实接线。M2–M4 后端能力落地前只显示诚实空态或引导。原型示例仅供视觉和交互核对，禁止硬编码数据冒充生产结果。
6. **图片双轨**。M4 为 §3.1 的目标论文工作区补充 `figures/` 目录，图片使用不可变 `fig:<slug>` 引用键和动态 `Fig. N` 显示编号。禁止把 `Fig. 1` 等展示编号用作存储键。
7. **分阶段推进**。严格按 M1 → M2 → M3 → M4 → M5 执行，禁止跨阶段修改。每阶段须通过对应 DoD、§6 的全仓回归及独立验收，方可进入下一阶段。
8. **Windows 换行符保真**：`worktree.py` 与 `drafting.py` 写盘与提交 Git 索引时须保留目标文件原有的 CRLF/LF 换行习惯，禁止无条件把 CRLF 稿件改写为 LF；LF 归一化仅用于 SHA-256 计算、块切分与内部 `git merge-file`。
9. **资源边界与只读核验沙箱**：HTTP 上传（如图库/实验表）与压缩包解析（XLSX）必须在路由读取与解压层执行显式字节/尺寸上限；`/fact-check`、`/reviewer-attack` 等非 Worktree 核验任务调用本机 CLI 时必须启用只读沙箱或默认拒绝写入的权限拦截，并校验主稿哈希不被改写。
10. **M4 收口与 M5 前置纪律**：进入 Milestone 5 前按 [M4 收口优化与 M5 前置计划](docs/specs/M4-收口优化与M5前置计划.md) 完成 Batch A/B 硬修复与回归，暂缓与 M5 视图重构重合的大规模前端/跨引擎拆解；实施 M5 时优先打通 `word_bridge`/`word_review`、`migrator`、`Rebuttal` 与 `Review` 统一 Diff 四条主干断链。
