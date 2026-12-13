# 第二批独立复核 · 2026-12-14

**APPROVE**。仅批准本次产品和测试快照。复核者未参与实施、修复或改动测试。新增独立证据仅在 Final-Review/final5 下，未改历史记录。依据 AGENTS.md、docs/specs/05_paperflow_v2_redesign.md、M4-收口优化与M5前置计划.md、06_paperflow_stability_plan.md、v2_api_contract.md §11、ui_prototype_v2.html、第一及第二批记录与负责人要求 §11。

## 快照和复核方式

分支 feat/v2-m5，HEAD aa2bc9fded7ef75c2cc49e5dcbfbce77e6bf162b，git diff --binary HEAD 原始字节 SHA-256 为 326d28537dccdadb968bcdca495f32201537223780be3f0b8c6e214cf39678c8。Final-Acceptance/product.sha256 共 360 项，自身 3b6f8ff6df9724b702572522305d7ec3be440731031cca20a287f69dae5c3fc4。复核前 Batch2-Integrated.sha256 共 673 项，自身 7aab325e9d25dce2317277c488f96d5a43b5e628925612e4c3007795556b1c78。开工用 snapshot.py verify，完成后另用 check.py 从 Git 列表重算范围并逐项比对，未缺项，结果见 snapshot.log。未跟踪的产品文件按字节一并核验。

仓库根目录调用 Final-Acceptance/suite.ps1，-Out 指向本目录 run，-Runs 3。串行执行，pytest 独占。随后运行本目录 flows.ps1，每项退出码均为 0。复现时使用新的证据目录，复制本目录脚本，保持同一层级，避免覆盖原日志。

| 编号 | 实测和结论 |
|---|---|
|06|通过。live.log 只读查询 Codex 0.177.4 已登录会话与 9 个模型，空 CODEX_HOME 未登录但有 12 个模型。OpenCode、Antigravity 各列出 69、1，账号未知。calls.log 受控 CLI 自动与显式路径的接收方、输入一致，实际执行 succeeded，last_call 存在且 text 为 confirmed。切会话失效与故障分类有回归。|
|07|通过。受控 stdio 验证已有会话、设备码和浏览器完成、失败、取消、超时与关闭，检查未调用 logout、终态不保留设备码。生产页面二次确认及取消走受控响应。|
|08|通过。命令名、绝对路径、中文空格、清空、错配、工作区与本机配置继承、覆盖和独立回读有测试。natural.log 原速与 switch.log 延迟真实 Codex 返回两次均阻止跨引擎切换。Web 测试覆盖表单、卡片解锁后原值、旧请求迟到及刷新失败恢复。|
|09|通过。live.log 三种路径均为签名只读能力，未变为协议模式。实际执行前的内置隔离、自定义程序拒绝与工具限制均有代码和测试依据。未用真实账号执行推理。|
|10|通过。六项展示、原生程序和启动器解析、缺失及冲突检测。Cursor 实际命中 Grok 被拒绝，Claude Code 缺失。visible.log 与 image-filter.png 显示图片筛选无候选，与接口空数组一致。|
|11|通过。错误 YAML 可发现、未确认和 revision 冲突保护、故障回退、DPAPI 解密核对与生产界面重建。|
|23|通过。检查 App、任务预览、四入口及旧稿到任务管理和实际发送，见下表。保存切换后工作台确认生效才报告成功，过期加载、刷新失败、延迟探测和连续切换有回归。|
|26|通过。live.log 慢程序 6.146 秒超时期间，文献、图片、主稿分别 5、4、6 毫秒返回 200。缓存、并发、刷新和分区加载有回归，生产窄屏延迟探测期间编辑成功并保持 CRLF。|
|27|通过。desktop-pipe.log 独立用例 1 通过，控制管道打开，已初始化工作树 ready。生产 desktop/dist/backend.js 诊断正常响应，空目录工作树未初始化、缺可选能力分项展示，pause、resume、stop 与退出状态通过。|

## 外发与漂移

| 入口 | 复核结果 |
|---|---|
|主创建|真实回环。receiver.py 保持模型和正文，60125 换为 60126，旧摘要 409 且两端零请求。重新预览后仅 60126 收到正确正文和模型。|
|重试|同一任务 60126 换回 60125，原摘要 409，无新增调用。新摘要发送至 60125，原端无重复请求。正文哈希一致，见 receiver.log。|
|批注组|按当前开放批注组装，preview_only 后摘要确认，回环实收与预览相等。|
|指标同步|按受影响目标及表组装，同样确认，回环实收与预览相等。|
|Worktree 评论|revise_now 确认后向回环发送，save_only 不调用。|
|Word 评论|实际生成 DOCX 修订并导入，revise_now 确认后向回环发送，save_only 不调用。|
|旧稿|旧稿回归验证 dry_run 仍需预览与摘要，状态改变后拒绝，受控程序核对输入。|

四次级见 tests/test_stability_two.py 的 test_dispatch_real_receiver_and_drift 四组实测，均缺摘要、换模型、更改辅助上下文返回 409，不入队、不发消息。确认后回环 /chat/completions 仅一次且模型、正文逐项相等。test_template_model_matches_actual_argv 对照受控子进程实收参数与标准输入，拒绝不一致覆盖并验证调用记录。浏览器创建、重试、旧稿必须确认，§11.5 兼容的旧非浏览器客户端省略摘要时无版本保护。CLI 验证止于实际传入的输入，不覆盖第三方后续自行读取或联网。

## DoD 和生产验收

run/environment.log、run/runs.log、flows.log 和同名日志记录环境、命令及耗时。Ruff、mypy 77 文件、pytest 485 项通过（1158.97 秒），Web 类型、60 测试、生产构建，桌面类型、3 测试和 tsc 全通过，无跳过。未再出现 WinError 5。Starlette、httpx 两条弃用警告，Vite 主包 1100.08 kB 有体积提示。

逐行对照 Gemini 原脚本，忽略换行差异后正式 verify.cjs 无删除断言。未使用 wait-options 补丁。run/chrome1 至 chrome3 用时 38.34、37.24、37.25 秒，direct 立即发送 37.29 秒。四份 e2e-summary.json 均逐项通过五项检查，1440×900、760×550 通过，CSP、非预期 console.error、pageerror 和非空内联样式均零，diagnostics-backend-1440.png 齐全。实收端口 56290、61201、50075、51271，均为 127.0.0.1 的 /v1/chat/completions，model-b2-e2e，1871 字节。第 21 行入选、图片与未选行排除、改稿 409 后再次确认均通过。direct/e2e.log 记录初始未配置，UTC 16:44:32.217 写盘，16:44:33.536 工作台生效，16:44:33.697 首次预览即为新接收方及 http_body。

未操作真实账号授权、退出或付费调用，测试使用临时稿件。受控授权不能证明真实用户完成新授权，模型列出不代表可调用。未发现本批阻塞。
