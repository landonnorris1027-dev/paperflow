# E1 outline compile fixture

A compact two-slot workspace used by `tests/test_outline_compile.py` and
`tests/test_outline_cli.py`:

- `english_slot` uses HTML fences, declares `language: en`, and cites
  `alpha2020`.
- `chinese_slot` uses LaTeX fences, declares `language: zh` with an explicit
  `word_budget: 450`, and cites the same key.
- Topic and closing sentences sit outside the fences so they are covered by the
  protected-text baseline and excluded from the slot budget.

Boundary tests rewrite only the fenced bodies and the protected text; the
checked-in fixture stays small and readable.
