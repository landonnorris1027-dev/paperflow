$ErrorActionPreference="Stop"
$env:PYTHONUTF8="1"
$env:UV_OFFLINE="1"
$env:PAPERFLOW_OFFLINE="1"
$r=$PSScriptRoot
$e=(Get-Item $r).Parent.Parent.FullName
$f="$e/Final-Acceptance"
function Invoke-ReviewFlow([string]$Name,[scriptblock]$Check) {
    $timer=[Diagnostics.Stopwatch]::StartNew()
    & $Check *> "$r/$Name.log"
    $code=$LASTEXITCODE
    $line="$Name "+$Check.ToString().Trim()+" exit=$code elapsed=$($timer.Elapsed)"
    Add-Content "$r/flows.log" $line -Encoding utf8
    Write-Output $line
}
Invoke-ReviewFlow switch { node "$r/switch.cjs" }
Invoke-ReviewFlow visible { node "$r/visible.cjs" }
Invoke-ReviewFlow calls { uv run python "$e/Final-Review/calls.py" }
Invoke-ReviewFlow direct { node "$f/immediate.cjs" "$r/direct" }
Invoke-ReviewFlow live { uv run python "$e/live.py" }
