# D1 Word export fixture

Two slots with deliberately similar prose:

- `results_a` ends with `... the southern basin remained stable.`
- `results_b` ends with `... the southern basin remained stable in the second year.`

The visible text outside the slots includes a heading, an advisor context
sentence, a bridge between the two similar paragraphs, and a closing sentence.
The fixture is used to verify that the exported DOCX keeps the visible Markdown
text, writes `pf_slot_results_a` / `pf_slot_results_b` bookmarks around the
correct paragraphs, and stores the protected-text baseline without modifying
the source draft.
