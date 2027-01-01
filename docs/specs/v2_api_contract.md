# PaperFlow v2.0 前后端 API 与数据结构冻结契约

> **适用范围与过渡说明**：本文冻结既有 API、Schema、错误码、SSE 与 Worktree 契约，技术契约在对应迁移 PR 合并前保持兼容。文中引用的旧 `AGENTS.md` 章节对应现行 [AGENTS.md](../../AGENTS.md) §7.2（原 §3.3）与 §7.3（原 §4）；旧角色、模型及交接模板仅作历史存档，当前工程治理、智能体分工与调用规则以 [AGENTS.md](../../AGENTS.md) 与 [07_paperflow_product_roadmap.md](07_paperflow_product_roadmap.md) 为准。

> **文档状态**：Milestone 0 返修冻结版（经负责人确认：架构与产品边界统一以 [05_paperflow_v2_redesign.md](05_paperflow_v2_redesign.md) 为准）  
> **适用范围**：`src/paperflow/api/`、`src/paperflow/`（v2 引擎）、`web/src/`、`desktop/`  
> **实现状态图例**：
> - `[已实现]`：Milestone 0 盘点时后端或前端已存在并经代码核验。
> - `[待 Milestone X 实现]`：契约已在 Milestone 0 冻结，具体代码将在对应里程碑落地。
> - `[过渡兼容 / 拟废弃]`：v1 既有接口在过渡期保持可用，待对应 Milestone 完成后由 v2 端点替代。

---

## 1. 设计裁决与兼容基线

经 Milestone 0 负责人拍板，以下四项边界统一以 **v2.0 规格** 为准，并已同步反映至 [AGENTS.md](../../AGENTS.md)：

1. **多 Agent 调度边界**：保留本机已登录 CLI Runner（`codex`、`claude_code`、`cursor` 等）为主路径，同时在 Milestone 4 引入 `OpenAICompatibleApiRunner` 作为用户自选备选；实现时仅使用轻量 HTTP 客户端（如 `httpx` / 标准库），**严禁引入** `openai`、`anthropic`、`google-genai` 等 vendor 官方 SDK，不得破坏 `AGENTS.md` 既有 CLI 测试。
2. **两份实验数据 Manifest 所有权与 CLI/MCP 行为（M4 起）**：
   - `artifacts/results_manifest.json` 归属 v1 用户/CLI 显式锁定工作流（`pf assets register` / `pf assets show`）。
   - `.paperflow/results_manifest.json` 归属 v2 工作台实验表系统（由 `POST /api/metrics/import` 与 `PATCH /api/metrics/tables/{table_id}` 独家维护），数据变更时自动重算哈希并返回受影响正文引用 `affected_references[]`，**不再向前端返回阻塞性 `ERR_MANIFEST_CHANGED`**。
   - 升级后的 MCP 按 SQLite 的 `metrics_manifest_state` 已提交记录识别 v2，并用新的只读事务读取该记录的 `manifest_json`。没有 v2 记录时使用锁定的 `artifacts/results_manifest.json` 及其 v1 门禁。磁盘镜像不参与模式判定。`pf assets` 始终面向 v1 清单。 v1 fallback 调用现有锁定清单读取器，尊重已登记的非默认路径。M2 起无槽位文档任务只开放 search_library、read_ref_page、get_asset_fact；读页渲染为后端缓存，签卡、写 BibTeX、finalize 仍须 v1 授权。
3. **Document-First 主稿目录与旧稿只读兼容**：
   - v2 默认主稿目录为 `manuscript/`（`manuscript/paper.md` 或分章 `.md`），锚点使用不可见 HTML 注释 `<!-- pf:sec=<section_id> -->`；所有 AI 改写通过 Git Worktree + 块级 Diff + 孤立三方合并交付，事实核验降级为后台非阻塞 `audit_annotations` + 论断绑定 `fact_fingerprint`。
   - **旧稿只读识别与迁移条件**：当工作区仅存在 v1 的 `draft_md/draft.md`（及 `prewrite/outline.yaml`）而无 `manuscript/` 时，v2 工作台仅以只读/兼容审视模式打开旧稿，**不自动改写** `draft_md/draft.md` 与 `prewrite/outline.yaml`；仅在用户显式点击迁徙确认后才复制生成 `manuscript/` 稿件，且原 `draft_md/` 与 `prewrite/` 原样保留供 v1 CLI 回退。
   - **v1 槽位规则适用范围**：`AGENTS.md` §3.3 的槽位预算（280 词/450 字）、首尾句锁死围栏、`allowed_refs` 白名单与 §4 `finalize_slot_audit` 强门禁仅适用于 **v1 槽位模式工作区及 CLI/MCP 槽位命令**，不约束 v2 `manuscript/` 自由文档起草。
4. **前端技术栈与严格安全头**：
   - **Tailwind CSS v4（`@tailwindcss/vite` + `web/src/styles.css` `@import "tailwindcss";`）`[已实现]`**；Milestone 1 在现有 Tailwind CSS v4 基础上引入 `shadcn/ui`（Radix 组件与语义 Token），Milestone 2 引入 `Tiptap`。
   - 所有构建产物必须继续满足 [errors.py](../../src/paperflow/api/errors.py) 与 [test_web_production.py](../../tests/test_web_production.py) 的严格 CSP（`style-src 'self'`，禁止 `'unsafe-inline'` 与 `'unsafe-eval'`），样式通过构建期 CSS 提取，禁止运行时动态注入 `<style>`。

---

## 2. 公共传输约定、路径边界与响应封套 `[已实现]`

| 维度 | 规范要求 | 失败时行为 |
| :--- | :--- | :--- |
| **监听与 Host 校验** | 仅绑定 `127.0.0.1:<port>`；`Host` 仅允许 `127.0.0.1`、`localhost`、`::1`（可带端口） | HTTP `403`，`ERR_HOST_FORBIDDEN` |
| **Origin 校验** | 无 `Origin` 的本机客户端放行；有 `Origin` 时协议/主机/端口必须与请求一致；不返回 CORS 头 | HTTP `403`，`ERR_ORIGIN_FORBIDDEN` |
| **桌面模式写锁** | `desktop_mode=True` 且工作区正在切换/排空时拒绝非 `GET/HEAD/OPTIONS` 写请求（`/api/agent/jobs/{job_id}/cancel\|permission` 例外） | HTTP `409`，`ERR_WORKSPACE_SWITCH_PENDING`（注：中间件 [app.py](../../src/paperflow/api/app.py#L145-L152) 当前响应体仅含 `ok`、`error_code`、`message`，**不含 `hint`**） |
| **安全响应头** | 所有响应（含 403/500）附带 `Content-Security-Policy`、`X-Content-Type-Options: nosniff`、`Referrer-Policy: no-referrer`、默认 `Cache-Control: no-store`（静态资源 `no-cache`） | — |
| **编码与路径边界** | 请求/响应 JSON 统一 UTF-8；所有**写入路径与工作区产物路径**必须使用相对路径且不得逃逸出 `binding.workspace` 或含 `..` / Windows 保留名 | HTTP `400/422`，对应路径错误码 |
| **外部只读文献源例外** | `POST /api/refs/import`（`library_path`、`bib_path`、`pdf_dir`）及 Better BibTeX 附件路径（见 [refs.py](../../src/paperflow/engines/refs.py#L399-L403) `_input_path`）**允许指向 `binding.workspace` 之外的本地只读路径**（如 Zotero 导出目录）；写入目标（`sync_bibtex`、`word`、`migrations`、`document`）严禁出界 | 不可读/非法格式返回 HTTP `422`，`ERR_LIBRARY_SOURCE` |
| **写接口媒体类型** | v1 依端点校验。`text/plain` 调用 outline/baseline 得到 `422 ERR_REQUEST_INVALID`，outline/compile 得到 `422 ERR_OUTLINE_INVALID`，word/export 得到 `415 ERR_WORD_CONTENT_TYPE`。v2 JSON 端点要求 `application/json`，metrics/import 要求 `multipart/form-data`。 | v2 媒体类型错误为 `415 ERR_REQUEST_INVALID` 或 `415 ERR_METRICS_CONTENT_TYPE` |

### 2.1 统一封套、非 JSON 响应与 `ErrorDetail` `[已实现]`

- **JSON 成功响应**：绝大多数业务端点返回 `application/json`，顶层包含 `"ok": true` 及各自业务字段；例外为 `GET /api/openapi.json`（返回标准 OpenAPI JSON 文档，不含 `"ok"` 字段）。
- **非 JSON / 文件与二进制响应**：
  - `GET /api/refs/{cite_key}/pages/{page}/image`：返回原始 PNG 字节流（`image/png`）。
  - `GET /api/rebuttal/runs/{run_id}/artifacts/{artifact_key}`：`FileResponse`（`application/pdf`、`text/plain; charset=utf-8` 或 `application/gzip`）。
  - `GET /api/rebuttal/exports/{export_id}/download`：`FileResponse`（`text/markdown; charset=utf-8`）。
  - 非 `/api/*` 路径：由 `install_spa` 返回 `web/dist/index.html`、`web/dist` 静态文件或未构建提示 HTML。
- **公共 `ErrorDetail` / `ErrorEnvelope` 结构**：
  ```json
  {
    "ok": false,
    "error_code": "ERR_...",
    "message": "人类可读错误描述",
    "hint": "可操作修复建议（可为空字符串）",
    "details": {}
  }
  ```
  - 作为 HTTP 错误封套时顶层含 `"ok": false`；作为内嵌对象（如 `JobView.error`、SSE `task.failed.payload.error`）时为 `ErrorDetail`（含 `error_code: string`、`message: string`、`hint?: string`、`details?: Record<string, unknown> | null`）。
  - **`hint` 可选性兼容说明**：`ApiError` 与 `payload_for_exception` 均输出 `hint`（默认 `""`），但 [app.py](../../src/paperflow/api/app.py#L145-L152) 桌面切区 `409 ERR_WORKSPACE_SWITCH_PENDING` 响应体省略了 `hint`。因此所有客户端须将 `hint` 视作可选字段，缺失时回退为 `""`（与 [client.ts](../../web/src/api/client.ts#L70) `body.hint ?? ""` 一致）。

---

## 3. 工作区状态存放与数据库迁移/回滚方案

### 3.1 目录职责划分

| 类别 | 路径 | 用途与所有权 | Milestone 0 状态 |
| :--- | :--- | :--- | :--- |
| **内部状态** | `.paperflow/state.sqlite` (+`-wal`/`-shm`) | SQLite 业务库与 FTS5/vec0 索引（现 `SCHEMA_VERSION="1"`，14 张逻辑表，另有虚表 shadow 表和 SQLite 内部表） | `[已实现]` |
| **内部状态** | `.paperflow/cache/{pages,agent,migrate,papilot,word}/` | 150 DPI PDF PNG、Agent 候选/日志、迁徙临时构建、Papilot 探测缓存、Word 导出中间缓存（[word_bridge.py](../../src/paperflow/engines/word_bridge.py#L722)） | `[已实现]` |
| **内部状态** | `.paperflow/runtime.yaml` | 本机 Agent CLI 与运行时配置 | `[已实现]` |
| **内部状态** | `.paperflow/outline_baseline.json`、`.paperflow/word_baselines/*.json` | v1 保护区基线、Word D1 导出基线 | `[已实现]` |
| **内部状态** | `.paperflow/migrations/*.json`、`.paperflow/papilot-evidence.json`、`.paperflow/rebuttal_runs/*.json` | 期刊迁徙报告、Papilot 选证、R2 run 注册副本 | `[已实现]` |
| **内部状态（v2 新增）** | `.paperflow/worktrees/<task_id>/`、`.paperflow/cache/merge/<task_id>/` | Agent 隔离 Git Worktree 沙箱、隔离三方合并计算区 | `[待 Milestone 2 实现]` |
| **内部状态（v2 新增）** | `.paperflow/results_manifest.json` | v2 内部实验数据表 manifest（由 Metrics API 自动维护） | `[待 Milestone 4 实现]` |
| **内部状态（v2 迁移备份）** | `.paperflow/state.sqlite.v1.bak`、`.paperflow/state.sqlite.pre_rollback.v2.bak`、`.paperflow/archive/` | 升级前 WAL 一致性备份、回滚前全量保全快照与 v2 表归档 | `[待 Milestone 2/3/4 实现]` |
| **用户论文源文件** | `manuscript/`（v2）、`draft_md/draft.md`、`prewrite/outline.yaml`、`refs/`、`artifacts/results_manifest.json`、`templates/` | 作者可编辑输入 | v1 已实现；v2 主稿与旧稿只读识别待 M2 |
| **可交付产物** | `submissions/`、`rebuttal/runs/<run_id>/`、`rebuttal/letters/<export_id>.md` | 导师审阅 DOCX、LaTeX 投稿分支产物、对比 PDF、Rebuttal 信件 | `[已实现]` |

> **现状与外置报告所有权标注（Milestone 0 不改路径）**：
> - `rebuttal/runs/<run_id>/report.json`（由 `rebuttal_diff.py` 随产出的 PDF/TeX 发布）为 R2 运行报告真源；`.paperflow/rebuttal_runs/<run_id>.json` 为索引注册镜像副本。
> - SQLite `letter_exports` 表为 R3 导出查询主索引；`rebuttal/letters/<export_id>.md` 为可交付信件真源；`rebuttal/letters/<export_id>.json` 为随信归档的元信息副本。
> - F1 在 `submissions/<目标目录>/migration_report.json` 发布随稿报告，并在 `.paperflow/migrations/<migration_id>.json` 登记工作区查询记录；后者记录最终交接状态。Word 基线归 `word_bridge.py`，大纲基线归 `outline.py`，Papilot 选证归 `audits.py`。

### 3.2 SQLite 迁移、WAL 一致性备份、分阶段版本与兼容边界 `[待 Milestone 2/3/4 实施]`

#### 3.2.1 停写范围、WAL 备份与 M2–M4 分阶段版本顺序
1. **分阶段版本机制与旧 CLI/MCP 兼容边界**：
   - **源码核查事实**：现网 11 个模块（`db.py`、`desktop.py`、`doctor.py`、`views.py`、`assets.py`、`audit.py`、`rebuttal.py`、`refs.py`、`search.py`、`verifier.py`、`word_review.py`）均严格校验 `system_meta.schema_version == "1"`。
   - **冻结策略**：v1 核心 14 张表结构与 `system_meta.schema_version = "1"` **保持不变**，从而零侵入兼容所有现有 v1 CLI/MCP 命令与 Phase 1A/1B 测试；v2 纯增量表演进改由新增元数据键 **`system_meta.v2_schema_version`** 分阶段推进：
     - **M2（`v2_schema_version = "2"`）**：新增 `agent_tasks`（M2 起任务即持久化，不延至 M4）、`worktree_tasks`、`merge_history`、`worktree_diff_comments`。
     - **M3（`v2_schema_version = "3"`）**：新增 `audit_annotations`、`review_annotations`。
     - **M4（`v2_schema_version = "4"`）**：新增 `metrics_tables`、`metrics_manifest_state`。
   - **旧 CLI/MCP 边界**：v1 的 `pf refs`、`pf search`、`pf rebuttal`、`pf word`、`pf mcp serve --slot` 可继续安全读写 14 张 v1 表，但**不感知** `manuscript/`、`agent_tasks`、`worktree_tasks`、`audit_annotations` 与 M4 `.paperflow/results_manifest.json`（M4 起需使用升级后的 MCP `get_asset_fact` 只读读取）。
2. **停写范围（Write Quiesce）**：
   - 拒绝新的 Web/Desktop 写请求并调用 `JobManager.pause()`，等待活跃请求和作业数都降到零，释放应用连接池。在工作区级维护互斥下执行升级或降级。 维护期间镜像自愈也按写入排空。
   - 维护连接在首次访问 WAL 数据前设置 `PRAGMA locking_mode=EXCLUSIVE`，取得一次成功的 `BEGIN EXCLUSIVE` 并提交，以该连接持有 SQLite 独占锁直至维护结束。其余连接（含旧 CLI/MCP）未退出或在超时内无法取得独占时返回 `409 ERR_DB_MIGRATION_BUSY`。备份使用该连接为源、另一个文件为目的；归档、计数、DDL、验证均在同一维护窗口执行。
3. **阶段一：WAL 一致性备份与验证（必须在 Autocommit 模式下执行）**：
   - **严禁**对只读连接（`?mode=ro`）执行 `wal_checkpoint`（实测报 `disk I/O error`），也**严禁**在 `BEGIN IMMEDIATE` 事务内执行 `PRAGMA wal_checkpoint(TRUNCATE)`，亦**严禁**用 OS 文件复制拷贝开启 WAL 的 `.sqlite`。
   - **已验证顺序**：以 `isolation_level=None` 打开读写连接 → 在事务外执行 `PRAGMA wal_checkpoint(TRUNCATE)` 并核对返回 `(busy, log, checkpointed)` 中 `busy == 0`（若 `busy != 0` 返回 `409 ERR_DB_MIGRATION_BUSY`）→ 使用 `sqlite3.Connection.backup(dst_conn)` 写入 `.paperflow/state.sqlite.v1.bak.tmp`（后续分阶段迁移前同理留存 `.v2.bak` / `.v3.bak`）→ 对 `.tmp` 执行 `PRAGMA integrity_check == 'ok'` 与全部已有表行数核对 → 关闭备份连接后原子 `os.replace` 为正式 `.bak` 并写入 `.meta.json`（含 `backup_at`、`schema_version`、`v2_schema_version` 与表行数）。校验失败则删除 `.tmp` 并中止（`422 ERR_DB_BACKUP_INVALID`）。 使用仓库的扩展加载器为源及备份校验连接加载 sqlite-vec 并立即关闭扩展加载权限，再核对虚表。
4. **阶段二：纯增量 DDL 与原子发布**：
   - 打开 `BEGIN IMMEDIATE` 排他写事务（配合 `PRAGMA busy_timeout = 5000`），**仅执行**对应里程碑的 `CREATE TABLE IF NOT EXISTS` / `CREATE INDEX IF NOT EXISTS` 与 `system_meta.v2_schema_version` 更新 → `COMMIT`。
   - 在 DDL 事务内校验版本、表结构与完整性后提交；提交后持锁复查并执行事务外 checkpoint。若后置验证失败，保持维护状态、保全现场并校验该阶段备份，在受控离线窗口恢复并复核后才开放写入。记录阶段、版本与备份位置供重启恢复；不能证明备份有效时保留现场，返回 `ERR_DB_BACKUP_INVALID`。 若进程已中断并释放独占锁，重启后重新取锁，核对现场与日志；发现后续业务写入时保全最新状态，采用增量恢复，禁止自动还原旧备份。
5. **阶段三：升级失败恢复**：
   - 阶段二事务内任一步失败立即 `ROLLBACK`，原数据库表结构与 `v2_schema_version` 100% 保持升级前状态；清理 `.tmp` 文件并恢复服务可用性。

#### 3.2.2 保全最新业务记录的降级与回滚策略
- **严禁默认用首次升级前的 `.v1.bak` 覆盖当前数据库**——恢复旧快照会丢弃升级后写入的文献索引、Word 审批记录、Rebuttal 修改以及仍留在磁盘上的 `rebuttal/letters/<id>.md` 所对应的 `letter_exports` SQLite 索引。
- **标准无损降级路径（`pf db downgrade --to 1`）**：
  1. 按 §3.2.1 停写全端（CLI/MCP/Web/Desktop），先用 SQLite Online Backup API 备份当前库至 `.paperflow/state.sqlite.pre_rollback.v2.bak`（保全 100% 最新状态）。
  2. 将全部 v2 新增表导出归档至 `.paperflow/archive/v2_export_<timestamp>.json`。
   3. 持维护锁在事务内移除 v2 表和版本键，保留 v1 表及新业务记录，按升级同样的前后置检查与失败恢复执行。降级前归档派生 JSON 与 revision；提交后移除旧镜像，若中断则启动时按 SQLite 版本完成清理。
- **极端恢复路径（仅当主库已损坏且无法执行无损降级时才允许使用 `.v1.bak`）**：
  - **数据时间点与影响范围**：`.v1.bak` 仅保存首次升级前（`.v1.meta.json` `backup_at`）的历史状态；恢复后**永久丢失升级后写入 SQLite 的所有记录**（即使 `rebuttal/letters/*.md` 或 `submissions/` 文件仍在磁盘上，其 SQLite 索引也将丢失）。
  - **强制前置保护**：必须先将**当前受损库**（含 `-wal`/`-shm`）保全备份至 `.paperflow/state.sqlite.pre_restore.<timestamp>.bak`，展示 `backup_at` 时间点与受影响范围，要求**显式人工确认**（`--confirm-data-loss RESTORE_V1_BACKUP`）后方可关闭全部连接、清理残留 `-wal`/`-shm` 并原子替换为 `.v1.bak`。
- **非 Git 工作区降级**：若目录尚未初始化 Git，Milestone 2 启动 Worktree 前引导或安全执行 `git init`（将 `.paperflow/` 写入 `.git/info/exclude` 并提交基准文件）；若缺失 `git` 可执行文件，返回 `422 ERR_WORKTREE_GIT_MISSING` 不改写工作区文件。

---

## 4. 新旧 API 全量映射与兼容策略

### 4.1 兼容策略与精确计数口径

- **现网路由精确口径**（经 `create_app(..., desktop_mode=False/True)` 实测枚举）：
  - `desktop_mode=False`：共 **61** 个 FastAPI 操作 = **59** 个常驻业务操作 + **2** 个 OpenAPI 操作（`GET /api/openapi.json`、`HEAD /api/openapi.json`）。
  - `desktop_mode=True`：共 **67** 个 FastAPI 操作 = 61 个常驻操作 + **6** 个桌面条件业务操作 = **65** 个业务操作（59 + 6）+ 2 个 OpenAPI 操作（另含 `install_spa` 静态与 SPA HTML 回退）。
  - `web/src/api/client.ts`：共 62 个方法属性，映射 **63 个 `(method, path)` 组合**（其中 `agentJobAction` 覆盖 `/cancel` 与 `/confirm` 两条路径，并包含 3 个 URL 构造助手 `pageImage`、`rebuttalArtifactUrl`、`rebuttalExportDownloadUrl`）。
  - **无 `client.ts` 方法的现网后端路由（共 2 个业务路由 + 2 个 OpenAPI 路由）**：
    1. `GET /api/health`（供 [desktop/src/backend.ts](../../desktop/src/backend.ts#L124) 存活探测使用）
    2. `GET /api/rebuttal/exports/{export_id}`（前端使用列表 `GET .../exports` 与下载 `GET .../download`，未调用单条详情）
    3. `GET /api/openapi.json` 与 `HEAD /api/openapi.json`
- **过渡废弃响应头**：标为 `[过渡兼容 / 拟废弃]` 的 v1 端点在对应 v2 端点上线后仍保持响应，并附加 `Deprecation: true` 与 `X-PaperFlow-Replaced-By: <new-endpoint>`。

### 4.2 现有 65 个业务端点 + 2 个 OpenAPI 端点全量映射表

| # | 后端端点 | 方法 | 响应类型 | `client.ts` 对应方法 | 现网状态 | v2 处置与映射目标 |
| :-: | :--- | :--- | :--- | :--- | :--- | :--- |
| 1 | `/api/health` | `GET` | JSON | *(无；`desktop/backend.ts` 调用)* | `[已实现]` | 保留并扩展 `mode` / `capabilities`（M5） |
| 2 | `/api/workspace` | `GET` | JSON | `workspace` | `[已实现]` | 保留并扩展文档模式、章节与核验汇总（M2/M3） |
| 3 | `/api/doctor` | `GET` | JSON | `doctor` | `[已实现]` | 保留并扩展 `?scope=core\|optional\|all`（M5；M1 仅迁移设置入口） |
| 4 | `/api/slots` | `GET` | JSON | `slots` | `[已实现]` | `[拟废弃]` → `GET /api/document` + `GET /api/document/outline`（M2） |
| 5 | `/api/slots/{slot_id}` | `GET` | JSON | `slot` | `[已实现]` | `[拟废弃]` → `GET /api/document/sections/{section_id}`（M2） |
| 6 | `/api/outline/compile` | `POST` | JSON | `compile` | `[已实现]` | `[拟废弃]` → 废除阻塞门禁，由 `POST /api/audit/run` 替代（M3） |
| 7 | `/api/outline/baseline` | `GET` | JSON | `baseline` | `[已实现]` | `[拟废弃]` → `GET /api/worktrees`（M2） |
| 8 | `/api/outline/baseline` | `POST` | JSON | `approveBaseline` | `[已实现]` | `[拟废弃]` → `POST /api/worktrees/{task_id}/accept`（M2） |
| 9 | `/api/refs` | `GET` | JSON | `references` | `[已实现]` | 长期保留 |
| 10 | `/api/refs/import` | `POST` | JSON | `importReferences` | `[已实现]` | 长期保留 |
| 11 | `/api/refs/{cite_key}/pages/{page}` | `GET` | JSON | `referencePage` | `[已实现]` | 长期保留 |
| 12 | `/api/refs/{cite_key}/pages/{page}/render` | `POST` | JSON | `renderPage` | `[已实现]` | 长期保留 |
| 13 | `/api/refs/{cite_key}/pages/{page}/image` | `GET` | `image/png` | `pageImage` *(URL 助手)* | `[已实现]` | 保留并支持 PDF 溯源抽屉展示（M3） |
| 14 | `/api/search/index` | `POST` (202) | JSON | `startIndex` | `[已实现]` | 保留并接入 SSE 进度事件（M4） |
| 15 | `/api/jobs/{job_id}` | `GET` | JSON | `job` | `[已实现]` | 保留兼容；v2 新任务统一使用 `/api/tasks/{task_id}`（M2/M4） |
| 16 | `/api/search/status` | `GET` | JSON | `searchStatus` | `[已实现]` | 长期保留（收进设置/资料库） |
| 17 | `/api/search` | `POST` | JSON | `search` | `[已实现]` | 保留并支持 `slot_id` 可选的全局检索（M2/M3） |
| 18 | `/api/assets` | `GET` | JSON | `assets` | `[已实现]` | `[拟废弃]` → `GET /api/metrics/tables`（M4） |
| 19 | `/api/assets/register` | `POST` | JSON | `registerAssets` | `[已实现]` | `[拟废弃]` → `POST /api/metrics/import`（M4） |
| 20 | `/api/assets/{asset_id:path}` | `GET` | JSON | `asset` | `[已实现]` | `[拟废弃]` → `GET /api/metrics/tables/{table_id}`（M4） |
| 21 | `/api/slots/{slot_id}/audits` | `GET` | JSON | `audits` | `[已实现]` | `[拟废弃]` → `GET /api/audit/annotations`（M3） |
| 22 | `/api/slots/{slot_id}/audits/{audit_id}/cards` | `GET` | JSON | `auditCards` | `[已实现]` | `[拟废弃]` → `GET /api/audit/annotations/{annotation_id}`（M3） |
| 23 | `/api/papilot/evidence` | `GET` | JSON | `papilotEvidence` | `[已实现]` *(仅桌面)* | 保留兼容（桌面 Papilot 选证） |
| 24 | `/api/papilot/evidence/{slot_id}/{audit_id}/{card_id}` | `PUT` | JSON | `savePapilotEvidence` | `[已实现]` *(仅桌面)* | 保留兼容 |
| 25 | `/api/papilot/evidence/{card_id}` | `DELETE` | JSON | `removePapilotEvidence` | `[已实现]` *(仅桌面)* | 保留兼容 |
| 26 | `/api/word/export` | `POST` | JSON | `wordExport` | `[已实现]` | 保留并增强支持 `manuscript/`（M5） |
| 27 | `/api/word/import` | `POST` | JSON | `wordImport` | `[已实现]` | 保留并增强映射为统一 Diff 提案（M5） |
| 28 | `/api/word/proposals` | `GET` | JSON | `wordProposals` | `[已实现]` | 保留（M5 接入 Diff 审阅视图） |
| 29 | `/api/word/proposals/{id}` | `GET` | JSON | `wordProposal` | `[已实现]` | 保留 |
| 30 | `/api/word/proposals/{id}/approve` | `POST` | JSON | `wordApprove` | `[已实现]` | 保留并支持三方合入（M5） |
| 31 | `/api/word/proposals/{id}/reject` | `POST` | JSON | `wordReject` | `[已实现]` | 保留 |
| 32 | `/api/agent/runtime` | `GET` | JSON | `agentRuntime` | `[已实现]` | 保留（收进设置） |
| 33 | `/api/agent/options` | `GET` | JSON | `agentOptions` | `[已实现]` *(仅桌面)* | M4 扩展为 Web 常驻 |
| 34 | `/api/agent/probe` | `POST` | JSON | `probeAgent` | `[已实现]` *(仅桌面)* | M4 扩展为 Web 常驻 |
| 35 | `/api/agent/options` | `PUT` | JSON | `selectAgent` | `[已实现]` *(仅桌面)* | M4 扩展为 Web 常驻 |
| 36 | `/api/agent/jobs/{job_id}/cancel` | `POST` | JSON | `agentJobAction("cancel")` | `[已实现]` | 保留兼容 → `POST /api/tasks/{task_id}/abort`（M2/M4） |
| 37 | `/api/agent/jobs/{job_id}/permission` | `POST` | JSON | `answerAgentPermission` | `[已实现]` | 保留兼容 → `POST /api/tasks/{task_id}/permission`（M3/M4） |
| 38 | `/api/agent/jobs/{job_id}/confirm` | `POST` | JSON | `agentJobAction("confirm")` | `[已实现]` | `[拟废弃]` → `POST /api/worktrees/{task_id}/accept`（M2） |
| 39 | `/api/slots/{slot_id}/expand/latest` | `GET` | JSON | `latestExpansion` | `[已实现]` | `[拟废弃]` → `GET /api/tasks`（M2/M4） |
| 40 | `/api/slots/{slot_id}/expand` | `POST` (202) | JSON | `expandSlot` | `[已实现]` | `[拟废弃]` → `POST /api/tasks`（M2/M4） |
| 41 | `/api/migrations/options` | `GET` | JSON | `migrationOptions` | `[已实现]` | 长期保留 |
| 42 | `/api/migrations` | `POST` (202) | JSON | `startMigration` | `[已实现]` | 长期保留 |
| 43 | `/api/migrations` | `GET` | JSON | `migrations` | `[已实现]` | 长期保留 |
| 44 | `/api/migrations/{migration_id}` | `GET` | JSON | `migration` | `[已实现]` | 长期保留 |
| 45 | `/api/rebuttal/options` | `GET` | JSON | `rebuttalOptions` | `[已实现]` | 长期保留（M5 三栏审稿回复） |
| 46 | `/api/rebuttal/rounds` | `GET` | JSON | `rebuttalRounds` | `[已实现]` | 长期保留 |
| 47 | `/api/rebuttal/rounds` | `POST` | JSON | `createRebuttalRound` | `[已实现]` | 长期保留 |
| 48 | `/api/rebuttal/rounds/{round_id}/items` | `GET` | JSON | `rebuttalItems` | `[已实现]` | 长期保留 |
| 49 | `/api/rebuttal/rounds/{round_id}/items` | `POST` | JSON | `createRebuttalItem` | `[已实现]` | 长期保留 |
| 50 | `/api/rebuttal/items/{item_id}` | `GET` | JSON | `rebuttalItem` | `[已实现]` | 长期保留 |
| 51 | `/api/rebuttal/items/{item_id}` | `PATCH` | JSON | `updateRebuttalItem` | `[已实现]` | 长期保留 |
| 52 | `/api/rebuttal/items/{item_id}/history` | `GET` | JSON | `rebuttalItemHistory` | `[已实现]` | 长期保留 |
| 53 | `/api/rebuttal/rounds/{round_id}/runs` | `GET` | JSON | `rebuttalRuns` | `[已实现]` | 长期保留 |
| 54 | `/api/rebuttal/versions/preview` | `POST` | JSON | `previewRebuttalVersions` | `[已实现]` | 长期保留 |
| 55 | `/api/rebuttal/rounds/{round_id}/diff` | `POST` (202) | JSON | `startRebuttalDiff` | `[已实现]` | 长期保留 |
| 56 | `/api/rebuttal/runs/{run_id}` | `GET` | JSON | `rebuttalRun` | `[已实现]` | 长期保留 |
| 57 | `/api/rebuttal/runs/{run_id}/logs` | `GET` | JSON | `rebuttalRunLog` | `[已实现]` | 长期保留 |
| 58 | `/api/rebuttal/runs/{run_id}/artifacts/{artifact_key}` | `GET` | `FileResponse` | `rebuttalArtifactUrl` *(URL 助手)* | `[已实现]` | 长期保留 |
| 59 | `/api/rebuttal/rounds/{round_id}/locations` | `GET` | JSON | `rebuttalLocations` | `[已实现]` | 长期保留 |
| 60 | `/api/rebuttal/rounds/{round_id}/locations/refresh` | `POST` (202) | JSON | `startRebuttalRefresh` | `[已实现]` | 长期保留 |
| 61 | `/api/rebuttal/rounds/{round_id}/locations/confirm` | `POST` | JSON | `confirmRebuttalLocation` | `[已实现]` | 长期保留 |
| 62 | `/api/rebuttal/rounds/{round_id}/exports` | `GET` | JSON | `rebuttalExports` | `[已实现]` | 长期保留 |
| 63 | `/api/rebuttal/rounds/{round_id}/exports` | `POST` | JSON | `exportRebuttalLetter` | `[已实现]` | 长期保留 |
| 64 | `/api/rebuttal/exports/{export_id}` | `GET` | JSON | *(无前端方法)* | `[已实现]` | 长期保留 |
| 65 | `/api/rebuttal/exports/{export_id}/download` | `GET` | `FileResponse` | `rebuttalExportDownloadUrl` *(URL 助手)* | `[已实现]` | 长期保留 |
| 66 | `/api/openapi.json` | `GET` | Raw OpenAPI JSON | *(无前端方法)* | `[已实现]` *(Schema 外)* | 长期保留 |
| 67 | `/api/openapi.json` | `HEAD` | Empty Headers | *(无前端方法)* | `[已实现]` *(Schema 外)* | 长期保留 |

### 4.3 v2 新增 HTTP 操作冻结清单（每行精确对应 1 个 `method + path` 操作，共 35 个操作）

| # | 方法 | 路径 | 所属里程碑 | 用途、关键请求/响应与失败分支 |
| :-: | :--- | :--- | :--- | :--- |
| 1 | `GET` | `/api/events` | `[待 M2 实现]` | 工作区级 SSE 流（`?topics=...`），见 §5 |
| 2 | `GET` | `/api/document` | `[待 M2 实现]` | 读取主稿与分章拼接视图，返回 `source_mode`（`"v2_manuscript" \| "v1_readonly_compat"`）、`read_only`、`migration_available`、`file_path`、`files[]`、`content`、`doc_sha256`、`head_commit`、`pending_diff_count`、`sections[]`、`event_cursor`；缺失主稿返回 `404 ERR_DOC_NOT_FOUND` |
| 3 | `PUT` | `/api/document` | `[待 M2 实现]` | 保存编辑器变更，请求 `{ "content": str, "file_path"?: str, "expected_doc_sha256": str }`；成功返回 `{ "ok": true, "file_path": str, "doc_sha256": str, "updated_at": str, "event_cursor": EventCursor }`；处于旧稿只读兼容态返回 `409 ERR_DOC_READONLY_COMPAT`；并发版本冲突返回 `409 ERR_DOC_VERSION_CONFLICT`；越界路径 `422 ERR_DOC_PATH_INVALID`；**永不因核验失败拒存** |
| 4 | `POST` | `/api/document/migrate` | `[待 M2 实现]` | 将 v1 `draft_md/draft.md` 显式非破坏性迁徙至 `manuscript/`，请求 `{ "confirm": "MIGRATE_TO_V2", "target_layout"?: "single_file" \| "by_section" }`；未确认 `400 ERR_DOC_MIGRATION_CONFIRMATION_REQUIRED`、已有 `manuscript/` `409 ERR_DOC_ALREADY_MIGRATED`、缺失旧稿 `404 ERR_DRAFT_MISSING`；成功 `201 {ok:true, source_mode:"v2_manuscript", files:string[], doc_sha256:string}`，先生成临时目录再原子发布；原 `draft_md/` 与 `prewrite/` 保留不变 |
| 5 | `GET` | `/api/document/outline` | `[待 M2 实现]` | 提取标题树与 `<!-- pf:sec=... -->` 章节锚点；缺失主稿 `404 ERR_DOC_NOT_FOUND` |
| 6 | `GET` | `/api/document/sections/{section_id}` | `[待 M2 实现]` | 按 `section_id` 读取单章/节 Markdown、起止行号与统计信息；不存在返回 `404 ERR_DOC_SECTION_NOT_FOUND` |
| 7 | `GET` | `/api/document/history` | `[待 M2 实现]` | 返回主稿 Git Commit 历史（含是否可 `undo` 的 PaperFlow Merge 标记） |
| 8 | `GET` | `/api/worktrees` | `[待 M2 实现]` | 列出 `WorktreeTask[]`、各任务待审阅 Hunk 统计与 `event_cursor` |
| 9 | `GET` | `/api/worktrees/{task_id}/diff` | M2 | `BlockDiffDocument`（`hunks[].comments` 及顶层 `event_cursor`）；缺失任务 `404 ERR_WORKTREE_NOT_FOUND` |
| 10 | `POST` | `/api/worktrees/{task_id}/accept` | M2 | 成功及冲突载荷见 §6.2.2。缺失任务 404；版本漂移、索引锁、目标已有暂存或合并冲突 409；持久发布失败 500。错误码见 §6.2.2。 |
| 11 | `POST` | `/api/worktrees/{task_id}/reject` | `[待 M2 实现]` | 拒绝全部或部分 Hunk（§6.2）；不存在 `404 ERR_WORKTREE_NOT_FOUND` |
| 12 | `POST` | `/api/worktrees/{task_id}/comment` | `[待 M2 实现]` | 对指定 `hunk_id` 添加 Diff 批注并可选立即触发修订（§6.2.4）；不存在 `404 ERR_WORKTREE_NOT_FOUND` / `404 ERR_WORKTREE_HUNK_NOT_FOUND`、已终结 `409 ERR_WORKTREE_STALE`、空批注 `422 ERR_REQUEST_INVALID` |
| 13 | `POST` | `/api/worktrees/undo` | M2 | 成功与错误见 §6.2.5，发布、版本与索引错误同 Accept；未知提交 `404 ERR_WORKTREE_COMMIT_NOT_FOUND`，已撤销 `409 ERR_WORKTREE_ALREADY_UNDONE`。 |
| 14 | `GET` | `/api/audit/annotations` | `[待 M3 实现]` | 查询当前文档非阻塞核验批注、汇总计数与 `event_cursor` |
| 15 | `POST` | `/api/audit/run` (202) | `[待 M3 实现]` | 手动触发 `/fact-check` 或 `/reviewer-attack` 异步核验，请求 `{ "file_path"?: str, "section_id"?: str, "mode": "fact_check" \| "reviewer_attack" }` |
| 16 | `GET` | `/api/audit/annotations/{annotation_id}` | `[待 M3 实现]` | 获取单条批注详情（含 150 DPI 页面 URL、`page_image_cached`、归一化高亮坐标框、`matched_pdf_excerpt` 或风险建议）；不存在 `404 ERR_AUDIT_ANNOTATION_NOT_FOUND` |
| 17 | `GET` | `/api/annotations` | `[待 M3 实现]` | 查询划词批注列表（`?file_path=...&color=...&status=...`）与 `event_cursor` |
| 18 | `POST` | `/api/annotations` | `[待 M3 实现]` | 创建划词批注（§8.1）；校验失败 `422 ERR_ANNOTATION_INVALID`、版本过旧 `409 ERR_DOC_VERSION_CONFLICT` |
| 19 | `PATCH` | `/api/annotations/{id}` | `[待 M3 实现]` | 更新批注内容/颜色/状态；不存在 `404 ERR_ANNOTATION_NOT_FOUND`、参数非法 `422 ERR_ANNOTATION_INVALID` |
| 20 | `DELETE` | `/api/annotations/{id}` | `[待 M3 实现]` | 删除划词批注；不存在 `404 ERR_ANNOTATION_NOT_FOUND`、`bundled` 运行中 `409 ERR_TASK_BUSY` |
| 21 | `POST` | `/api/annotations/dispatch` (202) | `[待 M3 实现]` | 将选定颜色或 ID 集合打包派发至 Worktree 任务（§8.1）；互斥运行中 `409 ERR_TASK_BUSY`、无可派发 `422 ERR_ANNOTATION_INVALID` |
| 22 | `GET` | `/api/metrics/tables` | `[待 M4 实现]` | 列出全部实验数据表摘要、SQLite `manifest_sha256` 与 `event_cursor` |
| 23 | `GET` | `/api/metrics/tables/{table_id}` | `[待 M4 实现]` | 读取单张实验表的完整列、行与 `affected_references[]`；不存在 `404 ERR_METRICS_TABLE_NOT_FOUND` |
| 24 | `POST` | `/api/metrics/import` | `[待 M4 实现]` | `multipart/form-data` 导入 `.csv`/`.xlsx`/`.json`（§8.2）；媒体类型错 `415 ERR_METRICS_CONTENT_TYPE`、超限 `422 ERR_METRICS_FILE_TOO_LARGE`、解析失败 `422 ERR_METRICS_PARSE_FAILED`、可选并发哈希不匹配 `409 ERR_METRICS_VERSION_CONFLICT` |
| 25 | `PATCH` | `/api/metrics/tables/{table_id}` | `[待 M4 实现]` | 在线修改单元格数值（§8.2）；并发哈希不匹配 `409 ERR_METRICS_VERSION_CONFLICT`、非法数值 `422 ERR_METRICS_CELL_INVALID`、不存在 `404 ERR_METRICS_TABLE_NOT_FOUND` |
| 26 | `POST` | `/api/metrics/sync-diff` (202) | `[待 M4 实现]` | 为指定 `table_id` 的受影响正文数值发起 Worktree 同步任务；无受影响引用 `422 ERR_METRICS_NO_AFFECTED_REFS` |
| 27 | `GET` | `/api/tasks` | `[待 M2 实现]` | 分页查询 `AgentTask[]` 与 `event_cursor`（M2 起支持列表；M4 补齐多 Runner 过滤） |
| 28 | `POST` | `/api/tasks` (202) | `[待 M2 起分阶段]` | 创建后台任务（M2 支持 `draft-section`/`custom`+Worktree；M3 扩展批注派发；M4 全量 6 Skills + 多 Runner，见 §8.3）；旧稿只读态 `409 ERR_DOC_READONLY_COMPAT` |
| 29 | `GET` | `/api/tasks/{task_id}` | `[待 M2 实现]` | 读取单个持久化任务状态；不存在 `404 ERR_TASK_NOT_FOUND` |
| 30 | `POST` | `/api/tasks/{task_id}/abort` | `[待 M2 实现]` | 强制中止子进程树并回收 Worktree；已处于终态 `409 ERR_TASK_NOT_ABORTABLE`、不存在 `404 ERR_TASK_NOT_FOUND` |
| 31 | `POST` | `/api/tasks/{task_id}/permission` | `[待 M3 实现]` | 应答协议型 CLI 权限请求（`{ "request_id": str, "decision": "allow_once" \| "deny" }`）；过期或状态不匹配 `409 ERR_AGENT_PERMISSION_REPLY` |
| 32 | `GET` | `/api/tasks/{task_id}/events` | `[待 M4 实现]` | 单任务 SSE 事件流（§5）；不存在 `404 ERR_SSE_TASK_NOT_FOUND` |
| 33 | `POST` | `/api/tasks/{task_id}/retry` (202) | `[待 M4 实现]` | 沿用原任务上下文并切换 `runner`/`model` 新建重试任务（设 `parent_task_id`，见 §8.3）；不可用 Runner `422 ERR_TASK_RUNNER_UNAVAILABLE`、不存在 `404 ERR_TASK_NOT_FOUND` |
| 34 | `POST` | `/api/papilot/open` | `[待 M5 实现]` | 检测本机 Papilot 并在候选投稿分支唤起；未安装/不可用 `422 ERR_PAPILOT_NOT_INSTALLED` |
| 35 | `POST` | `/api/demo/bootstrap` | `[待 M5 实现]` | 初始化零配置示例工作区，请求 `{ "force"?: bool }`；非空且未传 `force=true` 返回 `409 ERR_DEMO_WORKSPACE_NOT_EMPTY`、路径非法 `422 ERR_DOC_PATH_INVALID`、初始化异常 `500 ERR_DEMO_BOOTSTRAP_FAILED` |

#### 4.4 成功响应与入参

以下对象均含 ok:true。GET 无请求体，未标状态的成功响应为 200。七类快照另含 event_cursor。文档 SHA-256 使用 UTF-8、LF；多文件版本按相对路径排序，对紧凑 UTF-8 JSON 数组 [[path,sha256_or_null],...] 求 SHA-256，null 表示文件缺失。路径相对工作区，以正斜杠分隔。

- document 的 files 为 string[]，sections 为 Section[]。Section 含 section_id、title、file_path（string）及 level、start_line、end_line（从 1 开始的整数）。拼接视图 file_path 为 null，content 按 files 顺序以两个 LF 拼接。PUT 在多文件模式必传单个 file_path，以全稿版本校验后返回新全稿版本。无提交时 head_commit 为 null。outline 返回 {sections:Section[]}，章节返回 {section:Section,content:string,word_count:integer}，history 返回 {commits:{commit_sha:string,subject:string,can_undo:boolean}[]}。
- worktrees 返回 {tasks:WorktreeTask[],pending_counts:Record<string,integer>}，计数键为 task_id。audit 列表返回 {annotations:AuditAnnotation[],counts:{verified:integer,warning:integer,mismatch:integer,risk:integer}}，详情返回 {annotation:AuditAnnotation}。audit/run 将 mode 映射到 fact-check 或 reviewer-attack，返回 202 {task:AgentTask}。
- annotations 列表返回 {annotations:ReviewAnnotation[]}，创建与修改返回 {annotation:ReviewAnnotation}，删除返回 {deleted_id:string}，dispatch 返回 202 {task:AgentTask}。
- tasks 列表接受 offset（默认 0）、limit（默认 50，1–200）及 M4 runner 筛选，返回 {tasks:AgentTask[],total:integer}。创建时 skill 必填，instruction、scope、runner、model、ref_keys、metric_table_ids 可选，类型见 §8.3；缺省取空指令、全文、当前运行器与模型、空数组。创建及 retry 返回 202 {task:AgentTask}。单任务详情、权限应答、abort 返回 {task:AgentTask}，abort 在进程树终止后响应。
- papilot/open 请求 {migration_id:string}，按已验收记录定位分支和主文件，返回 {migration_id:string,branch:string,main_file:string}；无记录返回 404 ERR_MIGRATION_NOT_FOUND。demo/bootstrap 返回 {workspace:string,document_path:string}。force 只允许在非空工作区另建示例子目录，已有稿件保留。

---

## 5. SSE 事件格式契约 `[待 Milestone 2/3/4 实现]`

### 5.1 端点、跨工作区边界、控制帧与各资源快照重放规则

- **工作区总流**：`GET /api/events`（可选 `?topics=document,task,worktree,audit,annotations,metrics`，默认全订阅）。
- **单任务流**：`GET /api/tasks/{task_id}/events`（任务不存在直接返回 JSON `404 ERR_SSE_TASK_NOT_FOUND`，不升级为 SSE 流）。
- **跨工作区与统一游标体系（Composite Cursor）**：
  - 每次服务绑定固定单一 `workspace_id`（规范工作区路径的 SHA-256 前 16 位十六进制标识）及进程每次启动生成的唯一 UUID `server_epoch`。
  - 工作区维护单一单调递增整型序列 `seq >= 1`；工作区总流与单任务流**共享同一 `workspace_id`、`server_epoch` 与 `seq` 序**（单任务流仅按 `task_id` 过滤事件）。 每个工作区只设一个 Web 事件发布者，所有 Web 快照和推送通过该服务；它检测外部 CLI 已提交的版本变化并发布失效事件。每个资源路径及查询分别维护水位。
   - 业务帧 `id:` 为 `<workspace_id>:<server_epoch>:<seq>`。控制帧仅发事件名和 §5.3 所列 JSON payload，省略 `id:` 及业务序号；空流 `latest_event_id=0`。
  - **跨工作区隔离**：禁止跨工作区复用游标。若桌面端切换工作区（重启或切区后新连接服务绑定不同的 `workspace_id`），旧游标被判定为无效或由客户端显式比对 `workspace_id` 不匹配，立即重置并禁止将 A 工作区的增量事件应用至 B 工作区。
- **控制帧清单（不消费业务 `seq`）**：
  1. **握手确认帧 `stream.connected`**：无 `Last-Event-ID` 首次建连或游标校验并补发完成后发送，载荷 `{ "workspace_id": str, "server_epoch": str, "latest_event_id": int }`，供前端记录当前基准 `workspace_id` 与 `server_epoch`。
  2. **重置同步帧 `stream.reset`**：游标失效时作为首帧发送，载荷 `{ "reason": "server_restarted" | "buffer_overflow" | "invalid_cursor" | "workspace_changed", "workspace_id": str, "server_epoch": str, "latest_event_id": int }`。
  3. **唯一保活心跳帧**：空闲每 `15s` 发送标准 SSE 注释帧 `: keepalive\n\n`。**禁止**发送自定义 `event: heartbeat` 数据帧。
- **重连与重放边界**：
  - 内存环形缓冲保留每个工作区最近 `500` 条事件或最近 `10 分钟`（先到者淘汰）。
   - 接收三段式 `Last-Event-ID`，先检查格式，再检查 workspace、epoch、序号；按首个匹配分支处理。
     1. workspace 不同即 `workspace_changed`；同工作区 epoch 不同即 `server_restarted`。
     2. 同工作区同 epoch，`oldest_seq - 1 <= seq <= latest_seq` 则补发过滤后的 `(seq, latest_seq]`，再发 `stream.connected`；空缓冲仅接受 `seq == latest_seq`。
    3. 若 `<seq>` 已滑出缓冲窗口：发送 `stream.reset`（`reason: "buffer_overflow"`）。
     4. 格式错误、负数或 `seq > latest_seq` 均发 `stream.reset`（`invalid_cursor`）。
- **各资源快照水位与无竞态重放协议（Snapshot Handoff）**：
  - **参与断线重同步的 7 个资源快照端点**（`GET /api/document`、`GET /api/worktrees`、`GET /api/worktrees/{task_id}/diff`、`GET /api/audit/annotations`、`GET /api/annotations`、`GET /api/metrics/tables`、`GET /api/tasks`）统一在响应顶层返回原子采样的水位游标：
    `"event_cursor": { "workspace_id": str, "server_epoch": str, "event_id": int }`。
  - **水位原子采样保证**：服务端在同一读锁/序列屏障内生成快照与读取 `event_id = S`，保证返回的快照已完整反映全部 `<= S` 的已提交事件。
  - **无竞态交接流程**：
     1. 首次打开先建流，由服务端在同一序列屏障内注册订阅并采样 K；客户端收到 `stream.connected` 即开始缓存并拉取快照。重置时对 `stream.reset` 执行同一流程。正常断点重放结束后的 connected 仅确认游标。控制帧与后续实时事件按发送顺序交接。
    2. 前端进入 `buffering` 状态，暂存到达的所有事件，同时按需拉取上述受影响资源的 REST 快照。
    3. 前端先核对 `snapshot.event_cursor.workspace_id == stream.workspace_id` 且 `snapshot.event_cursor.server_epoch == stream.server_epoch`（若在拉取期间服务端再次重启导致 `epoch` 不匹配，丢弃本轮并触发下一轮重启重同步）。
    4. 应用每个快照后，仅对暂存队列中 **`event_id > snapshot.event_cursor.event_id`** 的对应主题事件按 `seq` 升序重放（丢弃 `<= S` 的已覆盖事件），全部快照对齐后退出 `buffering` 态。
- **响应头**：`Content-Type: text/event-stream; charset=utf-8`、`Cache-Control: no-cache, no-store`、`X-Accel-Buffering: no`，以及第 2 节全部安全响应头。

### 5.2 帧格式与公共 Payload 字段

```text
id: 9d4e7f1a2b3c8d0e:7b2c8e10-9a4b-4c22-8f1d-0123456789ab:42
event: task.log
data: {"workspace_id":"9d4e7f1a2b3c8d0e","server_epoch":"7b2c8e10-9a4b-4c22-8f1d-0123456789ab","event_id":42,"timestamp":"2026-12-02T03:00:00Z","task_id":"a1b2c3d4e5f6...","payload":{"task_id":"a1b2c3d4e5f6...","stream":"stdout","line":"Generating section 2...","truncated":false}}

```

| 字段 | 类型 | 必填 | 说明 |
| :--- | :--- | :--- | :--- |
| `workspace_id` | `string` (16-hex) | 是 | 绑定工作区规范路径指纹，防止跨工作区串扰 |
| `server_epoch` | `string` (UUID) | 是 | 本次服务端进程生命周期标识 |
| `event_id` | `integer` (`>= 1`) | 是 | 单调递增事件序号，与 SSE `id:` 冒号后缀一致 |
| `timestamp` | `string` (ISO-8601 UTC) | 是 | 服务端事件生成时间 |
| `task_id` | `string \| null` | 是 | 关联任务 ID；全局事件（如文档保存触发核验、指标漂移）明确为 `null` |
| `payload` | `object` | 是 | 事件具体载荷，见 §5.3 |

### 5.3 事件类型清单

| `event` 名称 | `payload` 关键字段与类型 | 触发时机与失败行为 |
| :--- | :--- | :--- |
| `stream.connected` | `{ "workspace_id": str, "server_epoch": str, "latest_event_id": int }` | 建连或断点补发完成后的控制帧 |
| `stream.reset` | `{ "reason": "server_restarted" \| "buffer_overflow" \| "invalid_cursor" \| "workspace_changed", "workspace_id": str, "server_epoch": str, "latest_event_id": int }` | 游标失效控制帧，触发前端 §5.1 无竞态快照重同步 |
| `task.queued` | `{ "task_id": str, "skill": str, "runner": str }` | 任务入队 |
| `task.started` | `{ "task_id": str, "worktree_path": str \| null, "base_commit": str \| null }` | 任务开始执行 |
| `task.log` | `{ "task_id": str, "stream": "stdout" \| "stderr" \| "system", "line": str, "truncated": bool }` | 脱敏后子进程输出；单行超过 4096 字节截断并置 `truncated=true` |
| `task.token` | `{ "task_id": str, "delta": str, "section_id": str \| null }` | 流式增量文本（仅支持流式的 Runner 发出） |
| `task.permission_required` | `{ "task_id": str, "request_id": str, "title": str, "read_paths": str[], "expires_at": str }` | 协议型 CLI 请求读取权限；超时未应答自动拒绝 |
| `task.completed` | `{ "task_id": str, "status": "succeeded", "worktree_task_id": str \| null, "summary": str }` | Agent 执行成功 |
| `task.failed` | `{ "task_id": str, "error": ErrorDetail, "cleaned_worktree": bool }` | 执行失败；`error` 遵循 §2.1 `ErrorDetail` 结构；临时 Worktree 在 `finally` 中安全回收 |
| `task.aborted` | `{ "task_id": str, "reason": str, "cleaned_worktree": bool }` | 用户中止后发出，确认子进程树已终止 |
| `worktree.diff_ready` | `{ "task_id": str, "worktree_task_id": str, "base_commit": str, "hunk_count": int, "files_changed": str[] }` | Worktree 计算完成 Block Diff |
| `worktree.comment_added` | `{ "task_id": str, "hunk_id": str, "comment_id": str, "followup_task_id": str \| null }` | Diff 块新增审阅批注 |
| `audit.updated` | `{ "file_path": str, "doc_sha256": str, "annotations_count": int, "counts": { "verified": int, "warning": int, "mismatch": int, "risk": int } }` | 后台异步核验完成，**绝不阻塞主编辑流** |
| `metrics.drift_detected` | `{ "table_id": str, "manifest_sha256": str, "affected_count": int }` | 实验表变更且命中正文数值引用 |
| `resource.invalidated` | `{ "paths": string[] }` | 任一快照内容变更都在版本屏障内发出，包含所有受影响的规范 GET 路径（含保存、迁移、Diff 决策、批注增删、无数值引用的实验表更新）。依路径首段分发，worktrees→worktree、tasks→task，其余同名。订阅者重新拉取对应资源及活跃查询。 |

---

## 6. Worktree Diff Schema 与孤立三方合并/回滚契约 `[待 Milestone 2 实现]`

### 6.1 核心数据结构

#### `WorktreeTask`（SQLite `worktree_tasks`）
| 字段 | 类型 | 必填 | 约束与说明 |
| :--- | :--- | :--- | :--- |
| `task_id` | `string` (32-hex / UUID) | 是 | 主键 |
| `branch_name` | `string` | 是 | 临时分支名 `pf/wt/<task_id>` |
| `worktree_path` | `string` | 是 | 相对路径 `.paperflow/worktrees/<task_id>` |
| `base_commit` | `string` (40-hex SHA-1) | 是 | 创建 Worktree 时主分支 `HEAD` |
| `head_commit` | `string \| null` | 否 | Worktree 产出的提交（若有） |
| `status` | `"running" \| "diff_ready" \| "merged" \| "partial" \| "rejected" \| "aborted" \| "failed"` | 是 | Worktree 决策生命周期 |
| `target_files` | `string[]` | 是 | 允许修改的相对路径列表 |
| `created_at` | `string` (ISO-8601 UTC) | 是 | 创建时间 |
| `cleaned_at` | `string \| null` | 否 | `git worktree remove` 完成时间 |

#### `BlockDiffDocument`（`GET /api/worktrees/{task_id}/diff` 响应）
| 字段 | 类型 | 必填 | 说明 |
| :--- | :--- | :--- | :--- |
| `ok` | `true` | 是 | 固定 `true` |
| `task_id` | `string` | 是 | 任务 ID |
| `base_commit` | `string` | 是 | Worktree 基准提交 |
| `current_head_commit` | `string` | 是 | 当前主分支 `HEAD` |
| `current_doc_sha256` | `string` | 是 | 当前磁盘目标文件规范化内容汇总 SHA-256（供 Accept 时乐观锁校验） |
| `has_concurrent_user_edits` | `boolean` | 是 | `base_commit != current_head_commit` 或目标文件存在未提交人工修改 |
| `hunks` | `DiffHunk[]` | 是 | 块级 Diff 列表 |
| `event_cursor` | `EventCursor` | 是 | 断线重同步原子采样水位（§5.1） |

#### `DiffHunk` 与 `DiffHunkComment`
| 字段 | 类型 | 必填 | 说明 |
| :--- | :--- | :--- | :--- |
| `hunk_id` | `string` | 是 | 确定性 ID（基于 `file_path + before_range + after_hash`） |
| `file_path` | `string` | 是 | 相对工作区 POSIX 路径 |
| `section_id` | `string \| null` | 否 | 所属 `<!-- pf:sec=... -->` 或标题锚点 |
| `op` | `"insert" \| "delete" \| "replace"` | 是 | 变更操作 |
| `before_start_line` | `integer` (`>= 1`) | 是 | 基准起始行号 |
| `before_end_line` | `integer` (`>= 0`) | 是 | 基准结束行号 |
| `after_start_line` | `integer` (`>= 1`) | 是 | 候选起始行号 |
| `after_end_line` | `integer` (`>= 0`) | 是 | 候选结束行号 |
| `before_markdown` | `string` | 是 | 变更前连续块文本 |
| `after_markdown` | `string` | 是 | 变更后连续块文本 |
| `unified_patch` | `string` | 是 | 标准 Unified Diff 片段 |
| `status` | `"pending" \| "accepted" \| "rejected" \| "conflicted"` | 是 | Hunk 当前决策状态 |
| `comments` | `DiffHunkComment[]` | 是（默认 `[]`） | 挂载在该块上的审阅批注列表（`{ "comment_id": str, "hunk_id": str, "comment": str, "followup_task_id": str \| null, "created_at": str }`） |

### 6.2 孤立三方合并与索引隔离发布（Accept / Reject / Comment / Undo）冻结契约

#### 6.2.1 三方输入定义（含未提交人工编辑）
- **`base`**：Worktree 创建基准点 `worktree_task.base_commit` 处 `<file_path>` 的 Git blob 内容。
- **`ours`**：**当前主工作区磁盘上的实际文件内容**（完整包含用户尚未 `git commit` 的手动修改！）。
- **`theirs`**：在隔离区基于 `base` 合成的候选内容——若 `scope="task"` 为所有未决 Hunk 合集；若 `scope="hunk"` 为仅把请求 `hunk_ids` 应用到 `base` 后的候选文本。

#### 6.2.2 索引隔离、发布前版本校验与部分失败恢复（禁止原地污染工作区与用户暂存区）
1. **发布前版本复核**：`POST /api/worktrees/{task_id}/accept` 请求体：
   ```json
   {
     "scope": "task",
     "hunk_ids": [],
     "expected_base_commit": "40-hex",
     "expected_head_commit": "40-hex",
     "expected_doc_sha256": "64-hex",
     "commit_message": "optional"
   }
   ```
   - `scope`: `"task" | "hunk"`（必填）；`scope="hunk"` 时 `hunk_ids` 必填且非空（含不可合并/不存在 ID 返回 `422 ERR_REQUEST_INVALID`）。 三个 expected 字段均必填；缺失返回 `422 ERR_REQUEST_INVALID`。
   - 若传入 `expected_base_commit` 与任务基准不符，或传入 `expected_head_commit` 与当前主分支 `HEAD` 不符 → `409 ERR_WORKTREE_STALE`。
   - 若传入 `expected_doc_sha256` 与当前磁盘目标文件汇总哈希不符 → `409 ERR_DOC_VERSION_CONFLICT`（附最新 `current_doc_sha256`）。
2. **隔离三方计算（`.paperflow/cache/merge/<task_id>/`）**：
   - **严禁**对主工作区或主 `.git/index` 执行 `git merge`、`git apply`、`git revert`、`git add -A` 或 `git commit`。
   - 后端在 `.paperflow/cache/merge/<task_id>/` 写入 `ours`、`base`、`theirs`，调用 `git merge-file -p ours base theirs`（`shell=False`）执行逐文件三方合并；仅实际文本冲突，返回 `409 ERR_MERGE_CONFLICT`；工具启动、I/O 或内部错误返回 `500 ERR_WORKTREE_PUBLISH_FAILED`（主稿、`.git/index` 与 `HEAD` 100% 保持原状，零 `UU` 冲突条目）。
3. **提交索引隔离（`GIT_INDEX_FILE`）**：
   - **保护用户其他已暂存文件（如用户先 `git add notes.md`，再发布 `manuscript/paper.md`）**：
     1. 设置环境变量 `GIT_INDEX_FILE=.paperflow/cache/merge/<task_id>/temp.index`，执行 `git read-tree <expected_head>`，确保临时索引仅基于当前 `HEAD`，**绝不读入真实 `.git/index` 中用户已暂存的 `notes.md`**。 用 `git rev-parse --git-path index` 定位真实索引；磁盘恢复保留原始字节，写入 Git 的 blob 按目标路径应用 Git 的 clean/EOL 规则。
     2. 若目标文件在合并前存在未提交人工改动（`ours != HEAD:<file_path>`）：先在临时索引中用 `git hash-object -w` + `git update-index --cacheinfo <original_mode>,<ours_blob>,<file_path>` 写入人工快照，执行 `git write-tree` + `git commit-tree` 生成 `pre_merge_commit`（父提交 `expected_head`）；再将合并结果写入临时索引同一路径生成 `merged_commit`（父提交 `pre_merge_commit`）。若无未提交人工改动，直接以 `expected_head` 为父提交生成 `merged_commit`。 缺失文件与空文件分别表示。已有文件沿用 Git mode，新建普通稿件用 100644。单侧新增/删除且另一侧仍为 base 时采用变更；两侧相同则采用共同结果，否则新增冲突或删除/修改冲突返回 409。删除从候选索引移除。
     3. 由此保证生成的提交**严格只包含本次 `<target_files>` 变更**，用户已暂存的 `notes.md` 既不会进入提交，也不会在真实 `.git/index` 中丢失暂存状态。
4. **分步发布与部分失败恢复协议（磁盘 / Git Ref & Index / SQLite）**：
   - **Step 1**：Accept、Undo、PUT 共用工作区跨进程发布锁。发布前取得 Git 真实索引的标准排他锁 `index.lock`（占用返回 `409 ERR_WORKTREE_GIT_BUSY`），从当前真实索引构造候选索引，保留无关条目。目标有暂存差异或未合并条目则返回 `409 ERR_WORKTREE_STALE`，提示用户先处理目标暂存。复核 HEAD、目标版本、索引条目及模式。持久化操作 ID、分支、前后 ref、文件前后像及存在标记、索引目标条目、SQLite 待办与 Hunk ID；日志和恢复素材落盘后方可修改主稿。
   - **Step 2**：按日志逐文件原子替换。每步校验并持久记录进度；任一文件出现第三种内容即暂停该发布，保留用户文件和日志供人工解决。覆盖失败仅恢复仍等于本次后像的文件。 自身写操作使用发布锁。Windows 下替换已有目标要原子保留被替换文件（ReplaceFileW 的备份路径），核对实际换出的字节；新增用排他创建，删除先移入恢复区。外部编辑器独立写入时保全第三种内容供解决。
   - **Step 3**：用 `git update-ref <ref> <new> <old>` 推进分支。CAS 失败且本操作尚未发布时，按上述条件恢复前像并返回 `409 ERR_WORKTREE_STALE`。崩溃重启先依据实际分支及提交谱系核定 CAS 结果。
   - **Step 4**：将保留无关暂存条目的候选索引通过 Git 锁文件原子提交。CAS 已成功后，索引或数据库失败一律保留日志并向前恢复。重试时重新取锁，以真实索引为底，仅更新仍为本操作前像的目标条目；后像跳过，第三种状态保留并报告待人工处理。只释放能证明由本操作持有的锁。可重试锁冲突返回 `409 ERR_WORKTREE_GIT_BUSY`，其余发布失败返回 `500 ERR_WORKTREE_PUBLISH_FAILED`。
   - **Step 5**：按操作 ID 幂等提交 SQLite 历史与 Hunk 状态；数据库提交后才回收已终结的 Worktree，清理成功才删除日志。重启或重试必须先恢复已有操作；CAS 后断电、索引替换失败、数据库或清理失败都不得产生第二个提交。返回成功前须验证文件、ref、目标索引与数据库的已发布状态。未知任务 `404 ERR_WORKTREE_NOT_FOUND`；版本冲突与合并冲突分别见本节步骤 1、2。
   - **成功响应**：
     ```json
     {
       "ok": true,
       "task_id": "...",
       "merged_commit": "40-hex",
       "pre_merge_commit": "40-hex",
       "applied_hunk_ids": ["..."],
       "remaining_hunk_ids": ["..."],
       "preserved_user_edits": true,
       "worktree_cleaned": true
     }
     ```
5. **合并冲突载荷（`409 ERR_MERGE_CONFLICT`）**：
   ```json
   {
     "ok": false,
     "error_code": "ERR_MERGE_CONFLICT",
     "message": "所选修改与您刚编辑的同一段落存在冲突，主稿未受影响。",
     "hint": "请刷新对比块，手动合并冲突处或单独拒绝冲突块后重试其余修改。",
     "details": {
       "conflicted_hunk_ids": ["h1"],
       "conflicted_files": [
         {
           "file_path": "manuscript/paper.md",
           "conflict_preview": "<<<<<<< ours\n...\n=======\n...\n>>>>>>> theirs",
           "base_excerpt": "...",
           "ours_excerpt": "...",
           "theirs_excerpt": "..."
         }
       ]
     }
   }
   ```

#### 6.2.3 Reject（拒绝与回收）
- **请求** `POST /api/worktrees/{task_id}/reject`：`{ "scope": "task" | "hunk", "hunk_ids"?: string[], "reason"?: string }`。
- **行为**：将目标 Hunk 状态置为 `rejected`；当 `scope="task"` 或不再存在 `pending`/`conflicted` Hunk 时，立即执行 `git worktree remove --force` + `git branch -D pf/wt/<task_id>` 并更新 `cleaned_at`。
- **响应**：`{ "ok": true, "task_id": str, "rejected_hunk_ids": str[], "remaining_hunk_ids": str[], "status": "partial" | "rejected", "worktree_cleaned": bool }`。
- **异常清理**：任务失败、超时或被 `/abort` 时，`finally` 块必须执行 `git worktree remove --force`、删除临时分支并执行 `git worktree prune`。

#### 6.2.4 Comment（M2 Diff 块级批注：`POST /api/worktrees/{task_id}/comment`）
- **请求**：`{ "hunk_id": str, "comment": str, "action"?: "save_only" | "revise_now", "runner"?: str, "model"?: str | null }`（默认 `action="save_only"`）。
- **校验与失败分支**：空 `comment` 返回 `422 ERR_REQUEST_INVALID`；`task_id` 不存在返回 `404 ERR_WORKTREE_NOT_FOUND`；`hunk_id` 不属于该任务返回 `404 ERR_WORKTREE_HUNK_NOT_FOUND`；任务已处于 `merged`/`rejected`/`aborted` 终态返回 `409 ERR_WORKTREE_STALE`。
- **行为**：持久化批注至 SQLite `worktree_diff_comments`；若 `action="revise_now"`，携带该 `hunk` 前后文与批注指令发起一条新 `AgentTask`（设置 `parent_task_id` 关联原任务），发出 SSE `worktree.comment_added`。
- **响应**：`{ "ok": true, "comment": DiffHunkComment, "followup_task": AgentTask | null }`。

#### 6.2.5 Undo（索引隔离安全回滚）
- **请求** `POST /api/worktrees/undo`：`{ "commit_sha": string, "expected_head_commit"?: string, "expected_doc_sha256"?: string }`。
- **校验**：`commit_sha` 必须在 `merge_history` 中记录且未被撤销（未知提交 `404 ERR_WORKTREE_COMMIT_NOT_FOUND`、已撤销 `409 ERR_WORKTREE_ALREADY_UNDONE`）；若传入 `expected_head_commit`/`expected_doc_sha256` 不匹配 → `409 ERR_WORKTREE_STALE` / `409 ERR_DOC_VERSION_CONFLICT`。
- **隔离逆向三方合并与索引隔离（严禁直接执行 `git revert --no-edit`）**：
  - 在 `.paperflow/cache/merge/undo_<commit_sha>/` 用 `git merge-file -p` 计算：`base = commit_sha:<file_path>`、`ours = 当前主工作区磁盘文件`（保留用户 Undo 前一切后续及未提交编辑）、`theirs = commit_sha^1:<file_path>`（`pre_merge_commit`）。
  - 通过后使用与 §6.2.2 相同的 **`GIT_INDEX_FILE` 隔离索引**（基于当前 `HEAD` 只更新 `<target_files>` 生成 `undo_commit`）、Step 1–5 原子写盘、CAS `update-ref`、主索引局部刷新及 SQLite 标记 `merge_history.reverted = 1`（**同样绝不带入用户已暂存的 `notes.md`**）。
   - Undo 成功返回 `{ok:true, commit_sha:string, undo_commit:string, reverted:true}`。版本、目标暂存、合并冲突、索引占用与发布失败均沿用 Accept 分支。

---

## 7. Audit Annotation Schema 与论断绑定 `fact_fingerprint` `[待 Milestone 3 实现]`

### 7.1 持久化表与 API 字段（`audit_annotations`）

| 字段 | 类型 | 必填 | 说明 |
| :--- | :--- | :--- | :--- |
| `annotation_id` | `string` (UUID) | 是 | 主键 |
| `file_path` | `string` | 是 | 文档相对路径 |
| `section_id` | `string \| null` | 否 | 所属章节锚点 ID |
| `block_id` | `string` | 是 | 段落/块逻辑定位键 |
| `doc_sha256` | `string` (64-hex) | 是 | 本条批注锚定对应的文档内容版本哈希 |
| `evidence_version_key` | `string` | 是 | 支撑证据版本键：`citation` 为 `pdf_sha256`（缺失 PDF 时为 `"missing_pdf"`）、`metric` 为 `manifest_sha256`、`synthesis_risk` 为规则/模型版本 |
| `claim_key` | `string` | 是 | 段落内论断顺序槽键（如 `sent_0:claim_1`），用于在重锚后定位同段多论断 |
| `target_text` | `string` | 是 | 被核验的正文论断/引用/数值片段 |
| `context_before` | `string` | 是 | 锚点前文上下文（最多 80 字符，用于非事实修改后重锚） |
| `context_after` | `string` | 是 | 锚点后文上下文（最多 80 字符） |
| `char_start` | `integer` (`>= 0`) | 是 | 规范化 LF 后块内起始 Unicode Code Point 偏移 |
| `char_end` | `integer` (`>= char_start`) | 是 | 块内结束 Unicode Code Point 偏移 |
| `fact_fingerprint` | `string` (64-hex SHA-256) | 是 | **论断绑定**事实特征指纹，见 §7.2 |
| `recheck_recommended` | `boolean` | 是 | 仅非事实润色复用旧结果时为 `false`；指纹变化或证据变更时为 `true` |
| `kind` | `"citation" \| "metric" \| "synthesis_risk"` | 是 | 批注类型（「引用溯源」「实验数据」「审稿风险」） |
| `status` | `"verified" \| "warning" \| "mismatch" \| "risk"` | 是 | 6px 状态点：`verified` 绿 `#16A34A`、`warning` 蓝 `#2563EB`、`mismatch` 柔红 `#DC2626`、`risk` 琥珀橙 `#D97706` |
| `summary` | `string` | 是 | Hover 一句话摘要（严禁含 `slot`/`manifest` 等旧黑话） |
| `cite_key` | `string \| null` | `kind="citation"` 时必填 | 文献键 |
| `physical_page` | `integer \| null` | `kind="citation"` 且命中 PDF 时必填 | 1-based 物理页码 |
| `pdf_sha256` | `string \| null` | `kind="citation"` 且命中 PDF 时必填 | 64-hex PDF 指纹 |
| `matched_pdf_excerpt` | `string \| null` | 否 | 后端从 PDF 原文实际命中窗口截取的未改写摘录 |
| `match_score` | `number \| null` | 否 | `rapidfuzz` 匹配分 `[0, 100]` |
| `page_image_url` | `string \| null` | 否 | `/api/refs/{cite_key}/pages/{page}/image`（150 DPI PNG） |
| `page_image_cached` | `boolean` | 是（默认 `false`） | 当前物理页 150 DPI PNG 是否已缓存于 `.paperflow/cache/pages/` |
| `highlight_boxes` | `PdfHighlightBox[]` | 是（默认 `[]`） | `[{ "page": int, "x0": float, "y0": float, "x1": float, "y1": float }]`（归一化 `[0.0, 1.0]` 比例坐标，左上角原点 `(0, 0)`，见 §7.3） |
| `metric_ref` | `MetricVerificationDetail \| null` | `kind="metric"` 时必填 | `{ "table_id": str, "row_id": str, "metric_key": str, "claimed_value": number, "claimed_unit": str, "claimed_stat_method": str, "table_value": number \| null, "table_unit": str \| null, "table_stat_method": str \| null }` |
| `risk_detail` | `SynthesisRiskDetail \| null` | `kind="synthesis_risk"` 时必填 | `{ "risk_type": "assumption_mismatch" \| "omitted_limitation" \| "logical_leap", "reviewer_question": str, "suggested_fix": str, "one_click_prompt": str }` |
| `created_at` | `string` (ISO-8601 UTC) | 是 | 创建时间 |
| `updated_at` | `string` (ISO-8601 UTC) | 是 | 更新时间 |

### 7.2 论断绑定与关系敏感 `fact_fingerprint` 规范（杜绝实体/关系/数值互换误继承）

针对「数值互换（`A 10%, B 20% → B 10%, A 20%`）」及「论断关系或方向反转（`A outperforms B → B outperforms A`、`A causes B → A correlates with B`、`A > B → A < B`）」误继承绿标的风险，Milestone 3 采用**论断单元 + 实体关系方向绑定指纹**：

1. **论断切分**：先将段落按句边界与分句（`. `、`。`、`；`、`;`、`but/whereas/while/而/但是`）拆分为有序**论断单元（Claim Units）**，使每条 `AuditAnnotation` 绑定到其所在的独立论断单元（而非无序的整段集合）。
2. **关系与事实元组抽取**：在论断单元内部，仅剥离标点、空白与纯修辞引导词/冠词（如 `demonstrates that`、`shows that`、`we observe`、`the`、`a`、`表明`、`显示`、`了`、`的`），保留有序结构：
   - `bound_claims`: 按出现顺序排列的局部绑定元组列表：
      `[{ "ordered_entities": str[], "relation_tokens": str[], "qualifiers": str[], "cite_keys": str[], "numbers_with_units": str[], "polarity": "pos" | "neg" }]`
     - `ordered_entities`：按主宾出现顺序保留的实体/指标词干序列（如 `["a", "b"]` vs `["b", "a"]`），使数值、引用与比较对象**强绑定到主宾顺序**。
      - `relation_tokens` 保留比较符及因果、相关、比较谓词。`qualifiers` 按作用对象和出现顺序保留可能性（may/must）、范围（部分/全部）、显著性及条件。未知词或无法可靠绑定的限定信息按保守策略保留原词并触发后台复核。`causes → may cause` 必须作废旧绿标。
     - `numbers_with_units`：统一 Unicode 负号（`−` → `-`）、去除千分位逗号后的数字与紧邻单位串。
     - `polarity`：使用 [verifier.py](../../src/paperflow/engines/verifier.py) `_EN_NEGATION` / `_ZH_NEGATION` 判定该子句极性。
3. **效果验证**：
   - **纯标点与引导词润色**（如 `"We observe that A achieves 10%."` → `"A achieves 10%, "`）：剥离修辞引导词与标点后 `bound_claims` 完全一致 → **复用原 `verified` 绿标**，`recheck_recommended = false`。
   - **主语与数值对调**（`"A 10%, B 20%"` → `"B 10%, A 20%"`）：`ordered_entities` 与局部绑定对齐关系改变 → **立即作废旧绿标并触发异步复核**。
   - **论断关系/方向/比较符变化**（`"A outperforms B by 10%"` → `"B outperforms A by 10%"`、`"A causes B"` → `"A correlates with B"`、`A > B` → `A < B`）：`ordered_entities` 或 `relation_tokens` 发生变化 → **立即作废旧绿标并触发异步复核**。
   - **极性反转、引用更换或数值改动**：指纹均立即变化。

### 7.3 PDF 冷缓存、高亮坐标、证据版本失效与过期结果丢弃

- **PDF 冷缓存处理**：
  - 既有 `GET /api/refs/{cite_key}/pages/{page}/image` 保持按缓存读取，未渲染时返回 `404 ERR_PAGE_IMAGE_NOT_FOUND`。
  - M3 异步核验 Worker 命中物理页后默认主动预渲染 150 DPI PNG 至 `.paperflow/cache/pages/` 并置 `page_image_cached=true`；若前端抽屉打开时遇到冷缓存（`page_image_cached=false` 或图片请求返回 `404 ERR_PAGE_IMAGE_NOT_FOUND`），前端先调用 `POST /api/refs/{cite_key}/pages/{page}/render` 懒渲染后再加载 `<img>`。若源 PDF 缺失/不可读（`422 ERR_PDF_UNAVAILABLE`），抽屉降级展示 `matched_pdf_excerpt` 原文摘录对照，绝不报错阻塞主界面。
- **高亮坐标空间规范（`highlight_boxes`）**：
   - 归一化以最终展示的 PNG 为准。默认渲染完整可见 CropBox。对 PyMuPDF 未旋转页面坐标系的文本框先乘 `page.rotation_matrix`，与旋转后的 `page.rect` 相交，减去该可见矩形原点再除以宽高。若渲染额外裁切，使用相同变换后的裁切矩形作为归一化域。原点在左上角，空交集舍弃；测试包含 90° 旋转和非零裁切偏移。
  - 跨行或跨栏摘录拆分为多个行级矩形框；若无法精确定位坐标则返回 `[]`，前端降级仅高亮文字摘录。
- **证据版本失效**：即使文档正文一字未改，只要引用文献被重新导入导致 `references_meta.pdf_sha256` 变更，或实验表导入/编辑导致 SQLite `metrics_manifest_state.manifest_sha256` 变更，所有依赖旧 `evidence_version_key` 的缓存绿标立即失效并入队复核。
- **偏移与重锚规则**：当 `PUT /api/document` 保存后某些批注的 `fact_fingerprint` 与 `evidence_version_key` 均未变化时，后端按 `block_id` 对齐后通过 `context_before + target_text + context_after` 精确/模糊重算 `char_start`、`char_end` 与 `doc_sha256`；若无法唯一重锚，不得继承旧状态，标记失效并重新核验。
- Worker 在锁外计算；PUT、Accept、Undo、外部更改重载、文献导入发布、metrics Step A 及核验结果发布按相同的工作区版本屏障排序（跨服务进程）。Worker 入屏障后重读文件摘要和证据版本，校验后在 SQLite 事务中写入带版本的批注；提交后在屏障内分配事件序号再推送。编辑先完成则丢弃旧结果；核验先完成则下一次编辑推进版本。外部编辑器不参与锁，audit.updated 触发重取；服务端按当前稿件及证据版本筛选批注，客户端按快照水位和稿件摘要应用。旧 CLI 独立更新证据时同样在读取时淘汰旧结果并排队复核。
- **绝对非阻塞**：核验队列失败、PDF 缺失或数值冲突只写入 `status="warning"|"mismatch"`，**永不阻塞**保存、起草、接受 Diff 或任何导出。

---

## 8. 划词批注、实验数据表与多 Agent 任务契约

### 8.1 划词批注（`ReviewAnnotation`，SQLite `review_annotations`） `[待 Milestone 3 实现]`

| 字段 | 类型 | 必填 | 说明 |
| :--- | :--- | :--- | :--- |
| `annotation_id` | `string` (UUID) | 是 | 主键 |
| `file_path` | `string` | 是 | 文档相对路径 |
| `doc_sha256` | `string` (64-hex) | 是 | 创建或最近重锚成功时的文档版本哈希 |
| `color` | `"yellow" \| "blue" \| "green" \| "red" \| "purple"` | 是 | 颜色分组标签（仅作作者自定义的联合修改任务分组篮子，无固定业务语义，同色批注可一次打包派发） |
| `selected_text` | `string` | 是 | 划选原文快照（非空） |
| `context_before` | `string` | 是 | 前文上下文（最多 120 字符） |
| `context_after` | `string` | 是 | 后文上下文（最多 120 字符） |
| `char_start` | `integer` (`>= 0`) | 是 | 文档内起始 Unicode Code Point 偏移 |
| `char_end` | `integer` (`> char_start`) | 是 | 文档内结束 Unicode Code Point 偏移 |
| `comment` | `string` | 是 | 用户修改指令（非空） |
| `status` | `"open" \| "bundled" \| "resolved" \| "orphaned"` | 是 | 生命周期状态 |
| `linked_task_id` | `string \| null` | 否 | 关联的 Worktree 任务 ID |
| `created_at` | `string` (ISO-8601 UTC) | 是 | 创建时间 |
| `updated_at` | `string` (ISO-8601 UTC) | 是 | 更新时间 |

- **创建与编辑契约**：
  - `POST /api/annotations`：请求 `{ "file_path": str, "doc_sha256": str, "color": str, "char_start": int, "char_end": int, "comment": str }`（后端从对应 `doc_sha256` 文档截取 `selected_text` 与前后上下文）；若 `doc_sha256` 过期返回 `409 ERR_DOC_VERSION_CONFLICT`；偏移越界/空批注/非法颜色返回 `422 ERR_ANNOTATION_INVALID`。
  - `PATCH /api/annotations/{id}`：允许修改 `comment`、`color`、`status`（仅允许合法转换）；不存在返回 `404 ERR_ANNOTATION_NOT_FOUND`。
  - `DELETE /api/annotations/{id}`：删除记录（`bundled` 状态运行中不可删则返回 `409 ERR_TASK_BUSY`）；不存在返回 `404 ERR_ANNOTATION_NOT_FOUND`。
- **重锚、部分采纳与派发失败规则**：
  - **重锚**：每次 `PUT /api/document` 或 `Accept Diff` 更新主稿后，对仍为 `open` 的批注按 `context_before + selected_text + context_after` 精确→模糊重算偏移并更新 `doc_sha256`；若原文已被大幅改写导致无法唯一匹配，置 `status="orphaned"` 保留历史批注供人工处理。
  - **派发与失败恢复（`POST /api/annotations/dispatch`）**：请求 `{ "color"?: str, "annotation_ids"?: str[], "runner"?: str, "model"?: str }`。若所选 `open` 批注为空返回 `422 ERR_ANNOTATION_INVALID`；若存在互斥任务返回 `409 ERR_TASK_BUSY`。**原子状态保护**：仅当 `AgentTask` 与 `WorktreeTask` 均创建成功后，才在事务中把这批批注置为 `bundled` 并绑定 `linked_task_id`；若创建阶段失败，批注**保持 `open` 且 `linked_task_id=null`**；若派发后的任务运行失败、被 `/abort` 或全量 `Reject`，后端自动将关联的 `bundled` 批注回退为 `open` 并清空 `linked_task_id`。
  - **部分采纳**：当用户对捆绑多条批注生成的 Diff 执行 `scope="hunk"` 部分 Accept 时，仅命中已采纳 Hunk 所在行/文本范围的批注置为 `resolved`，其余未被采纳（或被拒绝）的批注回退为 `open`。

### 8.2 实验数据表（SQLite 事务真源 + `.paperflow/results_manifest.json` 物化发布） `[待 Milestone 4 实现]`

- **事务真源与派生发布边界**：
  - **唯一事务真源**：SQLite `metrics_tables` 与单行状态表 `metrics_manifest_state`（`{ id=1, manifest_json, manifest_sha256, revision, pending_publish, updated_at }`）。
  - **派生发布物**：`.paperflow/results_manifest.json` 仅为已提交 SQLite 状态的原子物化副本，**绝不先于 SQLite 提交改写磁盘文件**。
- **稳定身份与重新导入匹配规则**：
  - `table_id`：基于导入文件名规范化 slug（或新建后持久化的不可变 UUID/slug），重传同名表（如 `threshold_summary.csv`）或显式传 `table_id` 参数时复用原 `table_id`。
  - 表内 row_id 由显式唯一稳定主键派生；无键时分配不可变 UUID，重传需携带 row_id 或唯一映射，存在歧义返回 `422 ERR_METRICS_PARSE_FAILED`，保留旧表。跨表 asset_id 为紧凑 UTF-8 JSON 数组 [table_id,row_id] 的无填充 base64url 编码。
- **数据类型、单位与统计口径**：
  - 单元格数值解析支持有限浮点数/整数（`number`，拒绝 `NaN`/`Infinity`）与分类文本（`string`）；每列或每指标绑定元数据 `unit: string`（默认 `""`）与 `stat_method: string`（默认 `""`，如 `mean±std`、`%`、`p-value`）。 v2 manifest_json 使用版本化对象 `{version:2,tables:MetricsTable[]}`，按 table_id 排序。MCP 返回带表、行、指标定位的原始值和元数据；只有有限数值且单位和统计口径已声明时才可作数值核验依据，文本及缺失信息只供展示。 规范序列化使用 UTF-8 无 BOM、紧凑 JSON、对象键排序、有限数值；列按导入顺序，行按表内持久顺序。
- **并发写入控制**：
  - 所有 `POST /api/metrics/import` 与 `PATCH /api/metrics/tables/{table_id}` 在进程内单写锁 + SQLite `BEGIN IMMEDIATE`（`busy_timeout=5000`）下严格串行化。
  - `PATCH /api/metrics/tables/{table_id}` 必填 `expected_manifest_sha256`（`POST /api/metrics/import` 可选传入 `expected_manifest_sha256`）。若两个并发请求同时提交，第一个提交成功并推进 `manifest_sha256` 与 `revision`，第二个进入 `BEGIN IMMEDIATE` 后复核哈希不等立即 `ROLLBACK` 并返回 `409 ERR_METRICS_VERSION_CONFLICT`（附最新 `current_manifest_sha256`）。
- **两步发布协议与崩溃自愈（覆盖文件替换与数据库提交之间崩溃）**：
  1. **Step A（事务真源提交）**：在 SQLite `BEGIN IMMEDIATE ... COMMIT` 内原子更新 `metrics_tables` 与 `metrics_manifest_state`（置 `revision = revision + 1`、`pending_publish = 1`）。
   2. **Step B**：任一发布者（含启动恢复）先开新的 `BEGIN IMMEDIATE`，在此事务内重新读取当前 revision、哈希及规范 UTF-8 JSON 字节，始终发布当前行。写唯一临时文件并刷盘，`os.replace` 后核对哈希，按该 revision 清零 pending，再提交。写锁贯穿读取、替换及清零，旧请求延迟执行也只能物化最新版本。I/O 失败回滚此事务，保留已提交的业务记录及重试标记。
  3. **崩溃恢复**：若进程在 Step A `COMMIT` 之后、Step B `os.replace` 之前或替换瞬间崩溃，磁盘上可能仍留存旧文件（或缺失文件），但 SQLite 已持久化新 `manifest_json` 且 `pending_publish = 1`。任何后续 `/api/metrics/*` 读写或服务启动初始化检测到 `pending_publish == 1` 或磁盘文件 SHA-256 != SQLite `manifest_sha256` 时，立即用 SQLite 真源幂等重写 `.paperflow/results_manifest.json` 并清零 `pending_publish`。
- **MCP 只读可见性（M4 起）**：
   - 升级后的 MCP 按 SQLite 的 `metrics_manifest_state` 已提交记录识别 v2，并用新的只读事务读取该记录的 `manifest_json`。没有 v2 记录时使用锁定的 `artifacts/results_manifest.json` 及其 v1 门禁。磁盘镜像不参与模式判定。`pf assets` 始终面向 v1 清单。 每次调用开启新的读快照。降级后的残留文件按 §3.2.2 处置。
- **请求与失败分支**：
  - `POST /api/metrics/import`：`multipart/form-data`（字段 `file` 必填，可选 `table_id`、`primary_key_column`、`expected_manifest_sha256`），单文件上限 `20MB`（超限 `422 ERR_METRICS_FILE_TOO_LARGE`），仅允许 `.csv`/`.xlsx`/`.json`（解析失败/空表/非 UTF-8 返回 `422 ERR_METRICS_PARSE_FAILED`，媒体类型错 `415 ERR_METRICS_CONTENT_TYPE`）。 可传 `column_metadata`（JSON 对象，键为列名，值含 unit、stat_method 字符串）；未声明取空字符串，不推断口径。
  - `PATCH /api/metrics/tables/{table_id}`：请求 `{ "expected_manifest_sha256": str, "updates": [{ "row_id": str, "column": str, "value": number \| string, "unit"?: str, "stat_method"?: str }] }`；冲突 `409 ERR_METRICS_VERSION_CONFLICT`、非法单元格 `422 ERR_METRICS_CELL_INVALID`、表不存在 `404 ERR_METRICS_TABLE_NOT_FOUND`。 元数据按列生效，同一请求对同列声明冲突口径则整批拒绝 `422 ERR_METRICS_CELL_INVALID`。
   - `MetricsTable = {table_id:string, name:string, columns:{key:string,unit:string,stat_method:string}[], rows:{row_id:string,values:Record<string,number|string>}[]}`。`AffectedReference = {file_path:string,block_id:string,table_id:string,row_id:string,metric_key:string,doc_sha256:string}`。
   - POST import、PATCH 和 GET 单表返回 `{ok:true,table:MetricsTable,manifest_sha256:string,projection_pending:boolean,affected_references:AffectedReference[]}`。GET 列表返回 `{ok:true,tables:{table_id:string,name:string,row_count:integer}[],manifest_sha256:string|null,event_cursor:EventCursor}`。空库返回空列表与 null 哈希。 Step A 成功即代表业务写入成功，若镜像发布失败返回成功及 projection_pending=true，服务端重试物化，不重做业务更新。
  - `POST /api/metrics/sync-diff`：请求 `{ "table_id": str, "runner"?: str, "model"?: str }`，创建 Worktree 同步任务返回 `{ "ok": true, "task": AgentTask }`（无受影响引用 `422 ERR_METRICS_NO_AFFECTED_REFS`）。

### 8.3 多 Agent 任务与 `/skills`（`AgentTask`，SQLite `agent_tasks`）

#### 分阶段能力矩阵
| 里程碑 | 支持的能力与 `/skills` |
| :--- | :--- |
| **Milestone 2（最小集）** | `POST /api/tasks`（支持 `skill="draft-section" \| "custom"`、使用当前配置的默认 CLI Runner、生成 Worktree Diff）、`GET /api/tasks`、`GET /api/tasks/{task_id}`、`POST /api/tasks/{task_id}/abort` |
| **Milestone 3（批注与核验扩展）** | `POST /api/annotations/dispatch` 触发 `annotation_ids` 作用域任务、`POST /api/tasks/{task_id}/permission`、后台 `audit.updated` 队列 |
| **Milestone 4（完整多 Runner）** | `CodexCliRunner`、`ClaudeCodeCliRunner`、`CursorCliRunner`、`OpenAICompatibleApiRunner`、全 6 个核心 `/skills`（`draft-section`、`polish`、`fact-check`、`reviewer-attack`、`sync-metrics`、`rebuttal-draft`）、`POST /api/tasks/{task_id}/retry`、`GET /api/tasks/{task_id}/events` |

#### `AgentTask` 数据模型
| 字段 | 类型 | 必填 | 说明 |
| :--- | :--- | :--- | :--- |
| `task_id` | `string` (UUID / 32-hex) | 是 | 主键 |
| `skill` | `"draft-section" \| "polish" \| "fact-check" \| "reviewer-attack" \| "sync-metrics" \| "rebuttal-draft" \| "custom"` | 是 | 技能指令 |
| `instruction` | `string` | 是 | 用户附加指令或自定义提示词（`skill="custom"` 时必须非空） |
| `runner` | `"codex" \| "claude_code" \| "cursor" \| "openai_compat" \| "opencode" \| "antigravity"` | 是 | 本次执行适配器 |
| `model` | `string \| null` | 否 | 模型标识 |
| `status` | `"queued" \| "running" \| "waiting_permission" \| "succeeded" \| "failed" \| "aborted"` | 是 | **Agent 执行终态为 `succeeded \| failed \| aborted`**；产出的 Diff 审阅状态独立记录于关联的 `worktree_tasks.status`（`diff_ready \| merged \| partial \| rejected`） |
| `permission_prompt` | `{ "request_id": str, "title": str, "read_paths": str[], "expires_at": str } \| null` | 否 | 仅 `status="waiting_permission"` 时非空 |
| `scope` | `{ "file_path": str \| null, "section_id": str \| null, "selection": { "start": int, "end": int } \| null, "annotation_ids": str[] }` | 是 | 作用范围 |
| `ref_keys` | `string[]` | 是 | 显式 `@文献` 键列表（空表示自动检索） |
| `metric_table_ids` | `string[]` | 是 | 显式 `@实验表` ID 列表 |
| `worktree_task_id` | `string \| null` | 否 | 产生文本修改时的关联 Worktree ID |
| `parent_task_id` | `string \| null` | 否 | 由 `/retry` 创建时指向被重试的原任务 ID |
| `error` | `ErrorDetail \| null` | 否 | 失败详情 |
| `created_at` | `string` (ISO-8601 UTC) | 是 | 创建时间 |
| `finished_at` | `string \| null` | 否 | 终态完成时间 |

- **重试语义（`POST /api/tasks/{task_id}/retry`）**：
  - 请求：`{ "runner"?: str, "model"?: str \| null, "instruction"?: str }`。
  - 仅终态任务可重试，活跃任务返回 `409 ERR_TASK_BUSY`。保留原任务与待审 Diff；新任务继承上下文，按请求覆盖 runner/model/instruction，并以最新 HEAD 创建新的 Worktree，由用户分别决定候选的去留。
  - 响应：HTTP `202`，`{ "ok": true, "task": AgentTask }`。Runner 不可用返回 `422 ERR_TASK_RUNNER_UNAVAILABLE`；原任务不存在返回 `404 ERR_TASK_NOT_FOUND`。

---

## 9. 完整错误码注册表

### 9.1 HTTP 状态码全局映射规则（精确对齐 [errors.py](../../src/paperflow/api/errors.py) 与各路由）

| HTTP 状态 | 语义 | 对应错误码范围 |
| :--- | :--- | :--- |
| `400` | 路由级显式确认/校验参数缺失（`ApiError` 默认 `status_code=400`） | `ERR_BASELINE_CONFIRMATION_REQUIRED`、`ERR_MANIFEST_CONFIRMATION_REQUIRED`、`ERR_MIGRATION_CONFIRMATION_REQUIRED`、`ERR_DOC_MIGRATION_CONFIRMATION_REQUIRED`、`ERR_PAPILOT_EVIDENCE`、`ERR_PAPILOT_EVIDENCE_PATH`、`ERR_AGENT_CONFIG_INVALID` *(symlink 检查)* |
| `403` | 本机安全守卫拒绝 | `ERR_HOST_FORBIDDEN`、`ERR_ORIGIN_FORBIDDEN` |
| `404` | 资源、路径或上下文不存在 | `ERR_NOT_FOUND`、`*_NOT_FOUND`（含 `ERR_MANIFEST_NOT_FOUND` 等全部 `_NOT_FOUND` 后缀）、`ERR_SLOT_CONTEXT`、`ERR_OUTLINE_MISSING`、`ERR_DRAFT_MISSING`、`ERR_DOC_NOT_FOUND`、`ERR_DOC_SECTION_NOT_FOUND`、`ERR_WORKTREE_NOT_FOUND`、`ERR_WORKTREE_HUNK_NOT_FOUND`、`ERR_WORKTREE_COMMIT_NOT_FOUND`、`ERR_AUDIT_ANNOTATION_NOT_FOUND`、`ERR_ANNOTATION_NOT_FOUND`、`ERR_METRICS_TABLE_NOT_FOUND`、`ERR_TASK_NOT_FOUND`、`ERR_SSE_TASK_NOT_FOUND` |
| `405` | 方法不允许（路由匹配但 HTTP 方法不匹配，附 `Allow` 头） | `ERR_HTTP`（由 [errors.py](../../src/paperflow/api/errors.py#L179-L191) `_http_error` 映射） |
| `409` | 状态冲突 / 并发锁 / 乐观版本 / Merge 冲突 | `_CONFLICT_CODES`（23 个：`ERR_DRAFT_CHANGED`、`ERR_BASELINE_CHANGED`、`ERR_BASELINE_PREVIEW_STALE`、`ERR_PROTECTED_BASELINE_MISMATCH`、`ERR_MANIFEST_CHANGED`、`ERR_MANIFEST_NOT_LOCKED`、`ERR_MIGRATION_DIRTY`、`ERR_MIGRATION_OUTPUT_EXISTS`、`ERR_WORD_BASELINE_EXISTS`、`ERR_WORD_OUTPUT_EXISTS`、`ERR_WORD_PROPOSAL_STATUS`、`ERR_WORD_PROPOSAL_NOT_PENDING`、`ERR_WORD_BASELINE_STALE`、`ERR_OUTLINE_BASELINE_MISMATCH`、`ERR_PDF_CHANGED`、`ERR_INDEX_NOT_BUILT`、`ERR_INDEX_INCOMPLETE`、`ERR_INDEX_MODEL_MISMATCH`、`ERR_REBUTTAL_VERSION_CONFLICT`、`ERR_REBUTTAL_LOC_CONFLICT`、`ERR_REBUTTAL_DUPLICATE_ORDER`、`ERR_REBUTTAL_DIFF_BUSY`、`ERR_REBUTTAL_LOC_BUSY`）、路由层 `409`（`ERR_WORKSPACE_SWITCH_PENDING`、`ERR_SLOT_EXPANSION_ACTIVE`、`ERR_MIGRATION_BUSY`、`ERR_AGENT_JOB`、`ERR_AGENT_PERMISSION_REPLY`、`ERR_AGENT_CANDIDATE`）、以及 v2 新增 `ERR_DB_MIGRATION_BUSY`、`ERR_DOC_READONLY_COMPAT`、`ERR_DOC_ALREADY_MIGRATED`、`ERR_DOC_VERSION_CONFLICT`、`ERR_WORKTREE_STALE`、`ERR_WORKTREE_ALREADY_UNDONE`、`ERR_WORKTREE_GIT_BUSY`、`ERR_MERGE_CONFLICT`、`ERR_METRICS_VERSION_CONFLICT`、`ERR_TASK_BUSY`、`ERR_TASK_NOT_ABORTABLE`、`ERR_DEMO_WORKSPACE_NOT_EMPTY` |
| `415` | 媒体类型错误 | `ERR_REQUEST_INVALID`（v2 媒体类型错误；字段错误为 422）、`ERR_AGENT_CONTENT_TYPE`、`ERR_ASSET_CONTENT_TYPE`、`ERR_IMPORT_CONTENT_TYPE`、`ERR_REBUTTAL_CONTENT_TYPE`、`ERR_WORD_CONTENT_TYPE`、`ERR_METRICS_CONTENT_TYPE` |
| `422` | 参数校验失败 / 业务规则或解析拒绝（`status_for_code` 默认回退） | `ERR_REQUEST_INVALID`、`ERR_SLOT_ID_INVALID`、`ERR_MANIFEST_INVALID`、`ERR_MANIFEST_ALREADY_LOCKED`、`ERR_MANIFEST_LOCK_CORRUPT`、`ERR_MANIFEST_OUTSIDE` 及其余业务校验码（含 `ERR_DB_BACKUP_INVALID`、`ERR_DOC_PATH_INVALID`、`ERR_WORKTREE_GIT_MISSING`、`ERR_ANNOTATION_INVALID`、`ERR_METRICS_FILE_TOO_LARGE`、`ERR_METRICS_PARSE_FAILED`、`ERR_METRICS_CELL_INVALID`、`ERR_METRICS_NO_AFFECTED_REFS`、`ERR_TASK_RUNNER_UNAVAILABLE`、`ERR_PAPILOT_NOT_INSTALLED`） |
| `500` | 未预期服务端异常或底层创建/发布故障 | `ERR_INTERNAL`、`ERR_WORKTREE_CREATE_FAILED`、`ERR_WORKTREE_PUBLISH_FAILED`、`ERR_DEMO_BOOTSTRAP_FAILED` |

### 9.2 现网全部已有错误码（212 个 `[已实现]`）

<details>
<summary>按领域分组列出全部 212 个现网错误码（与 src/paperflow/ 源码 1:1 校验）</summary>

1. **通用 / 传输 / 工作区（12）**：`ERR_HTTP`、`ERR_HOST_FORBIDDEN`、`ERR_ORIGIN_FORBIDDEN`、`ERR_NOT_FOUND`、`ERR_REQUEST_INVALID`、`ERR_INTERNAL`、`ERR_ENGINE`、`ERR_DB`、`ERR_WORKSPACE_DB`、`ERR_WORKSPACE_NOT_INITIALIZED`、`ERR_WORKSPACE_SWITCH_PENDING`、`ERR_JOB_NOT_FOUND`。
2. **大纲 / 槽位 / 基线（28）**：`ERR_OUTLINE_MISSING`、`ERR_OUTLINE_INVALID`、`ERR_OUTLINE_FAILED`、`ERR_OUTLINE_DB`、`ERR_OUTLINE_DRAFT_NOT_FOUND`、`ERR_OUTLINE_MULTIPLE_DRAFTS`、`ERR_OUTLINE_BASELINE_EXISTS`、`ERR_OUTLINE_BASELINE_INVALID`、`ERR_OUTLINE_BASELINE_MISMATCH`、`ERR_OUTLINE_BASELINE_MISSING`、`ERR_OUTLINE_BASELINE_PATH`、`ERR_OUTLINE_BASELINE_WRITE`、`ERR_BASELINE_CHANGED`、`ERR_BASELINE_CONFIRMATION_REQUIRED`、`ERR_BASELINE_PREVIEW_STALE`、`ERR_PROTECTED_BASELINE_MISMATCH`、`ERR_DRAFT_CHANGED`、`ERR_DRAFT_MISSING`、`ERR_SLOT_BUDGET_CONFIG`、`ERR_SLOT_BUDGET_EXCEEDED`、`ERR_SLOT_CONTEXT`、`ERR_SLOT_EMPTY`、`ERR_SLOT_EXPANSION_ACTIVE`、`ERR_SLOT_FENCE`、`ERR_SLOT_ID_INVALID`、`ERR_SLOT_LOCKED_SENTENCE`、`ERR_SLOT_NOT_FOUND`、`ERR_STALE_CONTENT`。
3. **文献 / PDF / 索引 / 检索 / BibTeX（19）**：`ERR_LIBRARY_SOURCE`、`ERR_IMPORT_CONTENT_TYPE`、`ERR_REF_NOT_FOUND`、`ERR_REF_NOT_WHITELISTED`、`ERR_PAGE_NOT_FOUND`、`ERR_PAGE_IMAGE_NOT_FOUND`、`ERR_PAGE_READ_FAILED`、`ERR_PDF_CHANGED`、`ERR_PDF_UNAVAILABLE`、`ERR_EMBEDDING`、`ERR_INDEX_INCOMPLETE`、`ERR_INDEX_MODEL_MISMATCH`、`ERR_INDEX_NOT_BUILT`、`ERR_INDEX_NOT_READY`、`ERR_SEARCH_FAILED`、`ERR_BIBTEX_FAILED`、`ERR_TARGET_BIB`、`ERR_TARGET_BIB_OUTSIDE`、`ERR_TARGET_BIB_READONLY`。
4. **证据卡 / 核验 / Papilot 选证（13）**：`ERR_AUDIT_NOT_FOUND`、`ERR_AUDIT_READ`、`ERR_CARD_FAILED`、`ERR_INVALID_CARD`、`ERR_QUOTE_NOT_FOUND`、`ERR_NUMERIC_MISMATCH`、`ERR_ARTIFACT_VALUE_CONFLICT`、`ERR_MISSING_CITATION`、`ERR_MISSING_ORANGE_CARD`、`ERR_SHALLOW_ORANGE_CARD`、`ERR_FINALIZE_FAILED`、`ERR_PAPILOT_EVIDENCE`、`ERR_PAPILOT_EVIDENCE_PATH`。
5. **实验资产 Manifest（12）**：`ERR_ASSET_CONTENT_TYPE`、`ERR_ASSET_FAILED`、`ERR_ASSET_NOT_FOUND`、`ERR_METRIC_NOT_FOUND`、`ERR_MANIFEST_ALREADY_LOCKED`、`ERR_MANIFEST_CHANGED` *(Web v2 M4 起不再阻塞前端)*、`ERR_MANIFEST_CONFIRMATION_REQUIRED`、`ERR_MANIFEST_INVALID`、`ERR_MANIFEST_LOCK_CORRUPT`、`ERR_MANIFEST_NOT_FOUND`、`ERR_MANIFEST_NOT_LOCKED`、`ERR_MANIFEST_OUTSIDE`。
6. **Agent 与扩写（21）**：`ERR_AGENT_CANCELLED`、`ERR_AGENT_CANDIDATE`、`ERR_AGENT_CANDIDATE_REDACTED`、`ERR_AGENT_CONFIG_INVALID`、`ERR_AGENT_CONFIG_MISSING`、`ERR_AGENT_CONTENT_TYPE`、`ERR_AGENT_EXIT`、`ERR_AGENT_JOB`、`ERR_AGENT_MISSING`、`ERR_AGENT_MODEL`、`ERR_AGENT_OUTPUT_INVALID`、`ERR_AGENT_OUTPUT_MISSING`、`ERR_AGENT_OUTPUT_TOO_LARGE`、`ERR_AGENT_PERMISSION_REPLY`、`ERR_AGENT_RUN_DIR`、`ERR_AGENT_START`、`ERR_AGENT_TIMEOUT`、`ERR_AGENT_WORKDIR`、`ERR_CANDIDATE_SCOPE`、`ERR_EXPANSION_FAILED`、`ERR_EXPANSION_WRITE_FAILED`。
7. **Word 双向桥接（33）**：`ERR_INVALID_BOOKMARK_NAME`、`ERR_PANDOC_FAILED`、`ERR_PANDOC_MISSING`、`ERR_WORD_ANCHOR_AMBIGUOUS`、`ERR_WORD_ANCHOR_NOT_FOUND`、`ERR_WORD_BASELINE_EXISTS`、`ERR_WORD_BASELINE_INVALID`、`ERR_WORD_BASELINE_NOT_FOUND`、`ERR_WORD_BASELINE_REFRESH_REQUIRED`、`ERR_WORD_BASELINE_STALE`、`ERR_WORD_BOOKMARK_INVALID`、`ERR_WORD_COMMENT_REPLACEMENT_REQUIRED`、`ERR_WORD_CONTENT_TYPE`、`ERR_WORD_DOCX_PATH`、`ERR_WORD_DRAFT_INVALID`、`ERR_WORD_DRAFT_NOT_FOUND`、`ERR_WORD_EMPTY_SLOT`、`ERR_WORD_FAILED`、`ERR_WORD_INVALID_APPROVAL`、`ERR_WORD_OUTPUT_EXISTS`、`ERR_WORD_OUTPUT_INVALID`、`ERR_WORD_PATH_OUTSIDE`、`ERR_WORD_PATH_RELATIVE_REQUIRED`、`ERR_WORD_PROPOSAL_NOT_FOUND`、`ERR_WORD_PROPOSAL_NOT_PENDING`、`ERR_WORD_PROPOSAL_STATUS`、`ERR_WORD_PROPOSAL_UNMAPPED`、`ERR_WORD_REVIEW_DOCX_NOT_FOUND`、`ERR_WORD_REVIEW_INVALID`、`ERR_WORD_SLOT_CONTEXT`、`ERR_WORD_SLOT_NOT_FOUND`、`ERR_WORD_UNSUPPORTED_CONTENT`、`ERR_WORD_WRITE_FAILED`。
8. **期刊迁徙 F1（24）**：`ERR_MIGRATION_BRANCH`、`ERR_MIGRATION_BRANCH_EXISTS`、`ERR_MIGRATION_BUSY`、`ERR_MIGRATION_COMPILE`、`ERR_MIGRATION_CONFIRMATION_REQUIRED`、`ERR_MIGRATION_CONTENT`、`ERR_MIGRATION_DIRTY`、`ERR_MIGRATION_DRAFT`、`ERR_MIGRATION_FAILED`、`ERR_MIGRATION_GIT`、`ERR_MIGRATION_LATEXMK`、`ERR_MIGRATION_NOT_FOUND`、`ERR_MIGRATION_OUTPUT`、`ERR_MIGRATION_OUTPUT_EXISTS`、`ERR_MIGRATION_PANDOC`、`ERR_MIGRATION_PAPILOT`、`ERR_MIGRATION_READ`、`ERR_MIGRATION_REPORT`、`ERR_MIGRATION_TEMPLATE`、`ERR_MIGRATION_TEX`、`ERR_MIGRATION_TIMEOUT`、`ERR_MIGRATION_TOOL`、`ERR_MIGRATION_UNDEFINED_CITATION`、`ERR_MIGRATION_UNDEFINED_REFERENCE`。
9. **Rebuttal R1–R4（50）**：`ERR_REBUTTAL_CONTENT_TYPE`、`ERR_REBUTTAL_DIFF_ARTIFACT_NOT_FOUND`、`ERR_REBUTTAL_DIFF_BUILD`、`ERR_REBUTTAL_DIFF_BUSY`、`ERR_REBUTTAL_DIFF_COMPILE`、`ERR_REBUTTAL_DIFF_DEPENDENCY`、`ERR_REBUTTAL_DIFF_DIFF`、`ERR_REBUTTAL_DIFF_ENGINE`、`ERR_REBUTTAL_DIFF_EXPAND`、`ERR_REBUTTAL_DIFF_GIT_ROOT`、`ERR_REBUTTAL_DIFF_GIT_STATUS`、`ERR_REBUTTAL_DIFF_LINEAGE`、`ERR_REBUTTAL_DIFF_LOG_NOT_FOUND`、`ERR_REBUTTAL_DIFF_MARKER`、`ERR_REBUTTAL_DIFF_MIGRATION`、`ERR_REBUTTAL_DIFF_NOT_FOUND`、`ERR_REBUTTAL_DIFF_PATH`、`ERR_REBUTTAL_DIFF_PDF`、`ERR_REBUTTAL_DIFF_RECORD`、`ERR_REBUTTAL_DIFF_REF`、`ERR_REBUTTAL_DIFF_REGISTER`、`ERR_REBUTTAL_DIFF_ROUND`、`ERR_REBUTTAL_DIFF_SNAPSHOT`、`ERR_REBUTTAL_DIFF_SYNCTEX`、`ERR_REBUTTAL_DIFF_TIMEOUT`、`ERR_REBUTTAL_DIFF_TOOL`、`ERR_REBUTTAL_DIFF_TOOL_MISSING`、`ERR_REBUTTAL_DUPLICATE_ORDER`、`ERR_REBUTTAL_EXPORT_BLOCKED`、`ERR_REBUTTAL_EXPORT_CORRUPT`、`ERR_REBUTTAL_EXPORT_NOT_FOUND`、`ERR_REBUTTAL_EXPORT_RUN_REQUIRED`、`ERR_REBUTTAL_FILE`、`ERR_REBUTTAL_INVALID`、`ERR_REBUTTAL_ITEM_NOT_FOUND`、`ERR_REBUTTAL_LOC_ANCHOR_NOT_FOUND`、`ERR_REBUTTAL_LOC_BUILD_FAILED`、`ERR_REBUTTAL_LOC_BUSY`、`ERR_REBUTTAL_LOC_CONFLICT`、`ERR_REBUTTAL_LOC_FINGERPRINT`、`ERR_REBUTTAL_LOC_INVALID`、`ERR_REBUTTAL_LOC_RUN_MISMATCH`、`ERR_REBUTTAL_LOC_TIMEOUT`、`ERR_REBUTTAL_LOC_TOOL`、`ERR_REBUTTAL_LOC_TOOL_MISSING`、`ERR_REBUTTAL_NO_CHANGES`、`ERR_REBUTTAL_ROUND_NOT_FOUND`、`ERR_REBUTTAL_STORAGE`、`ERR_REBUTTAL_VERSION_CONFLICT`、`ERR_REBUTTAL_WORKSPACE`。

</details>

### 9.3 v2 新增错误码（共 37 个 `[待 Milestone 2–5 实现]`）

| 错误码 | HTTP 状态 | 触发场景与恢复行为 | 目标里程碑 |
| :--- | :--- | :--- | :--- |
| `ERR_DB_MIGRATION_BUSY` | `409` | 外部 CLI/MCP 持锁或迁移进行中无法取得排他锁；提示关闭其他进程后重试 | M2 |
| `ERR_DB_BACKUP_INVALID` | `422` | 升级前 WAL 一致性备份完整性或表行数校验失败；中止升级并保持 v1 原状 | M2 |
| `ERR_DOC_NOT_FOUND` | `404` | 主稿或章节文件不存在 | M2 |
| `ERR_DOC_SECTION_NOT_FOUND` | `404` | 请求的 `section_id` 不存在 | M2 |
| `ERR_DOC_PATH_INVALID` | `422` | 文档路径逃逸工作区或扩展名非法 | M2 |
| `ERR_DOC_READONLY_COMPAT` | `409` | 工作区仅含 v1 旧稿且处于只读兼容模式时尝试写入或派发改稿；引导显式调用 `/api/document/migrate` | M2 |
| `ERR_DOC_MIGRATION_CONFIRMATION_REQUIRED` | `400` | `POST /api/document/migrate` 缺少 `confirm="MIGRATE_TO_V2"` | M2 |
| `ERR_DOC_ALREADY_MIGRATED` | `409` | `manuscript/` 主稿目录已存在，拒绝重复覆写 | M2 |
| `ERR_DOC_VERSION_CONFLICT` | `409` | `expected_doc_sha256` 与当前磁盘文件不一致，返回 `current_doc_sha256` | M2 |
| `ERR_WORKTREE_GIT_MISSING` | `422` | 缺失 `git` 可执行文件或初始化 Git 失败 | M2 |
| `ERR_WORKTREE_NOT_FOUND` | `404` | `task_id` 对应 Worktree 不存在 | M2 |
| `ERR_WORKTREE_HUNK_NOT_FOUND` | `404` | 请求批注/操作的 `hunk_id` 不存在于该 Worktree 任务 | M2 |
| `ERR_WORKTREE_STALE` | `409` | Worktree 已清理/已终结或 `expected_base_commit`/`expected_head_commit` 过期 | M2 |
| `ERR_WORKTREE_CREATE_FAILED` | `500` | `git worktree add` 失败并已回收临时目录 | M2 |
| `ERR_WORKTREE_PUBLISH_FAILED` | `500` | 持久发布或恢复失败；依 §6.2.2 日志和实际发布阶段恢复。 | M2 |
| `ERR_WORKTREE_COMMIT_NOT_FOUND` | `404` | `undo` 请求的 `commit_sha` 非有效的 PaperFlow Merge 提交 | M2 |
| `ERR_WORKTREE_ALREADY_UNDONE` | `409` | 该 AI Merge 提交已被撤销 | M2 |
| `ERR_WORKTREE_GIT_BUSY` | `409` | 暂态 Git 索引锁（`.git/index.lock`）占用，可安全幂等重试 | M2 |
| `ERR_MERGE_CONFLICT` | `409` | 孤立三方合并/逆向合并发生冲突；主稿、`.git/index` 与 `HEAD` 均 100% 保持原状 | M2 |
| `ERR_AUDIT_ANNOTATION_NOT_FOUND` | `404` | 查询的 `annotation_id`（核验批注）不存在 | M3 |
| `ERR_ANNOTATION_NOT_FOUND` | `404` | 划词批注 `id` 不存在 | M3 |
| `ERR_ANNOTATION_INVALID` | `422` | 划词范围越界、空批注、非法颜色或无可派发批注 | M3 |
| `ERR_METRICS_CONTENT_TYPE` | `415` | `/api/metrics/import` 未使用 `multipart/form-data` | M4 |
| `ERR_METRICS_FILE_TOO_LARGE` | `422` | 导入文件超过 20MB | M4 |
| `ERR_METRICS_PARSE_FAILED` | `422` | `.csv`/`.xlsx`/`.json` 解析失败或非 UTF-8；保留原表不变 | M4 |
| `ERR_METRICS_TABLE_NOT_FOUND` | `404` | `table_id` 不存在 | M4 |
| `ERR_METRICS_VERSION_CONFLICT` | `409` | `PATCH`/`import` 传入的 `expected_manifest_sha256` 过期 | M4 |
| `ERR_METRICS_CELL_INVALID` | `422` | 单元格数值非法（如 `NaN`/`Infinity`）或指定行/列不存在 | M4 |
| `ERR_METRICS_NO_AFFECTED_REFS` | `422` | `/api/metrics/sync-diff` 时指定表无受影响正文引用 | M4 |
| `ERR_TASK_NOT_FOUND` | `404` | `task_id` 不存在 | M2 |
| `ERR_TASK_BUSY` | `409` | 同作用域存在活跃互斥任务（或删除正处于 `bundled` 运行中的批注） | M2 / M3 |
| `ERR_TASK_NOT_ABORTABLE` | `409` | 任务已处于终态（`succeeded`/`failed`/`aborted`） | M2 |
| `ERR_TASK_RUNNER_UNAVAILABLE` | `422` | 所选 Runner 未配置或本机不可用 | M4 |
| `ERR_SSE_TASK_NOT_FOUND` | `404` | 订阅 `/api/tasks/{task_id}/events` 时任务不存在 | M4 |
| `ERR_PAPILOT_NOT_INSTALLED` | `422` | 本机未检测到可用 Papilot 可执行文件/源码 | M5 |
| `ERR_DEMO_WORKSPACE_NOT_EMPTY` | `409` | 目标工作区已含用户文件且未传 `force: true` | M5 |
| `ERR_DEMO_BOOTSTRAP_FAILED` | `500` | 示例工作区初始化 I/O 或数据库建库失败 | M5 |

---

## 10. 双模型交接提示词（历史模板）

> 历史模板，当前治理以 AGENTS.md 为准；角色分工与调用限制见 [AGENTS.md](../../AGENTS.md) §3–4，后续目标与流程见 [07_paperflow_product_roadmap.md](07_paperflow_product_roadmap.md)。

> 项目分工遵循 [重构方案 §5](05_paperflow_v2_redesign.md)。

Gemini 完成已批准里程碑的实现与自测后交给 GPT。GPT 负责独立验收、直接修复范围内的问题、复测并出具终审结论。每次交接在聊天主界面以独立代码块全文给出下一棒提示词。

### Gemini 实施时

```text
你是 Gemini 4 Hydrogen。工作区 D:\vibe-coding\paperflow。先完整读取 docs/specs/05_paperflow_v2_redesign.md，再读 AGENTS.md、docs/specs/v2_api_contract.md 和本次经批准的里程碑。按交付消息中的范围、版本和验收条件完成实现与自测，提供变更清单、diff、真实命令和未验证项。把含本次实际基线及证据的 GPT 验收提示词全文贴在聊天主界面，停在当前里程碑。
```

### GPT 验收时

```text
你是 GPT-6.2 Sol。工作区 D:\vibe-coding\paperflow。先完整读取 docs/specs/05_paperflow_v2_redesign.md，再按 AGENTS.md、docs/specs/v2_api_contract.md 和本次交付版本独立验收。直接修复本阶段可确定的问题并重新验证；涉及未裁决的架构选择时给负责人具体选项。报告实际批准的快照、实测结果和限制。通过后将带下一里程碑范围、DoD 与停步条件的 Gemini 提示词全文贴在主界面。
```

## 11. 稳定性第二批 · Agent 管理与资料预览

此增补适用于 Web 和桌面，沿用 §2 的单工作区回环服务、同源校验、JSON 与错误封套。所有路径以下均省略 `/api`。登录、模型探测、生成分别调用，登录成功或列出模型不表示生成成功。生产端不能在 UI 使用命令行、任意外链跳转、凭据引用或自行解析 CLI 文本。客户端实现见 `web/src/api/client.ts` 和 `types.ts`。

### 11.1 发现、授权与诊断

- `GET /agent/options` 对六类引擎做本机发现。查询参数 `runner` 可限定单项，`refresh=true` 强刷，`capability=text|readonly|tools|image` 仅保留具备相应适配路径的候选。text 含尚未实测的候选，image 不把仅能发送图题者列为具备读图能力。首次加载不请求账号、模型或推理。保留 `agents, selection, default_runner, default_model, runner_models, openai_compat`。新增 `config` 工作区诊断简报和 `runners[]` 各项详情。
- `POST /agent/probe` 接受 `{runner, executable?, model?, openai_compat?, online?, refresh?}`。旧参数 `agent` 可代替 runner。默认 online=true，可能访问官方服务或兼容服务的 /models。仅用户操作后发起。online=false 只查本地程序或服务配置。返回 `{ok:true,...单项详情}`。available=false 也可返回 200。
- `GET /agent/capabilities?runner=codex&online=false&refresh=false` 在临时样例或当前工作区做按需诊断，含 `checks:[{key,status,reason,hint}]` 和 `runners`。不传 runner 时包含所有提供方。状态按项解释，禁止作为强制保存门禁。`editing, worktree, literature, embedding, vector, pdf_text, pdf_render, word, latex, papilot` 分别指文稿读取和权限、Git 工作树列表、全文索引有无记录、本机缓存离线嵌入、向量检索、PDF 取字和渲染、Pandoc 两种转换及 Papilot 启动入口。ready 仅指该项测试。empty、uninitialized、cache_missing、missing、unavailable、readonly、failed、unverified、unknown 均需展示原因。没有执行目标模板编译和 Papilot 真实打开。引擎各项以 runner 名作前缀。
- 状态示例为字段节选，列表与路径不固定。
```json
{"ok":true,"runner":"codex","available":true,"discovered":true,"identity":"verified","mode":"exec","login":"logged_out","authorization":"required","model_status":"listed","model_selection":"default","last_call":null,"capabilities":{"text":"blocked","readonly":"supported","image":"metadata_only","tools":"unknown"}}
```

| 字段 | 语义 |
|---|---|
| runner / label / kind | codex、claude_code、cursor、opencode、antigravity、openai_compat。kind 为 cli 或 api |
| discovered / identity | 发现候选与身份分开。verified、mismatch、invalid_path、missing、launcher_only、failed、timeout，服务为 configured 或 unconfigured。verified 代表产品命令识别，不能作为代码签名证明 |
| source / launcher / executable / version | path、installed、manual 或 launcher，启动入口、最终路径和版本。兼容服务的 executable 是服务地址。身份不符时不可用，严禁根据 detail 或 launcher 改派 |
| mode / configured_path / config_source | exec、app_server、acp、http 或旧 template。手填路径与协议分离。options 的来源为 auto、machine 或 workspace |
| login / account_type / authorization | logged_in、logged_out、unknown、expired。会话类型不含个人标识。session 表示读到官方会话，required 表示待登录，accepted 表示模型接口接受。另有 expired、unauthorized、forbidden、network、timeout、failed、unknown、unsupported、empty |
| models / model_status / default_model / selected_model / model_selection | 官方目录、查询状态、服务默认、配置选择、选择状态。listed、empty、unsupported、failed、timeout、network、unauthorized、expired、forbidden、unknown。选择状态 default、listed、unavailable、unknown。未登录也可能返回目录 |
| capabilities / last_call | text 为 unknown、unverified、blocked 或 confirmed。readonly 为 supported 或 unsupported，表示权限通道。image=metadata_only。tools 为 permission_required、unsupported 或 unknown。last_call 为 null 或 {status,model,at}，at 是 Unix 秒。仅当前进程内同工作区与程序环境的近期结果，成功返回不代表稿件已采纳 |
| cached / online / detail / login_methods / login_hint | 缓存命中、本次是否深入探测、说明、当前支持的工作台授权方式、原生登录提示。单项超时可能只返回基础字段 |

并发池最多 4 个工作线程。相同查询合并，在线缓存 10 秒，本地 30 秒，按工作区、配置、环境、程序文件及 Codex 配置和授权文件修改时间区分。只检查文件元数据，不读取授权文件内容。强刷不打断同一在途请求。保存、重建、授权事件与实际调用结束触发失效。CLI 版本和帮助限时，签名检查另有上限。聚合接口等待本机最多约 10 秒、深查约 16 秒，资料和编辑独立加载。

### 11.2 登录生命周期

仅当 `login_methods` 包含相应方法、用户主动选择并确认，才调用 `POST /agent/login`。请求 `{"runner":"codex","method":"browser","confirmed":true,"timeout_seconds":300}`。也可用 device。时限 30–900 秒。返回 202 与 `{ok:true,runner,attempt,state}`，同一服务的重复启动返回进行中的 attempt。轮询 `GET /agent/login/{attempt}`，取消用 `POST /agent/login/{attempt}/cancel`，取消后继续查到终态。服务关闭时取消并回收。

`starting → waiting → completed | failed | cancelled | timeout`。已有会话可从 starting 直接 completed，返回 `reused:true`。完成返回 `account`（账号状态及模型结果），失败可能有 `reason`。只允许已通过签名和命令检查的 Codex 原生程序。通过官方 stdio 初始化、account/read(refreshToken=false)、account/login/start、account/login/completed、account/updated、account/login/cancel 和 model/list 实现。用系统默认浏览器打开校验过来源、路径及本机回调的授权 URL，URL 不交给渲染器跳转。设备方式仅在等待期间提供官方临时 `user_code, verification_url` 供用户核对输入。不得留存、记录、截图、索要密码或验证码。完成后强刷 probe 和 options。其他引擎按 login_hint 在官方客户端处理，禁止自动开启不确定的登录。未确认时 ERR_AGENT_CONFIRM，未知尝试 ERR_AGENT_LOGIN_NOT_FOUND，已关闭 ERR_AGENT_LOGIN_CLOSED。

### 11.3 配置与恢复

`PUT /agent/options` 例 `{"runner":"codex","scope":"workspace","executable":"codex","mode":"exec","model":null}`。返回原有 selection 与默认项，再读 options 确认实际路径。缺字段保留，null 或空串清除手动路径或模型覆盖。路径可为命令名或绝对路径。按候选名、PATH 目录顺序及常用安装目录查找，显式路径失败不改用其他程序。手填路径保存为经验证的绝对路径，清除后恢复发现。Codex 默认 exec，可显式选择 app_server。旧 agent 调用保留协议选择。OpenCode、Antigravity 使用 acp，Claude Code 和 Cursor 使用 exec。协议适配器要求原生程序。旧自定义 command 模板继续兼容，无法证明只读权限时拒绝外部核验。兼容服务仍用 openai_compat，密钥复用仅允许原规范化地址和原工作区的 "***"。不得提交 credential_ref。

`scope=machine` 保存本机内置 CLI 默认值至 `%LOCALAPPDATA%\PaperFlow\.paperflow\runtime.yaml`。工作区 `.paperflow/runtime.yaml` 同引擎整组优先，其他引擎独立继承。机器层不接收工作区密钥。工作区 `{"runner":"codex","inherit":true}` 撤销本引擎覆盖。runtime 新增 runner_paths、runner_modes、workspace_runners，旧 cursor_executable、protocol、command、runner_models 兼容。可提交 revision 核对读取版本。错误 ERR_AGENT_CREDENTIAL、ERR_AGENT_CREDENTIAL_MISMATCH、ERR_AGENT_CONFIG_INVALID、ERR_AGENT_MODEL、ERR_TASK_RUNNER_UNAVAILABLE。

`POST /agent/config` 请求 `{"action":"validate","scope":"workspace"}`，返回 `{ok,exists,revision,issues,hint}`。scope 也可 machine。issues 包含 yaml、missing_field、invalid_field、unknown_field、legacy、legacy_secret、credential、model、invalid_config、io 或 runner:路径状态。backup 与 reset 均须返回最新 revision 和 confirmed=true。reset 先做当前 Windows 用户 DPAPI 整文件加密备份并解密比对，原子写入默认配置。返回 backup 文件名，原本不存在时为 null。备份不是 YAML，不自动回灌可能已损坏的旧配置。故障时保留原文件，在原 Windows 用户下处理加密备份并重新验证。ERR_AGENT_CONFIG_CONFLICT 为 409，ERR_AGENT_BACKUP 为 422。未确认禁止覆盖。

### 11.4 资料范围

`POST /tasks/preview` 接受与创建相同的请求，仅读取工作区，可能进行本地程序发现，不创建任务或调用模型。示意请求如下，行 ID、列键均须取自当前表详情。
```json
{"skill":"polish","instruction":"修订指定段落","runner":"openai_compat","scope":{"section_id":"sec-method","figure_keys":["fig:arch"],"materials":{"rows":{"bench":["实际第21行ID"]},"columns":{"bench":["f1"]},"excluded_refs":["other"],"excluded_figures":["fig:arch"],"excluded_tables":[],"include_context":false,"include_reviews":false}},"ref_keys":["other"],"metric_table_ids":["bench"]}
```

响应含 runner、receiver、model、mode、boundary、doc_sha256、target_files、target_section、selection、outline、prior_sections、tail_limit、terms_limit、scope、policy、selected、automatic、recommendations、references、tables、figures、omitted、prompt 和 preview_sha256。prompt 是本次实际传递的文本。selected 是排除后的请求集合，附加成功与否看实际清单和 omitted。题录仅含键、标题、年份、页数。实验表返回 id、name、total、columns、rows 和 truncated，未选行时每张至多前 20 行，明确的非空行列集合按原数据顺序取全，错误键拒绝。图片只有 metadata_only，不传图像。建议取自文本引用，不自行加回附件。include_context 控制大纲、前文每节末 120 词、末 300 词及术语等辅助文本。原始正文或指令中出现的内容不会因排除对应附件而自动删去。审稿回复有明确目标时限于目标，未指定时按指令中的审稿人和序号匹配，include_reviews 可显式扩大范围。

用户确认后 `POST /tasks` 在原请求同级加入 preview_sha256。重试用原任务 skill、scope、ref_keys、metric_table_ids 及本次 runner/model/instruction 重新预览，再 `POST /tasks/{id}/retry` 提交覆盖项和新摘要。跨引擎不带旧模型。409 ERR_TASK_PREVIEW_CHANGED 表示重新预览，禁止丢掉摘要再次提交。兼容旧调用，未提交摘要时没有预览版本保护。资料随 scope_json 保留。http_body 覆盖兼容服务的 messages[0].content，cli_input 只覆盖 PaperFlow 交给本机 CLI 的输入。绑定预览或带过滤条件时不注入 PaperFlow 全库查询工具。外部 CLI 自身配置、工作树访问和后续网络行为不在出站文本验证范围内。预览内容只在当前会话显示，不写入日志、本地存储或诊断包。

### 11.5 第二批外发确认与兼容范围

工作台保存配置时，先使已有预览失效，再串行写入并刷新工作台 options。只有最新请求完成才能提示成功。刷新失败时点击「刷新发现」恢复。文稿编辑与保存独立运行。任务列表缺失原任务时，先按 ID 读取原任务再预览，不得绕过预览提交重试。

| POST 路径 | 触发条件 | 服务器构造的输入与提交后动作 |
|---|---|---|
| /annotations/dispatch | 选定批注或颜色组 | 当前开放批注、定位、文件和指令。入队时绑定批注 |
| /metrics/sync-diff | 有受影响的数值引用 | 表版本、受影响位置与权威值、表附件。同步指令中的必要值独立于可选附件 |
| /worktrees/{task_id}/comment | action=revise_now | 原候选、位置和用户评论。批注与跟进任务同事务写入 |
| /word/proposals/{id}/comment | action=revise_now | 待处理提案、定位原文和用户评论。批注与任务同事务写入 |

以上四个入口沿用各自的 POST 和原成功状态码。第一步在原请求同级附加 preview_only=true，响应直接为 §11.4 的预览对象，不写批注、不入队、不调用模型。可带 runner、model、materials（同 scope.materials）。第二步移除 preview_only，附加该响应的 preview_sha256 和相同覆盖项。后端从源数据重新构造任务，使用与主任务相同的 _outbound 复算。缺少摘要或摘要不符返回 409 ERR_TASK_PREVIEW_CHANGED，前端刷新预览后等待再次确认。无效源对象仍返回对应领域错误。两处评论的 save_only 只写本地，原请求无需摘要，不接受 preview_only=true。旧客户端调用这四个 AI 操作需增加预览步骤。

旧稿 /slots/{slot_id}/expand 使用 dry_run、preview_only、preview_sha256。dry_run 控制是否发布，不禁止推理。预览响应为 runner、receiver、model、prompt、boundary、doc_sha256、dry_run、preview_sha256。确认前和启动任务时分别核对摘要。旧稿围栏、白名单和发布审批保持原有约束。/audit/run 由 AuditManager 在本地执行确定性核验，外部核验技能经 /tasks 进入预览。

带 Sec-Fetch-Mode 的浏览器请求在创建、重试和旧稿生成时必须附摘要。旧的非浏览器客户端仍可按 §11.4 省略这三处摘要，省略即无版本保护。该请求头用于兼容性判定，不构成身份认证。不得把预览或实际接收程序解释为第三方后续网络行为保证。请求模型见 schemas/dispatch_preview.schema.json，主任务材料结构见 schemas/agent_task.schema.json。

旧命令模板按原有 argv 执行。仅将唯一且可识别的字面量 --model、-m 或其等号形式作为模板声明的模型。Python 的首个 -m 模块调用不视为模型。模板未声明可识别模型时不推断具体模型。与模板不一致的覆盖在预览时拒绝，已确认请求发生模型漂移则返回 409。调用记录使用实际模板参数，不承诺外部程序内部最终选择。

## 12. 稳定性第三批 · 全文、选区与任务历史

- POST /api/tasks/preview 返回 full_doc_strategy（scoped、single_pass 或 segmented）。分段时 segments 按 segment_index 从 0 开始，total_segments 为总段数，start_line、end_line 为文件内从 1 开始的闭区间。segment_sha256 对应原稿片段，segment_digests 按序对应实际请求提示词。prompt 以两个换行连接各次完整提示词。确认后只使用已核对的请求，单段可重试一次，失败不发布部分结果。缺章、空候选及明显截断记为 ERR_AGENT_OUTPUT_INVALID。大段删改提示见任务与候选文档的 warnings。
- 选区以文件和 LF 文本字符区间 [start,end) 为准。保存后核对 doc_sha256、selected_text，持久化 file_sha256 与两侧各至多 120 字符。新任务的 selection.occurrence_count 由服务端记录同文件原文非重叠出现次数，次数减少时暂停重选。旧记录兼容缺省值。长短选区均检查可用上下文，不能仅凭剩余一处匹配跨段重试。选区请求只附目标片段和明确选择的资料，包括下述显式授权的只读参考。版本变化时返回 reanchored、relocation_status 与 relocation 的新旧范围。无法判明原文返回 409 ERR_SELECTION_RELOCATE_REQUIRED。重新选区须重新预览，POST /api/tasks/{task_id}/retry 传 file_path、selection 与新 preview_sha256，新任务通过 parent_task_id 保留关系。资料、模型或版本漂移返回 409 ERR_TASK_PREVIEW_CHANGED。
- GET /api/tasks 支持 runner、status、q 组合筛选，limit 默认 50，上限 200。按 created_at、task_id 降序排列。续页传 next_cursor 内的 before_created_at 与 before_task_id，旧客户端可用 offset。total 反映查询时总量，has_more 指示续页。instance_id、active_instances 为当前服务和同工作区在线服务。新建有效 manuscript 工作区首次启动时初始化本地状态。心跳延迟不能单独证明进程已退出。恢复以任务状态和尝试令牌原子认领，终态不能重新完成。
- GET /api/tasks/{task_id} 返回任务、脱敏 logs、result_preview、parent_task、child_tasks 和 diff_available。预览最长 8000 字符。工作区已清理时仅展示保留的结果，不保证仍能打开候选。历史旧记录没有预览时不补造结果。

旧选区任务缺少原文或文稿版本时，工作台在预览前要求重新划选。手动重选必须携带 file_path、selection.start、end、selected_text 与当前 doc_sha256。重试接口拒绝仅用旧偏移确认，保留原任务。历史错误的 message、hint 与嵌套 details 在读取时脱敏，父子任务同样适用。全文检查按文稿解析器识别的章节逐项计数，混排文稿同时核对显式锚点与无锚点标题。

全文与分段覆盖核对按章节边界逐一比较正文，包括同名标题的出现次序。原有正文被清空且没有明确删除该章的指令时，保留锚点、标题或空注释也会返回 ERR_AGENT_OUTPUT_INVALID。原本为空的章节允许保持为空。明确删除时保留删改提醒。

## 13. 稳定性第四批 · 文献检索、实验数据与图片多模态

- `POST /api/search`：纯 `manuscript/` 工作区支持省略 `slot_id`，通过 `scope`（`workspace` / `selected` / `section`）与可选 `section_id`、`allowed_refs` 检索全部已导入文献、指定文献或当前章节引用文献。纯旧稿工作区（无 `manuscript/` 仅 `prewrite/outline.yaml` / `draft_md/`）仍严格要求 `slot_id` 与槽位白名单授权；混用 `slot_id` 与非 `slot` 范围返回 `422 ERR_SEARCH_SCOPE_CONFLICT`。响应新增 `scope`、`section_id`、`section_cited_refs`、`missing_pdf_refs`、`unindexed_pdf_refs`、`stale_pdf_refs`、`index_state`、`status_reason`、`total_hits`，命中片段补充 `title`、`authors`、`year`、`venue`、`char_start`、`char_end`、`pdf_path`、`pdf_available`、`pdf_status`、`match_reason`、`cited_in_section`。`GET /api/search/status` 的 `index` 增加 `references_with_pdf`、`missing_pdf_refs`、`unindexed_pdf_refs`、`stale_pdf_refs`、`status_reason`。
- 实验数据就绪度与覆盖率：`GET/POST/PATCH /api/metrics/...` 返回 `readiness`（及摘要列就绪度字段），区分 `missing_unit`、`dimensionless`（明确无量纲）、`percentage`、`decimal`、`physical_unit`、`invalid_value` 与 `missing_stat_method`，严禁将缺单位自动按无量纲处理或未换算直接等同 `0.92`、`92` 与 `92%`。`GET /api/audit/annotations` 返回 `metric_coverage`（分离覆盖率 `coverage_ratio` 与已对比通过率 `pass_rate`，并列出 `skipped_items` 与跳过原因），`metrics` 导入与更新自动作废旧实验核验并触发后台防抖重算。
- 图片能力与任务输入依据：`GET /api/agent/options` 与 `POST /api/agent/probe` 按引擎、运行模式与模型能力评估 `capabilities.image`（`supported_input`、`supported_readonly_tool`、`metadata_only`、`unknown`、`unavailable`）与 `image_capability`。`openai_compat` 在选中 PNG/JPEG/WEBP 时发送多模态 `image_url` 内容块；`codex` 支持 `--image` / `localImage`；`opencode` / `antigravity` 在 ACP 模式下可按任务作用域授予 `read_figure_image` 受控只读工具（限定当前工作区、`fig_keys`、有效期与类型/大小上限）。`preview_sha256` 纳入附图内容哈希、接收方、模型与传图方式；`AgentTask` 持久化 `image_provenance`，严格区分选中图片、授权范围、已传像素、工具实际读取与纯图题文字降级，且不在日志、历史与诊断中留存 base64 图片或密钥。

## 14. 稳定性第五批 · 导出版本一致性、Word 图片完整性与审稿回复目标绑定

- **即时导出与版本锁定（编号 15）**：
  - `POST /api/word/export` 新增可选请求字段 `expected_doc_sha256`（64 位小写 hex）、`force`（布尔，默认 `false`）与 `allow_missing_figures`（布尔，默认 `false`）。导出引擎在 `workspace_publish_lock` 下冻结主稿内容并计算 `doc_sha256`；若与 `expected_doc_sha256` 不一致则返回 `409 ERR_DOC_VERSION_CONFLICT`（`details.expected_doc_sha256`、`details.actual_doc_sha256`），严禁静默导出旧稿。响应与 `WordExportBaseline` 均返回 `doc_sha256` 与 `export_status`（`complete` \| `partial_with_placeholders`）。
  - `POST /api/migrations` 新增可选请求字段 `expected_doc_sha256`；派发后台迁徙任务前在 `workspace_publish_lock` 下同步冻结待迁徙主稿快照 `source_snapshot` 与 `source_doc_sha256`，不匹配直接返回 `409 ERR_DOC_VERSION_CONFLICT`。响应返回 `source_doc_sha256`，`MigrationReport` 持久化 `source_doc_sha256`。
- **Word 导出图片完整性与图库重新关联（编号 16）**：
  - 导出前对正文中的 `[Fig:fig:<slug>]` 与 Markdown 本地图片路径校验工作区边界、文件存在性、可读性及图像头/元数据/SVG/PDF 栅格化可用性；Pandoc 转换后解包检查 `word/document.xml` 中 `<a:blip>` / `<v:imagedata>`、`word/_rels/document.xml.rels` 与 `word/media/*` 的 SHA-256 及引用出现次数（兼容同一图片重复引用及多张不同图片）。
  - 默认（`allow_missing_figures=false`）若发生缺图、未注册、损坏或 OOXML 丢图，拒绝导出并返回 `422 ERR_WORD_MISSING_FIGURES`，`details.missing_figures` 列出 `{ fig_key, figure_name, file_path, display_number, reason, message, locations, has_record, placeholder_inserted }`。
  - 若作者显式传 `allow_missing_figures=true`，则在 DOCX 正文写入可见 `[缺图占位符 | MISSING FIGURE PLACEHOLDER]` 块，`WordExportBaseline` 与响应记录 `has_missing_figures=true`、`export_status="partial_with_placeholders"`、`missing_figures` 与 `embedded_figures`，严禁伪报完整成功。
  - 新增 `POST /api/figures/{key:path}/relink`（`multipart/form-data`，字段 `file`）：在不改动 `fig_key`、`caption`、`gallery_order`、`display_number` 与正文引用的前提下替换缺失/损坏图片的磁盘文件并原子更新尺寸与元数据。
- **审稿回复目标绑定与持久化（编号 20）**：
  - `AgentTaskScope` 新增 `rebuttal_round_id`、`rebuttal_mode`（`"item" | "standalone"`）与 `rebuttal_expected_version`（`>=1`）。
  - `POST /api/tasks/preview` 与浏览器/已确认 `POST /api/tasks` 派发 `rebuttal-draft` 时必须绑定 `rebuttal_item_id`（对应有效轮次与条目）或显式指定 `rebuttal_mode="standalone"`；缺少目标返回 `422 ERR_REBUTTAL_TARGET_REQUIRED`。独立草稿不得同时指定写回条目。先持久化完整草稿，再在同一事务内按版本更新条目、历史和关联状态。预览响应返回 `rebuttal_target` 并纳入 `preview_sha256` 摘要校验，切换轮次、条目、模式、模型、接收方或资料均使旧摘要失效（`409 ERR_TASK_PREVIEW_CHANGED`）。
  - 无论写回条目、独立草稿或发生生成期版本冲突/删改，完整回复均持久化至 `rebuttal/drafts/<task_id>.md` 与 SQLite `ai_rebuttal_drafts`（`status="linked" | "unlinked" | "conflict_preserved"`），`GET /api/tasks/{task_id}` 返回完整未截断的 `full_reply` 与 `rebuttal_draft`；版本冲突时不覆盖作者新版本（`ERR_REBUTTAL_VERSION_CONFLICT`）而以 `conflict_preserved` 保留 AI 草稿。
  - 新增 `GET /api/rebuttal/drafts` 与 `POST /api/rebuttal/drafts/{draft_id}/assign`（请求体 `{ item_id, expected_version, mode: "replace" | "append" }`），支持将独立草稿或冲突保留草稿按乐观锁关联写回指定审稿条目。

## 15. 稳定性第六批 · 首次新建/导入、离线示例证据与构建身份

- **新建空白论文与导入 Markdown（编号 22）**：
  - `POST /api/workspace/new-paper`（JSON `{ "title"?: string }`）在空工作区初始化数据库并创建 `manuscript/paper.md`，不覆盖任何已有文件；若已有 `manuscript/*.md` 返回 `409 ERR_PAPER_ALREADY_EXISTS`，已有旧版 `draft_md/draft.md` 返回 `409 ERR_WORKSPACE_LEGACY_PRESENT`，非法路径返回 `422 ERR_DOC_PATH_INVALID`，写入失败返回 `500 ERR_WORKSPACE_WRITE_FAILED`。响应返回 `file_path`、`files`、`doc_sha256`、`source_mode` 与初始 `content`。
  - `POST /api/workspace/import-markdown`（JSON `{ "filename": string, "content": string }`）将单个 UTF-8 Markdown 导入 `manuscript/<filename>`，保留原始 CRLF/LF 字节；仅允许合法 `.md` 文件名（拒绝路径分隔符、系统保留名与目录跳转），同名已存在返回 `409 ERR_DOC_ALREADY_EXISTS`，空内容返回 `422 ERR_IMPORT_EMPTY`，非法内容返回 `422 ERR_IMPORT_INVALID`。服务端不移动或删除调用方原始文件。
- **离线示例只读修改对照与真实来源（编号 21、24）**：
  - 离线示例的核验批注由真实索引页与导入后的实验表行重新计算（`fact_fingerprint`、`matched_pdf_excerpt`、数值/单位/统计口径与行绑定均来自数据库），不得手填 `verified`、相似度或方法名冒充 `row_id`；示例 CSV 需通过 `column_metadata` 声明列单位与统计口径。
  - 新增 `GET /api/demo/readonly-diff`：仅示例工作区可用，返回 `readonly=true`、`mode="demo_readonly_example"`、`unavailable_reason`、`explanation` 与 `sections[]`（`section_id`/`title`/`file_path`/`summary`/`before`/`after`/`removed[]`/`added[]`）。该内容不写入 `worktree_tasks` 或 `agent_tasks`，不提供 Accept/Reject/Undo；缺少 Git 时示例仍可查看只读差异。
- **构建身份（编号 28）**：
  - `GET /api/health` 新增可选字段 `build_id`、`git_commit`、`git_branch`、`product_snapshot_sha256`、`product_file_count`、`built_at_utc`、`identity_source`（`bundled` / `environment` / `development`），与桌面“设置 → 关于”一致；开发运行时缺省不伪造构建提交或快照指纹。

### v0.2.0 开发增量（模型目录与写作派发）

- GET `/api/agent/model-catalog?refresh=true` 手动刷新，省略 refresh 使用最长 120 秒缓存。每项含 runner、label、status 和 models。每个型号返回 id、label、efforts、variants。发现并发上限 3，单项失败、超时、未配置和未安装分别展示。目录不代表登录或推理成功。兼容 API 仅列显式配置型号。
- `scope.materials.context_sources` 在选区下仅当 include_context 为真才生效，缺省或空数组均不附自动选区参考。outline、neighbors、terms、section、document 合计最多 4000 字符，重定位邻文不构成授权。章节和全文起草仍按原策略。修改边界仍由 selection 独立约束。
- `scope.effort` 缺省或 null 不覆盖，字符串 none 表示显式请求。拒绝无法验证的档位。retry 顶层 effort 缺省时同模型继承，跨型号或引擎清空。任务 model 记录请求，confirmed_model 可空，仅记录协议回报。旧记录可读。
- `scope.deny_extra_reads` 默认 false，true 时拒绝提交给工作台的额外读取申请，不改变系统沙箱。`receiver_revision` 用于识别接收配置变化。普通任务允许复用会话内的确认意向，仍须为每次请求计算新 preview_sha256，提交时由后端复算。409 后须重新预览确认。

### v0.3.0 写作偏好与选区

- HTTP 操作、任务与预览请求体保持兼容。选区高亮只在编辑器中显示，不进入 Markdown。编辑令目标失效时禁止按旧范围提交。
- 桌面桥仅在已绑定工作区的主帧读取或保存本机写作偏好。只接受章节参考开关 auto 与可选固定项 pinned（runner、model、effort），总计最多 4096 字节。磁盘路径由主进程确定，不接收前端指定路径。浏览器版按来源和论文隔离。偏好不覆盖发送授权。
