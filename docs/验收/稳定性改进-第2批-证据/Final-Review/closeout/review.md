# 第二批独立复核

**REQUEST_CHANGES**。08 与 23 存在同一项阻塞。仅在本目录写入复核材料，未改产品、测试及过往证据。复核前后快照一致，见 snapshot.log。依据 AGENTS.md，docs/specs/05_paperflow_v2_redesign.md、M4-收口优化与M5前置计划.md、06_paperflow_stability_plan.md、v2_api_contract.md §11、ui_prototype_v2.html、两批记录及负责人要求第十一节。

## 可重复的跨引擎模型污染

生产 Chrome 1440×900，真实桌面后端，空白临时论文。打开设置的 AI 引擎页，选择 Codex 并保留模型为空，点击在线探测，随即通过引擎卡片切到 OpenCode。OpenCode 模型原为空。Codex 返回后，引擎选框仍为 opencode，但该模型输入框变为 gpt-6.3-astra。该值来自上一次 Codex 探测。没有点击保存、登录或发起推理。已确认界面污染，未声称发生真实误发。

- 根目录执行 node "$r/natural.cjs" 原速复现，无网络拦截。见 natural.log、natural.png，退出 1。
- node "$r/switch.cjs" 通过 route.fetch 原样保留真实响应，切换后释放响应，9 个模型，重复出现同一结果。见 switch.log、switched.png，退出 1。$r 指本目录。修复后应将脚本复制到新目录，避免覆盖旧证据。
- web/src/components/workbench/AgentCenterTab.tsx 第 1098 行卡片在探测时仍接收点击。第 519 行切换仅重置登录请求。第 546–580 行 runProbe 在 await 后无当前引擎和代次校验，第 558 行使用旧闭包的空选择写入新表单，提示也越过切换。buildSavePayload 会读取这个模型。需要确保过期探测无法覆盖当前模型、状态、错误或凭据选择，同时核对保存、刷新时的切换和同引擎切回。现有测试覆盖 options 刷新及登录迟到，遗漏独立 probe 响应。

## 独立核对

|编号|结果|
|---|---|
|06|真实只读探测 Codex 已登录 9 模型，临时空环境未登录仍返回 12。OpenCode、Antigravity 账号未知且模型数 69、1，Cursor 身份错配、Claude 缺失。calls.log 中受控 CLI 自动和手动路径都返回 succeeded、confirmed，接收程序及正文一致。错误分类、切换会话失效有测试。|
|07|受控协议覆盖已有会话、设备及浏览器流程、取消、拒绝、超时和退出，生产界面二次确认及取消通过。没有真实新授权。|
|08|后端命令名、绝对路径、空格、清空、继承和错程序拒绝通过。前端切换存在上述反例。|
|09|live.log 中三种路径均保持 exec 和签名只读能力，测试覆盖自定义程序拒绝与工具限制。|
|10|六项发现、空图片筛选回显一致，visible.log 及 image-filter.png。实际路径与冲突、仅有启动器处理已核对。|
|11|损坏配置仍可发现，未确认及版本冲突不覆盖，DPAPI 备份和故障回退、生产界面重建验证通过。|
|23|创建、重试、批注、指标同步、Worktree 和 Word 评论分别通过 test_stability_two.py 中的回环校验。HTTP 消息等于预览，两处 save_only 无推理，次级四项缺摘要、改变模型和上下文均拦截。浏览器创建、重试、旧稿要求摘要，非浏览器旧客户端兼容。旧稿 dry_run、模板固定模型和参数、漂移及实际输入回归通过。保存刷新后立即发送和旧 options 迟到回归通过，另见上述 probe 反例。|
|26|慢探测 6.158 秒期间，文献、图片和主稿 8、7、13 ms 返回 200。缓存、并发、强刷和不阻塞编辑有测试。|
|27|桌面控制管道保持打开，真实 Git 工作树、pause 及 stop 用例通过，生产 Chrome 全诊断及暂停、恢复和关闭通过。缺可选依赖仍可编辑。|

## 运行记录

run/environment.log、run/runs.log 及各项同名日志记录串行完整 DoD 的环境、命令、耗时和退出码。Ruff、mypy 77 文件、独占 pytest 485 项通过，1207.56 秒，Starlette 与 httpx 两项弃用提示。Web 类型、59 测试、生产构建通过，主包 1099.88 kB 有体积提醒。桌面类型、3 测试、tsc 通过。无跳过，未复现 WinError 5。

逐条比对 Gemini 与 Final-Acceptance/verify.cjs，原断言保留，新增真实接收方、正文及分项强断言。未使用 wait-options。run/chrome1–3 三轮 56.30、49.41、59.30 秒，另有 direct 57.14 秒保存后直接发送。四份 e2e-summary.json 均核对五项 passed、1440×900 和 760×550 通过、CSP、console.error、pageerror 均零。三轮均有 diagnostics-backend-1440.png。接收方均为 127.0.0.1 的 /v1/chat/completions，端口依次 50459、62046、62953、51068，模型 model-b2-e2e，各 1871 字节。见 flows.log 和对应脚本、日志。流程分项退出码以 flows.log 为准。

没有操作真实账号登录、发送真实论文或调用付费模型。受控授权不证明真实官方授权完成，CLI 输入比对不覆盖其后续网络行为。本复核只适用于 snapshot.log 对应快照，修复后须重新完整验收并独立复核。
