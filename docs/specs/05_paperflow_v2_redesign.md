# PaperFlow v2.0 全面重构方案（Document-First & Worktree Diff 架构）

> **版本**：v2.0-spec  
> **参考标杆**：Papilot (`PapilotAI/papilot`) 的产品哲学与交互范式  
> **执行策略**：Gemini 4 Hydrogen（主执行 / Builder）+ GPT-6.2 Sol（主审批 / Quality Gate）  
> **核心目标**：保留 PaperFlow 极稀缺的“本地优先 + 物理页溯源 + 实验数值校验 + Word/LaTeX/Rebuttal 闭环”后端护城河，彻底重构前端心智模型与写作流水线，消除“一段一段写、界面复杂、前端难看、强校验卡流程”四大痛点。

---

## 1. 设计哲学与五条不可违反的铁律

PaperFlow v1 的本质问题是**把后端防幻觉工程原语（Slot 槽位、四色证据卡、Manifest 锁定、Audit 轮次、MCP 接线）1:1 裸露成了前端界面**。v2.0 全面对齐 Papilot 的核心哲学——**“隐藏底层工程，只让用户面对完整论文；安全感来自可视化 Diff，而非规则报错拦截”**。

### 1.1 五条产品铁律（所有代码提交必须遵守，审批一票否决）
1. **整篇文档即主界面（Document-First）**：废除所有“段落/槽位卡片列表”视图。用户主界面永远是一篇连贯、可通读、带学术排版质感的完整论文画布。
2. **禁止人为切片起草（No Artificial Paragraph Slicing）**：初稿支持按“整章（Section）”或“全篇”连贯起草，底层通过 Git Worktree 沙箱隔离执行，不强迫用户一段一段点击编译与扩写。
3. **非阻塞异步核验（Draft First, Audit Async）**：B3 文献物理页核验、C1 实验数值核验、B4 审稿风险提示降级为**后台异步非阻塞批注**，严禁在起草阶段因校验未通过或 `content_hash` 变化而弹窗阻断写作。
4. **视觉级 Diff 决策（Visual Diff & Human-in-the-Loop）**：所有 Agent 对正文的起草、改写、数据同步均在独立 Git Worktree 中生成，返回文档级 `Before / After` 视觉对比，由用户点击 `Accept / Reject / Comment / Undo` 决策，合并采用三方合并保留用户手动编辑。
5. **界面零工程黑话（Zero Engineering Jargon）**：主界面彻底清除内部研发代号与底层概念（见下方映射表），所有环境诊断、MCP、索引引擎、模型路径全部收进二级「设置」弹窗。

### 1.2 UI 术语强制替换表（验收必查）

| 废弃的 v1 工程黑话（严禁出现在主界面） | v2.0 面向写作者的新文案（中 / 英） |
| :--- | :--- |
| `E1 槽位编译` / `slot_id` | 隐藏底层概念；用户仅操作「章节 / 选中文本」 |
| `E2 本机 Agent 扩写` | 「AI 起草」 / 「AI 改写」 (`Draft` / `Revise`) |
| `slot_audits` / `finalize_slot_audit` / `整段验收` | 「事实核验」 (`Fact Check`，非阻塞侧边状态) |
| `四色证据卡` / `basis_type=literature/synthesis/artifact` | 「引用溯源」「审稿风险」「实验数据」（用 6px 状态小圆点表示，禁止大色块卡片） |
| `results_manifest.json` / `ERR_MANIFEST_CHANGED` | 「实验数据表」 / 温和提示条：「数据表已更新，一键同步受影响数值」 |
| `F1 期刊迁徙 / Papilot 交接` | 顶部出口按钮：「导出 LaTeX / 在 Papilot 中打开」 |
| `pf doctor` / `MCP` / `sqlite-vec` / `FastEmbed` | 收进左下角「设置 → 环境与引擎」 |

---

## 2. 目标信息架构与前端视觉规范（UI Spec）

### 2.1 技术栈与视觉设计 Token
- **组件与样式**：React + TypeScript + Tailwind CSS + `shadcn/ui`（统一组件库，严禁混用手写内联样式与不一致的阴影/圆角）。
- **主题风格**：现代学术编辑室风格（参考 Papilot / Notion / Craft / Linear），原生支持**浅色纸张模式（默认）**与**深色护眼模式**。
  - 浅色主背景：`#FFFFFF`（画布）/ `#F8F9FA`（侧边栏）
  - 边框：`1px solid #E5E7EB`（极细分割线，禁止厚重卡片阴影）
  - 主强调色：单一沉稳色（如深墨蓝 `#1D4ED8` 或墨黑 `#111827`），避免花哨渐变按钮。
  - 状态色仅用于 **6px 圆点或 1.5px 下划线**：已验证 `#16A34A`（绿）、实验数据 `#2563EB`（蓝）、审稿风险 `#D97706`（琥珀橙）、待核验 `#DC2626`（柔红）。
- **正文排版**：画布内容区居中定宽 `max-width: 780px`，充足留白；中英混排字体 `Inter / Source Serif 4 / 思源宋体` 可切换；字号 `16px`，行高 `1.75`，段间距 `1.1em`。
- **面板自由度**：借鉴 Papilot，右侧抽屉支持 **停靠（Dock）/ 浮动（Float）/ 收起（Collapse）**，快捷键 `Cmd/Ctrl + \` 收放左栏，`Cmd/Ctrl + J` 呼出/收起右侧 Agent 栏。

### 2.2 空间布局蓝图（主工作台）

```text
+---------------------------------------------------------------------------------------------------+
| [PaperFlow]  论文标题 (可编辑)   |  [ 写作 ]  [ Diff 审阅 (3) ]  [ 审稿回复 ]   | [导师审阅Word] [Papilot/LaTeX] |  <-- 极简顶栏 44px
+--------------------+---------------------------------------------------+--------------------------+
| [大纲] [资料] [历史] |                                                   | [证据溯源]  [AI 助手] [×] |  <-- 右栏默认收起，按需滑出
|                    |               (居中定宽 max-w 780px)               |                          |
|  1. Introduction   |                                                   | --- 点击引用时展示 ---    |
|  2. Related Work   |   ## 1. Introduction                              | [PDF 物理页 150 DPI 截图] |
|  3. Methodology    |                                                   | + 高亮 matched_excerpt   |
|  4. Experiments    |   Recent studies demonstrate that ... [Hulse2009]● | 页码: P.4 | 置信度: 已命中 |
|  5. Conclusion     |   In our benchmark, accuracy reaches 94.2%● ...   |                          |
|                    |                                                   | --- 或 AI 对话/批注区 --- |
| ------------------ |   ┌─ Visual Diff Block (来自 Worktree #12) ─────┐ | 选中批注分组: 🟡组(2处)   |
| [资料库快捷区]      |   │ - 删除旧句...                               │ |                          |
| 📄 24 篇文献 PDF    |   │ + 新增连贯起草内容... [Ref1]● [94.2%]●      │ | [输入指令或输入 / 调技能] |
| 📊 3 张实验数据表   |   │   [✓ Accept] [✕ Reject] [💬 Comment] [↺]   │ | [@文献] [@实验表]        |
|                    |   └─────────────────────────────────────────────┘ | [Codex ▾] [换Agent重试]  |
| ------------------ |                                                   |                          |
| [● 环境正常] [⚙设置]|  底部极简状态条: 3,420 词 · 已核验 18/21 · 自动保存 |                          |
+--------------------+---------------------------------------------------+--------------------------+
```

### 2.3 五大核心交互流规范

1. **整章/全篇连贯起草流**
   - 在左栏大纲右键任一章节（或画布空章节提示处）点击「起草本章」，可选“仅起草本章 / 起草全文初稿”。
   - 弹出轻量配置浮层（仅 2 项：关联文献/数据表范围、补充写作意图，默认自动检索），点击开始后进入 Worktree 后台流式执行。
   - 执行过程中画布顶部显示克制进度条（支持展开实时日志与一键 `Abort` 终止）；完成后直接在连续文档流中呈现 **Before / After 视觉 Diff 块**，用户逐块或一键 `Accept / Reject / Comment`。
2. **划词批注 + 颜色分组（对标 Papilot）**
   - 在连续画布上划选任意句子/段落，弹出悬浮工具条：`[💬 添加批注] [✨ 学术润色] [📚 补充引用] [🔍 核验此段]`。
   - 用户可在文档不同位置添加多条批注并赋予颜色标签（如 🟡逻辑连贯 / 🔵数据对齐），一键将同色批注打包发送给 Agent，在一个 Worktree 任务中协同改完多处。
3. **PDF 物理页 150 DPI 溯源抽屉（PaperFlow 视觉王牌）**
   - 正文内所有引用渲染为精致行内徽章（如 `[Hulse2009]` + 6px 状态点）。
   - 鼠标 Hover 显示简短标题/年份/校验摘要；点击后右侧抽屉平滑滑出，**直接展示后端已懒渲染好的 PDF 物理页 150 DPI 高清 PNG 截图**，并高亮对应 `matched_pdf_excerpt` 文本。
   - 点击橙色「审稿风险」小点，展开对抗式审稿质疑，提供**「一键转为修改指令」**按钮，直接预填到 Agent 输入框。
4. **`/skills` 斜杠指令与多 Agent 切换**
   - 原先散落各处的按钮全部收敛进 Agent 输入框的 `/` 菜单：
     - `/draft-section`（整章连贯起草）
     - `/polish`（学术风格润色）
     - `/fact-check`（全篇/选区事实与引用复核）
     - `/reviewer-attack`（模拟审稿人挑刺，生成橙色风险批注）
     - `/sync-metrics`（同步最新实验数据表数值）
     - `/rebuttal-draft`（基于审稿意见起草逐条回复）
   - 输入框左下角提供极简 `Agent / Model` 下拉菜单；任何已完成的 Agent 任务卡片上都提供**「换个 Agent 重试（Retry with another agent）」**按钮。
5. **顶部双出口与审稿视图**
   - **「导师审阅 (Word)」**：弹窗一键导出带批注锚点的 `.docx`；导师改完回传后，自动解析修改与批注，直接进入主画布的 **`Diff 审阅`** 视图逐条 Accept/Reject。
   - **「审稿回复」Tab**：左栏审稿人意见列表，中栏对应论文定位与修改 Diff，右栏 Rebuttal 回复草稿。
   - **「Papilot / LaTeX」**：一键按模板生成 LaTeX 项目并建好 Git 候选分支；若检测到本机已安装 Papilot，直接提供「在 Papilot 中打开」一键唤起。

---

## 3. 后端架构与数据流改造方案

> **保护原则**：完整保留 `src/paperflow/` 中已验收的核心资产（SQLite 状态库、Better BibTeX/PDF 解析与 150 DPI 懒渲染、FastEmbed + FTS5 + `sqlite-vec` 混合检索、B3/C1/B4 事实核验引擎、共享 MCP、D1 Pandoc Word 双向回流、F1 LaTeX 迁徙）。

### 3.1 新增核心模块 1：Git Worktree 沙箱与三方合并服务 (`src/paperflow/worktree.py`)
- **替代目标**：彻底替代原 `slot_id + content_hash` 的阻塞式写入与锁状态机制。
- **运行流程**：
  1. 每次 Agent 任务启动时，在 `.paperflow/worktrees/<task_id>/` 创建基于当前 HEAD 的隔离 Git Worktree。
  2. Agent 仅在 Worktree 目录内读写论文源文件（如 `manuscript/paper.md` 或分章 `.md`），可只读调用共享 MCP 检索文献与实验表。
  3. 任务完成后，后端计算结构化 Block-Level Diff（与主分支当前最新状态对比），推送给前端 `Diff 审阅` 视图。
  4. 用户点击 `Accept`（单个 hunk 或整次任务）时，执行 **Git 3-Way Merge**（若用户在 Agent 运行期间手动编辑了其他段落，完整保留用户编辑不覆盖），并自动生成一条语义清晰的 Git Commit（支持一键 `Undo` 回滚）。
  5. 任务结束或清理时，安全 `git worktree remove --force` 回收临时目录，保持主项目目录零污染。

### 3.2 新增核心模块 2：整章连贯起草与隐式锚点协议 (`src/paperflow/drafting.py`)
- **文档存储格式**：主稿件统一为标准 Markdown（支持分章文件自动拼接为完整逻辑文档），段级/节级锚点通过极简不可见注释或编辑器 AST ID 维护（如 `<!-- pf:sec=intro -->`），不再强绑破碎的 Slot JSON 数组。
- **长文连贯策略**：
  - 整章起草时，Prompt 注入：`全文大纲 + 前一章已定稿摘要 + 本章关联文献摘要/MCP检索权 + 锁定实验表指标`。
  - 严禁后端把一章强行拆成 N 个孤立单段 Prompt 盲目拼接；若章节超长确需分小节（Subsection）续写，必须串行注入前文末尾 300 词与术语一致性清单。

### 3.3 改造核心模块 3：非阻塞异步核验管线与语义容错 (`src/paperflow/audit_async.py`)
- **触发方式**：当 Worktree 任务产出 Diff 或用户保存文档防抖（2s）后，后台异步 Worker 自动提取变动块中的 `[RefKey]` 引用与数值指标，调用现有 B3/C1/B4 逻辑计算核验结果，写入 SQLite `audit_annotations` 表并通过 WebSocket / SSE 推送给前端。
- **严禁阻断**：任何校验不通过只返回结构化状态 `verified | warning | mismatch | risk`，**绝不阻断保存、起草、接受 Diff 或导出**。
- **语义容错指纹（解决改标点就作废审计）**：
  - 在计算段落核验缓存键时，对文本先做**事实特征归一化**：仅提取 `{citations[], numbers_with_units[], negation_tokens[]}` 计算 `fact_fingerprint`。
  - 若用户仅做润色/改标点/调语序，未触动 `fact_fingerprint`，**复用已有已验证绿标**，仅标记为 `recheck_recommended=false`；只有引用或数值变化时才重新触发异步核验。

### 3.4 新增核心模块 4：可视化实验数据表与自动同步 (`src/paperflow/metrics.py`)
- **彻底告别手写 JSON**：提供 `POST /api/metrics/import` 接口，支持拖拽上传 `.csv` / `.xlsx` / `.json`，后端自动解析表格为规范结构化数据并生成/更新内部 `.paperflow/results_manifest.json` 与 SHA-256。
- **变更友好处理**：当用户重新导入或编辑实验表导致哈希变更时，**不再返回 `ERR_MANIFEST_CHANGED` 报错拦截**；而是扫描当前论文中关联该表的数值引用，返回受影响列表，前端顶部弹出温和提示条：「实验表已更新，涉及 5 处正文数值，[一键生成同步 Diff]」，点击即唤起 Worktree 任务批量生成更新 Diff。

### 3.5 改造核心模块 5：统一多 Agent 调度层 (`src/paperflow/agents/`)
- 抽象统一接口 `AgentRunner`：
  - `CodexCliRunner`（兼容现有本机已登录 Codex CLI，增加严格超时、stdout/stderr SSE 流式推送、`SIGTERM/SIGKILL` 中断清理）
  - `ClaudeCodeCliRunner` / `CursorCliRunner`（按本机可用性自动探测）
  - `OpenAICompatibleApiRunner`（支持自定义 Base URL / API Key / Model，作为本机 CLI 之外的稳定备选，解决 CLI 环境不稳定痛点）
- 所有任务持久化至 `agent_tasks` 表，支持：实时进度 SSE、随时 `POST /api/tasks/{id}/abort` 终止、`POST /api/tasks/{id}/retry?runner=...` 换 Agent 一键重试。

### 3.6 新增核心模块 6：`paperflow demo` 零配置模式与按需降级
- 内置极简示例工作区（1 篇 3 节示例论文 + 3 篇轻量开源 PDF + 1 张示例 CSV 实验表 + 预生成核验与 Diff 样本），执行 `paperflow demo` 或首次打开 Web 选择「体验示例论文」时，**无需安装 Pandoc、LaTeX、Zotero、外部 CLI 即可完整体验全套交互**。
- 将 `pf doctor` 拆分为 `core`（写作必需，零外部强依赖）与 `optional`（Word 需 Pandoc、LaTeX 需 TeX、交接需 Papilot），仅在用户点击对应导出按钮且缺失依赖时弹窗给出清晰安装命令。

---

## 4. 分阶段实施路线图（Milestones & DoD）

> **执行规则**：严禁跨阶段混改。每个 Milestone 完成后必须由 **Gemini 4 Hydrogen** 提交 PR Summary + 测试输出，经 **GPT-6.2 Sol** 审批通过后方可进入下一阶段。

### Milestone 0：现状盘点与前后端 API 契约冻结（预计 0.5 天）
- **目标**：扫描现有 `src/paperflow/` 与 `web/` 全部代码，输出路由映射与数据结构迁移说明，不破坏现有 Phase 1A CLI 测试。
- **交付物**：
  - `docs/specs/v2_api_contract.md`（明确新旧 API 映射、SSE 事件格式、Worktree Diff Schema、Audit Annotation Schema）。
  - 确认现有 `pytest` 基准全绿，所有项目状态文件收敛至 `.paperflow/`。
- **验收标准（DoD）**：现有 CLI 测试 100% 通过；新 API 契约字段无二义性、无缺失错误码。

### Milestone 1：前端视觉与信息架构大瘦身（外壳重构）
- **目标**：先解决“界面太复杂 + 前端难看”。
- **范围**：仅改 `web/`（引入/统一 Tailwind + `shadcn/ui`、浅色/深色主题）。
- **核心任务**：
  1. 重构全局布局为「44px 顶栏 + 可折叠左栏（大纲/资料/历史）+ 中央主区 + 默认收起/可 Dock/Float 右栏」。
  2. 全量清理主界面所有工程黑话（按 1.2 节替换表逐项核对）。
  3. 将 `pf doctor`、MCP、Embedding、Agent 配置全部迁移进左下角「设置」模态框。
- **验收标准（DoD）**：`npm run build` 0 报错；主界面不再出现任何 `slot` / `E1` / `E2` / `manifest` 字样；左右栏折叠流畅；移动端/窄屏无布局崩坏。

### Milestone 2：Git Worktree 沙箱 + Tiptap 连续画布 + 整章起草与视觉 Diff（最核心）
- **目标**：彻底解决“初稿一段一段写”的根源问题。
- **核心任务**：
  1. **后端**：实现 `worktree.py`（创建隔离 Worktree、整章起草调度、Block Diff 计算、3-Way Merge 接受、Commit 回滚 Undo、异常目录清理）。
  2. **前端**：废除旧段落卡片列表，接入 **Tiptap** 连续论文编辑器（Markdown 双向同步、自动防抖保存、大纲锚点跳转）。
  3. **Diff 审阅交互**：在主画布内渲染 Before/After 视觉对比块，支持单块/整次 `Accept / Reject / Comment / Undo`。
- **验收标准（DoD）**：
  - 编写针对并发编辑场景的单元测试：Agent 在 Worktree 改 A 节时，用户手动改 B 节，点 Accept 后 A 与 B 修改均完整保留（3-Way Merge 验证通过）。
  - 整章起草能连续写入完整章节并展示视觉 Diff，全过程无需逐段点击槽位验收。
  - 无残留僵尸 Worktree 目录。

### Milestone 3：非阻塞异步核验 + 150 DPI PDF 原页溯源抽屉 + 划词批注
- **目标**：把 PaperFlow 的后端王牌转化为极致的视觉爽点。
- **核心任务**：
  1. **后端**：实现 `audit_async.py`（非阻塞后台核验队列、事实特征指纹 `fact_fingerprint` 容错、SSE 增量推送）；暴露 PDF 物理页 150 DPI PNG 截图与高亮坐标/摘录接口。
  2. **前端**：实现行内引用徽章（6px 状态点）、点击平滑滑出右侧 PDF 原页截图抽屉、橙色审稿风险「一键转指令」。
  3. **前端 + 后端**：实现画布划词批注 + 颜色分组打包发给 Agent（Worktree 执行）。
- **验收标准（DoD）**：
  - 修改段落标点或语序不导致已绿标引用失效；修改数字或引用键会在 3 秒内异步更新对应徽章状态，全过程绝不弹窗阻断编辑。
  - 点击任意已命中引用，右侧 500ms 内清晰渲染对应 PDF 物理页截图与原文摘录。
  - 支持在两处不同段落添加同色批注并打包一次性生成联合 Diff。

### Milestone 4：可视化实验表同步 + 多 Agent 适配器 + `/skills` 菜单
- **目标**：修复功能实现脆弱与交互繁琐问题。
- **核心任务**：
  1. **后端 + 前端**：实现 CSV/Excel 拖拽导入实验表、在线表格预览编辑、自动更新哈希；更新数据时触发温和同步提示条并可一键生成数值同步 Diff（消灭 `ERR_MANIFEST_CHANGED` 粗暴报错）。
  2. **后端**：实现 `AgentRunner` 抽象层（Codex CLI + OpenAI-Compatible API + 可扩展 Claude/Cursor CLI），支持 SSE 流式进度、`Abort` 强制终止、`Retry with another agent`。
  3. **前端**：实现聊天框 `/` 斜杠技能菜单（6 个核心 Skills）与底部极简 Agent/Model 切换器。
- **验收标准（DoD）**：
  - 拖入真实 CSV -> 引用其中指标起草 -> 修改 CSV 中某指标重新上传 -> 点击提示条自动生成精准的数值变更 Diff。
  - 任务执行中点击中止，后端子进程被彻底 kill，无孤儿进程残留；换另一个 Runner 重试成功。

### Milestone 5：Word/Rebuttal 融合 + Papilot 一键联动 + `paperflow demo`
- **目标**：打通全闭环与零门槛首次体验。
- **核心任务**：
  1. 将 D1 Word 导师回流修改接入主画布统一的 `Diff 审阅` 视图；打磨「审稿回复」三栏联动视图。
  2. 顶部「Papilot / LaTeX」出口支持一键生成候选投稿分支并检测/唤起本机 Papilot。
  3. 实现 `paperflow demo` 内置示例工作区与按需依赖降级提示。
- **验收标准（DoD）**：在未安装 LaTeX 和 Zotero 的干净环境下，执行 `paperflow demo` 可在 10 秒内完整体验“阅读画布 -> 划词批注 -> 视觉 Diff -> 点击引用看 PDF 物理页截图 -> 导出检查降级提示”。

---

## 5. 双模型协同执行 SOP（Gemini 4 Hydrogen + GPT-6.2 Sol）

### 5.1 标准闭环（每个 Milestone 严格按 4 步走）
1. **Step 1（Hydrogen 探索与计划）**：用 `Gemini 4 Hydrogen (high)` 读取本方案对应 Milestone 及相关源码，输出精确的**文件变更清单与测试计划**（先别直接大改，你快速扫一眼确认方向）。
2. **Step 2（Hydrogen 实施与自测）**：用 `Gemini 4 Hydrogen (high/xhigh)` 按清单编码落地，并必须亲自运行 `pytest` / `vitest` / `npm run build` / E2E 冒烟，修到全绿后生成 `git diff` 与变更摘要。
3. **Step 3（Sol 严格审批）**：开一个**全新干净会话**，用 `GPT-6.2 Sol (High / Extra High)` 仅加载本 Milestone 规范 + `git diff` + 测试日志，执行严格代码审查，输出 `APPROVE` 或 `REQUEST_CHANGES`（带精确文件行号与复现路径）。
4. **Step 4（定点修复与终审）**：
   - GPT-6.2 Sol 直接修订审查中发现的、可由本阶段规格判定的问题，并复跑对应探针与回归检查。Gemini 负责经批准的实现任务。
   - 修订后由干净会话对最终快照复核。涉及未裁决的产品或架构冲突时列出选项交负责人；通过后在主界面贴出下一阶段可复制的 Gemini 提示词。

### 5.2 可直接复制的 Prompt 模板

#### A. 给 Gemini 4 Hydrogen 的执行 Prompt 模板
```text
你是 PaperFlow v2.0 的主执行工程师。先完整读取 `docs/specs/05_paperflow_v2_redesign.md`。

当前任务：执行【Milestone X：此处填入阶段名】。

执行硬约束（违反任何一条都将被审批打回）：
1. 严格遵守第 1.1 节五条铁律与第 1.2 节 UI 术语替换表，禁止主界面出现任何旧工程黑话。
2. 禁止偷懒使用假数据、硬编码 Mock 或跳过持久化来“假装功能跑通”；所有前后端状态必须真实读写后端 API / SQLite / Git Worktree。
3. 不要越界修改与当前 Milestone 无关的模块，不得破坏现有 Phase 1A CLI 自动化测试。
4. 完成后必须实际运行对应测试与构建命令（如 pytest / vitest / npm run build），并输出：
   - 变更文件清单与核心设计说明
   - 逐条对照本 Milestone DoD 的自检结果
   - 真实命令执行输出摘要
```

#### B. 给 GPT-6.2 Sol 的审批 Prompt 模板（每次新开会话）
```text
你是 PaperFlow v2.0 重构项目的严格代码审批官（Tech Lead / Reviewer）。你的唯一职责是在代码合入前拦截所有隐蔽缺陷、偷懒实现与架构违背。

请按 `docs/specs/05_paperflow_v2_redesign.md` 的当前里程碑审查工作区与测试日志。

请按以下 8 项防雷清单逐条严查（重点防备“界面看着很漂亮但底层暗藏断链”的问题）：
1. 【假完成/Mock 偷懒】：前端是否真实调用了后端 API 并持久化？有无硬编码数据、未接线按钮或空函数？
2. 【铁律与术语违背】：主界面是否残留 slot/E1/E2/manifest/ERR_MANIFEST_CHANGED 等工程黑话或阻塞式弹窗？
3. 【Git Worktree 与并发安全】：三方合并是否保护用户手动编辑？异常失败/取消时 Worktree 与子进程是否彻底清理？
4. 【数据一致性与边界条件】：SQLite 迁移是否向下兼容？空文件、超大文件、非法 CSV、重复点击、网络断开时是否崩溃？
5. 【语义容错与非阻塞】：纯语言微调是否错误作废了已通过核验？异步核验失败是否阻塞主编辑流程？
6. 【契约与类型安全】：前后端 JSON 字段名、类型、错误码是否 100% 对齐？有无隐式 any 或未处理 Promise？
7. 【回归风险】：是否破坏了现有 CLI、文献检索、150 DPI PDF 渲染、Word 导出等既有功能？
8. 【测试真实性】：测试是否覆盖了真实边界路径，而非只测 happy path？

输出格式要求：
- 结论：`APPROVE` 或 `REQUEST_CHANGES`
- 问题列表（按 P0 阻断 / P1 必须修 / P2 建议优化 分级，给出精确文件路径、行号、原因和具体修改方案）
- 言简意赅，不废话，不放水。
```