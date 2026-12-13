# 第二批稳定性改进 · GPT 核心实施与自测

2026-12-12 至 12-13，Windows，上海时间。范围为 06–11、23、26、27。状态为 **GPT 已自测，待 Gemini 实施界面和交互，尚未独立验收**。未部署、未提交、未推送、未制作安装包。仅使用临时论文、虚构内容、官方只读查询与回环服务。

## 基线与验收边界

- 负责人仅对第一批修后额外复核作一次性豁免。第一批原始记录保留，未新增 APPROVE，后续独立验收制度不变。
- 最初 `feat/v2-m5` 为 9922d0d6cb0fd9d6facd04d2e6f43b2df1b5f408，父提交 29b7d31df50ac5e119d17c3a5071ce5f93c63174。第一批未提交 diff 为 f5a1b3212fdd77cd08406a1e582c74da32e82c8bae8685818134b4d1004c617b。交接清单 Batch1-Review.sha256 自身 7A3D44A4F6A270ECD1248004BEEEF93D15CF9BC1EE58AE65E66F6DC5AA23D435，开工时 91 项全部相符。
- 负责人更新开发 HEAD 至 `aa2bc9fded7ef75c2cc49e5dcbfbce77e6bf162b`，父提交为 9922d0d6。前批 61 个变化文件已纳入 HEAD，清单复查通过。此时仅第二批复现脚本未跟踪。后续工作全部相对此 HEAD。未覆盖第一批清单和证据。
- GPT 最终 `git diff --binary HEAD` 的 SHA-256 为 `b6071dd6e78ea751eaacb0bc89022184a36259c33f90138dc9622b121f85eda1`。全部修改和新增文件的工作区原始字节哈希在 [GPT.sha256](稳定性改进-第2批-证据/GPT.sha256)，排除清单自身。未跟踪文件不在 git diff 中，必须再验清单。交接后另建 Gemini 快照，不改本清单。
- 必读 [AGENTS.md](../../AGENTS.md)、[v2 方案](../specs/05_paperflow_v2_redesign.md)、[M4/M5](../specs/M4-收口优化与M5前置计划.md)、[稳定性计划](../specs/06_paperflow_stability_plan.md)、[API §11](../specs/v2_api_contract.md)、[原型](../specs/ui_prototype_v2.html)、[第一批记录](稳定性改进-第1批.md)、[文献契约](../specs/01_refs_and_mcp.md)、schemas/agent_runtime.schema.json、schemas/agent_task.schema.json。原审计位于本机 01a26872-9de5-7651-affd-59a63b5317f8 目录。

## 逐项复现与证据

下列证据文件相对 [稳定性改进-第2批-证据](稳定性改进-第2批-证据/)。修前用 before.py，原始结果见 [before.log](稳定性改进-第2批-证据/before.log)。修后深查与诊断见 [live-final.log](稳定性改进-第2批-证据/live-final.log)。受控回归见 [test_stability_two.py](../../tests/test_stability_two.py)、[专项结果](稳定性改进-第2批-证据/batch2-final.log)。记录模型数量只描述本机本次响应。

| 编号 | 修前观察 | 修改与实测 | 边界 |
|---|---|---|---|
| 06 P1 | 两次普通探测都只有版本、可用、0 模型 | agent_status.py 调官方 account/read 与分页 model/list。正常 Codex 0.177.3 的 ChatGPT 会话为 logged_in、9 项，真实空 CODEX_HOME 为 logged_out、12 项、text blocked。test_rpc_status 覆盖超时、拒绝、过期、网络和未知异常 | 目录不保证推理权限。last_call 仅进程内记录 |
| 07 P1 | 登录路由缺失，原设置无状态回查 | agent_login.py 管理启动、重复点击、等待、重查、取消、超时、退出和 URL 校验。test_login_process_lifecycle 用 Windows 真实子进程和模拟协议跑 7 种路径，test_auth_destination 拒绝错误来源。复用时不发 login/start | 未在真实账号上发起登录、注销或切换，真实浏览器回调和设备确认待用户操作 |
| 08 P1 | 命令名 422、清空后旧路径仍在 | agent_settings.py 区分缺省和清除，按引擎保存，机器层限内置 CLI。test_switch_pin_clear_and_inherit 验证中文空格路径、重读、继承、两个版本切换。live-final.log 见三次真实 PUT | 机器配置在隔离目录验证，不更改用户默认配置 |
| 09 P1 | 正确 EXE 生成带路径 protocol，命中旧只读拒绝分支 | 命令名、绝对路径、清除三次均为 exec，签名及 read-only 参数通过。自定义模板无只读资格，旧恶意程序用例确认未启动，前后比较受保护稿件、提纲和清单。App Server 与 ACP 不默认授予核验资格 | 实际付费 CLI 核验未运行。未确认通道时仅保留确定性核验并提示，模板拒绝 |
| 10 P1 | 两个设置项是 CMD，协议却选择不同 EXE | agent_programs.py 解析启动器与原生路径，执行前再查身份。OpenCode v2.5.1 返回 69 个 ACP 模型，Antigravity 1.5.27 返回 1 个，Claude 缺失，Grok Build 1.0.106 与 Cursor 身份冲突。受控程序通过两份独立输出文件证实收到提示词的路径，替换或删除后拒绝 | ACP 模型不代表提供方登录。没有让这些真实产品接收任务 |
| 11 P1 | 不完整 command 数组使 options、probe、保存均 422 | 损坏配置允许安全发现与诊断，普通保存仍拒绝。test_invalid_repair_dpapi 验证确认与版本检查、DPAPI 可解密比对、替换失败保持原字节、成功重建和陈旧请求拒绝 | 加密备份依赖原 Windows 用户，不能跨机器直接导入 |
| 23 P1 | 代码取前 20 条题录、10 张表、前 20 行，审稿入口自动选 8 篇和 6 表 | drafting.py 和 agents/tasks.py 共用构建。test_preview_loopback_exclusion_retry_and_drift 导入 23 行表，只取第 21 行 f1=121，过滤其他列、文献、表和图片，正文或指令改变返回 409，首次与重试两次回环正文逐字相同。test_no_unrestricted_workspace_tools_for_scoped_requests 验证过滤后无全库工具挂载 | CLI 边界是交给进程的输入。原稿、用户指令中已有内容不自动编辑。旧客户端不带摘要时无预览版本保证，须由 Gemini 接线 |
| 26 P2 | 连续两次 options 为 2.296 和 0.897 秒，资料等待全组 Promise | agent_status.py 限并发、合并和失效。最终冷查 4.701 秒、命中 0.287 秒、强刷 1.734 秒。6.207 秒慢进程期间 refs、figures、document 用时 17、11、15 毫秒，均 200。test_bounded_cache_timeout 测合并、环境变化和单项超时 | 单次观测。新增签名和命令核对使冷查更慢，已脱离编辑与资料等待路径 |
| 27 P2 | 仅综合 doctor，无能力查询入口 | agent_capabilities.py 和 doctor.py 增加分项。实测编辑、PDF 提取与渲染、本地模型、Word 和 LaTeX 转换成功，临时论文 Git 未初始化、文献为空、向量不可用、Papilot 入口缺失。test_optional_missing_preserves_editor_and_no_auto_login 验证缺依赖与损坏配置同时存在仍可保存 | Pandoc 临时转换不覆盖期刊编译，未确认 Papilot 能打开目标论文 |

## 实施文件与接口交接

- `src/paperflow/core/` 新增 agent_programs.py、agent_settings.py、agent_status.py、agent_login.py、agent_capabilities.py。agent_runner.py 与 agent_protocol.py 共用程序解析、运行环境、权限与进程回收。沿用 credentials.py 的 Windows 凭据库绑定和原子替换。models.py、两个 agent Schema 与任务 scope_json 同步，无新数据库表。
- `src/paperflow/api/` 的 agent.py、app.py、errors.py、tasks.py 负责请求、生命周期、错误及预览。旧客户端保留 options、probe、select 和任务请求。Web 的 App.tsx 移除审稿默认附件，hooks/useMaterialsAndJobs.ts 拆开加载，api/types.ts 和 api/client.ts 提供真实封装。桌面壳和导航策略未改。
- tests/test_m4_runners_tasks.py 仅补受控程序的帮助输出，使真实探测可以核对协议参数，保留原断言。第二批新增 20 个测试（含参数化）。未添加云 SDK，未实施第三批全文覆盖、第四批图片传输等功能。
- Gemini 使用 [API §11](../specs/v2_api_contract.md) 的参数、状态和示例。在 SettingsModal 及管理中心接入 agentOptions、probeAgent、selectAgent、agentConfig、startAgentLogin、agentLogin、cancelAgentLogin、agentCapabilities。LeftSidebar 展示分项，RightInspector、AiAssistantTab、AiComposer、App、useTaskStream 及重试入口预览真实输入。支持显式排除与选择行列，确认后携摘要。出现 409 重新核对。切换引擎、模型、任务、配置或论文时废弃旧预览和旧异步结果。签名、授权来源、凭据与发送判断均留在后端。
- 官方核对 [Codex App Server](https://developers.openai.com/codex/app-server/)、[CLI](https://developers.openai.com/codex/cli/reference/)、[Claude Code](https://code.claude.com/docs/en/cli-reference)、[OpenCode](https://opencode.ai/docs/cli/)、[Antigravity](https://antigravity.google/docs/cli)、[Grok](https://docs.grok.com/build/whats-new)。对照正常用户环境 Codex 的 app-server generate-json-schema、exec --help 和 Authenticode 签名。沙箱 PATH 曾命中 0.177.1，结果使用正常环境 0.177.3。Claude 仅接 auth status，工作台内浏览器与设备方式限于经过验证的 Codex。其他产品使用原生登录引导，不复刻供应商登录页。

## 运行与原始记录

以仓库根目录为起点，按 [check.ps1](稳定性改进-第2批-证据/check.ps1) 的 apps、browser、python 分组执行。复核请将证据复制到新目录后运行，避免覆盖历史。live.py 只查账号和目录，正常用户已有会话是正对照，临时空目录是负对照。before.py 仅供前批快照使用。全仓 pytest 独立运行，期间没有其他测试、浏览器或改写任务。运行记录见 [runs.jsonl](稳定性改进-第2批-证据/runs.jsonl)。

| 工作目录与命令 | 退出码 | 墙钟秒 | 结果与日志 |
|---|---:|---:|---|
| 根 uv run ruff check src tests | 0 | 0.158 | 通过，ruff.log |
| 根 uv run mypy src | 0 | 1.170 | 77 文件，mypy.log |
| 根 uv run pytest -q | 0 | 1243.429 | 475 通过，0 跳过，pytest 自计 1241.30 秒，Starlette TestClient 和 httpx 原始文本上传各一条弃用警告，pytest.log |
| web npm.cmd run typecheck | 0 | 5.866 | 通过，web-typecheck.log |
| web npm.cmd run test | 0 | 8.764 | 8 文件 50 通过，0 跳过，web-test.log |
| web npm.cmd run build | 0 | 11.828 | Vite 大于 500 kB 的分块提示，web-build.log |
| desktop npm.cmd run typecheck | 0 | 1.465 | 通过，desktop-typecheck.log |
| desktop npm.cmd run test | 0 | 11.071 | 3 通过，0 跳过，desktop-test.log |
| desktop .\node_modules\.bin\tsc.cmd | 0 | 0.882 | 标准输出为空，desktop-tsc.log |
| 根 node browser.cjs（证据目录） | 0 | 20.436 | 生产构建、桌面 Backend、无头 Chrome、回环任务与 Grok 重试阻止，browser.log |

初次相关回归 related.log 中 7 个旧原生权限用例因 _argv 调用签名兼容问题失败，53 通过。恢复默认单参数路径后 protocol-recheck.log 原 15 项全过，全仓再次通过。专项先 18 项（core-test.log），补诊断和工具边界后 20 项（batch2-final.log，31.26 秒）。初版 live.log 的 Word 检查未指定二进制输出，已指定标准输出并检查 DOCX 文件头，见 live-final.log。首次 browser-initial.log 因脚本把 CRLF 写成字面转义串退出 1，耗时 15.381 秒。修正检查后两个尺寸键盘编辑成功，磁盘为 CRLF，CSP、console.error、pageerror 均 0，见 delayed-1440.png、delayed-760.png、review-retry.png。未做新管理界面、真实账号推理或本批 Electron 交互验收。

## 停止条件

本窗口停止写入后交本批 Gemini。实际用户点击、浏览器同意和设备验证只能由用户完成。真实账号推理另需负责人授权。Gemini 完成后交未参与实施的 GPT 独立验收。若有修复，复测后再交新的干净会话复核同一快照。未获独立 APPROVE 不推进第三批。

---

# 第二批稳定性改进 · Gemini 界面实施与联验记录

2026-12-13，上海时间。本节由第二批 Gemini 界面实施窗口追加，严格保留上方 GPT 原始记录与 [GPT.sha256](稳定性改进-第2批-证据/GPT.sha256)，所有证据存放在 [Gemini/](稳定性改进-第2批-证据/Gemini/)，整合快照清单见 [Batch2-Integrated.sha256](稳定性改进-第2批-证据/Batch2-Integrated.sha256)。

## 1. 九项界面修前与修后对照

| 编号 | 修前表现 | 修后界面与真实接线 |
|---|---|---|
| 06 P1 | 旧设置页仅显示基础可用性下拉与单一详情字符串 | 新增 [AgentCenterTab.tsx](../../web/src/components/workbench/AgentCenterTab.tsx)，卡片网格与详情区严格区分 6 类受批准引擎、程序发现与来源、产品身份、`launcher` 与 `executable`、登录状态、授权状态、模型目录与选中匹配、分项能力矩阵、配置来源及最近调用；`available=true` 与 `models.length>0` 均明确标注“仅核验程序存在/目录，不代表已登录或调用成功”；Grok Build 冲突沿用拦截 |
| 07 P1 | 仅有通用在线探测按钮，无法触发登录或查看设备码 | 接入 `probeAgent({ online: false/true })`、浏览器/设备码确认弹框（`alertdialog`）、防连点锁定、`startAgentLogin(method, true)`、`agentLogin(attempt)` 轮询、`cancelAgentLogin(attempt)`、设备码临时展示（禁止写入 `localStorage`/`sessionStorage`）、切换引擎防旧轮询覆盖及无 `login_methods` 时的原生终端登录指引与「重新检测」入口 |
| 08 P1 | 编辑路径、模式或切换作用域易互相覆盖或保留旧引擎状态 | 路径（缺省保留 vs 指定命令名/路径 vs `executable: null` 清除恢复自动）、运行协议模式（`exec`/`app_server`/`acp`/`http`/`template` 独立编辑，仅改路径不改 Codex 模式）、模型（目录选择/手动填写并提示未在目录中）、`scope: "workspace" | "machine"` 与 `inherit: true` 撤销覆盖全部拆分为独立状态；切换引擎不继承前序引擎路径或模型；`machine` 作用域禁用 `openai_compat` |
| 09 P1 | 缺少跨模式、身份与运行状态清晰映射 | 补齐 [agentConfig.ts](../../web/src/lib/agentConfig.ts) 全状态徽章映射；`template` 配置给出真实保留/切换说明；只读核验通道与工具权限分别标注 `supported`/`readonly`/`permission_required`/`unsupported`；`probeAgent` 缺失 `login_methods` 时保留发现列表里的授权入口与完成提示 |
| 10 P1 | 六类受支持引擎未在管理中心统一纳管且缺少服务商切换隔离 | 六类引擎清单严格锁死 `APPROVED_RUNNERS`（`codex`/`claude_code`/`cursor`/`opencode`/`antigravity`/`openai_compat`），展示 `launcher` vs `executable` 与可复制路径按钮；保留第一批 OpenAI 兼容服务地址变更清空旧凭据复用（`pending_choice`）及零本地密钥存储 |
| 11 P1 | 损坏配置导致相关弹窗无法正常定位问题与恢复 | 接入 `agentConfig({ action: "validate" | "backup" | "reset", scope, revision, confirmed: true })`，配置文件损坏时仍开放管理中心与程序发现；区分 `yaml`/`missing_field`/`invalid_field`/`legacy_secret` 等异常；备份与重建前弹窗说明仅限当前 Windows 用户的 DPAPI 加密机制并需显式确认，成功后展示备份文件名；处理 `409 ERR_AGENT_CONFIG_CONFLICT` 保留错误提示并刷新版本 |
| 23 P1 | `AiComposer`、`Rebuttal` AI 起草与任务重试直接调用发信接口 | 新增 [TaskPreviewModal.tsx](../../web/src/components/workbench/TaskPreviewModal.tsx)，统一接管 [App.tsx](../../web/src/App.tsx) 创建与重试入口与 [RightInspector.tsx](../../web/src/components/workbench/RightInspector.tsx) / [Rebuttal.tsx](../../web/src/Rebuttal.tsx) / [AiAssistantTab.tsx](../../web/src/components/workbench/inspector/AiAssistantTab.tsx)。发送前调用真实 `api.previewTask`，展示接收方、`cli_input`/`http_body` 外发边界、目标范围、文献/实验表/图片（标注 `metadata_only` 与前 20 行截断）、完整 Prompt 折叠区，支持排除、上下文/同轮审稿切换及按 `api.metricsTable` 选择任意行（含第 21+ 行）与列并触发重新预览；提交携带 `preview_sha256` 并拦截 `409 ERR_TASK_PREVIEW_CHANGED` |
| 26 P2 | 左侧边栏状态混杂，刷新未同步全局 | 保持 [useMaterialsAndJobs.ts](../../web/src/hooks/useMaterialsAndJobs.ts) 分区异步加载；[LeftSidebar.tsx](../../web/src/components/workbench/LeftSidebar.tsx) 底部区分发现中、状态异常、配置异常、无可用引擎、待登录授权、已发现待验证、全就绪；管理中心「刷新发现」通过 `onAgentChanged` 同步更新左栏与右栏状态 |
| 27 P2 | 仅旧综合诊断卡片，无能力实测矩阵与联网查询区分 | 新增 [DoctorAndCapabilitiesTab.tsx](../../web/src/components/workbench/DoctorAndCapabilitiesTab.tsx)，默认仅调用本地诊断 `api.agentCapabilities({ online: false })` 与 `api.doctor`，展示 `editing`/`worktree`/`literature`/`embedding`/`vector`/`pdf_text`/`pdf_render`/`word`/`latex`/`papilot` 及各引擎能力，缺失可选依赖不阻断正文编辑与保存；「深入联网诊断」由用户手动触发；所有 reason/hint 通过 `sanitizeWriterMessage` 清洗 |

## 2. 本轮发现的阻塞缺陷与次级入口边界（需 GPT 关注）

1. **[REQUEST_CHANGES 阻塞] `#27` `GET /api/agent/capabilities` 在 Desktop/`Backend`（`--desktop-session` 管道模式）下于 Windows 稳定挂起**
   - **受影响后端文件**：`src/paperflow/core/agent_capabilities.py` 第 51 行。
   - **复现条件**：通过 [desktop/dist/backend.js](../../desktop/dist/backend.js)（即 Electron 桌面壳实际启动方式：`paperflow web serve --desktop-session ...` 且父进程保持 `stdin` 管道打开，`desktop-control` 线程读取 `sys.stdin`）打开设置 -> 「环境诊断」，浏览器请求 `GET /api/agent/capabilities?online=false&refresh=false`。无论工作区是否执行过 `git init`，请求均在 `20s–45s+` 内无响应（独立 `TestClient` 与关闭 `stdin` 的 CLI `web serve` 约 6.5s 正常返回）。
   - **根因证据**：`python` `faulthandler` 线程栈抓包显示 `AnyIO worker thread` 停留在 `src/paperflow/core/agent_capabilities.py:51` 的 `subprocess.run([git, "worktree", "list", "--porcelain"], shell=False, cwd=root, capture_output=True, timeout=4)` -> `subprocess.py:565 run` -> `threading.py:1133 join`。与 [doctor.py](../../src/paperflow/core/doctor.py) 第 248 行不同，此处未传 `stdin=subprocess.DEVNULL`（及 `_creation_flags`），导致子进程 `git` 继承桌面控制管道的 `stdin` 并在 Windows 上阻塞。
   - **对照证据**：[diagnostics-backend-blocked-1440.png](稳定性改进-第2批-证据/Gemini/diagnostics-backend-blocked-1440.png)（`Backend` 模式挂起）/ [diagnostics-web-serve-1440.png](稳定性改进-第2批-证据/Gemini/diagnostics-web-serve-1440.png)（标准 `web serve` `stdio: ["ignore", ...]` 正常渲染全部能力卡片）。
2. **4 个次级后端 AI 入口尚无服务端 `preview_sha256` 绑定（未在 Gemini 侧伪造前端预览）**
   - `POST /api/annotations/dispatch`、`POST /api/metrics/sync-diff`、`POST /api/worktrees/{task_id}/comment`（`revise_now`）、`POST /api/word/proposals/{id}/comment`（`revise_now`）均由后端自行组装指令且请求模型配置 `extra="forbid"`，当前契约未要求且不接受 `preview_sha256`。所有经过 `POST /api/tasks` 与 `POST /api/tasks/{id}/retry` 的前端路径（`AiComposer`、`Rebuttal` AI 起草回复、`AiAssistantTab` 换引擎重试）已 100% 强制经过 [TaskPreviewModal.tsx](../../web/src/components/workbench/TaskPreviewModal.tsx)。

## 3. Gemini 实测 DoD 与生产浏览器核验记录

### 3.1 全量命令回归结果

| 工作目录与命令 | 退出码 | 耗时 | 结果、用例数与日志 |
|---|---:|---:|---|
| 根 `uv run ruff check src tests` | 0 | 0.78s | `All checks passed!`，[ruff.log](稳定性改进-第2批-证据/Gemini/ruff.log) |
| 根 `uv run mypy src` | 0 | 2.01s | `Success: no issues found in 77 source files`，[mypy.log](稳定性改进-第2批-证据/Gemini/mypy.log) |
| 根 `uv run pytest -q`（严格独立执行） | 0 | 1322.41s | `475 passed, 2 warnings in 1320.22s`（0 跳过，沿用 Starlette TestClient 与 httpx 2 条原有弃用警告），[pytest.log](稳定性改进-第2批-证据/Gemini/pytest.log) |
| `web` `npm.cmd run typecheck` | 0 | 7.34s | `tsc --noEmit` 0 错误，[web-typecheck.log](稳定性改进-第2批-证据/Gemini/web-typecheck.log) |
| `web` `npm.cmd run test` | 0 | 10.58s | `9 passed (9)` 文件共 `56 passed`（0 跳过，含新增 `stabilityTwoUi.test.tsx` 6 项专项测试），[web-test.log](稳定性改进-第2批-证据/Gemini/web-test.log) |
| `web` `npm.cmd run build` | 0 | 13.05s | `✓ built in 5.57s`（含 Vite >500 kB chunk 体积提示，无错误），[web-build.log](稳定性改进-第2批-证据/Gemini/web-build.log) |
| `desktop` `npm.cmd run typecheck` | 0 | 1.35s | `tsc --noEmit` 0 错误，[desktop-typecheck.log](稳定性改进-第2批-证据/Gemini/desktop-typecheck.log) |
| `desktop` `npm.cmd run test` | 0 | 10.12s | `3` 项全过（0 跳过），[desktop-test.log](稳定性改进-第2批-证据/Gemini/desktop-test.log) |
| `desktop` `.\node_modules\.bin\tsc.cmd` | 0 | 0.89s | 0 错误（构建 `desktop/dist`），[desktop-tsc.log](稳定性改进-第2批-证据/Gemini/desktop-tsc.log) |

### 3.2 生产 Chrome E2E 与双尺寸核验（[verify_batch2_e2e.cjs](稳定性改进-第2批-证据/Gemini/verify_batch2_e2e.cjs)）

- **真实后端 + `web/dist` 联验结果（[e2e.log](稳定性改进-第2批-证据/Gemini/e2e.log)、[e2e-summary.json](稳定性改进-第2批-证据/Gemini/e2e-summary.json)）**：
  - `1440×900`：[agent-center-1440.png](稳定性改进-第2批-证据/Gemini/agent-center-1440.png) 验证 6 类引擎列表、Codex 启动器与原生路径分离、Cursor/Grok 冲突状态；OpenAI 兼容回环配置探测返回 1 个模型并保存至当前论文工作区。
  - **受控授权 UI vs 真实授权边界**：在保留本机真实 `codex` 登录状态不变的前提下，验证点击「浏览器授权登录」后未确认前不发请求、点「暂不登录」发 0 次请求；通过前端路由仅拦截 `/api/agent/login*` 模拟 `waiting` 临时码 `CTRL-0000` 并点击「取消登录」（[controlled-login-1440.png](稳定性改进-第2批-证据/Gemini/controlled-login-1440.png)），确认设备码未进入 `localStorage`/`sessionStorage`。真实浏览器 OAuth 回调与真实设备码确认留待用户本人操作。
  - **第 21 行与 409 漂移回环实证**：向临时论文导入真实 23 行 CSV 与图片，在预览弹窗排除图与上下文、勾选列 `f1` 与第 21 行 `ROW21_TARGET_MODEL (98.76)`（[preview-row21-1440.png](稳定性改进-第2批-证据/Gemini/preview-row21-1440.png)）。确认发送前先通过 `PUT /api/document` 修改文稿，真实触发后端返回 `409 ERR_TASK_PREVIEW_CHANGED`，UI 阻止自动重发并刷新预览；再次确认后真实回环 `/v1/chat/completions` 请求体精确包含 `98.76` 且不含 `BASELINE_1..20`、已排除插图与 `Authorization` 头，浏览器存储中无预览文本。
  - `760×550` 与超时期间正文保存：路由延迟 `/api/agent/options` 期间，窄屏编辑与键盘保存成功写入磁盘并保留 `\r\n` 换行（[delayed-edit-760.png](稳定性改进-第2批-证据/Gemini/delayed-edit-760.png)）；窄屏打开管理中心与发送预览可用、支持 `Tab`/`Esc` 键盘关闭（[agent-center-760.png](稳定性改进-第2批-证据/Gemini/agent-center-760.png)、[preview-760.png](稳定性改进-第2批-证据/Gemini/preview-760.png)）。
  - **损坏配置自救**：写入语法损坏 `.paperflow/runtime.yaml` 后打开管理中心，显示 YAML 错误提示并保持 6 类引擎可见；点击重建触发 DPAPI 备份确认框（[corrupt-config-1440.png](稳定性改进-第2批-证据/Gemini/corrupt-config-1440.png)），确认后生成 `runtime-<hash>.dpapi` 并重建默认配置（[corrupt-recovered-1440.png](稳定性改进-第2批-证据/Gemini/corrupt-recovered-1440.png)）。
  - **安全与控制台统计**：`1440×900`、`760×550`、损坏工作区及标准 `web serve` 独立能力核验（[diagnostics-web-serve-1440.png](稳定性改进-第2批-证据/Gemini/diagnostics-web-serve-1440.png)）下，CSP 违规 = `0`、`pageerror` = `0`、非预期 `console.error` = `0`（仅人工构造 409 漂移拦截测试时浏览器按规范输出一条 409 网络响应日志），仅编辑器/自适应文本框存在空 `style=""` 且无任何内联样式规则。

## 4. 写作者操作说明

1. **打开 Agent 管理中心**：点击左下角引擎状态指示或「设置」-> 切换到「AI 引擎」，点击右上角「刷新发现」可重扫 6 类受支持引擎。
2. **登录、切换与恢复配置**：
   - 在列表中选择对应引擎查看程序身份、路径、登录与能力。支持浏览器/设备码的引擎点击授权按钮后需二次确认，过程中可点「取消登录」；无内置授权入口的引擎按提示在终端登录后点击「重新检测」。
   - 在下方表单可分别保存为「当前论文工作区覆盖」或「本机默认配置（仅内置 CLI）」，支持「清除手填路径并恢复自动」与「撤销当前论文覆盖」。
   - 配置异常时可在顶部「配置文件状态与修复」中点击「重新校验」「备份当前配置」或「加密备份并重建默认配置」（先生成仅限当前 Windows 用户的加密备份）。
3. **预览及限制外发资料**：在右侧 AI 助手输入指令或点击「换 Agent 重试」、在审稿回复页点击「AI 起草回复」后，均会弹出外发资料预览窗，可逐项排除文献/实验表/插图、勾选特定实验表列与具体行（含 20 行之后的数据）、开关辅助上下文并展开查看完整外发文本，核对无误后点击「确认发送」。

## 5. 停止条件与未验证范围

- **未验证/阻塞项**：(1) `#27` 在 Electron/`Backend` `--desktop-session` 模式因 `src/paperflow/core/agent_capabilities.py:51` 阻塞，须由 GPT 修补后重测；(2) 真实用户账号的浏览器 OAuth 同意与设备码确认及真实外部付费推理未在本次执行；(3) 4 个次级后端接口尚未绑定 `preview_sha256`。
- 本窗口不批准自身实施结果，因存在真实阻塞项，按总纲第 9 节与第 10 节输出 `REQUEST_CHANGES` 及对应 GPT 续修提示词后立即停止。

## 2026-12-13 GPT 续修记录（第二批 06–11、23、26、27）

**REQUEST_CHANGES**。#27 桌面挂起已修复。#23 保存引擎后立即预览存在时序风险。未改 Gemini 界面、测试或原证据，未进入第三批。所有新增证据相对于 [GPT-Repair](稳定性改进-第2批-证据/GPT-Repair/)。

### 基线与修复

feat/v2-m5，HEAD aa2bc9fded7ef75c2cc49e5dcbfbce77e6bf162b，原清单 B33DDBF660871C1E805F2F13BD540CCCA4B36DCE407BA1D35660F6506B120219，逐项通过 86/86。修前后 git diff --binary HEAD 均为 14c42052c7942cba6db0c37589a5ad4ac0b927a7d177673ed3806fc0b55d78f6，两个修改文件和本记录均未跟踪，以同目录更新的 Batch2-Integrated.sha256 为准。

- Windows、Python 3.14.2。src/paperflow/core/agent_capabilities.py 的 Git 工作树探测使用 DEVNULL，Git 与 Pandoc 均复用 doctor._creation_flags()。Pandoc 通过 input 传入独立管道，不可同时传 stdin。保留原超时与检查语义。
- uv run pytest -q tests/test_stability_two.py::test_desktop_capabilities_with_open_control_pipe 以临时 Git 论文运行真实 --desktop-session，父进程保持控制管道打开，限定 runner=openai_compat 离线探测。修前 before.log 10 秒 HTTP 超时（1 failed，19.48s），修后 after.log 200、worktree ready、pause 有响应、stop 正常退出（1 passed，19.70s）。全引擎请求另见 Chrome 实测。

### 独立自测

以下命令均退出 0。根目录 uv run ruff check src tests 全过，uv run mypy src 77 文件通过，单独 uv run pytest -q 476 passed，2 条既有弃用警告，1215.53s。对应 ruff.log、mypy.log、pytest.log。

web 下 npm.cmd run typecheck、npm.cmd run test、npm.cmd run build 分别 10.50、12.68、14.18 秒，9 文件 56 项通过，Vite 有大块体积提示。desktop 下 npm.cmd run typecheck、npm.cmd run test、.\node_modules\.bin\tsc.cmd 分别 1.95、15.06、1.19 秒，3 项通过。见 runs.log 和 web-*、desktop-* 日志。

### 真实 Backend 与生产 Chrome

在根目录用 PowerShell 复现，每次改用新的输出目录，禁止省略输出目录以免覆盖 Gemini。
~~~powershell
$e='docs/验收/稳定性改进-第2批-证据'
$out=Join-Path $env:TEMP ([guid]::NewGuid().ToString())
node "$e/Gemini/verify_batch2_e2e.cjs" "$out/direct"
node --require "./$e/GPT-Repair/wait-options.cjs" "$e/Gemini/verify_batch2_e2e.cjs" "$out/wait"
~~~

- 原速直接运行两次均退出 1，见 e2e.log、standalone-console.log 和 standalone/e2e-summary.json。诊断均返回 200（5.764s、4.265s）且生成 diagnostics-backend-1440.png。其后第 413 行等外发边界 http_body 超时 30s。原速摘要失败，不能据截图认定整套通过。另一次全局 slowMo 350ms 在第 349 行取消登录提示超时，见 pace.cjs、paced-console.log，仅作对照。
- AgentCenterTab.tsx 保存后先显示成功，随后 loadAgent、loadConfigReport、onAgentChanged，App.tsx 再异步 refreshAgentOptions。两次直接运行工作台刷新响应比诊断晚 972ms、999ms。存在预览可能沿用旧引擎的风险，未证明误发。需独立核对预览请求的实际 runner 和接收方。
- 仅在诊断截图后等待第二个真实 options 刷新响应的对照运行退出 0，见 verified-console.log、[摘要](稳定性改进-第2批-证据/GPT-Repair/verified/e2e-summary.json)、[诊断截图](稳定性改进-第2批-证据/GPT-Repair/verified/diagnostics-backend-1440.png)。wait-options.cjs 不改变路由、响应或原断言。诊断 4.404s 返回 200，capabilityDiagnosticsBackend 从 Gemini 的 blocked 转为 passed，两尺寸和五项检查通过，第 21 行与 409 漂移回环通过，CSP、pageErrors、非预期 consoleErrors 均为 0。该对照不能替代原速验收。未执行真实 OAuth 同意、设备码确认或外部付费推理。

### #23 契约与待决事项

按 v2_api_contract.md §11.4 保留创建与重试的摘要契约。POST /api/annotations/dispatch 组装自定义批注任务，POST /api/metrics/sync-diff 按表引用构造同步任务，POST /api/worktrees/{task_id}/comment 与 POST /api/word/proposals/{id}/comment 仅 revise_now 分别触发自定义和起草任务。四者均未绑定 preview_sha256，不能承诺发送前版本保护。当前没有扩大契约的明确授权，新增这些入口需要服务端共用预览构造、请求模型和调用端确认流程。本次保持原状，未认定负责人豁免。

按总纲 §9 停止产品修改。方案 A（建议）由负责人授权 Gemini 修复保存至工作台引擎生效间的竞态，补快速预览回归并重跑原脚本。方案 B 如独立取证证明界面已明确区分保存与生效且接收方正确，再由负责人决定是否仅调整联验同步点。当前禁止修改 Gemini 文件，未执行任一方案。仅交干净 GPT 独立核查第二批，禁止据等待版批准。

## 2026-12-13 第二批 Codex 独立初验与修复

本节依据负责人本轮专项授权接续前面的实施、续修记录。只处理 06–11、23、26、27。分支 feat/v2-m5，基线 aa2bc9fded7ef75c2cc49e5dcbfbce77e6bf162b，开工时远端同 SHA。原始差异 02b6d16754e051859076f05cf831c62709fe3e8a38c034a0ba84b8017f3252fe。原整合清单 8020712D605A4BE51402E533DFB84E5AEF9FBFABBB5414299DA74D39D17E5B93 的 126 项全部匹配，另有两份已授权的分工文档。以下证据相对于 [Final-Acceptance](稳定性改进-第2批-证据/Final-Acceptance/)。初始清单保存在 initial.sha256，旧证据保留。

### 初验与修复

|编号|原问题与本次处理|复验及边界|
|---|---|---|
|06|版本成功曾被当作可用。核查 agent_status.py 的身份、会话、模型和最近调用分层|live.log 中 Codex 0.177.3 已登录，目录 9 项。空 CODEX_HOME 未登录仍返回 12 项，均未推理。test_rpc_status 覆盖过期、网络与权限错误|
|07|授权缺少确认、取消及复查。检查 agent_login.py、AgentCenterTab 的显式授权和取消|test_login_process_lifecycle 用受控子进程覆盖已有会话、浏览器、设备、取消、超时、失败和关闭。Chrome 使用模拟授权和虚构设备码，未进行真实同意|
|08|命令名、路径覆盖与清除曾不一致。复验 agent_settings.py 写盘和重读|test_switch_pin_clear_and_inherit 用中文空格路径、命令名、自动、机器继承和工作区覆盖。live.log 的命令名、绝对路径、清空均成功|
|09|手填路径曾切换协议。核查 agent_programs、agent_runner 的身份校验和只读条件|live.log 三次设置均保持 exec。受控 CLI 实际输入落在固定程序，未确认只读的程序被拒。未对真实账号执行核验推理|
|10|启动器、原生程序与候选不一致|live.log 识别 OpenCode、Antigravity 原生程序，目录 69、1 项，登录未知。Cursor 身份错配，Claude Code 未发现。兼容服务通过回环实际调用|
|11|损坏配置导致设置不可用|test_invalid_repair_dpapi 覆盖错误 YAML、未确认、旧版本、替换失败和密文备份。Chrome 实测校验和重建。仅重建默认配置，旧文件加密保存，不自动回灌|
|23|预览曾沿用旧接收方，次级入口和旧稿兼容操作缺少确认|下表及 before.log、loop.log、legacy.log、ui2.log、run1/chrome*/e2e-summary.json。外部 CLI 获得的输入以外行为不在保证范围|
|26|探测曾拖延资料加载|live.log 首次、缓存、刷新为 3.766、0.229、1.614 秒。6.204 秒超时期间资料、图片、正文 HTTP 200 用时 11、10、12 ms。760 宽等待期间 CRLF 保存成功，另有 LF 回归|
|27|桌面控制管道曾被诊断进程继承|desktop-pipe.log 单测 1 passed 19.47s，真实 Git 工作区 ready。桌面 Backend 全量诊断、暂停、恢复、关闭见 run1/chrome*.log。未初始化 Git、无索引、缺可选依赖均按实际状态展示|

修前基线在临时论文重现。默认未配置，编辑器回退 Codex、模型为空。UTC 09:05:20.471 文件已写入 openai_compat / model-b2-e2e，09:05:27.288 预览仍请求 codex，接收程序为 codex.exe、边界 cli_input。工作台 GET 在 09:05:27.935 返回，晚 647 ms。未确认错误目标。修复将写入与最新 options 刷新串联，递增版本并撤销旧弹窗，刷新失败保留编辑，提示刷新发现。RightInspector 在绘制前同步默认选择。修复重试列表缺项时绕开确认的问题。新增延迟、连续切换、乱序返回和刷新失败恢复回归。首次新增 Tab 检查失败见 pilot.log，修复弹窗焦点和导航后 pilot2.log 通过。正式脚本不注入等待补丁。

### 外发入口

|入口|预览及摘要|实际接收方、漂移与证据|
|---|---|---|
|POST /tasks（含审稿回复起草）|/tasks/preview 后携摘要|本地兼容服务 /v1/chat/completions。改指令或主稿 409。原文与 messages[0].content 相等。test_preview_loopback_exclusion_retry_and_drift、Chrome|
|POST /tasks/{id}/retry|同一任务上下文重新预览，缺原任务先按 ID 查询|同一回环，浏览器缺摘要 409，实际内容相等。上项测试和 stabilityTwoUi|
|POST /annotations/dispatch|本端点 preview_only 再提交摘要|本地兼容服务，按当前批注组装。test_dispatch_real_receiver_and_drift[annotations]|
|POST /metrics/sync-diff|同上，受影响位置、必要数值与表附件分开|本地兼容服务。test_dispatch_real_receiver_and_drift[metrics]|
|POST /worktrees/{id}/comment|revise_now 同上，save_only 纯本地|本地兼容服务。批注与任务同事务。test_dispatch_real_receiver_and_drift[worktrees]|
|POST /word/proposals/{id}/comment|revise_now 同上，save_only 纯本地|真实 DOCX 修订导入后送本地兼容服务。test_dispatch_real_receiver_and_drift[word]|
|POST /slots/{id}/expand|旧稿生成也有独立预览，绑定 dry_run 与接收方|受控本地命令，切换发布模式 409。test_web_expansion_runtime_success_and_publish|

四个次级入口在无摘要、修改模型或辅助上下文时均 409、零请求、零任务，确认后各一次真实回环且模型和正文相等。仅验证发送边界，不将回环模型输出视为科研结果。/audit/run 调用本地 AuditManager，不进入外部 runner。前端复用 TaskPreviewModal，后端 TaskManager.dispatch 使用同一套构造和重算。字段与兼容边界见 [契约 §11.5](../specs/v2_api_contract.md) 与 schemas/dispatch_preview.schema.json。旧非浏览器调用者在主任务、重试、旧稿接口省略摘要时仍无版本保护。

### 完整 DoD 与原速联验

环境、命令、退出码、时长及原始输出见 run1/environment.log、run1/runs.log 及同名日志。Windows 10.0.26300、PowerShell 7.7、Python 3.14.2、uv 0.13.7、Node 26.13.1。串行执行，退出码均为 0。

|命令|结果|墙钟秒|
|---|---|---:|
|uv run ruff check src tests|通过|0.15|
|uv run mypy src|77 文件通过|0.97|
|uv run pytest -q|480 通过，0 失败，0 跳过|1172.27|
|web npm.cmd run typecheck / test / build|58 通过，0 失败，0 跳过|8.21 / 11.79 / 14.26|
|desktop npm.cmd run typecheck / test / .\node_modules\.bin\tsc.cmd|3 通过，0 失败，0 跳过|2.09 / 16.01 / 1.12|
|node verify.cjs 分三次运行|五项逐项 passed，两个视口全部通过|51.46 / 55.67 / 52.28|

两条弃用警告涉及 Starlette TestClient 和 httpx 原始上传参数，不影响本轮断言。Vite 主包约 1099 kB，超过 500 kB 提示线，保留为性能风险。没有复现 publish_log.json 的 WinError 5。三轮均生成 diagnostics-backend-1440.png，三次回环模型 model-b2-e2e，内容各 1871 字节，摘要和端口分别记录。CSP、页面异常和非预期控制台错误均为零。浏览器存在空 style 属性，未发现有效内联样式。截图仅包含临时论文与模拟授权，未提交真实论文、令牌或可用设备码。

补充实测见 extras.log、live.log、instant1–3。独立脚本 immediate.cjs 将诊断检查移到发送后，保存后直接关闭设置并发起预览。3 轮全部通过，用时 61.49、52.59、46.13 秒，首轮从保存生效提示到预览响应为 254 ms。未使用 wait-options 或固定等待来解决切换时序。只读探测 live.py 退出 0，用时 39.98 秒。

产品快照为 product.sha256 的 360 项工作树原始字节，清单自身 SHA-256 为 611bde6fdcd43e8b0e83a4d4dbc2ee8105a57991a4c3c21670b62d8b093abb20。未提交的 git diff --binary HEAD SHA-256 为 b9df9cb9d741e28f305c5765f3b6f2f9a5428460b574df985915ab91abc89216。另存未跟踪证据与后续复核记录，整合清单不含自身。复现时在根目录用 PowerShell 7 运行以下命令，Out 指向不存在的目录。

~~~powershell
$e = "docs/验收/稳定性改进-第2批-证据"
$f = "$e/Final-Acceptance"
python "$f/snapshot.py" verify "$f/product.sha256"
& "$f/suite.ps1" -Out "$env:TEMP/pf-$(New-Guid)" -Runs 3
node "$f/immediate.cjs" "$env:TEMP/pf-$(New-Guid)"
uv run python "$e/live.py"
~~~

### 第一次独立复核未通过及续修

[Final-Review/review.md](稳定性改进-第2批-证据/Final-Review/review.md) 记录第一次 REQUEST_CHANGES。保留 product-first.sha256、integrated-first.sha256 和原始反例。独立全仓 479 通过、1 失败，撤销合并时在 worktree.py 的 index_committed 阶段 os.replace 发布日志触发 WinError 5，原始堆栈在 Final-Review/run1/pytest.log。既往 Word 偶发错误与此同一替换点，未能确定具体占用进程。

- 06 自动路径在预览绑定后改为固定路径，导致运行结果写入另一个配置指纹。agents/tasks.py 与 core/agent_status.py 使用已确认的原指纹记录调用，执行仍锁定路径。内部私有字段不进序列化，切换会话后失效。原 calls.py 受控 CLI 两种路径均返回 succeeded、confirmed，接收方与逐字输入匹配。
- 10 AgentCenterTab 区分 runners 缺字段与空数组。不再回退到三个旧协议提供方并宣称就绪。零结果不给出错误保存对象，非空筛选只允许保存当前可见对象。只有 verified 的本机身份可宣称已确认，兼容服务单独描述。首轮 UI 测试定位到下拉框和列表两处同名项，收窄至实际列表后通过。原 visible.cjs 复制到单独目录运行，避免覆盖历史截图。结果为六项切到空数组，界面零选项、一个空态。
- worktree.py 对发布日志同一份已刷盘临时文件仅在 Windows 5/32/33 权限错误下重试，最多 7 次尝试、总等待 630 ms。持续失败保留旧日志并抛出原异常。新增短暂和持续拒绝两种回归。两个历史失败用例合跑 2 passed，见 round2/replace.log。未改变主稿、索引和原子替换契约。
- run2 后端 484 通过，Web 58 通过、1 失败。身份文案遗漏第一批断言要求的「当前不可用」，已恢复明确提示，未修改第一批测试。round2/web-all.log 59 通过。原始失败证据全部保留。

### 新快照与第二次完整自测

最终候选产品 360 项清单 Final-Acceptance/product.sha256 自身 ce1fbc1287258ddef4a6db3716b2658f9a6412d2b2ddad7557c945dc37481b78，基线 HEAD 不变，git diff --binary HEAD 原始 SHA-256 37fdc4ed9a17e5c296cfebaaa1266088c2889df7fc0742399ef8ad1e9fdeee95。未跟踪文件另以清单核对。以 run3 为准，命令与环境见 runs.log、extras.log、environment.log，退出码均 0。

|检查|计数及耗时（秒）|
|---|---|
|Ruff、mypy|通过，77 源文件，0.76 / 1.16|
|独占 pytest|484 通过、0 失败、0 跳过，1289.60，两条弃用警告同上|
|Web 类型、测试、构建|59 通过、0 失败、0 跳过，9.75 / 13.25 / 15.07，主包 1099.88 kB 体积提示|
|桌面类型、测试、编译|3 通过、0 失败、0 跳过，1.58 / 12.54 / 0.94|
|生产 Chrome 原速三轮|53.67 / 61.37 / 71.21，回环端口 53697、58731、53654|
|保存后直接发送三轮|64.64 / 51.17 / 48.62，回环端口 60489、61835、53952|
|筛选、受控 CLI、只读探测|15.44 / 16.95 / 35.89，见 visible.log、calls.log、live.log|

六轮逐项核对五项全部 passed、两尺寸通过、CSP 与非预期 console.error 及 pageerror 均 0，均收到 1871 字节匹配正文。instant1 UTC 11:05:08.334 写盘，11:05:10.687 界面生效，11:05:11.030 预览即为 openai_compat / model-b2-e2e / http_body，真实接收方 127.0.0.1:60489。慢探测期间文献、图片、正文 8、10、7 ms，账号目录与未授权对照仍可区分。六个入口与旧稿边界同上。仅作复核输入，等待全新上下文的独立结论。

### 复核中断后的最终候选

Final-Review/second/run 的 pytest 日志停在 89%，复核会话用量耗尽，没有退出码或批准。保留原记录和 run3 下的清单。进一步处理旧 command 模板模型覆盖问题。实际执行使用固定参数时，任务与旧稿预览及调用记录均读取模板中可识别的固定模型。覆盖不一致返回 ERR_AGENT_MODEL，带摘要的提交漂移返回 409，不能以请求中的模型名冒充已调用。test_template_model_matches_actual_argv 在受控 Python 子进程核对参数、正文、调用记录和拒绝路径。接口边界见 §11.5。

最终验收以 Final-Acceptance/run4 为准。基线不变，原始 git diff --binary HEAD SHA-256 为 326d28537dccdadb968bcdca495f32201537223780be3f0b8c6e214cf39678c8，360 项产品清单 product.sha256 自身 f893f30d6c29e06f06a7d0038e56ebeefdf77de4b90355abd91479e6e82cfb15。
串行 runs.log 与 extras.log 各项退出 0。Ruff 0.23 秒，mypy 77 文件 2.57 秒，pytest 485 通过 1233.96 秒，Web 类型、测试 59 通过、生产构建 6.56 / 9.86 / 10.74 秒，桌面类型、测试 3 通过、编译 1.51 / 11.96 / 0.93 秒。无失败或跳过，弃用与构建体积提醒同前。
三轮正式 Chrome 40.95 / 47.01 / 47.98 秒，加测立即发送 48.84 秒。端口 56606、50984、64274、54279，均为 127.0.0.1，正文 1871 字节，五项检查及两尺寸每轮通过，CSP、意外控制台错误、页面异常均为 0。visible.log、calls.log、live.log 再验空结果、自动与手动路径、现有会话与空环境，分别 13.29 / 15.70 / 36.39 秒。目录数与状态同前。慢探测期间文献、图片、文稿分别 7、4、7 ms。未使用付费模型、真实稿件或真实新授权。

### 2026-12-14 跨引擎探测修复与最终候选 run5

Final-Review/closeout/review.md 对 run4 给出 REQUEST_CHANGES。原速 natural 及暂缓真实响应的 switch 均复现了 Codex 探测返回后覆盖 OpenCode 空模型。未发生真实误发。AgentCenterTab 现在在探测、保存、刷新或配置操作期间统一锁定卡片与选择器。探测成功与异常写回前均检查挂载状态、加载代次与当前引擎，登录完成后的额外探测也在刷新前检查代次。保留登录时主动切换能力。stabilityTwoUi 的新用例同时检查两处锁定、释放及原模型。focus5/ui.log 首次定位未切换到手填模式，修正测试操作后 ui2.log 10 项通过。两条生产反例均通过。

基线 aa2bc9fded7ef75c2cc49e5dcbfbce77e6bf162b。原始 git diff --binary HEAD 为 326d28537dccdadb968bcdca495f32201537223780be3f0b8c6e214cf39678c8，与 run4 相同是因为两份修复文件均尚未跟踪。Final-Acceptance/product.sha256 覆盖 360 项实际文件，摘要 3b6f8ff6df9724b702572522305d7ec3be440731031cca20a287f69dae5c3fc4。旧清单保存在 run4。

Final-Acceptance/run5 的 runs.log、extras.log 和 environment.log 记录串行复测，全部退出 0。Ruff、mypy 77 文件、独占 pytest 485 通过（1323.95 秒，2 条弃用提示），Web 类型、60 测试及生产构建、桌面类型、3 测试及编译均通过。无失败或跳过，仍有构建体积提醒。生产 Chrome 三轮 53.50、59.22、56.14 秒，立即发送 61.08 秒。各轮五项及两尺寸通过，CSP、控制台错误、页面异常和内联样式均为 0。回环接收端口 65406、53730、57255、59214，模型 model-b2-e2e，逐次比对 1871 字节正文，哈希见各 e2e-summary.json。visible、calls、live、natural、switch 通过，6.211 秒慢探测时文献、图片和文稿分别 10、9、13 ms 返回 200。未使用真实论文、付费推理或真实新授权。
