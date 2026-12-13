param([Parameter(Mandatory)][string]$Out, [int]$Runs=3)
$ErrorActionPreference = "Stop"
$env:PYTHONUTF8="1"
$env:UV_OFFLINE="1"
$env:PAPERFLOW_OFFLINE="1"
$root=(Get-Location).Path
$dest=New-Item -ItemType Directory -Path $Out
function Invoke-PaperFlowCheck([string]$Name,[scriptblock]$Check) {
    $timer=[Diagnostics.Stopwatch]::StartNew()
    $command=$Check.ToString().Trim()
    $line="$(Get-Date -Format o) $((Get-Location).Path) $command"
    Add-Content "$dest/runs.log" $line -Encoding utf8
    & $Check *> "$dest/$Name.log"
    $code=$LASTEXITCODE
    $line="$Name exit=$code elapsed=$($timer.Elapsed)"
    Add-Content "$dest/runs.log" $line -Encoding utf8
    Write-Output $line
    if ($code -ne 0) { throw "$Name failed" }
}
@($PSVersionTable.PSVersion.ToString(),[Environment]::OSVersion.VersionString,(uv --version),(uv run python --version),(node --version),(npm.cmd --version),(git rev-parse HEAD)) | Set-Content "$dest/environment.log" -Encoding utf8
Invoke-PaperFlowCheck ruff { uv run ruff check src tests }
Invoke-PaperFlowCheck mypy { uv run mypy src }
Invoke-PaperFlowCheck pytest { uv run pytest -q }
Set-Location "$root/web"
Invoke-PaperFlowCheck web-typecheck { npm.cmd run typecheck }
Invoke-PaperFlowCheck web-test { npm.cmd run test }
Invoke-PaperFlowCheck web-build { npm.cmd run build }
Set-Location "$root/desktop"
Invoke-PaperFlowCheck desktop-typecheck { npm.cmd run typecheck }
Invoke-PaperFlowCheck desktop-test { npm.cmd run test }
Invoke-PaperFlowCheck desktop-tsc { .\node_modules\.bin\tsc.cmd }
Set-Location $root
for ($i=1;$i -le $Runs;$i++) {
    Invoke-PaperFlowCheck "chrome$i" { node "$PSScriptRoot/verify.cjs" "$dest/chrome$i" }
}
