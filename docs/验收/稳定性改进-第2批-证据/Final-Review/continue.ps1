# Independent continuation after the frozen suite stops at a non-zero pytest result.
$ErrorActionPreference = "Stop"
$env:PYTHONUTF8="1"
$env:UV_OFFLINE="1"
$env:PAPERFLOW_OFFLINE="1"
$root=(Get-Location).Path
$dest=$PSScriptRoot
$f=Join-Path (Split-Path $dest) "Final-Acceptance"
function Invoke-ReviewStep([string]$Name,[scriptblock]$Check) {
    $timer=[Diagnostics.Stopwatch]::StartNew()
    $command=$Check.ToString().Trim()
    $line="$(Get-Date -Format o) $((Get-Location).Path) $command"
    Add-Content "$dest/continue.log" $line -Encoding utf8
    & $Check *> "$dest/$Name.log"
    $code=$LASTEXITCODE
    $line="$Name exit=$code elapsed=$($timer.Elapsed)"
    Add-Content "$dest/continue.log" $line -Encoding utf8
    Write-Output $line
}
Invoke-ReviewStep calls { uv run python "$dest/calls.py" }
Invoke-ReviewStep desktop-pipe { uv run pytest -q tests/test_stability_two.py::test_desktop_capabilities_with_open_control_pipe }
Set-Location "$root/web"
Invoke-ReviewStep web-typecheck { npm.cmd run typecheck }
Invoke-ReviewStep web-test { npm.cmd run test }
Invoke-ReviewStep web-build { npm.cmd run build }
Set-Location "$root/desktop"
Invoke-ReviewStep desktop-typecheck { npm.cmd run typecheck }
Invoke-ReviewStep desktop-test { npm.cmd run test }
Invoke-ReviewStep desktop-tsc { .\node_modules\.bin\tsc.cmd }
Set-Location $root
Invoke-ReviewStep visible { node "$dest/visible.cjs" }
foreach($i in 1..3) {
    Invoke-ReviewStep "chrome$i" { node "$f/verify.cjs" "$dest/chrome$i" }
}
Invoke-ReviewStep immediate { node "$f/immediate.cjs" "$dest/direct" }
Invoke-ReviewStep live { uv run python "$f/../live.py" }
