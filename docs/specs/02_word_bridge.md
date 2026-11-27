# 02 — Word 导师审阅桥（D1 导出 / D2 回流设计）

本规范定义 PaperFlow 与导师 Word 审阅之间的单向导出与后续回流契约。D1 只实现
**导出导师审阅版 DOCX、写入隐藏槽位书签、保存导出基线**；D2 才解析批注、修订和
待审批提案。Markdown 草稿始终是真源，DOCX 是审阅副本，不是新的写作真源。

## 1. 范围与边界

- 输入：工作区的 `prewrite/outline.yaml` 与 `draft_md/draft.md`。
- 输出：一个 `.docx` 文件和一个位于 `.paperflow/word_baselines/` 的 JSON 基线。
- D1 不修改草稿、不导入 Word 修改、不刷新保护区基线。
- D2 通过基线中的书签名称、槽位正文和保护区哈希，把批注/修订映射回槽位；无法
  可靠映射时保留 `unmapped`，不自动改写草稿。
- 只用 Pandoc 生成 DOCX；只用 `python-docx` + `lxml` 检查/编辑 OOXML。禁止手写
  ZIP/XML 作为导出主路径。

## 2. 输入、围栏与哈希口径

### 2.1 槽位围栏

槽位正文必须位于恰好一对有序围栏之间，支持：

```markdown
<!-- SLOT_START: results_a -->
正文
<!-- SLOT_END: results_a -->
```

或 LaTeX 风格：

```text
% SLOT_START: results_a
正文
% SLOT_END: results_a
```

同一篇草稿中的每个槽位都必须有且只有一对围栏；围栏风格必须成对一致。围栏识别
忽略代码块内的示例围栏。槽位 ID 按 `outline.yaml` 为准，草稿中出现未知槽位 ID
视为错误。

### 2.2 正文与归一化

- 读取草稿后先将 CRLF、CR 统一为 LF，保留其他字符。
- **槽位正文**：从开始围栏行末换行之后，到结束围栏行首之前；包含正文内部的空行，
  不包含围栏行。该文本的 SHA-256 与 B4 的 `content_hash` 使用同一口径。
- **保护区文本**：整篇归一化草稿删除所有槽位正文后剩下的文本；围栏行本身保留。
  保护区哈希用于锁定人工批准的标题、首尾句、槽间过渡句和其他围栏外内容。
- **源文件哈希**：归一化整篇草稿的 SHA-256。
- **DOCX 哈希**：最终 `.docx` 文件原始字节的 SHA-256。
- 基线中的 `protected_text_sha256` 是 AGENTS §3.3 所指的保护区基线；导出不会自动
  刷新它，只有人类再次显式执行导出时才生成新的基线文件。

## 3. CLI 契约

```powershell
uv run pf word export --workspace "D:\Papers\我的 论文"
```

默认：

- 草稿：`outline.yaml` 的 `draft_file`；
- DOCX：`submissions/<draft_stem>_advisor.docx`；
- 基线：`.paperflow/word_baselines/<docx_stem>.json`；
- Pandoc：`shutil.which("pandoc")`，也可用 `--pandoc` 显式指定。

选项：

```text
--draft PATH      覆盖草稿路径（必须位于工作区内）
--output PATH     覆盖 DOCX 路径（.docx，必须位于工作区内）
--baseline PATH   覆盖基线路径（.json，必须位于工作区内）
--pandoc PATH     指定 Pandoc 可执行文件
--force           覆盖已存在的 DOCX 和基线
--json            输出机器可读摘要
```

默认拒绝覆盖已有 DOCX 或基线，避免把导师已经批注的文件静默替换。`--force` 只
用于人类明确确认要重新导出。

## 4. 导出流水线

1. 读取 outline 与草稿，解析全部槽位围栏；槽位缺失、重复、未知或正文为空均报错。
2. 在内存中生成临时 Pandoc Markdown：
   - 删除围栏行本身，避免槽位 ID 进入可见正文；
   - 把每个槽位正文包在
     `::: {custom-style="pf_slot_<slot_id>"}` … `:::` 中；
   - 其他正文、标题、空行原样保留；
   - 临时 Markdown 不写回草稿，导出完成即清理。
3. 调用 Pandoc：

   ```text
   pandoc <export.md> --from=markdown-smart --to=docx --output <pandoc.docx>
   ```

   `markdown-smart` 关闭智能引号/破折号转换，尽量保持可见文本与草稿一致。未启用
   `--citeproc`，`[@citekey]` 作为可见文本保留，供导师审阅。
4. 用 `python-docx` 打开 Pandoc DOCX，按自定义段落样式找到每个槽位的第一段和
   最后一段；在第一个槽位段落开头插入 `w:bookmarkStart`，在最后一个槽位段落末尾
   插入同 ID 的 `w:bookmarkEnd`。
5. 用 `lxml` 直接解析 `word/document.xml` 复核：书签名称、ID 配对、起止顺序、
   书签范围文本、可见正文不含 `pf_slot_` 注入文本。
6. 复核通过后写入最终 DOCX；计算 DOCX 哈希；生成并原子写入基线 JSON。
7. 任一步失败都不留下半成品 DOCX/基线。

## 5. OOXML 书签契约

- 书签名：`pf_slot_<slot_id>`。
- 槽位 ID 必须匹配 `[A-Za-z0-9_]+`，完整书签名长度不超过 40 个字符；否则报
  `ERR_INVALID_BOOKMARK_NAME`。
- 每个槽位恰好一个书签；`w:bookmarkStart` 与 `w:bookmarkEnd` 共享同一 `w:id`。
- 开始书签必须位于结束书签之前；范围覆盖该槽位的全部段落。
- 槽位 ID 不得作为可见文字写入正文。自定义样式名和书签名只出现在 OOXML 属性/
  样式中，不出现在 `w:t` 文本里。
- Pandoc 自己为标题生成的锚点书签（例如 `_results`）可以保留；它们不属于
  PaperFlow 槽位契约。

双槽位时，即使两个槽位正文完全相同，也必须依靠样式/书签区分，不能靠文本相似度
猜测。

## 6. 导出基线契约

基线文件是 JSON，默认路径：

```text
.paperflow/word_baselines/<docx_stem>.json
```

字段：

```json
{
  "version": 1,
  "baseline_id": "uuid4",
  "docx_path": "submissions/draft_advisor.docx",
  "docx_sha256": "64 hex chars",
  "source_draft": "draft_md/draft.md",
  "source_sha256": "64 hex chars",
  "outline_path": "prewrite/outline.yaml",
  "protected_text_sha256": "64 hex chars",
  "pandoc_version": "pandoc 3.14",
  "exported_at": "2026-11-22T10:00:00+00:00",
  "slots": [
    {
      "slot_id": "results_a",
      "bookmark_name": "pf_slot_results_a",
      "body": "槽位正文（LF 归一化，含内部换行）",
      "body_sha256": "64 hex chars",
      "visible_text": "DOCX 中该书签范围的实际可见文本",
      "paragraph_count": 1
    }
  ]
}
```

约束：

- `slots` 按 DOCX 文档顺序排列，而不是按 YAML 映射顺序。
- `body_sha256` 与 B4 槽位 `content_hash` 同口径。
- `visible_text` 是写入 DOCX 后重新读取书签范围得到的文本，用于 D2 在书签丢失
  时做模糊定位；不是 Agent 提交的摘录。
- 基线只在最终 DOCX 通过书签/可见文本复核后写入。
- D2 导入 Word 时不得自动重写基线；只有人类显式采纳保护区修改并重新导出，才
  生成新基线。
- 基线文件不应随导师审阅版 DOCX 一起发给导师；它保存在 `.paperflow/` 内部。

## 7. 双槽位往返样例

夹具：`tests/fixtures/word/`

`prewrite/outline.yaml`：

```yaml
version: 1
draft_file: draft_md/draft.md
slots:
  results_a:
    allowed_refs: []
  results_b:
    allowed_refs: []
```

`draft_md/draft.md`（节选）：

```markdown
# Results

The following results were approved by the advisor for review.

<!-- SLOT_START: results_a -->
The northern basin showed a 12% increase in monthly composite temperature, while the southern basin remained stable.
<!-- SLOT_END: results_a -->

A short bridge separates the two similar paragraphs.

<!-- SLOT_START: results_b -->
The northern basin showed a 12% increase in monthly composite temperature, while the southern basin remained stable in the second year.
<!-- SLOT_END: results_b -->

End of the advisor review draft.
```

导出后应得到：

| 书签 | 范围 | 可见正文 | 不得包含 |
|---|---|---|---|
| `pf_slot_results_a` | 第一个槽位段落 | 以 `stable.` 结束的句子 | `in the second year` |
| `pf_slot_results_b` | 第二个槽位段落 | 以 `in the second year.` 结束的句子 | 仅属于 A 的结束位置 |

可见正文（DOCX 段落）应包含且只包含一次：

```text
Results
The following results were approved by the advisor for review.
The northern basin showed a 12% increase in monthly composite temperature, while the southern basin remained stable.
A short bridge separates the two similar paragraphs.
The northern basin showed a 12% increase in monthly composite temperature, while the southern basin remained stable in the second year.
End of the advisor review draft.
```

基线中两个槽位的 `bookmark_name` 分别为 `pf_slot_results_a` 和
`pf_slot_results_b`；`body` 分别保存两段正文；`visible_text` 与上表一致。

D2 的预期往返：

1. 导师在第二个槽位的 `in the second year` 上写批注；
2. D2 读取 `word/document.xml`，命中 `pf_slot_results_b` 的开始/结束范围；
3. 批注关联到 `results_b`，保留原文和范围；
4. 若 Word 保存后书签丢失，D2 用基线 `visible_text`/`body` 与批注范围做模糊定位；
   两段高度相似且无法区分时标记 `unmapped`，不自动修改任一槽位；
5. D2 只生成待审批提案；人类采纳后才改草稿/刷新保护区基线。

## 8. 错误码

| 错误码 | 含义 |
|---|---|
| `ERR_PANDOC_MISSING` | PATH 或 `--pandoc` 找不到可执行 Pandoc |
| `ERR_PANDOC_FAILED` | Pandoc 启动失败、超时或非零退出 |
| `ERR_WORD_OUTPUT_EXISTS` | DOCX 已存在且未给 `--force` |
| `ERR_WORD_BASELINE_EXISTS` | 基线已存在且未给 `--force` |
| `ERR_WORD_PATH_OUTSIDE` | 草稿/输出/基线不在工作区内 |
| `ERR_WORD_DRAFT_NOT_FOUND` | 草稿不存在或不可读 |
| `ERR_WORD_DRAFT_INVALID` | 草稿不是 Markdown 文件 |
| `ERR_WORD_OUTPUT_INVALID` | 输出不是 `.docx`，或基线不是 `.json` |
| `ERR_WORD_SLOT_CONTEXT` | 围栏缺失、重复、未知或顺序错误 |
| `ERR_WORD_EMPTY_SLOT` | 槽位正文为空 |
| `ERR_WORD_UNSUPPORTED_CONTENT` | 槽位正文包含会破坏临时 Div 的 `:::` 行 |
| `ERR_INVALID_BOOKMARK_NAME` | 槽位 ID 不能形成合法 `pf_slot_<id>` 书签 |
| `ERR_WORD_SLOT_NOT_FOUND` | Pandoc DOCX 中找不到槽位样式段落 |
| `ERR_WORD_BOOKMARK_INVALID` | 书签名称/ID/顺序/范围/可见文本复核失败 |
| `ERR_WORD_WRITE_FAILED` | DOCX 或基线写入失败 |

可恢复的业务错误由引擎抛出带 `code`/`hint` 的 `WordBridgeError`；CLI 文本模式打印
错误与提示，`--json` 模式输出
`{ok:false, error_code, message, hint}` 并以非零退出码结束。

## 9. Windows 与外部工具

- 文件读写显式 `encoding="utf-8"`；路径使用 `pathlib.Path`。
- Pandoc 通过 `shutil.which("pandoc")` 或 `--pandoc` 定位，使用
  `subprocess.run([...], shell=False)`，设置超时并捕获 stdout/stderr。PATH 未刷新时，
  再检查 Windows 用户级 `%LOCALAPPDATA%\Pandoc\pandoc.exe` 和
  `%PROGRAMFILES%\Pandoc\pandoc.exe`。
- 推荐 Pandoc 3.x；本规范实测 Pandoc 3.14。
- 安装后若 `pandoc --version` 不可用，先修 PATH 或使用 `--pandoc`。
- 临时文件放在 `.paperflow/cache/word/` 下，完成或失败后清理。
- 输出和基线使用临时文件 + `replace` 原子替换；不得直接截断已存在的导师文件。

## 10. 未验证与后续

- D1 使用 `python-docx` + `lxml` 打开/检查 DOCX，未在 Microsoft Word GUI 中人工
  点击验证；导师实际批注/修订的 DOCX 由 D2 验收。
- 当前导出面向普通段落槽位；槽位内表格、列表、图片和嵌套 Div 的稳定样式映射
  未纳入 D1 验收。
- Word 重新保存可能重排 `w:id` 或改变书签范围；D2 必须按名称和范围重新解析，
  不能依赖基线中的数字 ID。
- 其他 Pandoc 版本、模板/参考 DOCX、页眉页脚和期刊样式不在 D1 范围。

---

以下为 D2 回流与审批契约。

## 11. D2 导入入口

```powershell
uv run pf word import --workspace "D:\Papers\我的 论文" `
  --docx submissions\reviewed.docx `
  --baseline .paperflow\word_baselines\draft_advisor.json
```

- `--baseline` 省略时先找 `.paperflow/word_baselines/<docx_stem>.json`；若目录中
  恰有一个基线，则使用该唯一基线；否则报 `ERR_WORD_BASELINE_NOT_FOUND`。
- 导入只读 reviewed DOCX、当前 draft 和基线；**不修改草稿、outline 或基线的任何
  字节**。提案写入 SQLite `word_proposals` 表。
- 导入报告返回 `import_id`、插入/跳过数量、mapped/protected/unmapped 计数和每条
  提案。
- 同一 reviewed DOCX 重复导入按 `fingerprint` 幂等；已存在提案不会重复插入，
  已接受/拒绝的提案也不会被重新激活。

## 12. 批注与修订解析

- 批注：
  - `word/comments.xml` 提供 `w:comment` 的 id、author、date 和 `<w:t>` 文本；
  - `word/document.xml` 的 `w:commentRangeStart` / `w:commentRangeEnd` 确定范围；
  - `w:commentReference` 作为无范围批注的落点回退；
  - 批注范围可跨段落、跨槽位；范围文本来自当前 DOCX 的可见 `w:t`。
- 修订：
  - `w:ins` 的可见文本进入文档流；
  - `w:del` 的 `w:delText` 不进入可见流，但作为 `original_text` 保存；
  - 同一作者、相同时间、位置相邻/重叠的 `w:ins` + `w:del` 合并为一条
    `kind=replace` 提案；纯插入/删除保留 `kind=insert` / `kind=delete`；
  - 空修订（仅段落标记）不作为可自动应用的提案；原始 OOXML 仍保留在 DOCX 中。
- 可见文本的段落以 `\n` 分隔；归一化只用于比较，不覆盖原始 `anchor_text`、
  `original_text`、`proposed_text` 或 comment 正文。

## 13. 槽位映射

优先级从高到低：

1. **书签重叠**：当前 DOCX 中 `pf_slot_<slot_id>` 的范围与批注/修订范围相交；
   命中一个或多个槽位即关联全部命中槽位。跨段批注通常命中两个槽位。
2. **保护区**：当前所有基线槽位书签都存在，但范围落在所有书签之外，标记
   `protected`，不关联槽位。
3. **书签丢失回退**：存在缺失书签时：
   - 修订的变更文本（replace/insert 用新文本，delete 用删除文本）只出现在一个
     槽位时，直接映射该槽位；
   - 变更文本出现在当前草稿的保护区时，标记 `protected`；
   - 批注范围文本完整包含一个或多个基线槽位可见文本时，映射这些槽位；
   - 批注范围文本是多个槽位文本的子串时，若锚点长度不足以覆盖多个槽位，标记
     `unmapped`；若锚点长度覆盖多个槽位的合计文本，映射全部高相关槽位；
   - 其余情况使用 `rapidfuzz.partial_ratio`，阈值 `85`，第一名与第二名差距至少
     `10` 才映射；否则 `unmapped`。
4. 无法可靠定位、多个候选接近、或文本在重复槽位中同样出现时，保留原始
   `anchor_text` / comment 正文 / OOXML 载荷，`mapping_status=unmapped`，不自动
   修改任何槽位。

`mapping_status` 枚举：`mapped`、`partial`、`protected`、`unmapped`。
跨槽位批注的 `affected_slots` 必须列出全部命中槽位。映射依据和候选分数保存在
`raw_payload_json`，供人工复核。

## 14. 提案存储

SQLite 表 `word_proposals`（D2 首次导入自动创建，旧工作区无需重建）：

- `proposal_id`、`fingerprint`（唯一）、`import_id`
- `docx_path`、`baseline_path`（工作区相对路径）
- `kind`：`comment` / `insert` / `delete` / `replace`
- `author`、`occurred_at`
- `anchor_text`、`original_text`、`proposed_text`
- `context_before`、`context_after`
- `affected_slots_json`、`mapping_status`、`mapping_reason`
- `raw_payload_json`（原始注释/修订 id、范围、书签范围、候选分数）
- `status`：`pending` / `accepted` / `rejected`
- `created_at`、`decided_at`

`anchor_text` 是 Word 当前可见锚点；`original_text` 是被删除/被替换的文本；
`proposed_text` 是插入文本、替换文本或 comment 正文。

## 15. 审批与基线刷新

```powershell
uv run pf word proposals --workspace "D:\Papers\我的 论文" --status pending
uv run pf word approve --workspace "D:\Papers\我的 论文" `
  --proposal <uuid> `
  [--replacement "人工批准的替换文本"] `
  [--refresh-baseline]
uv run pf word reject --workspace "D:\Papers\我的 论文" --proposal <uuid>
```

- `replace` / `delete` / `insert` 按记录文本定位并应用到 mapped 槽位或 protected
  区域；匹配到多个位置且上下文无法区分时返回 `ERR_WORD_ANCHOR_AMBIGUOUS`，不改文件。
- `comment` 是意见而非结构化替换：审批必须提供 `--replacement`，或者用
  `--acknowledge` 只关闭意见、不改草稿。
- `unmapped` 不得自动应用；人工可 `--acknowledge` 关闭或 `reject` 保留原样。
- `protected` 提案必须显式 `--refresh-baseline`，否则在写文件前返回
  `ERR_WORD_BASELINE_REFRESH_REQUIRED`。
- 保护区编辑若命中 `outline.yaml` 中某个槽位的 `topic_sentence` 或
  `closing_bridge`，同步更新对应字段；无法唯一定位时拒绝并要求人工处理。
- `--refresh-baseline` 显式重算基线中的 `source_sha256`、
  `protected_text_sha256` 和各槽位 `body` / `body_sha256`，并写入
  `refreshed_at` / `refresh_reason`。不传时基线字节保持不变。
- 普通映射的编辑仅在已映射槽位的各自正文内定位，跨槽位意见可保留全部关联。
- 刷新前核对现有保护区与基线；已有无关改动时返回 `ERR_WORD_BASELINE_STALE`。
- 草稿、outline、基线使用临时文件 + 备份替换；任一步文件替换或审批状态落库失败，回滚已发布的文件。
- 成功审批将对应提案状态改为 `accepted`；`reject` 只改状态，不改草稿或基线。

## 16. D2 真实夹具

`tests/fixtures/word_review/`：

- `exported.docx`：D1 导出的原始审阅版；
- `baseline.json`：对应 D1 基线；
- `reviewed.docx`：Microsoft Word 16.0 实际打开、添加批注/修订后保存；
- `reviewed_no_bookmarks.docx`：同一 Word 文档删除 `pf_slot_*` 书签后保存；
- `prewrite/outline.yaml`、`draft_md/draft.md`：源草稿与锁定首尾句。

`reviewed.docx` 包含：

| 类型 | 内容 | 预期映射 |
|---|---|---|
| 跨段批注 | A 句到 B 句 | `results_a` + `results_b` |
| B 批注 | `stable` → `unchanged` | `results_b` |
| 共同短语批注 | A 中 `southern basin remained stable` | 有书签时 A；无书签时 unmapped |
| A 修订 | `12%` → `15%` | `results_a` |
| B 插入 | `also ` | `results_b` |
| B 删除 | ` in the second year` | `results_b` |
| 锁定 topic | `primary test region` → `primary validation region` | protected |
| 锁定 closing | `remains provisional` → `remains preliminary` | protected |

`reviewed_no_bookmarks.docx` 用于验证：跨段批注仍映射 A+B、锁定句仍识别为
protected、B 的唯一删除仍映射 B；共同短语/短 `stable` 批注和 A 的相似替换在缺少
书签时保留为 `unmapped`。

## 17. D2 错误码

| 错误码 | 含义 |
|---|---|
| `ERR_WORD_REVIEW_DOCX_NOT_FOUND` | reviewed DOCX 不存在 |
| `ERR_WORD_REVIEW_INVALID` | 不是有效 DOCX，或无法解析批注/修订 |
| `ERR_WORD_BASELINE_NOT_FOUND` | 找不到 D1 基线 |
| `ERR_WORD_BASELINE_INVALID` | 基线 JSON 不符合契约 |
| `ERR_WORD_PROPOSAL_NOT_FOUND` | 提案不存在 |
| `ERR_WORD_PROPOSAL_NOT_PENDING` | 提案已接受/拒绝 |
| `ERR_WORD_PROPOSAL_UNMAPPED` | 无可靠槽位映射，不能自动应用 |
| `ERR_WORD_COMMENT_REPLACEMENT_REQUIRED` | comment 审批缺少 replacement |
| `ERR_WORD_BASELINE_REFRESH_REQUIRED` | protected 修改未显式刷新基线 |
| `ERR_WORD_BASELINE_STALE` | 刷新前保护区已偏离已批准基线 |
| `ERR_WORD_ANCHOR_NOT_FOUND` | 草稿中找不到原文本/插入上下文 |
| `ERR_WORD_ANCHOR_AMBIGUOUS` | 草稿中存在多个无法区分的候选 |
| `ERR_WORD_INVALID_APPROVAL` | 参数组合或提案类型不允许 |
| `ERR_WORD_PROPOSAL_STATUS` | 列表过滤状态非法 |
| `ERR_WORD_WRITE_FAILED` | 草稿/outline/基线写入失败 |

## 18. D2 未验证与边界

- 真实 Word 夹具由 Word 16.0 保存并读取，但未在 Microsoft Word GUI 中人工点击
  审批；审批由 CLI 完成。
- 复杂表格、图片、嵌套修订、移动修订（`w:moveFrom`/`w:moveTo`）和已解决批注
  的线程状态不在本轮自动应用范围；原始 OOXML 保留，人工可 reject/acknowledge。
- 保护区 sentence 同步只支持可在 outline.yaml 中唯一定位的完整句子；复杂 YAML
  引号/多行标量需人工处理。
- 无书签且多个槽位正文高度相似时，自动映射会保守地保留 `unmapped`；这是设计
  要求，不应以模糊分数强行猜测。
- 审批失败回滚覆盖普通文件写入错误；未模拟操作系统级并发写/断电。
