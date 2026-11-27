# D2 Word review fixture

This fixture contains the Markdown/outline source, a D1 baseline, and DOCX files
saved by Microsoft Word 16.0 after adding real comments and tracked revisions.

- `prewrite/outline.yaml` and `draft_md/draft.md` are the workspace source.
- `baseline.json` is the D1 export baseline generated from the source.
- `reviewed.docx` is a Word-saved copy with:
  - a cross-slot comment spanning `results_a` through `results_b`;
  - a comment on `results_b` asking to replace `stable` with `unchanged`;
  - tracked replacements in `results_a` and the locked `topic_sentence`;
  - a tracked insertion `also ` inside `results_b`;
  - a tracked deletion in `results_b`;
  - a tracked replacement in the locked `results_b` closing bridge.
- `reviewed_no_bookmarks.docx` is the same Word-saved review with the
  `pf_slot_*` bookmarks deleted in Word. It exercises fuzzy fallback and an
  intentionally ambiguous comment.

The DOCX files are binary fixtures produced by Word, not reconstructed OOXML.
