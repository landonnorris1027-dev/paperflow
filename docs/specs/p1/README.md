# P1 轻量降噪 · 阶段 A 设计与原型对照

**基线**：v0.3.2，`main` SHA `2a09d9da50def37fc3e84fc15eff1af0416d6f25`。  
**目标版本**：0.3.3（分两 PR 串行推进：PR 1.1 `feat/p1-writing-denoising`、PR 1.2 `feat/p1-ai-inspector`）。  
**当前状态**：仅交付阶段 A 可点击 HTML 原型与同尺寸对照截图，**未修改 `web/` 产品源码**，等待用户确认后进入开发。

打开交互原型：[docs/specs/p1-prototype.html](../p1-prototype.html)。  
顶部黑色审阅控制栏（非产品 UI）支持切换：
- `v0.3.2 现状` / `P1 降噪方案`
- `高亮本轮改动`（标出 1–6 号改动区域及说明索引，点击可跳转对应视图）
- `示例文稿` / `空工作区`
- `模拟核验异常`（对比现状 `.catch(() => {})` 静默吞错与 P1 非阻塞提示）

## 严格保留的 v0.3.2 现网基线（composer-a）

- 右栏顶栏右上角 `SlidersHorizontal`（「本次写作设置」额外参考弹层 + `发送预览`）
- 底部单一 `+` 统一菜单（选择技能 / 引用文献、图片或实验表 / 发送预览）
- 范围下拉（当前章节 / 选区 / 全文）
- 带本地供应商 SVG 图标与思考强度的分级 `ModelPicker`（`Ctrl+M`）
- `TaskPreviewModal` 强制发送预览确认边界

## 同尺寸前后对照截图

| 视口 | 场景 | v0.3.2 现状 | P1 降噪方案 |
| --- | --- | --- | --- |
| 1440×900 | 主写作台（大纲 + AI 助手） | [1440-before.png](1440-before.png) | [1440-after.png](1440-after.png) |
| 1440×900 | 开启「高亮本轮改动」 | — | [1440-after-highlight.png](1440-after-highlight.png) |
| 1440×900 | 资料栏 + 证据溯源 | [1440-sources-before.png](1440-sources-before.png) | [1440-sources-after.png](1440-sources-after.png) |
| 1440×900 | 空工作区欢迎页 | — | [1440-empty-after.png](1440-empty-after.png) |
| 1440×900 | 核验异常（非阻塞提示） | — | [1440-audit-error-after.png](1440-audit-error-after.png) |
| 760×550 | 窄屏（右栏展开） | [760-before.png](760-before.png) | [760-after.png](760-after.png) |
| 760×550 | 窄屏（双栏收起完整状态条） | — | [760-closed-after.png](760-closed-after.png) |

## 六处轻量降噪与现网源码映射

| # | 所属 PR | 现网位置 | v0.3.2 现状 | P1 方案 |
| :-: | --- | --- | --- | --- |
| 1 | PR 1.1 | `LeftSidebar.tsx` L536 / L575 | 大纲固定拼接 `{index + 1}. {title}`，自带 `1. ` / `1.1 ` / `第二章 ` 的标题重复编号 | 仅展示层检测已有编号前缀，不改 Markdown 原文与 `section_id` |
| 2 | PR 1.1 | `LeftSidebar.tsx` L600–622 | 「文献库 (PDF)」标题栏并列「快捷检索」+「检索」+「导入」 | 收敛为单一「检索」入口 +「导入」 |
| 3 | PR 1.1 | `LeftSidebar.tsx` L950–955 | 图片库首行 `[Fig. N]` 后紧跟长 `fig:<slug>`，图题退到第二行 | 首行改为 `[Fig. N]` + 可读图题，稳定键 `fig:<slug>` 降噪至次要行/详情；重排与引用键保持无损 |
| 4 | PR 1.1 | `DocumentCanvas.tsx` L603–746 & L1065–1102 | 底部 30px 状态条文字冗长，在 760×550 下截断且不可点击直达溯源 | 复核空工作区零演示数据渗入；状态条精简为简洁计数 + 可点击核验状态点胶囊（直达「证据溯源」），适配 760×550 |
| 5 | PR 1.2 | `AiAssistantTab.tsx` L202–264 & L740–758 | 主视图裸露 `succeeded` / `claude_code` / `task_id` / `确认型号` / `/draft-section` / `/custom`；执行日志默认展开 | 运行日志默认折叠（保留实时连接圆点与行数，点击展开）；主视图改用写作者中文文案，排障字段收进折叠「技术详情」 |
| 6 | PR 1.2 | `DocumentCanvas.tsx` L802 & **L919**，`useWorktreeAndAnnotations.ts` L340–355 | 顶部按钮（L802）与划词「核验引用」（L919）均存在 `.catch(() => {})` 静默吞错 | 去掉两处 `.catch(() => {})`，失败时给出非阻塞内联提示（含重试与跳转「证据溯源」），不阻断编辑/保存/Diff，「换 Agent 重试」保留候选 |

## 验证与安全检查

- 使用本机 Google Chrome Headless 实测渲染全部 10 张截图（PNG 实测尺寸精确为 `1440×900` 与 `760×550`），无 JS 运行报错。
- 原型不含外链字体 CDN、不含 `unsafe-eval`、不含系统 Emoji；图标采用 Lucide 单色线性 SVG，智能体图标来自 `web/public/assets/providers/` 本地 SVG。
- 生产实施（阶段 B）仍须严格遵循 `web/src/styles.css` 与 `src/paperflow/api/errors.py` 的 CSP（禁止 JSX `style={{...}}`、`unsafe-inline`、`unsafe-eval`），并在 `1440×900` 与 `760×550` 实测 `console.error = 0` 且 `securitypolicyviolation = 0`。

## 后续执行边界（待确认）

1. 用户确认本原型后，串行创建独立 Issue 与 Draft PR：
   - PR 1.1：`feat/p1-writing-denoising`（改动 1–4）
   - PR 1.2：`feat/p1-ai-inspector`（改动 5–6）
2. 开发/修复/测试通过 T3 原生委派给 OpenCode Go DeepSeek V4.1 Flash 1214 Max（先核对能力目录）；每个 PR 交由新的干净 GPT-6.3 Astra 只读独立验收。
3. 注意 `protect-main` 的 `strict up-to-date` 规则：PR 1.1 合入后，PR 1.2 须更新基线并重跑 `PR CI Gate`。
4. 已知非 P1 问题：`Issue #16`（CP1252 下 `latexmk` 中文路径）留待 P4；`tests/test_stability_three.py::test_batch3_mixed_anchor_coverage` 若在 CI 再次出现偶发 `409 Conflict`，单列记录不顺带修改。
