param([ValidateSet("apps","python","related","browser")][string]$Group)
$ErrorActionPreference="Stop"
$env:PYTHONUTF8="1"
$root=(Get-Location).Path
function Invoke-PaperFlowCheck([string]$Name,[string]$Directory,[string]$Exe,[string[]]$Arguments) {
    $log=Join-Path $PSScriptRoot "$Name.log"
    $watch=[Diagnostics.Stopwatch]::StartNew()
    Push-Location $Directory
    try {
        & $Exe @Arguments 2>&1 | ForEach-Object { "$_" } | Tee-Object -FilePath $log
        $rc=$LASTEXITCODE
        $item=[ordered]@{name=$Name;cwd=$Directory;command="$Exe $($Arguments -join ' ')";exit=$rc;seconds=[math]::Round($watch.Elapsed.TotalSeconds,3)}
        $item | ConvertTo-Json -Compress | Add-Content -LiteralPath (Join-Path $PSScriptRoot "runs.jsonl") -Encoding UTF8
        if ($rc -ne 0) {throw "failed $Name exit $rc"}
    } finally { Pop-Location }
}
if($Group -eq "apps") {
    Invoke-PaperFlowCheck "web-typecheck" "web" "npm.cmd" @("run","typecheck")
    Invoke-PaperFlowCheck "web-test" "web" "npm.cmd" @("run","test")
    Invoke-PaperFlowCheck "web-build" "web" "npm.cmd" @("run","build")
    Invoke-PaperFlowCheck "desktop-typecheck" "desktop" "npm.cmd" @("run","typecheck")
    Invoke-PaperFlowCheck "desktop-test" "desktop" "npm.cmd" @("run","test")
    Invoke-PaperFlowCheck "desktop-tsc" "desktop" ".\node_modules\.bin\tsc.cmd" @()
}
if($Group -eq "python") {
    Invoke-PaperFlowCheck "ruff" "." "uv" @("run","ruff","check","src","tests")
    Invoke-PaperFlowCheck "mypy" "." "uv" @("run","mypy","src")
    Invoke-PaperFlowCheck "pytest" "." "uv" @("run","pytest","-q")
}
if($Group -eq "related") {
    Invoke-PaperFlowCheck "focused" "." "uv" @("run","pytest","-q","tests/test_stability_two.py","tests/test_stability_one.py","tests/test_p3_agent.py","tests/test_agent_runner.py","tests/test_m4_runners_tasks.py","tests/test_m4_integration.py","tests/test_m2_document.py","--tb=short")
}
if($Group -eq "browser") {
    Invoke-PaperFlowCheck "browser" "." "node" @((Join-Path $PSScriptRoot "browser.cjs"))
}
