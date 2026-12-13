$ErrorActionPreference="Stop"
$env:PYTHONUTF8="1"
$env:UV_OFFLINE="1"
$env:PAPERFLOW_OFFLINE="1"
$r=$PSScriptRoot
$e=(Get-Item $r).Parent.Parent.FullName
$f="$e/Final-Acceptance"
function Invoke-ReviewFlow($Name,[scriptblock]$Action){
    $clock=[Diagnostics.Stopwatch]::StartNew()
    & $Action *> "$r/$Name.log"
    $code=$LASTEXITCODE
    "$Name exit=$code elapsed=$($clock.Elapsed) $Action" | Tee-Object -FilePath "$r/flows.log" -Append
}
Invoke-ReviewFlow desktop-pipe {uv run pytest -q tests/test_stability_two.py::test_desktop_capabilities_with_open_control_pipe}
Invoke-ReviewFlow immediate {node "$f/immediate.cjs" "$r/direct"}
Invoke-ReviewFlow visible {node "$r/visible.cjs"}
Invoke-ReviewFlow calls {uv run python "$e/Final-Review/calls.py"}
Invoke-ReviewFlow live {uv run python "$e/live.py"}
Invoke-ReviewFlow natural {node "$r/natural.cjs"}
Invoke-ReviewFlow switch {node "$r/switch.cjs"}
Invoke-ReviewFlow receiver {uv run python "$r/receiver.py"}
