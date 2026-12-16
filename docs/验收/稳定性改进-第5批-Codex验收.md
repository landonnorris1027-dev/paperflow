# 第五批 Codex 初验、修复与复测
2026-12-16 Windows 本机。仅 15、16、20。初验修复者不自批，独立结论另见同级证据目录的批准归档。所有下列日志和脚本位于 稳定性改进-第5批-证据/Codex/。

## 输入与复现
分支 feat/v2-m5，HEAD a30f946383ecbb8bdccc43b145e50bac0f3b2db9。第四批 Codex-R2 三份清单、快照和批准归档与交接值一致。第五批 Gemini/snapshot.json 为 4c26f8780e857106ccd6c5b9f2b890484a10a50095f9c007c65890ee7cdeb526，原差异 468303 字节，b2ce12bb0ee29b5493a3dc35ab0a0fe11a1f3084d9e1380013762c461320e968，逐文件核对 389 项含 6 个未跟踪产品、9 个构建和 38 项证据。保留历史证据。未见并发产品写入。原专项 4 通过见 baseline.log，原始三个问题的反例见相邻 Gemini/before_15.log、before_api.log。复测脚本 run.py 以参数 1 执行全套、9 仅执行 Chrome，重跑须先复制到同层新目录并改脚本输出目录，避免覆盖原始证据。

| 编号 | 输入与观察 | 修复和回归 | 实测与边界 |
|---|---|---|---|
|15|原入口先导出后保存。检查发现无法确认新哈希时还会回退到旧属性，冲突恢复有旧闭包风险。|web/src/components/workbench 下 WordExportModal、LatexExportModal、ExportGuardPanel 要求准备成功提供哈希，恢复后使用新渲染的回调。web/src/test/stabilityFiveUi.test.tsx 补无哈希反例。|tests/test_stability_five.py 的分章、409、冻结后磁盘变化与回流均通过。真实 Chrome 连点两次，注入首次保存 422、两次 PUT 各延迟 1.2 秒，失败无 POST，重试 1528 ms 后仅一次 POST，解包含最后输入。外部冲突重载、标准 OOXML 修订导入、Diff 采纳及撤销恢复通过。见 e2e_audit.json、shot_15*。|
|16|before.log 复现截断 50 字节 JPEG 和保留媒体但改为 link 的 DOCX 被误判。基线缺少 export_status。|figures.py 解码像素，engines/word_bridge.py 只计内部 image 关系与真实嵌图并保留缺图行号，core/models.py 与 word_export_baseline.schema.json 同步。test_16_truncated_jpeg、test_16_link_is_not_embedded 修后通过。|两张图三次嵌入，移动、删除、损坏、重复引用、显式非完整占位、重新关联与新媒体哈希通过。e2e_*.docx 经 python-docx 打开。未做 Microsoft Word GUI 人工修订。|
|20|原实现先改条目再写文件，存储失败会留下错误写回。|agents/tasks.py 先持久化候选，engines/rebuttal.py 以事务关联并校验版本。拒绝独立和条目歧义、空回复，写回前检查取消。test_m5_runner_rebuttal.py 核对作者并发修改及保留文件，test_20_during_generation 覆盖两轮同序号、删除、取消、存储失败和生成失败重试。|lifecycle.log、target.log、e2e_audit.json。两入口各 15618 字符，目标外条目未改。新 Python 进程读取历史任务、SQLite、两份文件及导出草稿信逐字一致。e2e_rebuttal_*。使用回环模型，非真实付费账号；未重启桌面外壳。|
 
## 真实交接与回归
Pandoc 3.14、elsarticle 3.5 (2026/01/09)，模板 c2181dfb79285482c3f964140d3d240ecf93a27342d833b3ff475424986d0334。公式/图/表/引用/交叉引用 1/2/1/1/2 前后一致，无差异位置。latexmk 退出 0，未定义引用、缺键、警告和错误均为空。check_outputs.py 核对实际模板、类、PDF、日志哈希、submission/journal 指向 10d71e60a61d5024ff01d39b1a306401b9f93239 和 Git 中 main.tex。Papilot 0.10.4 实际 http-open 成功。启动参数、类指纹、源哈希及门禁见 e2e_migration_report.json，保留 journal.pdf、e2e_migration_main.tex、e2e_migration_compile.log。仅该临时目标期刊通过，其他期刊需独立验证。

summary.log 记录本地时间、命令、退出码与秒数。首次 Ruff 新测试行长问题见 initial_ruff.log，拆行后完整独占串行 dod1–9.log 全绿。Ruff、mypy 77、pytest 523 通过零跳过（两条依赖弃用提示）、Web 类型/69 测试/构建、Desktop 类型/3 测试。生产 Chrome 61.03 秒，1440×900、760×550、键盘焦点循环、Escape、存储检查通过，未观察到 console/page/CSP/服务错误、禁用术语、Emoji、图片数据或明文密钥泄漏。覆盖限于脚本检查的页面与存储。最终清单与字节级差异见 snapshot.json。未进入第六批。
