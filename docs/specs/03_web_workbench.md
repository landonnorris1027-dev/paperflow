# 03 — Web 工作台 API 与页面契约（Phase 1B / W1–W10）

本规格覆盖 Phase 1B 的 W1–W10。W1 只读取磁盘状态并在浏览器展示，不写草稿、outline、基线或数据库业务数据，不启动 embedding 模型，不执行 Pandoc、Git、LaTeX、Papilot 或本机 Agent CLI。后续能力见对应模块。

Phase 1B 的模块划分与验收标准见 `docs/执行计划.md`。第 1–9 节记录 W1 的只读契约，第 10 节记录 W2，第 11 节记录 W3，第 12 节记录 W4。

## 1. 范围与非目标

W1 提供：

- `pf web serve --workspace <path> --port 8765`，启动时绑定一个工作区。
- 四个只读 JSON 端点：健康检查、工作区快照、槽位列表、单槽位快照。
- React + TypeScript + Vite + Tailwind 的浅色工作台。总览优先展示槽位，工作区、数据库、outline 和基线状态按需展开，保留重新读取、空态与错误态。
- 未初始化、缺 outline、outline 解析失败、单槽位围栏损坏、数据库损坏的可操作提示。

W1 明确不做：

- 正文编辑、基线审批、编译校验、证据卡签发、审计结束核验、索引、检索、Agent 扩写、Word 导入导出、期刊迁徙。
- 后台作业、SSE、WebSocket。
- 多工作区切换、远程访问、用户认证/多用户。
- 任何 LaTeX → Markdown 同步，任何对 Papilot 源码或数据的写入。

## 2. 启动、绑定与静态托管

```powershell
uv sync --extra web
cd web
npm ci
npm run build
cd ..
uv run pf web serve --workspace "D:\Papers\我的 论文" --port 8765
```

- `web` 是可选依赖组（`fastapi`、`uvicorn`）。未安装时 `pf web serve` 打印 `uv sync --extra web` 并退出 1。
- 工作区在 `create_app` 构造时用 `resolve_workspace` 解析并固定在 `app.state.binding`。没有任何路由、查询参数或请求体可以指定或切换工作区。
- 服务端固定监听 `127.0.0.1`；`--port` 只影响端口。
- 若 `web/dist/index.html` 存在，FastAPI 直接托管构建产物；SPA 深链接回退到 `index.html`。若不存在，`/` 返回一段构建提示 HTML，API 仍可用。
- `/api/*` 路径的未知请求返回 JSON 404，不回退到 SPA；带扩展名的缺失静态资源返回 JSON 404。
- API 禁用 FastAPI 默认的 Swagger UI / ReDoc，避免加载外部 CDN；机器可读契约仍可在 `/api/openapi.json` 获取。

开发模式：先启动 `pf web serve`，再在 `web/` 运行 `npm run dev`，Vite 将 `/api` 代理到 `http://127.0.0.1:8765`。

## 3. 安全边界

每个请求先经过 Host 与 Origin 校验，再进入路由：

| 检查 | 规则 | 失败结果 |
|---|---|---|
| Host | 仅允许 `127.0.0.1`、`localhost`、`::1`，可带端口；大小写与 IPv6 方括号已处理 | 403 `ERR_HOST_FORBIDDEN` |
| Origin | 无 Origin 的本机客户端放行；有 Origin 时协议、主机、端口必须与请求一致。Vite 代理保留浏览器传入的 Host | 403 `ERR_ORIGIN_FORBIDDEN` |
| CORS | 不启用 CORS 中间件，不返回 `Access-Control-Allow-Origin` | 跨源页面无法读取响应 |
| 路径 | 路由不接收工作区路径；槽位 ID 不得为空或包含 `/`、`\`；静态文件解析后必须仍在 `web/dist` 内 | 422 / 403 / 404 |

包括拒绝请求和 500 在内的响应均附加 `X-Content-Type-Options: nosniff`、`Referrer-Policy: no-referrer` 和 CSP。缓存与生产深链接规则见第 18 节。

本边界只防浏览器跨源与 DNS rebinding，不防本机同用户的其他进程。远程访问、反向代理和多用户认证不在 Phase 1B 范围。

## 4. 错误封套与 HTTP 映射

所有失败响应遵循同一封套：

```json
{
  "ok": false,
  "error_code": "ERR_OUTLINE_INVALID",
  "message": "Could not read outline ...: ...",
  "hint": "修复 prewrite/outline.yaml。",
  "details": { "...": "可选，JSON 安全" }
}
```

| HTTP | 场景 | 典型错误码 |
|---|---|---|
| 200 | 读取成功；包括“未初始化/缺 outline/围栏损坏/数据库损坏”的可降级状态 | — |
| 403 | Host/Origin 校验失败 | `ERR_HOST_FORBIDDEN`、`ERR_ORIGIN_FORBIDDEN` |
| 404 | 未知 API 路径、未知槽位、outline 缺失时的单槽位请求 | `ERR_NOT_FOUND`、`ERR_SLOT_NOT_FOUND`、`ERR_OUTLINE_MISSING` |
| 405 | 对只读端点使用写方法 | `ERR_HTTP` |
| 422 | 槽位 ID 非法、outline 存在但无法解析 | `ERR_REQUEST_INVALID`、`ERR_SLOT_ID_INVALID`、`ERR_OUTLINE_INVALID` |
| 500 | 未预期异常；响应只给通用文案，堆栈只进服务端日志 | `ERR_INTERNAL` |

可降级状态一律用 200 + 状态字段表达，不把用户的论文状态当成服务器故障：

- 工作区未初始化：`/api/workspace` 返回 `initialized=false`、`database.status="missing"`、`outline.status="missing"`。
- 数据库损坏：`database.status="error"`，附 `ERR_WORKSPACE_DB`。
- outline 缺失或无法解析：`outline.status="missing"|"error"`，附错误详情；`/api/slots` 返回 `slots=[]` 和 `outline_status`。
- 单槽位围栏损坏：该槽位 `fence_ok=false`、`body=null`、`error.error_code="ERR_SLOT_FENCE"`；其他槽位照常返回；整页仍为 200。

## 5. 端点

### 5.1 `GET /api/health`

```json
{
  "ok": true,
  "name": "paperflow",
  "version": "0.1.0",
  "workspace": "D:\\Papers\\我的 论文",
  "read_only": true,
  "uptime_seconds": 6.036
}
```

### 5.2 `GET /api/workspace`

返回工作区级快照。字段：

| 字段 | 说明 |
|---|---|
| `name` / `path` | 工作区目录名与绝对路径（仅本机页面展示） |
| `initialized` | `database.status=="ok"` 且 `schema_version=="1"` |
| `database.status` | `ok` / `missing` / `error` |
| `database.path` | 相对工作区的 `.paperflow/state.sqlite` |
| `database.schema_version` | 从 `system_meta` 只读读取 |
| `database.embedding_model` / `embedding_dim` | **只读元数据**，不代表 W1 加载了模型 |
| `database.journal_mode` | 实际读取，W1 要求 `wal` |
| `database.integrity` | `PRAGMA integrity_check` 结果 |
| `database.tables` | 实际表清单 |
| `outline.status` | `ok` / `missing` / `error` |
| `outline.draft_file` | 相对工作区的草稿路径 |
| `outline.slot_count` | outline 声明的槽位数 |
| `outline.baseline` | 见 5.5 |
| `warnings` | 面向页面的中文提示列表，不替代结构化字段 |

`database` 使用 `core/db.py::inspect_workspace`：以 `mode=ro` 的 SQLite URI 打开，加载 `sqlite-vec` 扩展后立即关闭扩展开关，执行 WAL/完整性与表检查。加载扩展不等于加载向量模型。

### 5.3 `GET /api/slots`

```json
{
  "ok": true,
  "slots": [
    {
      "slot_id": "english_slot",
      "language": "en",
      "unit": "words",
      "count": 10,
      "budget": 280,
      "limit": 280,
      "content_hash": "8c7c0264feed55db7047b4c652eb24407ffb226eaf3549999c444855d1c176a5",
      "topic_sentence": "English topic sentence outside the fence.",
      "closing_bridge": "English closing bridge outside the fence.",
      "allowed_refs": ["alpha2020"],
      "citations": ["alpha2020"],
      "citations_outside_allowed_refs": [],
      "body": "The measured effect was stable across the primary window [@alpha2020].\n",
      "fence_ok": true,
      "error": null
    }
  ],
  "outline_status": "ok",
  "outline_error": null
}
```

- 槽位顺序为 outline 中的声明顺序。
- `unit` 来自 `slot_budget_limit`（`words` / `characters`）；`budget` 是 `word_budget` 或语言硬上限；`limit` 是硬上限。
- `count` 来自 `count_slot_units`，只统计一对围栏之间的正文。
- `content_hash` 来自 `read_slot_body`，对归一化（CRLF/CR → LF）后的围栏正文取 SHA-256。
- `citations` 来自 `extract_citations`，忽略示例块、行内代码与注释。
- `citations_outside_allowed_refs` 仅为**正文引用 − allowed_refs** 的差集，使用 `unauthorized_citation_keys(citations, (), allowed_refs)`。它不是 E1 最终越权结论（后者还要并上已签文献卡键），完整判定在 W2。
- 围栏损坏时：`fence_ok=false`、`body=null`、`count/content_hash=null`、`error` 为结构化详情；`unit/budget/limit/allowed_refs` 仍按 outline 声明返回。
- `outline_status!=="ok"` 时 `slots=[]`，并带 `outline_error`（`ERR_OUTLINE_MISSING` 或 `ERR_OUTLINE_INVALID`）。

### 5.4 `GET /api/slots/{slot_id}`

返回 `{"ok": true, "slot": { ...同上... }}`。未知槽位返回 404 `ERR_SLOT_NOT_FOUND`；outline 缺失返回 404；outline 存在但无法解析返回 422。围栏损坏的**已声明**槽位仍返回 200 快照，便于页面展示可操作错误。

### 5.5 保护区基线状态

`outline.baseline` 字段：

| 字段 | 说明 |
|---|---|
| `status` | `match` / `mismatch` / `missing` / `unavailable` |
| `exists` | 基线文件是否存在 |
| `path` | `.paperflow/outline_baseline.json`（或 Word 基线路径） |
| `protected_text_sha256` | 当前草稿的围栏外哈希（可计算时） |
| `approved_protected_text_sha256` | 基线记录的哈希 |
| `reason` | 中文说明，尤其是无法判定/不匹配的原因 |

状态优先级（从高到低）：

1. **unavailable**：草稿无法读取，或 `read_slot_spans` 无法解析全部围栏。即使还没有基线文件，也优先报无法判定；单槽位损坏时全文保护区无法计算。
2. **missing**：围栏可完整解析，但 `.paperflow/outline_baseline.json` 不存在。
3. **mismatch**：基线绑定的草稿/outline 路径与当前不一致，或当前围栏外哈希 ≠ 已批准哈希。
4. **match**：路径绑定和哈希都一致。

哈希口径完全复用 E1：`normalize_newlines` → `extract_protected_text`（删除槽位正文、保留围栏行）→ `sha256_text`。W1 不刷新、不重写基线。

## 6. 只读保证

W1 的四个端点只做读取：

- 草稿、outline、基线 JSON：只用 `read_text(encoding="utf-8")` / `read_bytes`，不写、不改 mtime。
- SQLite：`inspect_workspace` 使用 `mode=ro` 连接；W1 不执行 `INSERT`/`UPDATE`/`DELETE`，不改 journal 模式。
- SQLite 的 `-wal` / `-shm` 是 SQLite 自身的辅助文件，打开只读连接时可能被创建或大小变化；验收时单独记录，不作为业务数据变更依据。业务表行内容与 `journal_mode` 必须不变。
- 不实例化 `FastEmbedBackend`，不下载/加载模型，不发网络请求。
- 不调用 `pandoc`、`git`、`latexmk`、`papilot` 或本机 Agent CLI。

对应回归：`tests/test_web_api.py::test_read_only_keeps_draft_outline_baseline_and_rows` 与 `test_w1_never_instantiates_the_embedding_backend`。

## 7. 前端

- 技术：TypeScript 严格模式、React 19、Vite 7、Tailwind CSS v4（`@tailwindcss/vite`）。不引组件库。
- 页面：单路由 `/`；点击槽位卡片打开右侧只读抽屉（Esc 关闭，焦点落在关闭按钮）。
- 顶部：工作区名/路径、“重新读取”、只读标识。
- 状态条：SQLite、outline/草稿、保护区基线、运行边界。
- 槽位卡片：语言、围栏、计数/预算/硬上限、哈希、白名单、正文引用、正文引用差集提示、错误详情。
- 空态/错误态：未初始化、缺 outline、outline 解析失败、空槽位列表、网络/API 错误；均提供下一步操作文案。
- 主题令牌：背景 `#0a0c0e`、表面 `#12161a`、边框 `#2a3036`、正文 `#f0f3f5`、次要文字 `#9ba6b0`、强调 `#4cc2ff`、成功/警告/错误 `#4ade80`/`#fbbf24`/`#f87171`。正文与背景对比度达到 WCAG AA。
- 前端不做业务判定：预算颜色、引用差集标记只消费后端字段；E1 结论不在此处计算。
- W1 总览提供只读快照。W2 控件见第 10 节。

## 8. 开发与检查

```powershell
uv run ruff check src tests
uv run mypy src
uv run pytest -q
cd web
npm ci
npm run typecheck
npm run build
```

W1 新增后端测试 18 项，复用 `tests/fixtures/e1`，新增 `tests/fixtures/web/broken_fence`。测试覆盖：真实引擎数值、只读、基线刷新两种情形、CRLF 归一化、异常状态、Host/Origin、工作区绑定、不启动 embedding、缺少可选依赖时的 CLI 提示。

## 9. 已知限制与后续

- 在 Windows、Python 3.12.10 / 3.14.2、Node 26.13.1 实测；浏览器实测为本机 Chromium 系（browse 与 Playwright），未覆盖 Firefox/Safari 与 POSIX。
- 浏览器实测覆盖桌面宽度 1280/1440/1920；窄屏仅使用响应式类，未做移动端验收。
- 不提供本机多用户隔离；同用户其他进程可直接访问回环端口。
- W1 的只读端点保持兼容，`GET /api/health` 中的 `read_only` 保留为 W1 快照契约字段。

## 10. W2 编译闸门、基线审批与诊断

四个新增入口均使用启动时绑定的单工作区，沿用 Host 与 Origin 校验。页面直接展示引擎结果和结构化错误，包括 `error_code`、`message`、`hint` 和可用的 `details`。

| 方法和路径 | 契约 |
|---|---|
| `POST /api/outline/compile` | 对磁盘上的当前稿运行 E1，只读。成功返回引擎的槽位、计数、预算、引用与哈希。失败按 E1 顺序返回当前阻断项，可含多个违规槽位或引用键。保护区不匹配返回 409。 |
| `GET /api/outline/baseline` | 返回 `draft_file`、`baseline_path`、`protected_text`、`protected_text_sha256`、`approved_protected_text_sha256`。首次批准前已批准哈希为 `null`。保护区文本按 E1 口径归一化换行、保留围栏行并排除槽位正文。 |
| `POST /api/outline/baseline` | JSON 包含 `confirm: "REFRESH"`、`force: true` 及预览返回的 `draft_file` 和 `protected_text_sha256`。服务端自行从绑定工作区读取草稿，路径字段仅用于比对身份。缺少确认信息返回 400。改选草稿、保护区变化或无法重新解析时返回 409 `ERR_BASELINE_PREVIEW_STALE`，需重新预览。单独修改槽位正文仍可批准同一保护区。成功返回 `baseline_path` 和写入的 `baseline`。 |
| `GET /api/doctor?strict=false` | 200 返回 `checks`、`tools`、`strict`、`passed` 与 `exit_code`。`ok` 表示请求成功。`passed` 是 doctor 的实际判定，`strict=true` 会将外部工具缺失计入失败。 |

基线弹窗显示保护区原文、新旧哈希及草稿路径，取消或按 Esc 关闭时不发送审批请求。引擎用同一份校验过的快照生成基线，并在原子替换前重新校验保护区。审批只持久化 `.paperflow/outline_baseline.json`。独立进程仍可编辑草稿，文件系统未对草稿和基线提供跨文件事务。

## 11. W3 文献库浏览与导入

工作区总览链接到 `/library`。文献库按 cite_key 筛选，并展示物理页码及该页的提取原文。用户显式点击才发出渲染请求。导入表单支持 BBT 和 BibTeX + PDF 目录两种模式，显示引擎的导入、更新、复用、缺 PDF、页数和警告。目录模式按 BibTeX 书目导入，在指定目录查找与引用键同名的 `<cite_key>.pdf`。

| 方法和路径 | 契约 |
|---|---|
| `GET /api/refs?cite_key=` | `{ok, references}`。按键排序，查询为可选的大小写不敏感键子串。每条含 `cite_key`、`title`、`year`、`page_count`、`pdf_sha256`、`pdf_path`、`indexed_at`。 |
| `POST /api/refs/import` | JSON 指定 `source: "bbt"` 或 `"dir"`，可选 `library_path`、`bib_path`、`pdf_dir`。路径可为本机绝对路径或相对绑定工作区。省略时使用引擎默认的 `refs/library.json`、`refs/references.bib`、`refs/pdfs`。返回 `{ok, report}`，其中 `report` 为引擎导入计数和警告。 |
| `GET /api/refs/{cite_key}/pages/{page}` | `{ok, cite_key, page_num, total_pages, pdf_sha256, raw_text, normalized_text, image_cached}`。物理页从 1 起。读取采用 SQLite 只读连接。 |
| `POST /api/refs/{cite_key}/pages/{page}/render` | 调用引擎懒渲染 150 DPI 页图，返回 `{ok, cite_key, page_num}`。缓存复用前核对 PDF 指纹并确认 PNG 可解码。缓存损坏时重新生成。 |
| `GET /api/refs/{cite_key}/pages/{page}/image` | 读取已有缓存，成功为 `image/png`。引擎根据当前文献和物理页核对指纹、标准缓存文件名及路径。请求不能指定缓存文件路径。 |

文献不存在返回 404 `ERR_REF_NOT_FOUND`，物理页越界返回 404 `ERR_PAGE_NOT_FOUND`，合法页尚未渲染或缓存无法读取返回 404 `ERR_PAGE_IMAGE_NOT_FOUND`。导入源不合法返回 422 `ERR_LIBRARY_SOURCE`，渲染时 PDF 指纹变化返回 409 `ERR_PDF_CHANGED`。其它错误沿用第 4 节封套。

所有接口沿用 Host、Origin 和工作区启动绑定。导入读取书目导出文件与 PDF，写入绑定工作区的导入记录和物理页文本。渲染写入该工作区的 `.paperflow/cache/pages/` 与对应缓存记录。W3 使用 PyMuPDF 入口，无索引作业或混合检索控件。

## 12. W4 索引作业与混合检索

W4 新增 `/search` 页面和四个接口。服务端从启动时绑定的工作区读取 `prewrite/outline.yaml`，按请求中的 `slot_id` 取该槽位当前的 `allowed_refs`；客户端传入的 `allowed_refs` 只与槽位白名单取交集，空交集表示零篇授权。前端只展示后端返回的 `applied_whitelist`、命中、排名、计数和错误，不自行判断越权。

索引作业不修改草稿、outline、保护区基线或证据数据，只维护 `ref_chunks`、`ref_chunks_fts`、`ref_chunks_vec` 与 `system_meta` 的索引元数据。检索为只读查询。作业失败时事务回滚，旧切片与向量保持可用。

| 方法和路径 | 契约 |
|---|---|
| `POST /api/search/index` | 可选 JSON `{"force": false}`。解析当前导入页并增量维护切片、FTS5 与 sqlite-vec 索引。立即返回 `202 {ok, job}`；同一进程使用单 worker 串行执行，重复提交会进入 `queued`。`force=true` 重算全部向量但复用未变化切片。 |
| `GET /api/jobs/{job_id}` | `{ok, job}`。`job.status` 为 `queued`、`running`、`succeeded`、`failed` 之一，含 `created_at`、`started_at`、`finished_at`、`elapsed_seconds`、`result`、`error` 与最多 200 条 `logs`。`result` 为引擎 `IndexReport` 的 JSON 形式。未知作业返回 404 `ERR_JOB_NOT_FOUND`；作业仅保留在当前服务进程内，重启后丢失。 |
| `GET /api/search/status` | `{ok, offline, model_loaded, loaded_model, idle_unload_seconds, index, last_job}`。`index.state` 为 `uninitialized`、`empty`、`stale`、`incomplete`、`model_mismatch` 或 `ready`，并返回模型、维度、表维度、切片/向量数、页/文献数、切片配置、更新时间。`ready` 表示切片配置为当前版本、向量数与切片数一致且存储维度一致。该接口不加载模型。 |
| `POST /api/search` | JSON `{slot_id, query, allowed_refs?, top_k?}`。`top_k` 默认 5，范围 1–15；`allowed_refs` 省略时使用完整槽位白名单，传入时只能缩小。返回 `{ok, slot_id, query, top_k, slot_whitelist, requested_allowed_refs, ignored_allowed_refs, narrowed_by_client, applied_whitelist, vector_candidates, fts_candidates, hits}`。每个命中含 `cite_key`、1-based `page_num`、`snippet`、`rrf_score`、`pdf_sha256`、`chunk_id`、`vector_rank`、`fts_rank`；两个排名为 `null` 表示该召回路径未命中。 |

错误映射：

| HTTP | 场景 | 错误码 |
|---|---|---|
| 404 | 作业不存在、槽位不存在、缺 outline | `ERR_JOB_NOT_FOUND`、`ERR_SLOT_NOT_FOUND`、`ERR_OUTLINE_MISSING` |
| 409 | 无当前索引、向量不完整、模型或维度不匹配 | `ERR_INDEX_NOT_BUILT`、`ERR_INDEX_INCOMPLETE`、`ERR_INDEX_MODEL_MISMATCH` |
| 422 | 参数校验失败、outline 无法解析、模型加载失败 | `ERR_REQUEST_INVALID`、`ERR_OUTLINE_INVALID`、`ERR_EMBEDDING` |
| 500 | 未预期异常，仅返回通用文案 | `ERR_INTERNAL` |

离线模式只在启动时确定：

```powershell
uv run pf web serve --workspace "D:\Papers\我的 论文" --offline
```

`--offline` 使索引作业和检索创建的 `FastEmbedBackend` 使用 `local_files_only=True`，模型必须已在 FastEmbed 缓存中；单个请求不能用 `offline` 字段切换模式（该字段会被 `extra="forbid"` 拒绝）。服务进程复用同一个模型实例，模型名变化时关闭旧实例；空闲 300 秒后由每 5 秒运行的检查释放，下次检索再懒加载。模型忙时跳过当次检查。`GET /api/search/status` 从同一数据库快照读取索引统计，按实际 ONNX 模型是否驻留返回 `model_loaded`，读取本身不触发加载。

前端 `/search` 提供索引状态、启动/刷新索引按钮、作业轮询与日志、槽位选择、白名单多选、`top_k`、命中片段与 FTS/向量排名。每个命中链接到 `/library?cite_key=<cite_key>&page=<page>`；文献库读取这两个查询参数并直接打开对应物理页。检索页与文献库互有导航链接。W4 不提供模型切换、索引删除、跨工作区检索或检索历史。

## 13. W5 实验清单与资产浏览

工作区总览链接到 `/assets`。页面从锁定清单读取清单路径、版本、登记时间与 SHA-256，展示资产 ID、描述、来源文件，以及各指标的数值、单位和统计口径。关键词由 C1 引擎匹配资产，命中时返回该资产的完整指标。来源文件路径用于定位，不作为 Web 文件读取入口。

| 方法和路径 | 契约 |
|---|---|
| `GET /api/assets?query=` | 返回 `{ok, manifest_locked, manifest_path, manifest_sha256, manifest_version, registered_at, assets}`。省略关键词返回全部已锁资产。 |
| `GET /api/assets/{asset_id}` | 按精确资产 ID 查询，返回相同的清单元信息和单个 `asset`。未找到时返回 404 `ERR_ASSET_NOT_FOUND`。 |
| `POST /api/assets/register` | JSON `{}` 可首次注册或幂等复用。重锁需 `{"force": true, "confirm": "RELOCK"}`，可提供 `expected_manifest_sha256` 核对已审阅版本。返回 `{ok, manifest_path, manifest_sha256, asset_count, metric_count, already_locked, relocked}`。缺少或错写确认词返回 400 `ERR_MANIFEST_CONFIRMATION_REQUIRED`。 |

首次注册用绑定工作区的 `artifacts/results_manifest.json`，后续沿用已锁定的工作区内路径。浏览使用只读 SQLite 连接。普通登记和重锁只更新清单锁定元数据，证据卡保留签发当时的实验值、单位和统计口径。同源和单工作区约束沿用第 3 节。

尚未锁定时查询返回 409 `ERR_MANIFEST_NOT_LOCKED`。磁盘清单发生漂移时，读取和普通登记返回 409 `ERR_MANIFEST_CHANGED`。响应的 `details` 含 `manifest_path`、`locked_sha256`、`current_sha256`，页面展示两个完整摘要并清除旧指标。重锁表单要求输入 `RELOCK`，并提交页面显示的磁盘摘要。引擎在登记开始和写事务提交前核对该摘要，摘要变化时回滚并返回 409 与更新后的摘要，需要重新确认。文件系统未对清单和数据库提供跨文件事务。

## 14. W6 槽位核验与证据卡审阅

桌面槽位详情并排展示当前正文和核验，窄屏使用「正文」和「核验」标签切换。核验区展示轮次、四色计数、缺失与越权引用和失败原因。选中的卡片依次展示申报论断、Agent 判断和已签发依据。文献卡保留签发时的 `quote_match.matched_pdf_excerpt` 与 PDF 指纹，并可跳转到文献库查看当前收录文献的对应物理页。提交时的独立 `verbatim_quote` 未落库。资产卡展示签发时的申报和锁定指标。橙卡展示推理步骤、风险、审阅问题和建议。

| 方法和路径 | 契约 |
|---|---|
| `GET /api/slots/{slot_id}/audits?content_hash=` | 可选小写 64 位 SHA-256 按轮次历史正文过滤。返回 `{ok, slot_id, current_content_hash, body_error, audits}`，轮次按创建时间倒序。 |
| `GET /api/slots/{slot_id}/audits/{audit_id}/cards` | 返回 `{ok, slot_id, current_content_hash, body_error, audit, cards}`。轮次 ID 为 UUID 且必须属于 URL 中的槽位。卡片按创建顺序返回。 |

轮次包含数据库的状态、计数、创建/结束时间和正文哈希。带 `_json` 后缀的字段解码后去掉后缀。引擎对当前围栏正文重新计算哈希，`stale=true` 表示轮次正文与当前不一致。轮次详情返回时，页面根据同一响应同步选择器的版本标记。正文无法读取时 `current_content_hash=null`、`stale=null`，返回 `body_error` 并仍允许查看历史。历史状态保持签发或结束核验时的记录。

两个 GET 沿用同源和工作区绑定，只以 SQLite `mode=ro` 读取。当槽位或该槽位下的轮次不存在时，分别返回 404 `ERR_SLOT_NOT_FOUND` 或 `ERR_AUDIT_NOT_FOUND`。签卡和结束核验继续使用 B4 入口。

## 15. W7 Word 导出、回流与提案审批

工作区总览链接到 `/review`。提案列表、正文对照和来源映射各有独立区域。页面展示 `mapped`、`partial`、`protected` 和 `unmapped` 提案、关联槽位、映射说明、锚点、原文、修订或意见。受保护提案须在确认对话框中勾选刷新 Word 导出基线。Word 文件和配套基线保存在本机工作区，结果回显相对路径。

| 方法与路径 | 契约 |
|---|---|
| `POST /api/word/export` | JSON `{docx_path?}`。从 outline 绑定草稿导出 Word 与 D1 基线。省略路径沿用 D1 默认位置。目标已存在返回 409。 |
| `POST /api/word/import` | JSON `{docx_path, exported_docx_path?}`。选填的原导出 DOCX 路径通过文件名定位 D1 基线，省略则调用 D2 同名/唯一基线选择。返回 D2 报告，包括新增、跳过、四类映射数量、警告及提案。 |
| `GET /api/word/proposals?status=` | 返回 `{ok, proposals}`。可选状态为 `pending`、`accepted` 或 `rejected`。 |
| `GET /api/word/proposals/{id}` | 返回 `{ok, proposal}`，使用提案 UUID。 |
| `POST /api/word/proposals/{id}/approve` | JSON `{replacement?, acknowledge?, refresh_baseline?}`，布尔值必须为 JSON 布尔值。返回 D2 决策报告。 |
| `POST /api/word/proposals/{id}/reject` | JSON `{}`。返回 `{ok, proposal}`，提案状态改为 `rejected`。 |

两个 DOCX 路径字段只接受工作区内的相对 `.docx` 路径。Word 引擎解析实际路径并拒绝越界，路由沿用启动时工作区绑定与 Host、Origin 校验。API 不接受工作区、草稿、基线 JSON 或 Pandoc 路径作为请求参数。

审阅 DOCX 的正文或批注 XML 无法解析时，导入返回 422 `ERR_WORD_REVIEW_INVALID`，指出损坏的部分并提示在 Word 中重新保存。

批注采纳需要人工替换文本，或通过 `acknowledge: true` 仅确认。未映射提案可确认或拒绝。锁定文字采纳需显式提交 `refresh_baseline: true`。只有对应锁定句和 D2 的 Word 导出基线同步更新，W2 独立基线继续走其审批流程。D2 定位按规范化正文执行，写回保留编辑范围以外的换行字节。导入、仅确认与拒绝均不改草稿、outline 和基线。提案 GET 以 SQLite `mode=ro` 查询，旧工作区缺提案表时返回空列表。

## 16. W8 本机 Agent 扩写任务

槽位抽屉的「扩写」标签页显示运行配置摘要，提供试运行、正式扩写和作业轮询。执行仅调用 E2 配置的本机 CLI，候选由 E2/E1 校验。试运行保留验证后的候选，正式扩写通过后发布目标槽位正文。浏览器收到发布结果后刷新总览和已打开的槽位正文，并保留作业报告供查看。草稿、outline 与基线的发布前复核沿用 E2。

| 方法与路径 | 契约 |
|---|---|
| `GET /api/agent/runtime` | 返回 `{ok, version, timeout_seconds, prompt_mode, output_mode, delivery_mode, output_format}`。只验证配置结构。缺配置或配置无效时返回 422 与固定说明。 |
| `POST /api/slots/{slot_id}/expand` | JSON `{dry_run?: boolean}`，默认 `true`。工作区来自服务绑定，槽位来自 URL 并核对 outline。返回 `202 {ok, job}`。同槽位已排队或运行时返回 409 `ERR_SLOT_EXPANSION_ACTIVE`，`details.job_id` 可用于继续查看。 |
| `GET /api/jobs/{job_id}` | 复用 W4 的同一进程内作业注册表。扩写作业的 `kind` 为 `slot_expand`。成功报告在 `result`，失败报告在 `error.details`。 |

报告提供 `dry_run`、`published`、`validation` 和可用的 Agent 执行信息。校验状态为 `passed`、`failed` 或 `not_run`，通过时返回词字计数、预算和引用。候选经校验后可显示摘要与正文。Agent 已启动时报告工作区相对运行目录、耗时、退出码、超时标记和 stdout/stderr 的最后 4000 字符。超时没有正常退出码。

Web 接口不返回运行命令、环境变量或 YAML 原文。输出在截尾前过滤配置提供的环境变量值、命令参数、可识别的进程环境值和常见凭证格式。原始输出和候选文件保留在本机 E2 运行目录，Web 未提供原始日志下载。过滤不保证识别 Agent 自行编解码或从其他文件取得的未知秘密。独占范围为当前服务进程的槽位；独立 CLI 或另一服务进程仍依赖 E2 的文件复核。

## 17. W9 期刊迁徙与 Papilot 交接

工作区总览链接到 `/submission`。将期刊 Pandoc 模板放在绑定工作区的 `templates/` 下。启动 `pf web serve --workspace <工作区> --papilot-source <本机原版 Papilot 源码目录>` 后，在页面输入候选 Git 分支并选择模板。F1 从工作区解析草稿及输出目录，校验 Git 状态，再切换到候选分支执行迁徙。强制迁徙允许复用已有候选分支，仍检查已跟踪文件的改动，并保留已有输出。模板哈希取实际交给 Pandoc 的模板字节。

| 方法与路径 | 契约 |
|---|---|
| `GET /api/migrations/options` | 返回 `{ok, templates, papilot_source_bound, force_confirmation, last_job}`。模板为 `templates/` 的直属 `.tex` 文件名，排除链接。最近作业来自当前服务进程，供刷新后续查。 |
| `POST /api/migrations` | JSON `{branch, template, force?, confirm?}`。仅接受上述字段，`force` 默认为 `false` 且必须为 JSON 布尔值。强制时须在确认框输入 `FORCE`，缺少正确确认返回 400 `ERR_MIGRATION_CONFIRMATION_REQUIRED`。接受后返回 `202 {ok, job}`。已有迁徙排队或运行时返回 409 `ERR_MIGRATION_BUSY`，含 `details.job_id`。 |
| `GET /api/jobs/{job_id}` | 复用 W4 作业管理器。迁徙的 `kind` 为 `migration`。轮询返回阶段日志，成功报告位于 `result.report`，检查失败报告位于 `error.details.report`。脏工作区、已有输出和缺模板沿用 `ERR_MIGRATION_DIRTY`、`ERR_MIGRATION_OUTPUT_EXISTS` 和 `ERR_MIGRATION_TEMPLATE`，从轮询响应的 `error.error_code` 读取。 |
| `GET /api/migrations` | 返回 `{ok, migrations, unreadable}`，按时间倒序展示已落盘报告的 ID、时间、分支、Markdown 真源标记及交接提交。无完整报告的前置错误仅见作业状态。 |
| `GET /api/migrations/{migration_id}` | 按 UUID 只读返回 `{ok, report}`，沿用 F1 报告格式。报告来自 `.paperflow/migrations/<UUID>.json`，重启后仍可读取。缺失返回 404，损坏返回 422。 |

浏览器提交模板文件名，沿用本机同源与工作区约束。Papilot 来源只在启动时绑定。未绑定时仍可执行内容和编译检查，Papilot 加载门禁无法通过。探测启动独立的 Papilot 进程并使用隔离项目数据。报告列出模板和文档类指纹、迁徙前后对象计数、TeX 退出码、编译日志路径、未解析引用和差异行号。即使 TeX 退出码为 0，发现未解析引用也视为失败，Markdown 仍是真源。F1 全部门禁通过后才提交交接并切换候选真源。迁徙方向为 Markdown → LaTeX。

W4 的单工作线程执行迁徙，其他只读页面可继续访问。作业互斥与阶段日志的生命周期限定为单个服务进程。F1 的候选目录和落盘报告按工作区保留。历史接口在 Git 交接提交成功后才显示 LaTeX 真源报告。

### W9 本机复验

从 PaperFlow 仓库执行下列命令。首次构建时先在 `web/` 中运行 `npm ci`。真实用例需要本机 Git、Pandoc、含 `elsarticle.cls` 的 TeX、Node 和已安装依赖的原版 Papilot checkout。

```powershell
Push-Location web
npm.cmd run typecheck
npm.cmd run build
Pop-Location
uv run --locked --extra web ruff check src tests
uv run --locked --extra web mypy src
uv run --locked --extra web pytest -q
uv run --locked --extra web python tests/fixtures/f1/check_web_migration.py --papilot-source D:/vibe-coding/papilot
```

脚本通过真实 `pf web serve` 和 HTTP 验证。每个场景使用独立的 Git 工作区。输出目录包含工具版本、服务日志、作业快照、报告、Git HEAD 及原稿前后哈希。成功场景要求 HTTP 返回的 Papilot 项目 ID、交接提交和运行期间可完成的只读请求。失败场景要求定位未解析引用原行，保留原稿字节、Markdown 真源和原 Git HEAD。另复验脏工作区、已有输出及缺模板。

## 18. W10 生产托管、安全与键盘访问

生产环境在 `web/` 执行 `npm run build`。随后从仓库根目录运行 `uv run pf web serve --workspace <工作区>` 即可同时托管工作台和 API。静态文件来自源码检出中的 `web/dist`。

- `GET` 和 `HEAD` 可直接加载或刷新 `/slots/{id}`、`/library`、`/search`、`/assets`、`/review` 和 `/submission`。槽位链接打开总览中的详情抽屉。未声明的槽位显示 API 返回的错误码与提示。无法识别的前端页面由 SPA 展示返回总览入口。
- 已知 API 路由优先匹配，错误方法返回 JSON 405。未知 `/api/*` 对任意方法返回 JSON 404。缺失资源返回 JSON 404。未构建时，HTML 路径显示构建提示，API 仍可用。
- API、HTML 和错误响应使用 `Cache-Control: no-store`。实际静态资源使用 `Cache-Control: no-cache`，访问时重新校验。CSP 默认禁止资源，允许同源脚本、样式、字体、图片和连接，另允许 `data:` 图片用于本页图标。禁止内联脚本和样式、动态代码执行、嵌入页面、设置 base URL 及跨源表单。服务固定监听 `127.0.0.1`。不同源 Origin 或非回环 Host 在进入路由前返回 403。
- 总览首个 Tab 提供跳至主要内容的链接，工作台导航和槽位详情均有可见焦点。槽位抽屉用原生模态对话框。Tab 在对话框中导航，左右方向键移到相邻标签，Enter 激活，Esc 关闭。从卡片进入时焦点回到卡片，直接打开或刷新槽位地址后关闭时焦点落到总览主区域。
- 页面浏览使用本机资源，不加载 CDN。用户主动下载索引模型或启动 Papilot 的环境验证沿用各模块契约。

后端验收在 Python 3.12 和 3.14 下分别执行 `uv run --locked --python <版本> --extra web ruff check src tests`、`uv run --locked --python <版本> --extra web mypy src` 和 `uv run --locked --python <版本> --extra web pytest -q`。建议给两个版本设置各自的 `UV_PROJECT_ENVIRONMENT`。前端执行 `npm run typecheck` 与 `npm run build`。在带中文和空格的已初始化 E1 夹具目录启动生产服务，从浏览器检查直接打开、刷新、错误态、键盘和资源同源；从实际响应检查 403、404 和安全头。
