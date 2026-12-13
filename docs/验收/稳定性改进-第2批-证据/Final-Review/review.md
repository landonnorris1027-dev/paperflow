# 第二批独立复核记录

**REQUEST_CHANGES**。本轮仅在 Final-Review 新增证据。主会话修复后须对后续产品快照重新独立验收。

复核基于 feat/v2-m5，HEAD aa2bc9fded7ef75c2cc49e5dcbfbce77e6bf162b。原始 git diff --binary HEAD 的 SHA-256 为 b9df9cb9d741e28f305c5765f3b6f2f9a5428460b574df985915ab91abc89216。产品 360 项清单自身 611bde6fdcd43e8b0e83a4d4dbc2ee8105a57991a4c3c21670b62d8b093abb20，复核前整合 267 项清单自身 bf7ed124ae5142b7dd5fcdfbbb8ef3295386453f8b2b1031f2a417b07b7bbf90。依据 AGENTS.md、docs/specs/05_paperflow_v2_redesign.md、docs/specs/M4-收口优化与M5前置计划.md、docs/specs/06_paperflow_stability_plan.md、docs/specs/v2_api_contract.md §11、docs/specs/ui_prototype_v2.html 和负责人附件 §11。

## 三项阻塞

1. 06 最近调用丢失。根目录用 uv run python "$e/Final-Review/calls.py" 复现，$e 为 docs/验收/稳定性改进-第2批-证据。calls.log 记录同一个受控程序和模型，两个临时论文分别用自动发现和绝对路径。两次真实预览、摘要确认、入队、CLI 输入和返回成功均已核实。强刷 options 后，自动为 last_call=null 和 unverified，手动为 succeeded 和 confirmed。agents/tasks.py 第 1677 行把自动路径固定后传给 run_agent，agent_status.record_call 用已改动的配置计算指纹，管理中心用原配置查询。修复须保留执行路径锁定、会话隔离和变更失效。
2. 10 空能力结果被错误标为程序就绪。根目录用 node "$e/Final-Review/visible.cjs" 复现。见 visible.log、image-filter.png。真实桌面后端、生产 Chrome 首次展示六项，点击图片输入，API.runners 为空，管理中心仍将 Codex、OpenCode、Antigravity 标为程序就绪，且同屏显示未发现、无可用路径、身份已确认。AgentCenterTab.tsx 第 269–280、366、427 行把空数组当成旧协议，第 801、1217 行把缺状态等同于身份确认。请明确区分缺字段、空结果、CLI 身份与 HTTP 服务配置，核对筛选后显示的选择与保存动作。
3. 全仓 pytest 独占执行出现 WinError 5。见 run1/pytest.log，tests/test_m2_worktree_merge.py::test_partial_accept_reject_comment_and_undo_via_http 在 undo 阶段 worktree.py 第 1575、308 行发布 index_committed 日志时 os.replace 拒绝访问。既往 Word 回流也发生过同一替换点异常。两用例一起单独复测通过（replace.log，20.56 秒）。当前堆栈无法证明占用者，不能据此归因到特定进程。应保留原子替换与恢复语义，补短暂和持续占用回归。

## 九项范围及证据

|编号|核验与结论|
|---|---|
|06|实际调用状态有上述反例。区分程序、目录、会话和真实调用。|
|07|受控协议生命周期与异常、二次确认、取消、超时、会话复用测试通过。生产页面登录使用受控响应，未操作真实账号登录授权。|
|08|工作区和本机独立配置、命令名、中文空格绝对路径、清空及继承、错程序拒绝回归通过。筛选后的表单另见 10。|
|09|内置只读模式与路径分离、未验证自定义程序拒绝、受限工具回归通过。未向真实模型推理。|
|10|原生路径与冲突检测有覆盖。空能力筛选有上述反例。|
|11|损坏 YAML、确认、修复冲突、DPAPI 备份恢复字节比对及生产页面重建通过。|
|23|主创建及重试、批注组、指标同步、Worktree 和真实 Word 提案评论逐项运行 TestClient 与回环校验。两处 save_only 本地，四个次级操作缺摘要、换模型、换上下文均 409，确认后实际消息与预览一致。旧稿受控 CLI 核对 dry_run 漂移。生产 Chrome 额外核对第 21 行选择、排除图片、主稿改变后再次确认、目标和消息。非浏览器旧客户端创建、重试、旧稿允许省略摘要，CLI 自身后续行为不在输入比对范围。|
|26|探测超时、并发缓存与编辑独立，迟到响应及刷新失败恢复回归通过。|
|27|desktop-pipe.log 单独回归 1 通过，17.50 秒。生产桌面完整诊断、暂停恢复和关闭正常。已初始化 Git 夹具返回 ready，初始空目录返回 uninitialized。|

## 执行记录

run1/environment.log、run1/runs.log 与同名日志记录 PowerShell 7.7、Windows 10.0.26300、Python 3.14.2、Node 26.13.1。冻结 suite.ps1 在 pytest 非零退出后停止。先单独复测上述两用例，再按 continue.ps1 和 continue.log 串行执行其余命令。独立补测脚本失败保留原始输出。

Ruff 和 mypy 77 文件通过。pytest 479 通过、1 失败、0 跳过，1177.22 秒，Starlette 和 httpx 弃用警告各一。Web 类型检查、58 测试及生产构建通过，主包 1099.36 kB 触发 Vite 体积提醒。桌面类型检查、3 测试、tsc 通过。逐条对照 Gemini 原始脚本，正式 verify.cjs 保留原有断言，新增接收方、模型、正文、登录取消、焦点与汇总检查。未以 wait-options 作为通过条件。

chrome1–3 的 e2e-summary.json 和 diagnostics-backend-1440.png 三份齐全。五项检查和 1440×900、760×550 均逐项通过，CSP、pageerror、非预期 console.error 零。三次接收端口 63244、50506、62971，均为 127.0.0.1 的 /v1/chat/completions，model-b2-e2e，消息 1871 字节。三轮用时 56.56、56.09、47.13 秒。上述成功无法覆盖两项独立反例及全仓失败。

另见 direct/e2e-summary.json，保存立即预览并发送，端口 51649，五项和两个视口通过。live.log 本机只读查到 Codex 0.177.4 已登录 9 个目录项，临时空环境未登录仍有 12 项。OpenCode 和 Antigravity 分别列出 69 和 1 项且账号未知，Cursor 命中 Grok 被拒，Claude 缺失。Codex 命令名、绝对路径、清空三种均校验出签名只读能力，协议不变。慢程序 6.213 秒超时，其间文献、图片、主稿分别 8、8、11 ms 返回 200。未改动真实账号，未调用付费推理，未发送真实稿件。结束后再次核对两个清单和差异字节摘要，见 snapshot.log。
