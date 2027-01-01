<p align="center">
  <img src="web/public/paperflow.png" width="92" height="92" alt="PaperFlow">
</p>

# PaperFlow

**在本地写论文，回到原文核对证据，逐条决定哪些修改进入主稿。**

PaperFlow 把 Markdown 主稿、参考文献 PDF、实验表和插图放在同一个工作区。你可以自己写，也可以让 AI 提出修改，再对照原文审阅。导师在 Word 中留下的批注和修订也可以带回来处理。

[下载 Windows x64 桌面版](https://github.com/landonnorris1027-dev/paperflow/releases/latest) · [中文使用指南](docs/使用指南.md) · [发布记录](docs/发布记录.md) · [命令行与源码开发](#命令行与源码开发)

![离线示例的写作界面，左侧大纲与正文中的引用、插图和核验标记](docs/验收/稳定性改进-第6批-证据/Codex/Electron/el-demo.png)

## 第一次使用

1. **安装**。打开上方下载页，展开 **Assets**，下载以 `PaperFlow-Setup-` 开头的 x64 安装程序和 `SHA256SUMS.txt`。v0.3.2 外壳未签名（内置后端使用官方 Python Software Foundation 签名的嵌入运行时），请对照校验值确认文件。升级前退出应用，备份整个论文文件夹，包括隐藏的 `.paperflow` 和 `.git`。
2. **选一个空文件夹**。启动 PaperFlow，点击「选择目录」，选一个专门用来试写的空目录，确认初始化。每篇论文建议使用独立目录。
3. **点击右下角的「体验示例论文」**。无需配置 AI 或导入自己的材料。看到左侧三节大纲和中间的示例正文，就可以开始试用了。

![开始一篇新论文，右下角为离线示例入口](docs/验收/稳定性改进-第6批-证据/Codex/Electron/el-welcome.png)

> 截图来自早期桌面版的离线示例，左上角仍为旧图标。新版的 AI 输入区和部分按钮位置有所调整。

## 试着审阅一处数字改动

在「写作」里点击左侧 **2 Experimental Results**，找到实验结果。切换到顶部的 **Diff 审阅**，对照红色的修改前和绿色的修改后。示例把 89.5% 的 precision 改成了 94.2% 的 accuracy，连指标含义也变了。回到「资料」核对实验表里的指标名和数值，再决定是否采用。

![示例中的修改对照，左侧为原句，右侧为候选句](docs/验收/稳定性改进-第6批-证据/Codex/Electron/el-diff.png)

示例的修改对照是预置的，只能浏览。处理自己的论文时，可对可编辑的候选逐块采纳或拒绝。核验标记是复查线索，仍需自己判断原文是否支持结论。

## 开始自己的论文

换到新的工作区，在欢迎页选择「新建空白论文」或「导入 Markdown」。下次打开时选择原来的论文目录，主稿保存在 `manuscript/` 下。

| 我要做什么 | 在哪里操作 |
| --- | --- |
| 核对文献 | 在「资料」导入 PDF，点击引用，在「证据溯源」对照物理页和原文。 |
| 更新实验结果 | 在「资料」导入实验表，更新数据后查看受影响的句子，生成修改对照。 |
| 只改一段话 | 在设置中配置 AI 引擎，选中正文，确认修改范围和随任务发送的参考材料，再提交。 |
| 请导师审阅 | 点「导师审阅 (Word)」导出，收到修订稿后从同一入口导入，在「Diff 审阅」处理。 |
| 准备投稿或返修 | 在「Papilot / LaTeX」准备投稿分支，在「审稿回复」整理意见与回复。 |

**数据与依赖**　主稿保存在本机。调用 AI 时，所选 CLI 或 API 可能把任务内容发送给模型服务商。处理未公开材料前请检查发送范围。需要合并 AI 修改时请准备 Git，Word 导出需要 Pandoc。遇到工具缺失，可先查看设置中的环境诊断。

## 命令行与源码开发

以下保留旧版槽位工作流和开发命令。使用桌面版体验示例可跳过这些步骤。另见[开发计划](docs/执行计划.md)与[贡献指南](CONTRIBUTING.md)。

## 环境

- Python 3.12+
- [uv](https://docs.astral.sh/uv/)
- Pandoc 3.x（D1 Word 导出与 F1 LaTeX 迁徙；D1 也可用 `--pandoc` 指定）
- Git 2.x（F1 候选投稿分支）
- TeX 发行版：`latexmk`、`pdflatex`/`xelatex` 和期刊文档类（F1）
- 已登录的本机 Agent CLI，例如 Codex（E2；不要求云端 API Key）
- 原版 Papilot（F1 交接加载；可用 npm 安装或 `--papilot-source` 指向源码检出）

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

## 文献入库与读页

将 Better BibTeX 自动导出放到工作区：

```text
refs/library.json       # BetterBibTeX JSON（含 attachments 本地 PDF 路径）
refs/references.bib     # 同一 Collection 的 BibTeX 导出
```

或使用本地文件夹模式：`refs/references.bib` + `refs/pdfs/<cite_key>.pdf`。

```powershell
uv run pf refs import --workspace "D:\Papers\我的 论文"
uv run pf refs import --workspace "D:\Papers\我的 论文" --source dir
uv run pf refs list   --workspace "D:\Papers\我的 论文"
uv run pf refs page <cite_key> 1 --workspace "D:\Papers\我的 论文"
uv run pf refs page <cite_key> 1 --render --workspace "D:\Papers\我的 论文"
uv run pf refs page <cite_key> 2 --json --workspace "D:\Papers\我的 论文"
```

导入只读取源 `.bib` / `.json` / `.pdf`，不会修改它们；PDF 以 SHA-256 指纹去重，
重复导入不会重复写入页记录。`--render` 按 150 DPI 懒渲染 PNG 到
`.paperflow/cache/pages/<sha256[:12]>_p<page>.png`。默认使用 PyMuPDF。需要 Docling 的本地版面、表格与公式解析时，先安装可选依赖并下载模型。

```powershell
uv sync --extra docling
uv run --extra docling docling-tools models download layout tableformerv2 code_formula
uv run --extra docling pf refs import --parser docling --workspace "D:\Papers\我的 论文"
```

可通过 `DOCLING_ARTIFACTS_PATH` 指定已下载的本地模型目录。Docling 按物理页保存 Markdown 解析结果。

## 本地混合检索

`pf refs index` 按物理页切分（目标 450 字符、重叠 80 字符），用 FastEmbed
`intfloat/multilingual-e5-small` 生成 384 维向量，并维护 FTS5 trigram 与
sqlite-vec 索引：

```powershell
uv run pf refs index --workspace "D:\Papers\我的 论文"
uv run pf refs search "monthly composite temperature" --workspace "D:\Papers\我的 论文"
uv run pf refs search "short wind events hidden by monthly averaging" `
  --allowed-ref Hulse2009 --workspace "D:\Papers\我的 论文"
```

`--allowed-ref` 可重复，检索的两条路径都会先按该白名单过滤；服务端槽位绑定与
MCP 接线留给 B4。模型首次使用需要联网下载到 FastEmbed 缓存（默认
`%TEMP%\fastembed_cache`，可用 `FASTEMBED_CACHE_PATH` 覆盖）。预缓存后可断网：

```powershell
uv run pf refs index --workspace "D:\Papers\我的 论文" --offline
uv run pf refs search "composite temperature" --workspace "D:\Papers\我的 论文" --offline
```

重复建索引会跳过未变化页面的切片和向量计算。重新导入有变化的 PDF 时，
对应的旧切片及索引会随页文本一起失效。再次运行 `pf refs index` 后，
更新的页可被检索。模型或维度变化会重算全库向量。可用 `--model BAAI/bge-m3`
切换到 1024 维模型，查询时传入同一模型名。首次缓存该模型需要下载约 2.3 GB。

## 证据卡签发

B3 支持文献事实卡（`basis_type=literature`）和对抗式橙卡
（`basis_type=synthesis`）；C1 接通实验资产卡（`basis_type=artifact`）。卡片以
UTF-8 JSON 文件提交：

```powershell
uv run pf refs card `
  --card-file .\card.json `
  --workspace "D:\Papers\我的 论文" `
  --allowed-ref <cite_key>
```

文献卡会在指定物理页执行归一化模糊匹配（阈值 85），并在实际命中窗口内执行
数字硬校验；`matched_pdf_excerpt` 由后端从 PDF 原始文本截取。单位或否定词差异
只写入 `soft_warnings`，不自动拒签。橙卡会校验 `orange` / `synthesis_risk` 以及
具体审稿问题的长度。资产卡把 `artifact_input` 申报的数值、单位和统计口径与锁定
清单比对：数值允许清单绝对值 `1e-4` 的相对误差，清单值为零时必须精确相等；
单位和统计口径按去除首尾空白后的完整字段比较。成功签发会创建/复用对应
`slot_id + content_hash` 的 `slot_audits` 轮次并更新四色计数；最终整段验收由
B4 的 `finalize_slot_audit` 完成。

## 实验事实清单

先把实验指标写入 `artifacts/results_manifest.json`，再通过 CLI 注册并锁定：

```json
{
  "version": 1,
  "assets": [
    {
      "asset_id": "tbl_threshold_metrics",
      "source_file": "artifacts/threshold_summary.csv",
      "description": "Monthly composite temperature and precipitation threshold metrics",
      "metrics": [
        {
          "metric_key": "temp_r2_monthly",
          "value": 0.68,
          "unit": "dimensionless",
          "stat_method": "OLS monthly composite (n=240, p<0.001)"
        }
      ]
    }
  ]
}
```

```powershell
uv run pf assets register --workspace "D:\Papers\我的 论文"
uv run pf assets show --workspace "D:\Papers\我的 论文" --asset-id tbl_threshold_metrics --json
uv run pf assets show --workspace "D:\Papers\我的 论文" --query "monthly composite temperature"
```

- 首次 `register` 将清单 SHA-256（UTF-8 文本，CRLF/CR 归一为 LF）写入
  `system_meta`。同一内容重复注册幂等；内容或路径变化默认拒绝，需人工复核后使用
  `--force` 重新锁定。
- `get_asset_fact` 与资产卡签发都只读取锁定版本；清单在磁盘上被改动时返回
  `ERR_MANIFEST_CHANGED`，未注册时返回 `ERR_MANIFEST_NOT_LOCKED`。
- MCP 可按 `asset_id` 精确查找，或按 asset id、描述、指标名、单位、统计口径和
  来源文件做关键词查询；同一个指标在两种查询下返回相同字段。
- 资产卡要求 `claim_text` 逐字引用当前槽位中的可见片段，含申报数值、单位和统计口径。
  表格或图注提供口径时，一并引用该槽位内相关的连续文本。后端核对正文哈希，并逐项比对锁定清单。
  冲突时返回 `ERR_ARTIFACT_VALUE_CONFLICT` 和具体 `conflict_fields`；未知
  `asset_id` / `metric_key` 分别返回 `ERR_ASSET_NOT_FOUND` / `ERR_METRIC_NOT_FOUND`，
  卡片不落库。
- `--force` 只改变锁定版本；此前签发的资产卡保留其历史清单值，不会静默重写。

## 槽位编译与保护区

E1 在扩写前后编译 `outline.yaml` 与草稿，确定性地检查围栏、保护区基线、槽位预算和
引用白名单。它不修改草稿或 outline，也不会自动刷新保护区基线。

```powershell
# 人类审阅围栏外标题、首尾句和过渡句后，显式批准一次基线
uv run pf outline baseline --workspace "D:\Papers\我的 论文"

# 扩写后校验；失败时列出槽位、超限计数或越界引用键
uv run pf outline compile --workspace "D:\Papers\我的 论文" --json
```

槽位可声明主语言和可选预算：

```yaml
slots:
  results_a:
    allowed_refs: [chen2022_scale]
    language: en          # en（默认）或 zh
    word_budget: 260      # 可省略；不得高于 280 词 / 450 字
    topic_sentence: The northern basin was the primary test region.
    closing_bridge: These results frame the second-year comparison.
```

- 预算只统计一对 `SLOT_START` / `SLOT_END` 围栏之间的正文。锁定的
  `topic_sentence`、`closing_bridge`、标题和槽间过渡句位于围栏外，不计入。
  已声明的首尾句须分别出现在对应围栏之前和之后的保护区。
- 英文按空白分词，硬上限 280 词；中文按去除所有空白后的字符数，硬上限 450 字。
  中英混写按 `language` 声明的主语言统一计数。配置的 `word_budget` 高于对应硬上限，
  或正文超过槽位预算，均拒绝编译。
- 保护区基线保存于 `.paperflow/outline_baseline.json`，哈希口径与 D2 相同：CRLF、CR
  统一为 LF，删除槽位正文但保留围栏行，其余字符原样保留。编译只读取基线；已有基线
  必须用 `pf outline baseline --force` 显式刷新，单独跑 `compile` 不会改动它。
  也可用 `compile --baseline <路径>` 显式读取同一草稿和 outline 的 D1/D2 Word 基线。
- 编译从围栏正文提取 Pandoc 单项/组合引用和 LaTeX `\cite` 多键引用，并与当前
  `slot_id + content_hash` 已签文献卡的键取并集。并集超出 `allowed_refs` 时返回
  `ERR_REF_NOT_WHITELISTED` 并列出全部越界键。
- 主要错误码：`ERR_SLOT_FENCE`、`ERR_SLOT_EMPTY`、`ERR_OUTLINE_BASELINE_MISSING`、
  `ERR_PROTECTED_BASELINE_MISMATCH`、`ERR_SLOT_BUDGET_CONFIG`、
  `ERR_SLOT_BUDGET_EXCEEDED`、`ERR_REF_NOT_WHITELISTED`。`--json` 输出结构化字段和
  `details`，便于 E2 拒绝交付并保留原稿。

## 本机 Agent 扩写

E2 通过 `.paperflow/runtime.yaml` 调度本机已登录的 Agent CLI，不引入云端模型 SDK，
也不要求 API Key。命令是 argv 数组，始终使用 `shell=False` 执行。

Codex 示例（`codex exec` 已在本机登录）：

```yaml
version: 1
command:
  - codex
  - exec
  - --skip-git-repo-check
  - --sandbox
  - read-only
  - --ephemeral
  - --color
  - never
  - --output-last-message
  - "{output_file}"
  - "-"
prompt_mode: stdin        # stdin 或 file
output_mode: file         # stdout 或 file；file 需要 {output_file}
delivery_mode: slot_body  # slot_body 或 candidate_draft
output_format: raw        # raw（final message 可直接用）或 markers（强制标记）
timeout_seconds: 300
max_output_chars: 200000
working_directory: "."
env: {}
```

其他本地 CLI 可把 `command` 改为例如 `["claude", "-p", "-"]` 或使用
`prompt_mode: file` 并把 `{prompt_file}` 放入 argv。`{workspace}`、`{prompt_file}`、
`{output_file}`、`{run_dir}`、`{slot_id}` 是可用占位符；文件模式缺少对应占位符会
`ERR_AGENT_CONFIG_INVALID`。

```powershell
# 先显式批准保护区基线
uv run pf outline baseline --workspace "D:\Papers\我的 论文"

# 运行一个槽位；默认仅在候选通过 E1 后发布
uv run pf agent expand results_a --workspace "D:\Papers\我的 论文" --json

# 只运行并校验，不改草稿
uv run pf agent expand results_a --workspace "D:\Papers\我的 论文" --dry-run
```

流程：

- 先运行 E1 `compile_outline`，确认当前围栏、保护区和预算有效。
- 生成自包含提示词，包含槽位 ID、主语言、当前计数/预算、锁定首尾句、白名单键和
  当前正文。`prompt_mode: file` 时提示词写入本次运行目录。
- 执行本机 CLI，捕获 stdout、stderr、退出码和耗时；超时或非零退出直接失败。
- `delivery_mode: slot_body` 要求模型只返回替换正文；E2 只替换目标围栏正文。
  `candidate_draft` 允许返回完整草稿，用于人工/自动候选稿校验。
- 候选写入 `.paperflow/cache/agent/<时间>-<id>/candidate.md`，并用 E1 的
  `compile_outline(draft_text=...)` 校验围栏、保护区、预算和引用白名单。
- 只有校验通过且 `--dry-run` 未设置时，才用临时文件 + 原子替换发布草稿。
  任何模型失败、超时、输出格式错误或 E1 拒绝都保留原稿与基线原字节。

`output_format: markers` 要求最终回答位于 `<<<PAPERFLOW_BODY>>>` /
`<<<END_PAPERFLOW_BODY>>>`（或完整草稿的 `<<<PAPERFLOW_DRAFT>>>` /
`<<<END_PAPERFLOW_DRAFT>>>`）之间，避免 CLI 日志混入正文。`raw` 允许无标记正文；
若输出仍带标记会自动提取，并会尝试去掉最外层 Markdown 代码围栏。

主要错误码：`ERR_AGENT_CONFIG_MISSING`、`ERR_AGENT_CONFIG_INVALID`、
`ERR_AGENT_MISSING`、`ERR_AGENT_TIMEOUT`、`ERR_AGENT_EXIT`、
`ERR_AGENT_OUTPUT_MISSING`、`ERR_AGENT_OUTPUT_INVALID`、`ERR_DRAFT_CHANGED`、
`ERR_BASELINE_CHANGED`、`ERR_CANDIDATE_SCOPE`、`ERR_EXPANSION_WRITE_FAILED`，以及 E1
的围栏、预算和引用错误码。`--json` 输出运行目录、退出码、stdout/stderr 尾部、
候选路径和校验计数。

## 期刊迁徙与 Papilot 交接

F1 在一个候选投稿 Git 分支上，用 Pandoc 和实际期刊 LaTeX 模板生成 `main.tex`，
编译并核对公式、图、表、引用与交叉引用后再交给原版 Papilot 加载。Markdown 在全部
检查通过前始终是真源。

```powershell
# 模板必须是带 \documentclass{...} 的 Pandoc LaTeX 模板
uv run pf migrate run --workspace "D:\Papers\我的 论文" `
  --branch submission/elsarticle `
  --template prewrite\elsarticle-pandoc.tex `
  --papilot-source D:\vibe-coding\papilot `
  --json
```

流程：

1. 校验草稿和模板；从模板解析文档类，并用 `kpsewhich` 定位实际 `.cls`，记录
   Pandoc 版本、模板 SHA-256、文档类路径/版本/SHA-256。
2. 确保工作区是 Git 仓库；在干净的 tracked 状态上创建或切换
   `--branch`。默认输出到 `submissions/<分支名替换斜杠后>/`。
   `--force` 允许复用分支，提交产物仍需选择一个新目录，已有目录原样保留。
3. 复制 `source.md`、Pandoc 模板、`refs/references.bib` 和 `figures/`/`assets/`，
   用 `pandoc --from=markdown-smart --to=latex --standalone --natbib --wrap=none`
   生成 `main.tex`。
4. 对比迁徙前后的公式、图、表、引用和交叉引用次数，包含重复键。差异和对应行号
   写入 `migration_report.json` 并阻止交接。
5. 用 `latexmk -pdf -interaction=nonstopmode -file-line-error -synctex=1` 实际编译，
   检查退出码、PDF、未定义引用、未定义文献和 LaTeX 错误；日志保存为
   `migration_compile.log`，问题尽量定位到 `main.tex:行号`。
6. 启动原版 Papilot（`--papilot-source` 或 PATH 中的 `papilot`），用隔离数据目录请求
   `/api/projects/open` 加载候选分支，记录 Papilot 版本、项目 ID 和启动命令；随后
   停止 Papilot。PaperFlow 不修改 Papilot 源码或数据。
7. 全部通过后才写入 `latex_source_of_truth: true` 和 `SOURCE_OF_TRUTH` 标记，
   提交候选分支，记录 handoff commit。报告同时写入
   `submissions/<branch>/migration_report.json` 和
   `.paperflow/migrations/<migration_id>.json`；后者包含最终交接提交。

失败时（内容计数不一致、LaTeX 编译错误、未定义引用/文献、Papilot 加载失败）不提交
handoff，报告中的 `markdown_source_of_truth` 仍为 `true`。例如在草稿中加入
`\ref{fig:missing}`，报告会给出 `ERR_MIGRATION_UNDEFINED_REFERENCE` 及
`main.tex` 行号，Markdown 保持真源。

示例使用本机 Pandoc 3.14、MiKTeX `elsarticle.cls` 3.5（2026/01/09）和
Papilot 0.10.4。主要错误码：`ERR_MIGRATION_TEMPLATE`、`ERR_MIGRATION_PANDOC`、
`ERR_MIGRATION_LATEXMK`、`ERR_MIGRATION_GIT`、`ERR_MIGRATION_DIRTY`、
`ERR_MIGRATION_OUTPUT_EXISTS`、`ERR_MIGRATION_CONTENT`、
`ERR_MIGRATION_COMPILE`、`ERR_MIGRATION_UNDEFINED_REFERENCE`、
`ERR_MIGRATION_UNDEFINED_CITATION`、`ERR_MIGRATION_PAPILOT`。

## Word 导师审阅导出

D1 从 Markdown 草稿生成导师审阅版 DOCX，并在每个槽位段落外写入隐藏 OOXML 书签
`pf_slot_<slot_id>`；槽位 ID 不会出现在可见正文。Markdown 仍是真源，导出不改草稿。

前置：安装 Pandoc 3.x，确保 `pandoc --version` 可运行（`pf doctor` 会报告），
或使用 `--pandoc` 指定路径。PATH 尚未刷新时，导出也会检查 Windows 用户级
`%LOCALAPPDATA%\Pandoc\pandoc.exe` 和 `%PROGRAMFILES%\Pandoc\pandoc.exe`。

```powershell
uv run pf word export --workspace "D:\Papers\我的 论文"
uv run pf word export --workspace "D:\Papers\我的 论文" `
  --output submissions\review.docx --json
```

默认输出 `submissions/<draft_stem>_advisor.docx`，基线
`.paperflow/word_baselines/<docx_stem>.json`。已有输出或基线默认拒绝覆盖，确认后加
`--force`。

导出流程：

- 读取 outline/draft，校验每个槽位恰有一对有序围栏；
- 临时 Markdown 用 Pandoc `--from=markdown-smart --to=docx` 生成 DOCX；
- 用 `python-docx` + `lxml` 查找 `pf_slot_*` 自定义样式段落，插入
  `w:bookmarkStart` / `w:bookmarkEnd`，并复核书签名称、ID、起止范围和可见文字；
- 写入保护区哈希、槽位正文、可见文字和 DOCX 哈希到基线。

基线锁定槽位外文本的 SHA-256，同时保存每个槽位的正文与 DOCX 可见文字，供 D2 把
批注/修订映射回槽位。双槽位相似或相同正文依靠书签区分，不靠文本猜测。详细契约见
[docs/specs/02_word_bridge.md](docs/specs/02_word_bridge.md)。

## Word 回流与审批

D2 解析导师在 Word 中保存的批注、插入和删除，生成待审批提案；导入本身不改草稿、
outline 或基线。

```powershell
uv run pf word import --workspace "D:\Papers\我的 论文" `
  --docx submissions\reviewed.docx
uv run pf word proposals --workspace "D:\Papers\我的 论文" --status pending
uv run pf word approve --workspace "D:\Papers\我的 论文" --proposal <uuid>
uv run pf word reject --workspace "D:\Papers\我的 论文" --proposal <uuid>
```

- 跨段批注按当前 `pf_slot_*` 书签范围关联全部受影响槽位；书签丢失时按基线可见
  文本回退，多个候选无法区分时保留 `unmapped`。
- `replace` / `delete` / `insert` 审批会把记录文本应用到 mapped 槽位或 protected
  区域；comment 审批需 `--replacement`，或 `--acknowledge` 仅关闭意见。
- 修改槽位外保护区时必须在审批时显式加 `--refresh-baseline`；若命中 outline 的
  `topic_sentence` / `closing_bridge`，同步更新对应句子并重算保护区哈希。
- 同一 Word 文件重复导入按提案指纹幂等；已接受/拒绝的提案不会复活。

## 共享 MCP 服务

启动本地 stdio MCP Server；工作区绑定，槽位由 `--slot` 指定，单槽位 outline
可自动推断：

```powershell
uv run pf mcp serve --workspace "D:\Papers\我的 论文" --slot discussion_1
```

服务端从 `prewrite/outline.yaml` 重新读取 `allowed_refs`，因此修改白名单无需重启。
六个工具为：`search_library`、`read_ref_page`、`get_asset_fact`、
`emit_evidence_card`、`finalize_slot_audit`、`sync_bibtex`：

- `search_library` 的两路召回都受当前槽位白名单约束；调用方的
  `allowed_refs` 只能取交集。
- `read_ref_page`、`emit_evidence_card` 和 `sync_bibtex` 在读取或写入前检查
  每个 cite_key。
- `emit_evidence_card` 与 `finalize_slot_audit` 由服务端从当前围栏正文重算
  content_hash；旧哈希返回 `ERR_STALE_CONTENT`。卡片分支支持文献、实验资产和
  橙卡，资产卡还要求已锁定的实验清单。
- `finalize_slot_audit` 检查正文引用覆盖、当前 PDF 指纹、白名单并集以及至少一张
  合规橙卡，然后更新同一轮 `slot_audits`。
- `sync_bibtex` 校验整批 cite_key 后才写目标 `.bib`，保留目标已有条目并跳过已存在键。
  自定义源 `.bib` 在 `pf refs import --bib` 时登记为只读来源。此前以自定义路径导入的库可重新导入以登记来源。
- `get_asset_fact` 读取锁定的 `artifacts/results_manifest.json`；按 `asset_id`
  或关键词查询返回资产和指标，未注册或清单漂移时返回明确错误。

## Web 工作台（Phase 1B / W1–W10）

W1 提供只读的工作区与槽位总览：SQLite 状态、outline/草稿、保护区基线、槽位语言、
围栏、字数/预算、正文哈希、白名单与正文引用。它在服务启动时绑定一个工作区，只监听
`127.0.0.1`。点击“运行编译校验”调用 E1 只读校验。点击“预览保护区”可查看草稿路径、保护区文本和新旧哈希；输入 `REFRESH` 并批准后才写入基线。环境诊断按需探测本机工具。

```powershell
uv sync --extra web
cd web
npm ci
npm run build
cd ..
uv run pf web serve --workspace "D:\Papers\我的 论文" --port 8765
```

构建完成后，`pf web serve` 同时托管界面和 API，无需另起前端服务。打开
`http://127.0.0.1:8765/`，或直接打开 `http://127.0.0.1:8765/slots/<slot_id>` 并刷新。
槽位抽屉支持 Tab、方向键、Enter 和 Esc。未初始化、缺 outline、outline 解析失败和围栏损坏
都会在页面中显示可操作提示。未知 `/api/*` 返回 JSON 404。

生产页面从同源加载脚本、样式和接口，使用系统字体。所有响应附加内容安全策略（CSP）、
`X-Content-Type-Options: nosniff` 和 `Referrer-Policy: no-referrer`。Host 与 Origin
检查失败时返回 403。索引模型下载和 Papilot 交接由对应操作触发，离线索引请预缓存模型并添加 `--offline`。

开发模式先运行 `pf web serve`，再在 `web/` 执行 `npm run dev`；Vite 将 `/api` 代理到
`http://127.0.0.1:8765`。

从总览进入「文献库」可导入、按引用键筛选、读取 PDF 物理页及按需渲染页图。目录模式使用 BibTeX 书目，并在指定 PDF 目录查找与引用键同名的 `<cite_key>.pdf`。

从总览或文献库进入「检索」可启动后台索引作业，查看 `queued` / `running` / `succeeded` / `failed` 状态与日志，并在所选槽位的 `allowed_refs` 内执行 FTS5 + sqlite-vec 混合检索。命中会显示片段、物理页、RRF 分数以及向量/FTS 排名，并可直接跳转到文献库对应页。客户端勾选只能缩小白名单，`top_k` 限制为 1–15。预缓存模型后可完全离线运行：

```powershell
uv run pf web serve --workspace "D:\Papers\我的 论文" --offline
```

- `POST /api/search/index`、`GET /api/jobs/{job_id}`、`GET /api/search/status`、`POST /api/search`
  为 W4 端点。索引作业单 worker 串行执行；失败回滚且不破坏既有索引。无索引返回
  `ERR_INDEX_NOT_BUILT`，模型或维度不一致返回 `ERR_INDEX_MODEL_MISMATCH`。
- `GET /api/health`、`GET /api/workspace`、`GET /api/slots`、`GET /api/slots/{slot_id}`
  为 W1 全部端点。请求不能切换工作区；Host 与 Origin 仅允许 loopback。
- `citations_outside_allowed_refs` 只是正文引用与 `allowed_refs` 的差集；E1 完整判定
  （含已签文献卡并集）由“运行编译校验”提供。
- 单槽位围栏损坏时，其他可独立解析的槽位继续展示；全文保护区状态为“无法判定”。
- 契约与错误码见 [docs/specs/03_web_workbench.md](docs/specs/03_web_workbench.md)。

## 开发检查

```powershell
uv run ruff check src tests
uv run mypy src
uv run pytest -q
```
