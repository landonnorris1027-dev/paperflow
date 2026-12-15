# 第三批 Codex 独立初验与直接修复记录

2026-12-15，Windows，feat/v2-m5，HEAD 9d15fb02bb999c0af7c8200acb87f6230287f8e4。此报告仅记录初验和修复复测，不作为独立批准。最终快照见同目录 snapshot.json、product.sha256 和 evidence.sha256。后者包含报告与构建摘要，排除自身。产品清单在 Gemini 362 项基础上补入缺少的 specs 文档。未提交或推送。

## 交接核对和复现

baseline.log 记录 Git 状态及 Python 按原始字节检查的结果。起点差异 235320 字节，摘要 3a31bd382556238a8167be4fb1def23e39703c4e6c505fac9511f46e1508d38d。产品 362 项、证据 17 项、构建产物与 Gemini 交接全部一致。probe.py 的前后对照见 before.log、after.log。第三批契约补入 docs/specs/v2_api_contract.md §12。

|编号|初验发现与修复|最终复测|
|---|---|---|
|12|预览显示分段但执行计划缺失纯文本开关，原故障注入依赖全局请求序号。改用确认时冻结的逐段提示词，逐个校验摘要。修复否定删改误判、空响应、无标题末段和空白分段。|tests/test_stability_three.py 中 test_task12 两项和另两项边界测试。回环覆盖长稿、三文件、缺章、空结果、单段重试与持续失败，直接 CLI 修改混合换行文件。第二段重发一次，失败保留首段完成记录与原稿字节。验证部分拒绝、全部拒绝、同期编辑、采纳和撤销。|
|13|多文件缺路径会默认取首文件，旧章节可能覆盖选区文件，选区附近正文还会混入请求，预览出错无法触发人工重选。现要求文件归属明确，保存后按版本重锚，错误弹窗回到编辑器。|test_task13 和 stabilityThreeUi.test.tsx。重复、文件缺失、无文件归属、删除、相同偏移上下文改变均暂停，重选和重启保留父子关系，模型或正文漂移 409。Chrome 输入 Bravo and 后实际顺序 save → preview，Alpha 从 94..99 移到 104..109，整个回环请求无 Bravo。|
|14|只含 manuscript 的有效工作区未登记实例，心跳超时会误收活进程。补充状态初始化、PID 核对、终态写入保护与日志保护。|test_task14 和 test_batch3_fresh_manuscript_and_live_pid。两个真实进程同时启动、正常退出、强杀、两恢复者竞争、旧令牌及原令牌迟到写入、多工作区和损坏库关闭均通过。|
|25|普通 token 赋值未被遮蔽，历史列表误查 worktrees，已拒绝任务仍显示候选。改用 worktree_tasks，区分部分处理、已拒绝和已清理。防止异步详情或旧筛选快照插入无关历史。|test_task25、test_task12、Web 专项与 Chrome。55 条历史、6 类引擎、3 种终态、插入后续页、跨页组合搜索、脱敏与重启回看。生产页面加载 52 条种子记录并核对拒绝后保留结果且无 Diff。|

## 最终验证和边界

在仓库根用 python 加本目录 run.py 和 target、dod 参数依次运行。脚本逐项记录工作目录、命令、时间和退出码。使用 D:\AppTemp\T3Code\fastembed_cache 已有权重及隔离 pytest 临时目录，pytest 独占。target-logs.log 和 target-receiver.log 各 1 项、target.log 13 项和 target-ui.log 2 项通过。最终 18:59 起完整串行运行，ruff.log、mypy.log（77 个源文件）、pytest.log（498 通过，0 跳过，2 条依赖弃用警告），web-typecheck.log、web-test.log（62 通过）、web-build.log（大包提示），desktop-typecheck.log、desktop-test.log（3 通过）、desktop-tsc.log，退出码均为 0。

chrome.cjs 基于交接脚本扩展，加载最终 desktop/dist/backend 和 web/dist，真实 Chrome 158.0.8127.108、双本地服务、合成稿件与本地 HTTP 回环。chrome.log、e2e_summary.json 和四张 PNG 记录 1440×900 核心交互、760×550 布局与键盘导航、第二批设置和探测、全文 Diff、采纳撤销、历史、选区及双实例。CSP、console.error、pageerror 均为 0。强杀、CAS、漂移、负例和分段请求由独立进程、API 与界面自动化分层覆盖。未使用真实付费账号、未外发论文，未做安装包或全部引擎真实联网推理。进程存活判据偏保守，PID 被复用可能延迟恢复。删减意图为规则判断，仍需作者核对候选。

round1 保存旧轮结果。早期 desktop-tsc-initial.log 为验收脚本 Windows 启动路径错误，chrome-initial.log 为窄屏焦点未指定起点。已改为按 desktop 目录定位程序并从导航验证 Home、Tab、Shift+Tab。首轮通过后通过截图发现已拒绝任务误标，修复后重新执行上述全套。仅以本目录最终同名日志为准。


## 第一次独立复核后的直接修复与复测

review1/verdict.md 记录第一次独立复核的 REQUEST_CHANGES，review1 归档对应的 493 项测试轮。下列问题已在新快照修复。第一轮复核后串行复测为 12:19–12:41，全仓 495 项通过，无跳过，Web 62 项、Desktop 3 项及双视口生产 Chrome 全部通过，详情见 review2 中原始日志。

- 12 的 test_batch3_mixed_anchor_coverage 用真实回环、临时论文和 Git 复现保留两端锚点却删掉中间 Methods。章节识别复用 parse_file_sections，分别按次数核对显式锚点和普通标题。未授权丢章失败，显式删除能生成带提示的候选，两次主稿均未变化。
- 13 的 test_batch3_legacy_retry_and_history_error_redaction 复现旧选区 11..16 回传问题。旧任务缺原文或版本时，App 在预览前要求人工重新选择。后端拒绝回传旧偏移、缺版本与不匹配的原文，四次拒绝均无外发。只有提交当前文件、版本与所选 Alpha 才成功，父任务保留。Web 专项也断言预览调用数没有增加。
- 25 复用同一测试，覆盖旧失败任务中消息、提示、嵌套对象与数组内的独立敏感字段。列表、详情和父子任务均脱敏，非敏感布尔字段保留。
- 14 重跑原进程级回归。复核后产品改动限于 v2_api_contract.md、agents/tasks.py、drafting.py、App.tsx 与前后端两份第三批测试。与本轮开跑时的差异摘要一致。

## 第二次独立复核后的直接修复与复测

review2/verdict.md 记录第二次独立复核的 REQUEST_CHANGES。13、14、25 通过，12 原有判断未拦截仅剩锚点的空章。针对该问题，按编辑器解析的章节及同名出现次序，逐章比较非空正文，排除标题、锚点、空白和 HTML 注释。明确删除对应章节才按请求放行并提醒，原本为空的章节可保持为空。章节仅剩很少文字时增加逐章大幅删除提醒。这是结构检查，不判断模型返回的语义是否等价。

- test_batch3_reject_emptied_chapters_before_diff 通过本地 HTTP 回环检验五次真实任务。仅剩锚点、锚点和标题、只有标题或只补一条注释均失败，主稿 CRLF 字节保持不变，无可审阅 Diff。显式 Delete Methods 成功并有提醒，原空章 Future 未误报。
- test_batch3_unanchored_and_duplicate_section_bodies 验证同名普通标题、原空章及跨章节删除意图。专项 12 项和 Web 2 项通过。该轮 12:48–13:10 完整串行回归 497 项通过、0 跳过，前端 62 项、桌面 3 项和生产浏览器所有检查通过。该轮已归档至 review3，diff 与开跑时相同。第二次复核后仅改动 drafting.py、test_stability_three.py、v2_api_contract.md。

## 第三次独立复核后的直接修复与复测

review3/verdict.md 记录 REQUEST_CHANGES。此前版本的两项复核问题及本次 Chrome 新发现的一项问题均已补回归。

- 12 仅把明确以章节名或章节键为删除对象的中英文命令作为整章授权。test_batch3_mixed_anchor_coverage 对同一缺章候选逐条发起 10 次任务，7 条普通润色、局部删改、否定或保留指令返回 ERR_AGENT_OUTPUT_INVALID，3 条明确整章删除指令成功并告警。每次主稿保持原始字节。复杂句式可能被保守拒绝，请拆成明确指令。
- 13 选区优先于全文章节标签，模型提示也明确仅操作选区。Web 专项覆盖同时带章节标识与选区。生产 Chrome 断言侧栏及弹窗范围，e2e_summary.json 记录原任务 94..99、重锚 104..109 和两次请求的实际 Alpha。
- 25 首次重跑在清除筛选后未见 50 条首页，见 pagination-chrome.log。固定第二次详情读取晚于清除筛选的次序，复现旧任务插回首页，见 late-detail-before.log。详情缓存独立更新，只有未结束的新任务事件能向无筛选列表补入新行。原断言保留，late-detail-after.log 及 target-ui.log 验证 53 条数据首页仍为 50 条且可继续查看旧任务。生产重新验证清除后 50 条、翻页后 52 条。
- 14 进程级回归、双服务横幅和正常退出再次通过。17:11–17:40 完成专项、全仓串行 DoD 及 Chrome。本轮同名日志、截图和清单归档至 review4，开跑及结束差异均为 255338 字节，SHA-256 200e2c6947742695845fde98f3905ae56b65907e1ac4b56c72bc9da40e2ca3b2。冻结后独立复核结论由独立会话回复。

## 第四次独立复核后的直接修复与复测

review4/verdict.md 记录 REQUEST_CHANGES。12、14、25 通过。13 复现了原稿两处长句相同，改写目标后误选另一句。现对长短选区都校验可用的邻近上下文，新增可选 occurrence_count 由后端从同一文件计算，出现次数减少时要求作者重新选区。模型、JSON Schema、Web 类型和契约同步更新。如果改的是另一处相同文字，也会保守地请作者重选。

- test_batch3_selection_surviving_duplicate_is_not_the_target 用临时 Git、TestClient、本地 HTTP 回环复现原例。原选区 45..72。改写 Alpha 句后带计数和旧版无计数的预览、带原摘要重试均为 409 ERR_SELECTION_RELOCATE_REQUIRED，只有初始一次回环派发，主稿无额外改动。两段完整互换时按上下文命中移动后的 Alpha 句。
- 首次全仓重跑 497 通过 1 失败。pytest-receiver-drift.log 和 receiver-drift.log 记录同步 Diff 测试中发送前指纹变化，无法从摘要反推具体变动。测试替换了执行器但原本仍使用实时 Codex 配置文件的元数据。只在该用例中隔离 CODEX_HOME，保留原断言、生产指纹校验和漂移拒绝。专项及全仓均通过。
- 18:24–18:50 完整串行复测，498 项后端、62 项 Web、3 项桌面及生产 Chrome 双视口通过。该轮同名日志和清单已归档至 review5。开跑及结束差异均为 257184 字节，SHA-256 d8b2279e3d844f3e643bd6987a9ee0bff23632115355a4fc9c6d322b7ccf95a9。独立复核在冻结后只读执行，结论在会话中交付。

## 第五次独立复核后的直接修复与复测

review5/verdict.md 记录 REQUEST_CHANGES。12、13、14 通过。25 修正带闭引号的 Authorization、refreshToken、authToken 等字符串漏遮蔽，日志、预览及嵌套错误复用敏感键模式。检索 instruction、summary、result_preview 时也先遮蔽，避免命中数暴露原敏感值。规则覆盖已知形式，不能识别任意无标记密文。

- 真实子进程测试 test_task_failure_redacts_secrets_and_cleans_worktree 检查落库日志和错误。target-logs-env-collision.log 记录新增普通诊断行断言最初受夹具环境值 fail 影响，failure 被部分遮蔽。将夹具环境值与诊断行区分，仍用命令参数 fail，保留全部原断言，并增加至少四条遮蔽标记检查。target-logs.log 通过。
- test_task25 在 55 条历史中注入引号和驼峰键的模拟凭据，重启前后确认日志及预览不泄漏，普通输出可见，搜索敏感值返回零条，原关键词与跨页查询正常。
- 18:56–19:23 完整串行复测，498 项后端、62 项 Web、3 项桌面及生产 Chrome 双视口通过，git diff --check HEAD 通过。开跑及结束差异均为 259927 字节，SHA-256 840e3233b4c73c5976767e15aa978c96f3399c051dfbb2abd98e61a0a333d521。以本目录最新同名日志、截图和清单为准。冻结后只读复核，结论在会话中交付。
