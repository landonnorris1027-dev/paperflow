# F1 migration fixture

This workspace is a small, deterministic paper used by
`tests/test_migrator.py` and the manual F1 acceptance run:

- `draft_md/draft.md` contains a numbered equation, a figure, a table, two
  citations and `\ref`/`\eqref` cross-references.
- `refs/references.bib` supplies both citation keys.
- `figures/demo.png` is a generated 64x32 RGB image, not third-party artwork.
- `elsarticle-pandoc.tex` in the parent directory is the Pandoc template. The
  document class comes from the installed `elsarticle.cls` (Elsevier's real
  article class, LPPL).

The unresolved-reference regression appends `\ref{fig:missing}` to the draft.
The migration must then report the generated `main.tex` line and leave
`markdown_source_of_truth=true`.
