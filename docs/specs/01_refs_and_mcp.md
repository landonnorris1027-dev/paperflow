# 01 — 本地文献引擎、SQLite 存储与共享 MCP 详细设计规范

本规范定义 PaperFlow（引擎 A）的核心知识底座与共享 MCP 服务，覆盖：

1. `.paperflow/state.sqlite` 完整建表结构（`WAL` + `FTS5` + `sqlite-vec`）；
2. Zotero Better BibTeX 只读同步与零 Token 本地索引管线；
3. 服务端槽位白名单鉴权与扩写出口硬闸门；
4. 后端确定性核验引擎（引文匹配与事实支持分离、数字精确校验、三类依据分治）；
5. 面向引擎 A 与原版 Papilot 的 6 个标准 MCP 工具契约。

---

## 1. SQLite 存储引擎与建表规范（`src/paperflow/core/db.py`）

### 1.1 连接初始化与 Windows 兼容规则

每次打开 `.paperflow/state.sqlite` 必须按以下顺序初始化：

```python
conn.execute("PRAGMA journal_mode = WAL;")
conn.execute("PRAGMA synchronous = NORMAL;")
conn.execute("PRAGMA foreign_keys = ON;")
conn.execute("PRAGMA busy_timeout = 5000;")

# 加载 sqlite-vec（Windows 下必须显式开关扩展加载权限）
conn.enable_load_extension(True)
try:
    sqlite_vec.load(conn)
finally:
    conn.enable_load_extension(False)

```

### 1.2 完整建表 SQL

说明：

* `FTS5` 强制使用 `tokenize='trigram'`，开箱即用支持中英文混排论文的子串召回，避免标准 `unicode61` 对中文分词失效。
* `ref_chunks_vec` 的向量维度与 `system_meta.embedding_dim` 绑定（默认使用 `intfloat/multilingual-e5-small`，维度 `384`，兼顾中英跨语种检索与普通 Windows 笔记本 CPU 速度；切换至 `BAAI/bge-m3` 1024 维时由系统检测维度变化并触发重建）。

```sql
-- 1. 系统元数据（记录 Schema 版本、当前向量模型与维度）
CREATE TABLE IF NOT EXISTS system_meta (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL,
    updated_at TEXT NOT NULL DEFAULT (datetime('now'))
);

-- 2. 文献元数据主表（Zotero BBT / .bib + 本地 PDF 绑定）
CREATE TABLE IF NOT EXISTS references_meta (
    cite_key TEXT PRIMARY KEY,
    title TEXT NOT NULL,
    authors_json TEXT NOT NULL,              -- JSON 数组: ["Chen, X.", "Li, Y."]
    year INTEGER,
    venue TEXT,
    doi TEXT,
    bibtex_raw TEXT NOT NULL,                -- 原始 BibTeX 条目，供 sync_bibtex 原样写入
    pdf_path TEXT,                           -- 相对工作区或绝对规范路径
    pdf_sha256 TEXT,                         -- PDF 内容指纹，用于增量同步与证据溯源
    page_count INTEGER DEFAULT 0,
    parser_engine TEXT DEFAULT 'pymupdf',    -- 'pymupdf' | 'docling'
    indexed_at TEXT,
    UNIQUE(cite_key)
);

CREATE INDEX IF NOT EXISTS idx_refs_sha256 ON references_meta(pdf_sha256);

-- 3. 文献逐页原文表（后端确定性核验与按页精读的唯一文本真源）
CREATE TABLE IF NOT EXISTS ref_pages (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    cite_key TEXT NOT NULL REFERENCES references_meta(cite_key) ON DELETE CASCADE,
    pdf_sha256 TEXT NOT NULL,
    page_num INTEGER NOT NULL,               -- 1-based 物理页码
    raw_text TEXT NOT NULL,                  -- 解析原始文本
    normalized_text TEXT NOT NULL,           -- 清洗断行/连字符/多空格后的核验文本
    image_cache_path TEXT,                   -- 懒渲染的 PNG 缓存相对路径
    UNIQUE(cite_key, page_num)
);

-- 4. 文献检索切片表（仅用于混合检索召回）
CREATE TABLE IF NOT EXISTS ref_chunks (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    cite_key TEXT NOT NULL REFERENCES references_meta(cite_key) ON DELETE CASCADE,
    page_num INTEGER NOT NULL,               -- 切片起始 1-based 物理页码
    chunk_index INTEGER NOT NULL,
    section_hint TEXT DEFAULT '',            -- 可选：识别出的章节名（如 Methods / Limitations）
    content TEXT NOT NULL,
    char_start INTEGER NOT NULL,             -- 在对应 ref_pages.normalized_text 中的起止偏移
    char_end INTEGER NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_chunks_cite_page ON ref_chunks(cite_key, page_num);

-- 5. FTS5 全文索引虚表（支持中英混合 trigram 检索）
CREATE VIRTUAL TABLE IF NOT EXISTS ref_chunks_fts USING fts5(
    content,
    cite_key UNINDEXED,
    page_num UNINDEXED,
    content='ref_chunks',
    content_rowid='id',
    tokenize='trigram'
);

-- 6. sqlite-vec 向量索引虚表（维度由代码按 system_meta.embedding_dim 动态渲染，默认 384）
CREATE VIRTUAL TABLE IF NOT EXISTS ref_chunks_vec USING vec0(
    chunk_id INTEGER PRIMARY KEY,
    embedding float[384] distance_metric=cosine
);

-- 7. 段落核验轮次表（配合 finalize_slot_audit 强制闭环）
CREATE TABLE IF NOT EXISTS slot_audits (
    audit_id TEXT PRIMARY KEY,               -- UUIDv4
    slot_id TEXT NOT NULL,
    content_hash TEXT NOT NULL,              -- 归一化后的槽位正文 SHA-256
    status TEXT NOT NULL CHECK (status IN ('in_progress', 'passed', 'failed')),
    total_cards INTEGER NOT NULL DEFAULT 0,
    green_count INTEGER NOT NULL DEFAULT 0,
    yellow_count INTEGER NOT NULL DEFAULT 0,
    red_count INTEGER NOT NULL DEFAULT 0,
    orange_count INTEGER NOT NULL DEFAULT 0,
    missing_citations_json TEXT DEFAULT '[]',       -- 文中出现但未提交证据卡的 cite_key
    unauthorized_citations_json TEXT DEFAULT '[]',  -- 文中出现但不在白名单内的 cite_key
    failure_reasons_json TEXT DEFAULT '[]',
    created_at TEXT NOT NULL DEFAULT (datetime('now')),
    finalized_at TEXT
);
CREATE UNIQUE INDEX IF NOT EXISTS idx_audit_version ON slot_audits(slot_id, content_hash);
CREATE INDEX IF NOT EXISTS idx_slot_audits_lookup ON slot_audits(slot_id, content_hash);

-- 8. 四色证据卡片表（严格分离 quote_match 与 claim_judgment，并分治三类依据）
CREATE TABLE IF NOT EXISTS evidence_cards (
    card_id TEXT PRIMARY KEY,                -- UUIDv4
    audit_id TEXT NOT NULL REFERENCES slot_audits(audit_id) ON DELETE CASCADE,
    slot_id TEXT NOT NULL,
    content_hash TEXT NOT NULL,
    basis_type TEXT NOT NULL CHECK (basis_type IN ('literature', 'artifact', 'synthesis')),
    status TEXT NOT NULL CHECK (status IN ('green', 'yellow', 'red', 'orange')),
    error_category TEXT NOT NULL CHECK (
        error_category IN (
            'numeric', 'polarity', 'causality', 'target',
            'scope', 'definition', 'synthesis_risk', 'none'
        )
    ),
    claim_text TEXT NOT NULL,                -- 草稿中被核验的原子论断句
    claim_judgment_json TEXT NOT NULL,       -- Agent 对“是否支持论断”的逻辑判断依据
    quote_match_json TEXT,                   -- 文献卡必填，含 cite_key、PDF 指纹、物理页、原文偏移及命中片段
    artifact_ref_json TEXT,                  -- basis_type='artifact' 时必填：实验清单指标比对结果
    synthesis_target_json TEXT,              -- basis_type='synthesis' 时必填：被质疑的论证步骤与风险类型
    created_at TEXT NOT NULL DEFAULT (datetime('now'))
);

CREATE INDEX IF NOT EXISTS idx_cards_audit ON evidence_cards(audit_id);
CREATE INDEX IF NOT EXISTS idx_cards_slot_hash ON evidence_cards(slot_id, content_hash);

```

---

## 2. Zotero 只读同步与本地索引管线（`engines/refs.py`）

### 2.1 只读接入策略（零文件锁风险）

* **禁止**直接打开 Zotero 安装目录下的 `zotero.sqlite`。
* 支持两种输入源，均采用纯只读模式：
1. **Better BibTeX 自动导出文件**（推荐）：用户将 Zotero 当前论文 Collection 配置为自动导出至工作区 `refs/library.json`（BetterBibTeX JSON 格式，自带每个条目的本地 PDF 附件路径）与 `refs/references.bib`。
2. **本地文件夹模式**：读取 `refs/references.bib` + `refs/pdfs/<cite_key>.pdf`。


* 同步始终刷新有变化的书目信息。PDF 指纹和解析配置均未变时复用页文本；切片配置、模型标识和维度均未变时复用索引。同维度换模型也须重算向量。
* 内容变更时在事务中更新页、切片及对应 FTS/向量索引；提交后清理失效页图。旧卡保留原始证据，指纹过期的卡不能用于新核验。



### 2.2 文本清洗与分块规则

* **默认解析器**：使用 `PyMuPDF`（`fitz`）按 `sort=True` 提取双栏阅读顺序文本；提供 `--parser docling` 参数，用于对含复杂三线表或密集公式的核心文献做高精度重解析。
* **文本归一化（`normalize_text`）**：同时作用于入库的 `ref_pages.normalized_text` 与核验时的 `verbatim_quote`：
1. 统一换行符为 `\n`，合并 PDF 跨行英文连字符（`r"([A-Za-z])-\n([A-Za-z])"` → `\1\2`）；
2. 统一 Unicode 符号：全角空格转半角、数学负号 `−`/`–` 转 `-`、中文/英文弯引号统一为直引号；
3. 折叠连续空白符为单个空格；规范百分号前空格（`1.2 %` → `1.2%`）。


* **分块策略**：单页内按段落优先切分，目标块长 `450` 字符、重叠 `80` 字符；记录精确的 `page_num`（1-based 物理页码）与 `char_start / char_end`，绝不跨页盲切以保证页码溯源准确。

### 2.3 本地 Embedding 生命周期与混合检索

* **模型与内存控制**：使用 `fastembed.TextEmbedding` 在 CPU（ONNX Runtime）运行。在常驻 MCP Server 进程中，采用懒加载 + 空闲 300 秒自动卸载（`del model; gc.collect()`）策略，避免长期占用内存。
* **混合检索（RRF 融合）**：
1. 向量检索（`ref_chunks_vec`）在白名单过滤集合内取 Top-20；
2. 关键词检索（`ref_chunks_fts`）在白名单过滤集合内取 Top-20；
3. 使用倒数排名融合（Reciprocal Rank Fusion，$k=60$）合并排序，返回 Top-K 结果：

$$\text{score}(d) = \frac{1}{60 + r_{\text{vec}}(d)} + \frac{1}{60 + r_{\text{fts}}(d)}$$




* **懒渲染原页缩略图**：仅当 `read_ref_page(..., render_image=True)` 或前端预览点击时，用 `PyMuPDF` 以 `150 DPI` 渲染该物理页为 PNG，缓存至 `.paperflow/cache/pages/<sha256[:12]>_p<page_num>.png` 并回写 `ref_pages.image_cache_path`。

---

## 3. 服务端槽位白名单鉴权与出口硬闸门

### 3.1 统一服务端白名单解析

* 服务端在启动槽位任务时绑定工作区和槽位，绑定在该任务内不可切换。每次从绑定工作区的 `prewrite/outline.yaml` 读取当前白名单；缺少绑定、槽位未知或请求槽位不一致时返回 `ERR_SLOT_CONTEXT`。空白名单授权零篇文献。
* 搜索始终在白名单内召回；调用方可选的 `allowed_refs` 仅取交集。读页（含渲染）、签发文献卡和同步 BibTeX 在读取原文或写文件前检查文献键，越界返回 `ERR_REF_NOT_WHITELISTED`。批量同步先校验全部键。
* 如启用全库探索，须由宿主另行启动只读探索会话，仅用于检索和读页。省略工具参数不能改变当前任务模式。

### 3.2 扩写出口硬闸门（替代 OS 级文件权限沙箱）

不折腾脆弱的 Windows 文件系统读盘沙箱，改在 `engines/outline.py` 与 `finalize_slot_audit` 中执行**确定性出口扫描**：

1. 从工作区读取该槽位围栏内正文，提取 Pandoc 单项与组合引用（如 `[@a; @b]`）及 LaTeX 的 `\cite`、`\citep`、`\citet` 多键引用，排除代码示例与注释。
2. 将正文引用键与当前版本已签文献卡的 cite_key 取并集，对当前白名单求差集；有差集即失败并列出全部越界键。

---

## 4. 后端确定性核验引擎（`engines/verifier.py`）

核心原则：**“引文确实出现在该页（确定性代码校验）”与“该引文是否逻辑支持草稿论断（Agent 语义判断）”必须彻底拆分记录与展示。**

### 4.1 文献事实卡校验（`basis_type == "literature"`）

当 Agent 调用 `emit_evidence_card` 提交文献卡时，后端按以下 6 步串行执行：

1. 先校验槽位上下文及白名单，再查当前 PDF 指纹、文献和 1-based 物理页。越界返回 `ERR_REF_NOT_WHITELISTED`，授权范围内缺页返回 `ERR_PAGE_NOT_FOUND`。
2. 归一化非空 `verbatim_quote`，在已归一化的该页上用 `rapidfuzz.fuzz.partial_ratio_alignment` 定位，命中区间使用半开区间 [start,end)。归一化时为输出字符保留其对应 raw_text 的起止位置，以便从原页取回展示文本。
3. **85 分模糊匹配底线（硬拦截）**：若 `match_score < 85.0`，直接拒签（`ERR_QUOTE_NOT_FOUND`），要求 Agent 调用 `read_ref_page` 重新核对页码与逐字摘录。
4. 在整页归一化文本上识别完整数字，再选取完全落入命中区间的数字。边界切断数字时拒签。以同一轻量规则从摘录提取数字，比较顺序、数值串与出现次数；保留小数点和正负号，允许规范化千分位，不把百分号等单位纳入数字硬校验。仅使用实际命中区间，超出窗口、重复次数不符或任何数值串不同均返回 `ERR_NUMERIC_MISMATCH`。


5. **单位与否定词软警报（非阻塞，防止误杀）**：
* 检查 `norm_quote` 与真实命中片段 `matched_pdf_excerpt` 之间是否存在否定词极性差异（英文：`not, no, never, without, non-, neither, insignificant`；中文：`未, 无, 不, 非, 并非, 缺乏`）或常见单位符号漂移。
* 若检测到差异，**不拒签**，而是写入 `quote_match.soft_warnings` 列表，供前端 UI 用高亮角标提醒人工重点复核。


6. 将命中区间映射回原页，保存 `raw_text[raw_start:raw_end]` 为 `quote_match.matched_pdf_excerpt`，连同 cite_key、PDF 指纹、物理页和原文偏移落库。CLI 与 UI 展示该原文片段，保留跨行连字符、空白与原始符号。

### 4.2 实验资产卡校验（`basis_type == "artifact"`）

用于核验论文草稿中引用自家实验结果（Results / Discussion）的论断：

1. 按 asset_id 和 metric_key 读取锁定清单，并取得草稿论断实际申报的 claimed_value、claimed_unit 和 claimed_stat_method。申报内容须可在当前版本的论断或其明确关联的表头、图注中定位；不得拿清单字段冒充草稿申报值。提交资产卡时，`claim_text` 逐字引用该槽位内包含数值、单位与口径的连续可见片段，可包含关联的表头、数据行与图注。后端复核槽位正文哈希和该片段，逐项定位申报字段。
2. 数值按十进制比较：绝对差不超过清单值绝对值乘以 1e-4 时通过；清单值为零时要求相等。单位与统计口径默认比较去除首尾空白后的完整字段。若报告使用不同表述，需提供可核对的相同口径后再提交。
3. 申报值、单位或统计口径缺失或冲突时拒绝签发对应资产卡，返回 `ERR_ARTIFACT_VALUE_CONFLICT` 和具体字段。成功时分别保存申报值和清单值，并记录清单来源文件。

### 4.3 对抗式橙卡校验（`basis_type == "synthesis"`）

1. 强制约束：`status` 必须为 `"orange"`，`error_category` 必须为 `"synthesis_risk"`；
2. 必填字段：`risk_type`（`"assumption_mismatch" | "omitted_limitation" | "logical_leap"`）、`target_reasoning_step`（明确指出被质疑的是哪一步推导）以及 `reviewer_question`（审稿人视角的具体追问）；
3. 若空泛敷衍（`reviewer_question` 长度 < 15 字符），后端拒签（`ERR_SHALLOW_ORANGE_CARD`）。

### 4.4 轮次结束统一验收（`finalize_slot_audit`）

1. 签卡与结束核验共用版本规则。服务端按绑定工作区及槽位读取当前稿件唯一配对围栏之间的正文（不含标记行），将 CRLF 和 CR 转 LF，保留其他字符，以 UTF-8 编码计算 SHA-256。缺失或重复围栏报错；请求哈希与实际哈希不符返回 `ERR_STALE_CONTENT`。
2. 仅使用同一 slot_id、content_hash 下成功签发的卡；写入时卡与所属轮次的槽位及版本必须一致。检查 §3.2 的并集；正文每个键都要有当前 PDF 指纹的文献卡覆盖，且本版本至少有一张 synthesis 橙卡。事实卡不能使用 orange；仅计数类型与状态均合规的质询卡。
3. 以同一事务从持久化卡片重算计数、缺项和结论。缺橙卡、越界或缺覆盖均失败并列明原因；补交后可重验。重复结束不新增轮次，正文变更后重新签卡；展示完成状态时按当前版本和有效授权读取。

---

## 5. 共享本地 MCP Server 工具精确契约（`src/paperflow/mcp_server/server.py`）

使用官方 Python `mcp` SDK（`FastMCP`），默认运行于 **stdio 传输模式**（供本机 Codex / Claude Code / Antigravity 及原版 Papilot 直接挂载），启动命令：

```bash
uv run pf mcp serve --workspace <path_to_paper_repo>

```

所有工具统一返回结构化 JSON；发生可恢复业务拒签时返回 `{"ok": false, "error_code": "...", "message": "...", "hint": "..."}`，引导 Agent 自我修正而非抛出未捕获异常。

### 工具 1：`search_library`

混合检索本地文献库（零 Token）。

* **输入参数**：
```json
{
  "query": "string (检索问题或专业术语)",
  "allowed_refs": "list[str] | null（可选，仅收窄服务端白名单）",
  "top_k": "integer (默认 5, 范围 1..15)"
}

```


* **输出结构**：
```json
{
  "ok": true,
  "applied_whitelist": ["chen2022_scale", "wang2023_threshold"],
  "hits": [
    {
      "cite_key": "chen2022_scale",
      "page_num": 11,
      "section_hint": "Discussion",
      "snippet": "Sub-weekly wind mixing events are masked by monthly aggregation...",
      "rrf_score": 0.0328,
      "pdf_sha256": "a1b2c3..."
    }
  ]
}

```



### 工具 2：`read_ref_page`

精读指定文献物理页完整文本，可选懒渲染原页 PNG 供多模态 Agent 查看实验表格/趋势图。

* **输入参数**：
```json
{
  "cite_key": "string",
  "page": "integer (1-based 物理页码)",
  "render_image": "boolean (默认 false)"
}

```


* **输出结构**：
```json
{
  "ok": true,
  "cite_key": "chen2022_scale",
  "page_num": 11,
  "total_pages": 14,
  "pdf_sha256": "a1b2c3...",
  "normalized_text": "完整清洗后的第 11 页文本...",
  "image_path": "D:/Papers/demo/.paperflow/cache/pages/a1b2c3d4e5f6_p11.png"
}

```



### 工具 3：`get_asset_fact`

读取阶段 1 已锁定的自家实验资产清单（`artifacts/results_manifest.json`）。

* **输入参数**：
```json
{
  "asset_id": "string | null (精确查找某个图表或结果表)",
  "query": "string | null (按关键词检索指标名或描述)"
}

```


* **输出结构**：
```json
{
  "ok": true,
  "manifest_locked": true,
  "assets": [
    {
      "asset_id": "tbl_threshold_metrics",
      "source_file": "artifacts/threshold_summary.csv",
      "description": "不同水文气象因子的阈值回归结果",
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



### 工具 4：`emit_evidence_card`

提交单张证据卡片，经 `engines/verifier.py` 确定性硬校验后落库。

* **输入参数**：`card: EvidenceCardInput`。下例描述 card 对象的字段。签发前按 §4.4 核实版本。
```json
{
  "slot_id": "string (必填)",
  "content_hash": "string (当前槽位归一化正文 SHA-256)",
  "basis_type": "literature | artifact | synthesis",
  "status": "green | yellow | red | orange",
  "error_category": "numeric | polarity | causality | target | scope | definition | synthesis_risk | none",
  "claim_text": "string (被核验的草稿原句；资产卡使用本槽位提供指标申报依据的连续原文)",
  "claim_judgment": {
    "supports_claim": "boolean",
    "reasoning": "string (明确说明该依据为何支持/部分支持/反驳草稿论断)"
  },
  "literature_input": {
    "cite_key": "string",
    "page_num": "integer",
    "verbatim_quote": "string (逐字摘录)"
  },
  "artifact_input": {
    "asset_id": "string",
    "metric_key": "string",
    "claimed_value": "number",
    "claimed_unit": "string",
    "claimed_stat_method": "string"
  },
  "synthesis_input": {
    "risk_type": "assumption_mismatch | omitted_limitation | logical_leap",
    "target_reasoning_step": "string",
    "reviewer_question": "string",
    "suggested_fix": "string"
  }
}

```


*按 basis_type 使用 Pydantic v2 判别联合，只接受对应的一组依据字段。上表列出三个分支的字段目录。*
* **成功输出（以 `literature` 为例，注意返回了后端真实截取的原文）**：
```json
{
  "ok": true,
  "card_id": "uuid-...",
  "audit_id": "uuid-...",
  "quote_match": {
    "verified": true,
    "match_score": 96.4,
    "cite_key": "chen2022_scale",
    "numeric_tokens_verified": ["68"],
    "physical_page": 7,
    "pdf_sha256": "a1b2c3...",
    "matched_pdf_excerpt": "Monthly composite temperature explained 68% of inter-annual variance.",
    "soft_warnings": []
  }
}

```


* **拒签输出示例（数字被篡改）**：
```json
{
  "ok": false,
  "error_code": "ERR_NUMERIC_MISMATCH",
  "message": "Quote numeric tokens ['12%'] not found in matched window of chen2022_scale p.7 (window contains ['1.2%']).",
  "hint": "Call read_ref_page('chen2022_scale', 7) to verify exact figures before re-emitting."
}

```



### 工具 5：`finalize_slot_audit`

结束当前槽位本轮核验，触发总检（橙卡底线 + 出口引用白名单 + 引用全覆盖）。

* **输入参数**：
```json
{
  "slot_id": "string",
  "content_hash": "string (当前工作区槽位正文的 SHA-256)"
}

```


* **输出结构**：
```json
{
  "ok": true,
  "audit_id": "uuid-...",
  "audit_status": "passed",
  "summary": {
    "green": 3,
    "yellow": 1,
    "red": 0,
    "orange": 1
  },
  "missing_citations": [],
  "unauthorized_citations": [],
  "failure_reasons": []
}

```



### 工具 6：`sync_bibtex`

从本地已索引的 `references_meta.bibtex_raw` 精准抽取条目写入指定 `.bib` 文件（幂等去重，不破坏目标 `.bib` 中用户手动维护的其他条目）。

* **输入参数**：
```json
{
  "cite_keys": ["string"],
  "target_bib": "string (工作区目标 .bib 路径，须区别于只读源库)"
}

```


* **输出结构**：
```json
{
  "ok": true,
  "added_keys": ["chen2022_scale"],
  "skipped_existing_keys": ["wang2023_threshold"],
  "target_bib_path": "draft_md/references.bib"
}

```



---

## 6. 必过回归测试清单（`tests/integration/test_refs_and_mcp.py`）

A1 验收以下场景的输入和预期结果。B1 至 C1 分别使用实际 PDF、BBT 导出及锁定实验清单实现相应回归，代码交付时执行总纲规定的三项检查。

1. **增量索引幂等性**：同一 PDF 在相同配置下同步两次，第二次解析、切片和向量化次数均为零，行数不增长。
2. **中英混合检索召回**：用中文概念关键词和英文术语分别调用 `search_library`，均能通过 `FTS5(trigram) + sqlite-vec` 召回正确页码。
3. **授权隔离**：绑定仅授权 A 的槽位，检索 B 返回零条，直接读 B、渲染、签卡或写 BibTeX 均失败。未绑定的槽位任务报错；显式空筛选返回零条；省略筛选仍受绑定白名单约束。
4. **数字篡改精准拒签**：从 `sample_paper.pdf` 抽取一句含小数的真实原句，仅将其中数字修改（如 `1.2` → `12`），整句相似度仍 > 90%，调用 `emit_evidence_card` 必须被 `ERR_NUMERIC_MISMATCH` 拒签。
5. **真实原文落库验证**：提交合法摘录后，查询数据库确认 `quote_match.matched_pdf_excerpt` 来自 PDF 原页文本且附带正确 `pdf_sha256` 与 `physical_page`。
6. **否定词软警报不误杀**：构造含轻微否定词表述差异的摘录，验证卡片能签发成功且 `soft_warnings` 非空。
7. **核验闭环总检**：
* 仅提交绿卡就调用 `finalize_slot_audit` → 必须返回 `failed`（`ERR_MISSING_ORANGE_CARD`）；
* 补交 1 张合规橙卡后再次调用 → 返回 `passed`；
* 提交含未授权组合引用的新正文，即使沿用旧哈希也不能完成；旧哈希报版本过期，新哈希报告越界键。正文未改但签卡后撤销其文献授权，即使正文未引用该键也必须报告越界。
8. **相邻数字与原始偏移**：本句 1.2%，相邻句 12%，将本句抄成 12% 必须拒签。另以跨行连字符和 Unicode 负号的正确摘录签发，逐字符比对数据库片段与 raw_text 对应区间。
9. **实验事实**：清单与草稿均为 12 mg 月均值时通过；分别替换为 12 g、年均值或超容差数值，每次拒签并返回对应字段。
10. **错页及漏核**：授权范围内缺页报缺页；选错现有页且无匹配原文时报引文未找到。已有橙卡但组合引用漏一张文献卡时报告缺键，补齐后通过。
