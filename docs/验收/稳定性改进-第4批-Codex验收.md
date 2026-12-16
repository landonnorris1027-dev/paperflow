# 第四批 Codex 独立验收与复核

2026-12-16，Windows，feat/v2-m5，HEAD a30f946383ecbb8bdccc43b145e50bac0f3b2db9，未提交工作区。仅 17、18、19。最终结论 **APPROVE**。第五批未启动。

## 证据与版本

相对本报告的证据根目录为 [稳定性改进-第4批-证据](稳定性改进-第4批-证据/)。Gemini 原报告和原目录保持不变。开工差异 255819 字节，SHA-256 1b99571ecdd74075ebeb414b11a9cd009824b67c72bb249183199f1856d90907，385 项产品和 20 项证据逐一相符。交接文字中 evidence.sha256 摘要不完整，实算 2bd13a35cd249f7bcbd11843f987f7637b1f3b67e84d786868be598ab709aa52 与原 snapshot.json 一致。见 Codex/check.log。

Codex/ 为初验记录，含为进一步修复而主动中止的 2.log 和完整跑通的 final-0 至 final-8。第一次干净复核对 17、19 通过，对 18 给出 REQUEST_CHANGES，原快照不作为准入依据。复现日志见 [before.log](稳定性改进-第4批-证据/Codex-R2/before.log)。下文均使用 [Codex-R2 最终快照](稳定性改进-第4批-证据/Codex-R2/snapshot.json)。

| 核对对象 | 数量 | SHA-256 |
|---|---:|---|
| git diff --binary HEAD | 263630 字节 | 87f963302cfc6e7788a09eb06a5a59b39efa9d833bcfa4776a160363ede26864 |
| product.sha256，含两个未跟踪测试文件 | 385 | 5767e1ff8c7f644413c7d5799709d3ad88f1de3f08428f1164a159fffa43f753 |
| dist.sha256 | 9 | 8ccafe114f31c964810c2c7e8df2019007e884e6e3b6206c3008ac4859f9236b |
| evidence.sha256 | 34 | d3199c66e08eef57799482f55d3dbd046356096c6cf88a91043f0fd662b84d0a |
| snapshot.json | 1 | eb03ae6f96633358f0db19149ac7e8cda1b7931c2f95c5b79b094c2a332361a0 |

## 逐项验收

| 编号 | 反例与修复 | 最终验证 | 结论 |
|---|---|---|---|
| 17 | 指定文献省略列表时可能扩大到全库，切换范围或工作区可能保留早先的响应和查询词。api/search.py 限定空选集，ReferenceSearch.tsx 清理状态并隔离旧轮询。engines/search.py 将页文本变化纳入并发检测。 | tests/test_search.py 中交错建库、改页及无关表写入分别拦截、拦截、放行。tests/test_stability_four.py 与 probe.py 覆盖空库、缺 PDF、旧大纲及兼容稿 422、范围冲突、建库和 stale 强制重建。生产 Chrome 写作页点入 Smith2024 第 2 页并显示原文匹配，设置分别实测全部、章节、指定。 | 通过 |
| 18 | 两张表都有 Alpha Accuracy，First 92 配置 % 和 mean，Second 71 未配置时，明确写 Second 和未指表的声明均误绑 First。audit_async.py 先保留所有候选，核验与覆盖率共用同一提取和定位过程，按句区分相同位置。metrics.py 计入无效值和空格。 | test_missing_metadata_cannot_hide_competing_table 对 71、N/A、空值均验证 1/3 覆盖，未指表为歧义，Second 跳过，First 通过。test_task18 精确核验裸 CSV 0 覆盖且通过率为空，PATCH 后中文紧邻、逗号前置、F1 和物理单位合计 6/7 覆盖、5/6 通过。浏览器 2/2 比对、1/2 通过，0.92 与 92% 冲突。 | 通过 |
| 19 | 授权缺哈希、替换任务、伪 MIME、路径与工具范围不严，预授权可能被计入实际授权。core/agent_runner.py、agent_protocol.py、agent_status.py、agents/tasks.py、cli.py、mcp_server/server.py 补发前校验、受限只读工具、授权固定、脱敏及实际调用记录。 | 六引擎能力及过滤、Codex --image 与 localImage 参数、OpenCode 和 Antigravity 受控 ACP 调用及未调用、过期、撤销、跨工作区、越界、内容漂移和 10 MiB 上限均有回归。probe.py 实传两张同题异像素 PNG，解码逐字节相同。选图、模型、接收地址变更均 409，原图被改由 test_task19 验证。未调用工具时 tool_invoked 为 false。 | 通过 |

## 完整串行验证与边界

在仓库根设置 FASTEMBED_CACHE_PATH 为 D:\AppTemp\T3Code\fastembed_cache。临时论文、本地索引、虚构凭据、受控进程与回环 HTTP。原始命令、退出码与秒数见 [final.log](稳定性改进-第4批-证据/Codex-R2/final.log)，依次对应 final-0.log 到 final-8.log。所有退出码为 0。

| 命令 | 结果 | 秒 |
|---|---|---:|
| uv run ruff check src tests | 通过 | 0.10 |
| uv run mypy src | 77 文件通过 | 1.01 |
| uv run pytest -q | 513 通过，0 跳过，2 条弃用警告 | 1026.39 |
| npm --prefix web run typecheck | 通过 | 5.79 |
| npm --prefix web run test | 65 通过 | 9.51 |
| npm --prefix web run build | 通过，有大包提醒 | 9.87 |
| npm --prefix desktop run typecheck | 通过 | 1.23 |
| npm --prefix desktop run test | 3 通过 | 8.52 |
| node e2e_batch4_cdp.mjs（脚本在 Codex-R2 下，从仓库根按完整路径执行） | 生产 Chrome 和真实后端通过 | 45.07 |

[Chrome 记录](稳定性改进-第4批-证据/Codex-R2/e2e_summary.json) 与 [8 张截图](稳定性改进-第4批-证据/Codex-R2/screenshots/) 已逐张核对。1440×900 验证主流程，760×550 检查抽屉、任务溯源和横向溢出。Tab 焦点移到 BUTTON。控制台、页面、CSP 错误均 0，截图时可见文案扫描未发现总纲禁词、Emoji、图片数据串和测试密钥。回环收到红图摘要 92483f892149edd656191a03d99074335d3c3dae95612cddd719104364784a6a。双图及重建另见 [probe.log](稳定性改进-第4批-证据/Codex-R2/probe.log)。测试只证明程序传输与授权行为，未用公网商业模型验证视觉理解，未改真实登录状态。含图兼容接口回复在脱敏后集中交付，首段呈现可能延后。

## 最终独立复核

第二个不继承对话的 Codex 会话在主会话暂停写入期间核对本报告所列最终差异和全部三份清单，独立复跑后端专项 30 项、前端专项 3 项及 probe.py，另以反向导入、两行同名指标、完整列元数据验证 1/3 覆盖、已比对通过率 100%。全仓 DoD 和 Chrome 由复核者核对归档。最终明确 APPROVE。批准后仅增补报告及归档摘要。
