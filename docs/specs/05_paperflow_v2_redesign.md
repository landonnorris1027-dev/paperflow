# PaperFlow v2.0 全面重构方案（v2.1 终稿 · Document-First & Worktree Diff 架构）

> **适用范围与过渡说明**：本文记录 v2.0/v2.1 既有架构与 UI 行为基线；文中“Gemini 4 Hydrogen / GPT-6.2 Sol 协同分工”及旧导航、强依赖 Papilot 的规划为历史口径，当前工程治理、智能体分工与调用限制、GitHub Flow、CI/CD、发布与未来 P1–P7 目标统一以 [AGENTS.md](../../AGENTS.md) 与 [docs/specs/07_paperflow_product_roadmap.md](07_paperflow_product_roadmap.md) 为准；既有契约与行为描述继续有效，既有接口在对应迁移 PR 合并前保持兼容。

**视觉与交互基线**为 [docs/specs/ui_prototype_v2.html](ui_prototype_v2.html)。后续 Agent 以 [docs/specs/05_paperflow_v2_redesign.md](05_paperflow_v2_redesign.md) 为唯一重构计划入口，以 [M0 API 冻结契约](v2_api_contract.md) 为既有接口、Schema、错误码和一致性协议的技术依据。

**协同分工**为 Gemini 4 Hydrogen 主执行，GPT-6.2 Sol 负责计划定稿、独立验收、定点修复和审批。

**核心目标**是把 PaperFlow 重构为围绕完整论文工作的本地写作台，解决逐段起草、界面复杂和强校验阻断写作的问题。保留本地混合检索、150 DPI PDF 物理页溯源、实验数据防篡改、Word 导师回流、LaTeX/Papilot 交接和 Rebuttal，补齐论文图片库与自动编号。

## 1. 设计哲学与六条不可违反的铁律

### 1.1 审批一票否决项

1. **整篇文档即主界面**。中央画布是一篇连续的学术论文白纸，段落之间无卡片边框、背景或分割线。主界面移除 v1 槽位卡片和 E1 编译闸门。
2. **整章或全文连贯起草**。Agent 在隔离 Git Worktree 中工作，用户可以从章节、选区或全文提出写作任务，无需逐段编译、扩写和验收。
3. **写作优先，后台核验**。B3 文献物理页核验、C1 实验数值比对和 B4 审稿风险提示使用 6px 状态点与右栏溯源。v2 核验结果、措辞变化或实验表更新均不得阻断保存、起草、接受 Diff 或导出。
4. **在论文上下文中审阅修改**。AI 起草、改写、实验数值同步和导师 Word 回流都以对应文段的 `Before / After` Diff 提交。支持逐块或批量 `Accept / Reject`、块级 `Comment` 和按接受记录 `Undo`。孤立三方合并保护作者手动修改。
5. **主界面使用写作者术语，生产构建遵守严格 CSP**。工程诊断和引擎配置归入左下角设置。React 功能图标使用 `lucide-react` 单色线性图标与构建期 CSS。仅智能体与模型提供商品牌标识可使用授权明确、随包保留来源与许可的本地 SVG。禁止系统 Emoji、`style={{...}}`、外链字体 CDN、运行时 `<style>` 注入以及 `'unsafe-inline'`、`'unsafe-eval'`。安全基线见 [errors.py](../../src/paperflow/api/errors.py)。
6. **真实接线与诚实空态**。现有能力按真实接口接线。后续阶段能力在落地前给出空态或准确的下一步引导。原型的样稿、图表、状态和交互脚本用于演示视觉与交互。生产版本从实际工作区和后端获得数据。

### 1.2 UI 术语强制清洗映射表

| 主界面禁用的内部术语 | 面向写作者的文案 |
| --- | --- |
| `slot`、`slot_id`、槽位、`SLOT_START`、围栏 | 章节、段落、选区 |
| `E1`、`CompileGate` | 移除主界面编译闸门 |
| `E2`、试运行 | AI 起草、AI 改写、生成候选、采纳合入 |
| `slot_audits`、`finalize_slot_audit`、整段验收 | 事实核验，用非阻塞侧边状态呈现 |
| 四色证据卡、`basis_type` | 引用溯源、实验数据、审稿风险，用 6px 状态点呈现 |
| `manifest`、`results_manifest.json`、`ERR_MANIFEST_CHANGED` | 实验数据表。v2 表更新时提示「实验表已更新，一键生成同步 Diff」 |
| `F1`、`W9`、`R2`、`PHASE 2`、`outline.yaml` | 主界面清除研发代号。出口使用「导师审阅 (Word)」「Papilot / LaTeX」 |
| `pf doctor`、`MCP`、`sqlite-vec`、`FastEmbed` | 归入设置的「环境诊断」「索引与资料库」「AI 引擎」 |

## 2. 视觉规范与信息架构

### 2.1 Papilot 式浅色三层中性灰

- `index.html` 保持 `color-scheme: light`，`styles.css` 仅提供浅色工作台样式。v2.0 产品周期内禁用深色主题、`.dark` 分支和主题切换入口。
- 桌面背景 `#F5F6F8`，左栏 `#FAFAFB`，顶栏及论文纸张 `#FFFFFF`。居中纸张按原型取 `760px` 最大宽度，属于终稿的 `760–780px` 范围。桌面内边距 `48px 56px`，外缘 `1px solid #E5E7EB`，配轻阴影。普通段落连续排布。
- 唯一主强调色为 `#2563EB`。悬停 `#1D4ED8`、浅激活底 `#EFF6FF`、细边 `#BFDBFE`。用于主按钮、当前章节、交互激活和输入焦点。核验状态色用于 6px 小圆点，接受和拒绝动作分别使用绿、红。`verified` 用 `#16A34A`，`warning` 或实验数据用 `#2563EB`，`risk` 用 `#D97706`，`mismatch` 用 `#DC2626`。原型的 Diff 增删底色、高亮摘录、图号徽章和选区工具条属于各自的局部交互。
- UI 使用本地无衬线栈 `ui-sans-serif, -apple-system, BlinkMacSystemFont, "Segoe UI", "PingFang SC", "Hiragino Sans GB", "Microsoft YaHei", sans-serif`。正文默认学术衬线 `Georgia, "Times New Roman", "Songti SC", "STSong", "Noto Serif CJK SC", SimSun, serif`，按原型使用 `16px`、`1.82` 行高。可切换无衬线正文为 `15px`、`1.78` 行高。入口仅在「设置 → 外观与排版」，偏好存入 `localStorage`。
- 以现有 React + TypeScript + Tailwind CSS v4 为基础，M1 采用 shadcn/ui 风格组件和编译期样式，M2 接入 Tiptap。定位、焦点、状态及尺寸使用静态 CSS 类和样式表，组件库也必须通过实际生产 CSP 验证。CSS、脚本、字体等遵循 `errors.py` 的同源策略，图片仅使用策略允许的来源。

### 2.2 三栏布局与交互

工作台面向桌面浏览器与 Electron。Electron 最小窗口为 `760×550`。内容区小于 `1024px` 时，左栏使用可收起的抽屉，右栏覆盖画布，保留正文与主要操作的访问入口。

- **44px 顶栏**。左侧提供左栏收放和「写作｜Diff 审阅 (N)｜审稿回复」三切。右侧提供「导师审阅 (Word)」「Papilot / LaTeX」及右栏收放。计数来自真实待审阅数据。
- **左栏**。桌面宽度按原型为 `260px`，以 `Ctrl/Cmd + \` 收放。顶部单层「大纲｜资料｜任务」，栏内一个滚动容器。大纲定位章节，任务显示支持查询的真实任务，M1 只按已知的作业 ID 查询，缺少 ID 时显示空态。页脚常驻本地引擎状态和「设置」，状态取真实检测结果。设置收纳外观排版、AI 引擎与模型、索引与资料库及环境诊断。
  - **文献库（PDF）**显示真实文献和已有核验状态，选中文献或引用后在右栏读物理页。
  - **实验数据表（CSV/资产）**展示指标和可用的锁定状态，M1 使用现有只读资产查询，M4 增加真实导入和编辑。
  - **论文图片库**展示缩略图、动态 `Fig. N`、稳定键、上移/下移和 `@` 挂接动作。M1 展示空态，M4 接入实际图库。
- **中央画布**。连续白纸，章节悬停或选中只在左页边距显示 2px 蓝线和轻量起草/改写入口。严禁左侧 PDF 垂直悬浮工具条。划词工具条提供「批注修改」「学术润色」「核验引用」，**必须脱离文档流悬浮定位在选区右下角**（近选区末尾且防视口溢出，严禁以文档流或顶部吸顶块把论文白纸往下挤压）；M3 支持五色分组批注（黄/蓝/绿/红/紫为自由任务分组标签，同色批注可打包联合派发），批注编写与列表**已确定采纳方案 A（由右侧边栏「批注」页签承接）**，中央始终保持纯净白纸不挤压正文。Diff 审阅在原位置显示 `Before / After` 和对应操作。底部 `30px` 状态条呈现当前章节、字数、插图数、核验统计和快捷键，数据随各阶段真实能力开通。
- **右栏**。按 `Ctrl/Cmd + J` 收放，支持停靠、浮动、收起。桌面宽度按原型取停靠 `364px`、浮动 `376px`。生产版默认收起，原型的展开状态用于展示右栏细节。顶栏为「AI 助手｜批注 (N)｜证据溯源」（已采纳方案 A，点击「批注修改」自动展开右栏并切到「批注」页签），附新建对话、停靠/浮动切换和收起按钮。窄屏按同一信息架构收放面板，保证正文与主要操作可达。
  - **PDF 文献预览**显示文献标题、物理页码、核验状态、150 DPI PNG 与原文命中摘录。高亮和冷缓存按 §3.3 处理。
  - **实验数据表预览**以来源/指标表头展示结构化表格、误差比对、单位与 SHA-256 状态。资料类型须准确，CSV 使用自己的预览头。
  - **论文图片预览**以 `Fig. N`、稳定键及文件信息为专属预览头。显示原图或适当的预览图、可得的分辨率/DPI 投稿体检、可编辑图题、AI 要点说明，并提供「插入当前章节」「结合此图写作」。未测得 DPI 时显示未知。
  - **Composer**使用 1px 中性边框和蓝色焦点环。`@` 芯片可挂接选区、文献、图片或实验表。`/` 菜单按能力开放起草、润色、核验、审稿、同步指标及回复起草，附图时提供 `/describe-figure`。下方提供 Agent/Model 选择及「换 Agent 重试」。已有任务的重试保留原任务和待审 Diff。

### 2.3 主要工作流

1. **整章或全文起草**。从大纲或画布选定本章或全文，设置文献/数据范围和补充写作意图。执行时显示轻量进度、可展开日志和中止入口，候选直接进入原位置的 Diff 审阅。
2. **划词批注与分组**。在不同文段添加带颜色标签的批注，同色或指定批注可一次派发给 Agent，在同一 Worktree 产生联合 Diff。审稿风险可一键转为输入框中的修改指令。
3. **溯源与图表复用**。点击引用、数值或图号打开对应右栏预览。在图号详情可编辑图题、插入当前章或挂接给 AI。插入与导出使用稳定键，全篇展示按当前顺序计算。
4. **顶部出口与审稿回复**。Word 导出用于导师审阅，回传批注与修订经 M5 进入统一 Diff。审稿回复采用原型的意见与回复双栏联动，论文定位、修改 Diff 和证据可由工作台画布及全局右栏承接。「Papilot / LaTeX」生成候选投稿分支和交接产物，验收通过且检测可用时提供 Papilot 唤起。

## 3. 后端架构与数据契约

### 3.1 Git Worktree 与孤立三方合并（M2，`src/paperflow/worktree.py`）

- 在 `.paperflow/worktrees/<task_id>/` 创建隔离 Git Worktree，记录基础 HEAD 与文档版本。主稿含未提交内容时，在隔离索引生成以当时 HEAD 为父提交的稿件快照，任务提示词与 Worktree 使用同一版本。Agent 在该目录内修改论文文件。工作区级 MCP 只读工具提供检索、读页和资产事实，沿用 [M0 契约 §1](v2_api_contract.md#1-设计裁决与兼容基线) 的 v1 写权限边界。M4 扩展图库只读工具。
- 完成后生成带基线的 `BlockDiffDocument`，任务状态与 Diff 审阅状态独立。Accept 纳入当前未提交的人类编辑，在隔离区计算三方合并，通过版本、真实索引和引用校验后发布 Git 提交。冲突保留现场和人工编辑，由用户处理。Accept/Undo 的隔离索引、CAS、持久发布日志和故障恢复完全沿用 [M0 契约 §6](v2_api_contract.md#6-worktree-diff-schema-与孤立三方合并回滚契约-待-milestone-2-实现)。
- 支持逐块/批量 Accept、Reject、块级 Comment 与安全 Undo。任务取消、失败或终结按契约回收受控进程树和临时 Worktree，保全待审候选、已提交结果和发布恢复所需数据。

### 3.2 文档协议与整章起草（M2，`src/paperflow/drafting.py`）

- `manuscript/paper.md` 或 `manuscript/` 分章 Markdown 为主稿，锚点采用 `<!-- pf:sec=<section_id> -->`。Tiptap 与 Markdown 同步并防抖保存，支持大纲跳转。`GET /api/document` 返回 `source_mode`、`read_only`、`sections[]` 和 `doc_sha256`。保存携带 `expected_doc_sha256`，多文件模式携带目标 `file_path`。
- 仅有 `draft_md/draft.md` 与 `prewrite/outline.yaml` 时进入旧稿只读兼容态。用户显式确认 `POST /api/document/migrate` 后才复制到 `manuscript/`，旧稿留作 v1 回退。v1 CLI/MCP 槽位预算、围栏、白名单与核验门禁依照 `AGENTS.md` 保留。
- Prompt 结合全文大纲、前章摘要、关联合规资料和锁定数据。超长章节确需按小节续写时，串行传递前文末尾 300 词及术语一致性清单。普通章节整章执行。
- M2 起按 [M0 数据迁移契约](v2_api_contract.md#3-工作区状态存放与数据库迁移回滚方案) 维护 `system_meta.v2_schema_version` 并增量建表。v1 `system_meta.schema_version` 保持 `"1"`。在维护排他窗口验证 WAL 一致性备份与结构，降级先保全最新状态。M2 持久化 `agent_tasks` 及 Worktree 相关表，M3 增加核验及划词批注表，M4 增加实验表和图库表。图库是 v2.1 的 M4 补充项，沿用同一迁移与归档边界。

### 3.3 非阻塞异步核验（M3，`src/paperflow/audit_async.py`）

- Diff 产出或保存防抖 2 秒后在后台核验，通过 SSE 发送版本化事件，持久化 `audit_annotations`。状态为 `verified | warning | mismatch | risk`，任何核验失败均不阻断保存、起草、接受 Diff 或导出。
- `fact_fingerprint` 按 [M0 Audit Annotation 契约 §7](v2_api_contract.md#7-audit-annotation-schema-与论断绑定-fact_fingerprint-待-milestone-3-实现) 绑定论断。引用、数字及单位、否定极性都与实体主宾顺序、关系、限定条件共同校验。只有事实结构和证据版本一致且批注可唯一重锚时，标点或非事实润色才复用已核验结果。数字、引用、极性、关系、实体绑定、证据版本改变或不可靠重锚均后台复核，过期结果丢弃。SSE 游标、快照与过期事件处理沿用冻结契约 §5。
- PDF 文本来自实际命中窗口的 `matched_pdf_excerpt`。页图沿用 `GET /api/refs/{cite_key}/pages/{page}/image`，冷缓存先 `POST /api/refs/{cite_key}/pages/{page}/render`，再读取 150 DPI PNG。高亮框以最终页图坐标归一化并正确处理旋转和裁切。缺图或无法定位高亮时继续展示可用的原文摘录。

### 3.4 实验数据表与温和同步（M4，`src/paperflow/metrics.py`）

- `POST /api/metrics/import` 接受 CSV、Excel 和 JSON，`PATCH /api/metrics/tables/{table_id}` 进行有版本校验的编辑。表和行使用稳定 ID，保留数值、单位及统计口径，契约见 [M0 §8.2](v2_api_contract.md#82-实验数据表sqlite-事务真源--paperflowresults_manifestjson-物化发布-待-milestone-4-实现)。
- v2 以 SQLite `metrics_tables`、`metrics_manifest_state` 为事务真源。提交后串行物化 `.paperflow/results_manifest.json`，按已提交版本自愈。MCP `get_asset_fact` 在新的只读事务中按已提交状态识别 v2。无 v2 状态时回退锁定的 v1 `artifacts/results_manifest.json`。`pf assets` 始终读写 v1 清单，保留相应门禁。
- 变更后按 `affected_references[]` 提示受影响的正文数值，作者点击「一键生成同步 Diff」时调用 `POST /api/metrics/sync-diff`。v2 同步通知不恢复 `ERR_MANIFEST_CHANGED` 写作闸门。

### 3.5 多 Agent 调度与技能（M2–M4，`src/paperflow/agents/`）

- M2 通过当前配置的本机 CLI 执行最小任务集并支持 `Abort`。M3 扩展划词批注派发、核验和权限应答。M4 提供 `CodexCliRunner`、`ClaudeCodeCliRunner`、`CursorCliRunner` 及用户自选 `OpenAICompatibleApiRunner`。CLI 仍为默认路径，API 备选仅使用轻量 HTTP 客户端，按需配置 Base URL、API Key 和模型。保持 Windows 进程树中止与 stdout/stderr 流，严禁引入云模型官方 SDK 或要求所有用户提供 API Key。
- 任务与进度持久化，使用 `POST /api/tasks/{task_id}/abort` 和 `POST /api/tasks/{task_id}/retry`。重试的 `runner`、`model`、`instruction` 放入 JSON 请求体，来自 [M0 §8.3](v2_api_contract.md#83-多-agent-任务与-skillsagenttasksqlite-agent_tasks)。
- 保留契约的六个核心技能 `/draft-section`、`/polish`、`/fact-check`、`/reviewer-attack`、`/sync-metrics`、`/rebuttal-draft`。图片联动提供 `/describe-figure`，作为带稳定图片键的自定义指令提交（`skill="custom"`），由图库 MCP 获取真实图片，复用现有任务契约。

### 3.6 论文图片库与双轨自动编号（M4，`src/paperflow/figures.py`）

- 支持拖拽上传 PNG、JPG、SVG、PDF 至目标论文工作区 `figures/`，SQLite `figures` 持久化文件位置、图题、必要的图片元数据、图库顺序与不可变 `fig:<slug>` 键。文件读取和写入按工作区路径边界校验，上传、删除和调序须通过真实数据回读验收。
- 稳定键用于 Markdown 引用（如 `[Fig:fig:arch]`）、AI 挂接及存储，`Fig. N` 是显示编号。原型以持久化图库顺序计算编号，上移/下移后全篇引用徽章、缩略图和预览同步重编号。导入已有主稿时，如尚无图库顺序，可按正文首次引用顺序初始化。缺失或删除的键保留可识别的未解析状态。
- M4 新增计划接口 `GET /api/figures`、`POST /api/figures`、`PATCH /api/figures/{key}`、`PUT /api/figures/reorder`、`DELETE /api/figures/{key}`、`GET /api/figures/{key}/file`，以及工作区级只读 MCP 工具 `list_figures()` 和 `get_figure(fig_key)`。这六项 HTTP 操作为 v2.1 M4 补充，既有冻结路由和计数继续按 M0 口径引用。
- Word 映射使用带动态编号的图注，LaTeX/Papilot 使用 `\label{fig:...}` 与 `\ref{fig:...}`。M4 在夹具中核对编号、图注及标签映射，M5 以实际导出和候选分支核对端到端编号与资源收录。

### 3.7 零配置 Demo 与按需依赖（M5）

- 在现有 `pf` CLI 下新增 `pf demo`，Web「体验示例论文」使用计划中的 `POST /api/demo/bootstrap`。示例工作区含一篇三节论文、三份轻量开放 PDF、一张 CSV 实验表、示例插图与可追溯的预生成核验及 Diff 样本。示例必须有独立工作区与明确标识，正常工作区保留其实际资料和状态。
- `pf doctor` 细分核心与可选依赖，继续支持既有诊断。Demo 无需外部 Agent CLI、Zotero、Pandoc 或 TeX 即可浏览并体验内置流程。导出时检测 Pandoc、TeX、Papilot 等所需工具，缺失时准确指引。

## 4. 分阶段实施路线图与验收

严格按 M0 → M1 → M2 → M3 → M4 → M5 推进。每阶段独立验收后进入下一阶段，并通过全仓 `uv run ruff check src tests`、`uv run mypy src`、`uv run pytest -q`。阶段涉及前端时，在 `web/` 执行 `npm run typecheck`、`npm run test`、`npm run build`，保留真实结果和阶段 DoD 证据。

### M0　基线盘点与 API 契约冻结

冻结 [§4.2 现有接口全量映射](v2_api_contract.md#42-现有-65-个业务端点--2-个-openapi-端点全量映射表) 与 [§4.3 既定新增接口](v2_api_contract.md#43-v2-新增-http-操作冻结清单每行精确对应-1-个-method--path-操作共-35-个操作)，保留原有路由、字段、错误码、SSE、Diff、Audit Schema 和迁移/回滚约定。当前后端 Web 有 59 个业务操作，桌面有 65 个业务操作，另各含 `GET` 和 `HEAD /api/openapi.json`。DoD 为现有回归通过、实现与契约逐项对齐。

### M1　前端视觉与信息架构重构

**仅改 `web/`**。保持后端 API、Phase 1A CLI 和旧页面入口映射。凡保留的交互使用现有后端数据并显示真实加载、空和失败状态。

- **Step 1 外壳与画布**。落地浅色 Tailwind Token、`typography.tsx`、`lucide-react`、`TopBar`、单层三切 `LeftSidebar`、双 Tab `RightInspector`、`DocumentCanvas`、`SettingsModal`、`WordExportModal`、`LatexExportModal`。用真实工作区和旧稿章节快照拼接只读连续画布，带 2px 悬停线。三类证据沿用各自预览头，尚无来源时显示空态。
- **Step 2 次级视图与回归**。接入 Review、Rebuttal 和资料视图。清理旧研发术语及确认已无引用的 `CompileGate`、`StatusStrip`、`SlotCard`、`SlotDrawer`。旧路由仍能到达受支持的入口。

| M1 可直接接线的能力 | 现有 HTTP 操作与关键字段 |
| --- | --- |
| 工作区、大纲与只读画布 | `GET /api/workspace`（`name`、`outline`）、`GET /api/slots`（`slots[]`、`outline_status`）、`GET /api/slots/{slot_id}`（`slot`，正文 `body`） |
| 文献、检索及物理页 | `GET /api/refs`、`POST /api/refs/import`、`GET /api/refs/{cite_key}/pages/{page}`（`image_cached`）、`POST /api/refs/{cite_key}/pages/{page}/render`（`page_num`）、`GET /api/refs/{cite_key}/pages/{page}/image`（PNG）、`GET /api/search/status`、`POST /api/search`、`POST /api/search/index` |
| 旧稿真实证据 | `GET /api/slots/{slot_id}/audits`、`GET /api/slots/{slot_id}/audits/{audit_id}/cards`。使用已签发记录，M3 增加论断绑定核验 |
| 实验资产和作业进度 | `GET /api/assets`（`assets[]`、`manifest_sha256`）、`GET /api/assets/{asset_id:path}`（`asset`，OpenAPI 路径写作 `/api/assets/{asset_id}`）、`GET /api/jobs/{job_id}`（`job`）。当前无 `GET /api/jobs` 列表；`POST /api/assets/register` 保持 v1 契约 |
| 设置 | `GET /api/doctor`、`GET /api/agent/runtime`。桌面模式才提供 `GET /api/agent/options`、`PUT /api/agent/options`、`POST /api/agent/probe` |
| Word 现有导入、导出与提案 | `POST /api/word/export`、`POST /api/word/import`、`GET /api/word/proposals`、`GET /api/word/proposals/{id}`、`POST /api/word/proposals/{id}/approve`、`POST /api/word/proposals/{id}/reject`。保留旧稿书签与审批语义 |
| LaTeX 候选迁徙 | `GET /api/migrations/options`、`GET /api/migrations`、`POST /api/migrations`、`GET /api/migrations/{migration_id}`。M5 增加唤起能力 |
| 审稿回复 | 沿用 M0 §4.2 第 45–65 项 `/api/rebuttal/...`，覆盖轮次、条目、版本预览、对比、定位、日志和导出。第 64 项为已实现的导出单条详情，现有界面使用列表和下载 |

桌面专用 Papilot 选证、v1 大纲编译和基线、旧扩写及作业控制均按 M0 §4.2 保留兼容。M1 连续文档主流程不调用 v1 编译、保护区审批或槽位扩写作为前置门禁。

**DoD**。前端三条命令及全仓回归通过，术语清零检查通过。生产构建零 JSX 内联样式、外链字体 CDN、运行时样式注入或系统 Emoji。在 `1440×900` 桌面视口和 `760×550` Electron 最小窗口留存冒烟截图，两个尺寸可正常收放栏位和访问核心动作，采集 `console.error` 和 `securitypolicyviolation`，两者均为零。无真实后端支持的稿件编辑、Worktree 列表、图片数据与核验批注保持明确空态或引导。

### M2　Worktree、Tiptap、整章起草与内联 Diff

按 §3.1–3.2 落地。新增文档读写/迁徙/大纲/章节/历史，Worktree 列表、Diff、Accept/Reject/Comment/Undo，工作区 SSE 与持久任务最小集，精确方法和路径见 M0 §4.3。

**DoD**。Agent 改 A 节且用户改 B 节时，Accept 后两个变更完整保留，冲突与中断可恢复。整章及全文起草保留连续上下文，候选在正文对应位置可审阅，旧稿仍可读、可显式迁徙，失败和中止回收临时 Worktree。

### M3　异步核验、150 DPI 溯源与划词批注

按 §3.3 接入 `/api/audit/*`、`/api/annotations/*` 及任务权限应答，复用现有页图接口。支持事实状态、三类资料联动、审稿风险转指令和颜色分组批注。

> **M3 划词批注交互修正决定（2026-12-04）**：
> 1. 划词悬浮条（「批注修改 | 学术润色 | 核验引用」）**脱离文档流悬浮定位在选区右下角**，不得使用顶部 `sticky` 块或文档流占位把论文白纸向下推挤。
> 2. 五色（黄/蓝/绿/红/紫）仅作为作者自定义的联合修改任务分组标签，无系统强制语义；UI 需明确提示“同色批注可打包一次派发产生联合 Diff”。
> 3. 批注输入卡与批注列表**置于侧边而不挤压正文**：已提供 **方案 A（右侧边栏承接）** 与 **方案 B（白纸右侧外边距旁注栏，窄屏退化至右栏）** 两个 HTML 对比原型供负责人审阅，**已确定采纳方案 A（右侧边栏承接）** 并写入前端实现，详见 [M3-批注交互决策与修改记录.md](M3-批注交互决策与修改记录.md)。

**DoD**。纯标点及事实不变的润色保留可重锚的绿标，引用或数值更改的核验状态在测试场景 3 秒内更新，主体关系变化也应重新核验。已缓存的命中页在测试场景 500ms 内读到 150 DPI PNG 和实际摘录，冷缓存覆盖渲染和摘录降级。两处不同段落同色批注可一次生成联合 Diff。全流程保持非阻塞。

### M4　论文图片库、实验表同步、多 Runner 与技能

按 §3.4–3.6 接入图库、稳定键、重编号、原图/DPI/图题、图库 MCP 与 AI 挂接。新增 Metrics 接口、既定任务单流/重试接口和图库接口，开放 Agent/Model 切换与完整技能菜单。

**DoD**。上传并调序后，全篇 `Fig. N` 动态重排且稳定键不变。Word 编号图注和 LaTeX `\label`/`\ref` 映射夹具通过。真实 CSV 可导入、引用和更新，并按受影响位置生成精确同步 Diff。中止后无孤儿进程，选择另一可用 Runner 可成功重试并保留原候选。

> **M4 收口加固与边界决定（2026-12-07）**：基于 `feat/v2-m4 @ 09726ce` 并发/安全审计与源码实审，M4 交付验收前须按 [M4-收口优化与M5前置计划.md](M4-收口优化与M5前置计划.md) 完成 **Batch A + Batch B** 收口修复（图库有界读取与 SVG 隔离、XLSX 解压防 Zip Bomb、`worktree.py` 与 `drafting.py` 协同保留 Windows CRLF/LF、Worktree Reject/Comment 发布锁与残留 `index.lock`/Step 5 自愈、只读核验沙箱、事件锁/SQLite 写锁瘦身、前端 SSE 按资源水位过滤与 `loadM2Data` 合并、Tiptap 码点与 Diff 缓存及对应边界测试）。`App.tsx`/`RightInspector.tsx` 大拆（`P2-11`）、跨引擎大抽离（`P2-13`）与 manifest 哈希字段调整（`P2-5`）明确暂缓至 M5 或 M5 收官后处理，不在 M4 收口期提前返工。

### M5　Word/Rebuttal 融合、Papilot 一键联动与 Demo

统一呈现 Word 导师回流的上下文 Diff，完成审稿意见、论文定位和回复联动。增强 Word 和 LaTeX 出口以生成正确图注及图片引用，实际验证候选分支与 Papilot 交接。提供 `pf demo` 和按需依赖指引。

> **M5 启动前置断链清单（2026-12-07 实审确认）**：M5 实施须优先打通以下 5 处主干断链（详见 [M4-收口优化与M5前置计划.md §4](M4-收口优化与M5前置计划.md#4-严重影响-m5-推进的主干断链m5-启动前首步必须解决)）：
> 1. `engines/word_bridge.py` 与 `engines/word_review.py` 解耦 `prewrite/outline.yaml` 和 `draft_md/draft.md`，原生支持 `manuscript/` 锚点与动态 `Fig. N` 图注；
> 2. `engines/migrator.py` 支持 `manuscript/` 多文件聚合、`[Fig:fig:<slug>]` 转图注与 `\label{fig:...}`/`\ref{fig:...}` 及数量对比；
> 3. `web/src/Rebuttal.tsx` 与 `agents/tasks.py`（`/rebuttal-draft`）接通主画布定位、Diff 与右栏溯源/条目回写；
> 4. `web/src/Review.tsx` 将 `WordProposal` 与 Worktree `BlockDiffDocument` 融合进统一 Diff 审阅与三方合并；
> 5. `agents/tasks.py`（`_apply_output_to_worktree`）补齐多文件 `manuscript/*.md` 下纯文本输出型 Runner 的候选落盘协议。

**DoD**。按 AGENTS.md 的迁徙清单验证实际模板，核对图片打包、公式、表格、文献、图号与交叉引用。干净环境无 LaTeX/Zotero 时，Demo 在 10 秒内可进入并体验画布、划词批注、视觉 Diff、PDF 原页和导出依赖提示。

### 4.1 M2–M5 计划 HTTP 操作速查

下列操作随对应阶段上线。请求、响应、错误码和事件细节仍以 M0 §4.3–§9 为准，图库按 §3.6 的 v2.1 扩展执行。

| 阶段与能力 | 方法和路径 |
| --- | --- |
| M2 文档与 SSE | `GET /api/events`、`GET /api/document`、`PUT /api/document`、`POST /api/document/migrate`、`GET /api/document/outline`、`GET /api/document/sections/{section_id}`、`GET /api/document/history` |
| M2 Diff | `GET /api/worktrees`、`GET /api/worktrees/{task_id}/diff`、`POST /api/worktrees/{task_id}/accept`、`POST /api/worktrees/{task_id}/reject`、`POST /api/worktrees/{task_id}/comment`、`POST /api/worktrees/undo` |
| M2 持久任务 | `GET /api/tasks`、`POST /api/tasks`、`GET /api/tasks/{task_id}`、`POST /api/tasks/{task_id}/abort` |
| M3 核验、批注及权限 | `GET /api/audit/annotations`、`GET /api/audit/annotations/{annotation_id}`、`POST /api/audit/run`、`GET /api/annotations`、`POST /api/annotations`、`PATCH /api/annotations/{id}`、`DELETE /api/annotations/{id}`、`POST /api/annotations/dispatch`、`POST /api/tasks/{task_id}/permission` |
| M4 实验数据表 | `GET /api/metrics/tables`、`GET /api/metrics/tables/{table_id}`、`POST /api/metrics/import`、`PATCH /api/metrics/tables/{table_id}`、`POST /api/metrics/sync-diff` |
| M4 多 Runner | `GET /api/tasks/{task_id}/events`、`POST /api/tasks/{task_id}/retry`，并扩展既有 Agent 选项和探测能力至 Web |
| M4 论文图片库（v2.1 补充） | `GET /api/figures`、`POST /api/figures`、`PATCH /api/figures/{key}`、`PUT /api/figures/reorder`、`DELETE /api/figures/{key}`、`GET /api/figures/{key}/file` |
| M5 Papilot 与 Demo | `POST /api/papilot/open`、`POST /api/demo/bootstrap` |

## 5. 双模型协同执行与审批

### 5.1 每阶段执行闭环

1. Gemini 4 Hydrogen（`high`，复杂阶段可用 `xhigh`）先读完整方案、原型、适用契约与源码，提交当前阶段的变更清单、真实接口映射和测试计划。
2. Gemini 按批准范围实现，亲自跑全仓回归、适用的前端构建/单测与浏览器冒烟，提交变更摘要、`git diff` 和验收证据。
3. GPT-6.2 Sol 在干净会话独立验收，M2/M3 采用 `Extra High`。核查真实接口与空态、铁律与术语、CSP 与图标、Worktree 并发和进程清理、事实指纹与非阻塞、稳定图键与动态编号、Schema/CLI 兼容以及边界测试真实性，给出 `APPROVE` 或 `REQUEST_CHANGES` 与可定位证据。
4. GPT 修复本阶段可由规格确定的问题并复测，最终快照经独立复核后贴出下一阶段可直接复制的 Gemini 提示词。涉及未裁决的架构或产品冲突按 AGENTS.md 处理。

### 5.2 交接提示词模板

**Gemini 实施**

```text
先完整读取 docs/specs/05_paperflow_v2_redesign.md、AGENTS.md 及适用的 M0 API 契约，按 docs/specs/ui_prototype_v2.html 核对视觉基线。
执行已批准的 Milestone X。先列变更文件、真实 API 映射、工作区状态及测试计划。
遵守六条铁律、术语表、CSP、阶段边界及旧版兼容契约。已实现能力接真实接口，后续能力显示诚实空态。
完成后亲自运行 DoD 命令，提交逐条验收结果、截图或探针证据、git diff 与变更摘要。停在本里程碑，等待 GPT 独立验收。
```

**GPT 验收**

```text
先完整读取 docs/specs/05_paperflow_v2_redesign.md、AGENTS.md 及相关契约，对照 docs/specs/ui_prototype_v2.html。
独立审查 Milestone X 的 git diff、真实接口和测试证据，逐条执行 §5.1 的审批核查。
输出 APPROVE 或 REQUEST_CHANGES，按 P0/P1/P2 提供路径、行号、复现与修复依据。直接修复规格可判定的本阶段问题，复测后由干净会话复核最终快照。
验收通过后，在聊天贴出下一阶段完整可复制的 Gemini 提示词。
```
