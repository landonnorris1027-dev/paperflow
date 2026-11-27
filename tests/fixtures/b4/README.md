# B4 MCP fixture

- `prewrite/outline.yaml` binds slot `discussion_1` to `trap2024`.
- `draft_md/draft.md` contains the matching unique fence pair and one authorized
  Pandoc citation.

The literature/PDF source is `tests/fixtures/verifier/`; B4 tests initialize a
workspace, import that fixture, add a decoy reference for authorization checks,
build the local index, and copy these outline/draft files into the workspace.
