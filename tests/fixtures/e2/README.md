# E2 controlled Agent fixture

`fake_agent.py` is a real child process used to exercise the E2 runner without a
network or a logged-in model. Modes:

- `body` / `body-file`: emit a valid marked slot body on stdout or `--output`.
- `candidate-draft`: emit a complete valid draft with the target body replaced.
- `other-slot`: emit a complete draft that also changes the Chinese slot body.
- `tamper`: emit a complete draft whose protected topic sentence was changed.
- `fence`: emit a body containing a slot fence line.
- `unauthorized`: emit a body citing an unauthorized key.
- `raw`: emit an unmarked body for `output_format: raw`.
- `fail`: write stderr and exit 7.
- `sleep`: sleep past the configured timeout.
- `no-output`: exit 0 without writing the configured output file.

Tests build `.paperflow/runtime.yaml` with `sys.executable` and this script so the
command is a real `subprocess.run(..., shell=False)` invocation.
