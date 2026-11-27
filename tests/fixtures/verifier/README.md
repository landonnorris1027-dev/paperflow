# B3 verifier fixture

`trap2024` is a two-page synthetic PDF generated with PyMuPDF and DejaVuSans.
It contains, on the same physical page:

- `1.2%` in the primary window and `12%` in a separate control sentence;
- a cross-line `inter-` + `annual` word;
- a Unicode minus `−0.5%`.

Page 2 contains:

- a negated claim (`did not reduce`);
- `12 mg` and `12 g` in different sentences for unit-warning tests.

The PDF is public test material, not a real paper. Its SHA-256 is
`b8d0ae6147e225a6a96a093d3047aeb3770998dfad047d67f5e6f880ec40394f`.
Import it with the normal `pf refs import` path; source files are read-only.
