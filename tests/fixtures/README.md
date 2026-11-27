# B1 文献导入夹具

`bbt_export/` 使用 Better BibTeX 官方仓库中的真实导出夹具：

- `library.json` 是 `test/fixtures/export/Better BibLaTeX.010.json` 的副本（Windows CRLF 换行）
  （单一 `conferencePaper` 条目，含 `citationKey` 与 `attachments` PDF 路径）。
- `references.bib` 是对应的 `Better BibLaTeX.010.biblatex` 原样副本，提供
  `bibtex_raw` 的逐字原文。
- 原始夹具来自
  <https://github.com/retorquere/zotero-better-bibtex>，按 [MIT License](better-bibtex.LICENSE) 使用；
  这些官方测试夹具用于验证 BBT JSON 的 `config`/`items`/`citationKey`/
  `creators`/`attachments` 字段，而不是在测试代码里 Mock 一个列表。

`attachments/` 下的 PDF 是本项目用 PyMuPDF 生成的两页合成 PDF（不是原论文
PDF，无第三方版权内容），放在官方夹具引用的附件路径上。第 1 页只含
`PAGE-ONE-TOKEN`，第 2 页只含 `PAGE-TWO-TOKEN`，用于核对物理页与按需渲染。
PDF 的 SHA-256 为
`fa314a63e73c0ecffbc64fde5f8021770e22ba7f70b4535aeb2d2cab17f3605a`。

该目录是测试夹具，不是用户论文数据；测试会把整个目录复制到临时工作区，确认
导入只读、不修改源 PDF。

`c1/` 是 C1 锁定实验清单夹具：`artifacts/results_manifest.json` 包含四个指标，
`threshold_summary.csv` 提供可读的来源表；测试只复制 `artifacts/` 并走真实的
注册、锁定、MCP 查询与资产卡比对路径。详见 `c1/README.md`。

`word/` 是 D1 双槽位 Word 导出夹具：`prewrite/outline.yaml` 声明 `results_a` 与
`results_b`，两段正文高度相似；测试用真实 Pandoc 生成 DOCX，核对可见正文、
`pf_slot_*` 书签范围、保护区哈希与导出基线。详见 `word/README.md`。

`word_review/` 是 D2 真实 Word 回流夹具：`reviewed.docx` 与
`reviewed_no_bookmarks.docx` 由 Microsoft Word 16.0 添加真实批注和修订后保存；
测试核对跨段批注、锁定句更新、书签丢失回退、unmapped 保留和导入只读。详见
`word_review/README.md`。

`e1/` 是 E1 槽位编译夹具：两个槽位分别使用 HTML 与 LaTeX 围栏、声明英文和中文
主语言，锁定首尾句位于围栏外。测试改写字数/字符边界、CRLF 与保护区篡改场景。
详见 `e1/README.md`。

`e2/fake_agent.py` 是 E2 的真实子进程夹具：通过 stdin/文件接收提示词，覆盖正常
正文、完整候选稿、保护区篡改、围栏混入、超时、非零退出和缺失输出文件。详见
`e2/README.md`。

`f1/` 是期刊迁徙夹具：`workspace/` 内含包含公式、图、表、引用和交叉引用的
Markdown 样例、BibTeX 与 64×32 PNG；`elsarticle-pandoc.tex` 是 Pandoc 模板。
测试使用本机 Pandoc 3.14、MiKTeX 的 Elsevier `elsarticle.cls` 3.5 和 `latexmk`。
详见 `f1/workspace/README.md`。
