param(
    [ValidateSet('dir', 'nsis', 'all')]
    [string]$Target = 'all'
)

$ErrorActionPreference = 'Stop'
Set-StrictMode -Version Latest

function Invoke-BuildStep {
    param([string]$Executable, [string[]]$Arguments)
    Write-Host ('> ' + $Executable + ' ' + ($Arguments -join ' '))
    & $Executable @Arguments
    if ($LASTEXITCODE -ne 0) { throw "$Executable exited with code $LASTEXITCODE" }
}

if ([Runtime.InteropServices.RuntimeInformation]::OSArchitecture.ToString() -ne 'X64' -or
    [Environment]::OSVersion.Platform -ne [PlatformID]::Win32NT) {
    throw 'The PaperFlow desktop build requires Windows x64.'
}

$repo = Split-Path -Parent $PSScriptRoot
$build = Join-Path $PSScriptRoot 'build'
$manifestPath = Join-Path $build 'package/build-manifest.json'
$environment = Join-Path $build 'runtime-venv'
$python = Join-Path $environment 'Scripts/python.exe'
$pythonVersion = '3.12.10'
$pythonEmbedName = "python-$pythonVersion-embed-amd64.zip"
$pythonEmbedUrl = "https://www.python.org/ftp/python/$pythonVersion/$pythonEmbedName"
$pythonEmbedSha256 = '4acbed6dd1c744b0376e3b1cf57ce906f9dc9e95e68824584c8099a63025a3c3'
$downloadsDir = Join-Path $build 'downloads'
$pythonEmbedZip = Join-Path $downloadsDir $pythonEmbedName
$backendRuntime = Join-Path $build 'runtime/backend'
$sync = @('sync', '--locked', '--python', $pythonVersion, '--no-default-groups',
    '--extra', 'web', '--no-install-project')
$previousEnvironment = $env:UV_PROJECT_ENVIRONMENT
$previousElectronPlatform = $env:ELECTRON_INSTALL_PLATFORM
$previousElectronArch = $env:ELECTRON_INSTALL_ARCH
$previousBuildId = $env:PAPERFLOW_BUILD_ID
$buildId = if ($env:PAPERFLOW_BUILD_ID) { $env:PAPERFLOW_BUILD_ID } else {
    'b6-' + (Get-Date).ToUniversalTime().ToString('yyyyMMddHHmmss')
}
$buildInfoPath = Join-Path $PSScriptRoot 'build/package/build-info.json'
$releaseDirectory = Join-Path $PSScriptRoot 'release'
$archivedInstaller = $null

function Copy-TreeWithoutBytecode {
    param([string]$Source, [string]$Destination, [string[]]$ExcludeNames = @())
    New-Item -ItemType Directory -Force -Path $Destination | Out-Null
    & robocopy $Source $Destination /E /XD __pycache__ /XF *.pyc *.pyo /NFL /NDL /NJH /NJS /NP | Out-Null
    if ($LASTEXITCODE -ge 8) {
        throw "robocopy failed from $Source to $Destination with exit code $LASTEXITCODE"
    }
    foreach ($relUnix in $ExcludeNames) {
        $target = Join-Path $Destination ($relUnix.Replace('/', '\'))
        if (Test-Path -LiteralPath $target) {
            Remove-Item -LiteralPath $target -Force
        }
    }
}

Push-Location $repo
try {
    $env:UV_PROJECT_ENVIRONMENT = $environment
    $env:PAPERFLOW_BUILD_ID = $buildId
    Invoke-BuildStep 'uv' $sync
    & $python -c "import platform, sys; sys.exit(0 if platform.machine() == 'AMD64' else 1)"
    if ($LASTEXITCODE -ne 0) { throw 'The build interpreter must be Windows x64.' }
    Invoke-BuildStep $python @((Join-Path $repo 'scripts/stamp_build_info.py'), '--build-id', $buildId)
    New-Item -ItemType Directory -Force -Path (Split-Path -Parent $buildInfoPath) | Out-Null
    Copy-Item -LiteralPath (Join-Path $repo 'src/paperflow/_build_info.json') -Destination $buildInfoPath -Force
    Push-Location (Join-Path $repo 'web')
    try {
        Invoke-BuildStep 'npm.cmd' @('ci')
        Invoke-BuildStep 'npm.cmd' @('run', 'build')
    } finally { Pop-Location }

    New-Item -ItemType Directory -Force -Path $downloadsDir | Out-Null
    if (-not (Test-Path -LiteralPath $pythonEmbedZip)) {
        Write-Host "> Invoke-WebRequest $pythonEmbedUrl"
        Invoke-WebRequest -Uri $pythonEmbedUrl -OutFile $pythonEmbedZip -UseBasicParsing
    }
    $embedHash = (Get-FileHash -LiteralPath $pythonEmbedZip -Algorithm SHA256).Hash.ToLowerInvariant()
    if ($embedHash -ne $pythonEmbedSha256) {
        throw "Embedded Python archive SHA-256 mismatch: got $embedHash, expected $pythonEmbedSha256"
    }

    if (Test-Path -LiteralPath $backendRuntime) {
        Remove-Item -LiteralPath $backendRuntime -Recurse -Force
    }
    New-Item -ItemType Directory -Force -Path $backendRuntime | Out-Null
    Expand-Archive -LiteralPath $pythonEmbedZip -DestinationPath $backendRuntime -Force

    $expectedSigners = [ordered]@{
        'python.exe' = 'CN=Python Software Foundation'
        'python312.dll' = 'CN=Python Software Foundation'
        'python3.dll' = 'CN=Python Software Foundation'
        'vcruntime140.dll' = 'O=Microsoft Corporation'
        'vcruntime140_1.dll' = 'O=Microsoft Corporation'
    }
    $embedSignatures = [ordered]@{}
    foreach ($name in $expectedSigners.Keys) {
        $filePath = Join-Path $backendRuntime $name
        $sig = Get-AuthenticodeSignature -LiteralPath $filePath
        $subject = if ($sig.SignerCertificate) { $sig.SignerCertificate.Subject } else { '' }
        if ($sig.Status -ne 'Valid' -or -not $subject.Contains($expectedSigners[$name])) {
            throw "Invalid Authenticode signature for ${name}: Status=$($sig.Status), Subject=$subject"
        }
        $embedSignatures[$name] = [ordered]@{
            status = $sig.Status.ToString()
            subject = $subject
            thumbprint = $sig.SignerCertificate.Thumbprint
        }
    }

    $pthContent = "python312.zip`n.`napp`nLib/site-packages`nimport site`n"
    [System.IO.File]::WriteAllText(
        (Join-Path $backendRuntime 'python312._pth'),
        $pthContent,
        [System.Text.Encoding]::ASCII
    )
    $runtimeMarker = [ordered]@{
        schema_version = 1
        mode = 'embedded-python'
        python_version = $pythonVersion
        embed_sha256 = $pythonEmbedSha256
    } | ConvertTo-Json -Depth 4
    [System.IO.File]::WriteAllText(
        (Join-Path $backendRuntime 'paperflow-runtime.json'),
        ($runtimeMarker.Replace("`r`n", "`n") + "`n"),
        [System.Text.UTF8Encoding]::new($false)
    )

    Copy-TreeWithoutBytecode -Source (Join-Path $repo 'src/paperflow') -Destination (Join-Path $backendRuntime 'app/paperflow')
    if (-not (Test-Path -LiteralPath (Join-Path $backendRuntime 'app/paperflow/_build_info.json'))) {
        throw 'Missing _build_info.json in staged backend runtime.'
    }
    $excludedExes = @(
        'pythonwin/Pythonwin.exe',
        'win32/pythonservice.exe',
        'setuptools/cli.exe',
        'setuptools/cli-32.exe',
        'setuptools/cli-64.exe',
        'setuptools/cli-arm64.exe',
        'setuptools/gui.exe',
        'setuptools/gui-32.exe',
        'setuptools/gui-64.exe',
        'setuptools/gui-arm64.exe'
    )
    Copy-TreeWithoutBytecode -Source (Join-Path $environment 'Lib/site-packages') -Destination (Join-Path $backendRuntime 'Lib/site-packages') -ExcludeNames $excludedExes

    $runtimePython = Join-Path $backendRuntime 'python.exe'
    Invoke-BuildStep $runtimePython @('-X', 'utf8', '-m', 'compileall', '-q', (Join-Path $backendRuntime 'app/paperflow'))
    $smokeCode = @'
import paperflow, paperflow.cli, pymupdf, docx, sqlite_vec, onnxruntime, fastembed, uvicorn, fastapi, win32api
from paperflow.core.runtime import is_bundled
from paperflow.build_info import get_build_info
assert is_bundled(), "expected bundled embedded python"
info = get_build_info()
assert info["identity_source"] == "bundled", info
print("embedded-python smoke ok:", info["version"], info["build_id"])
'@
    $smokeCode | & $runtimePython -X utf8 -
    if ($LASTEXITCODE -ne 0) { throw "Embedded Python smoke check exited with code $LASTEXITCODE" }

    Push-Location $PSScriptRoot
    try {
        $env:ELECTRON_INSTALL_PLATFORM = 'win32'
        $env:ELECTRON_INSTALL_ARCH = 'x64'
        Invoke-BuildStep 'npm.cmd' @('ci')
        if (Test-Path -LiteralPath $manifestPath) { Remove-Item -LiteralPath $manifestPath }
        $packScript = if ($Target -eq 'dir') { 'pack:dir' } else { 'pack:nsis' }
        Invoke-BuildStep 'npm.cmd' @('run', $packScript)
    } finally { Pop-Location }

    $output = Join-Path $build 'package/win-unpacked'
    $dependencies = Get-Content -LiteralPath (Join-Path $PSScriptRoot 'package.json') -Raw -Encoding UTF8 |
        ConvertFrom-Json
    $installerPath = Join-Path $build ("package/PaperFlow-Setup-$($dependencies.version)-x64.exe")
    $installerInfo = $null
    if (($Target -ne 'dir') -and (Test-Path -LiteralPath $installerPath)) {
        $installerItem = Get-Item -LiteralPath $installerPath
        $installerInfo = [ordered]@{
            path = $installerItem.Name
            full_path = $installerItem.FullName
            bytes = $installerItem.Length
            sha256 = (Get-FileHash -LiteralPath $installerItem.FullName -Algorithm SHA256).Hash.ToLowerInvariant()
        }
        if (-not (Test-Path -LiteralPath $releaseDirectory)) {
            New-Item -ItemType Directory -Path $releaseDirectory | Out-Null
        }
        $archivedInstaller = Join-Path $releaseDirectory ("PaperFlow-Setup-$($dependencies.version)-x64-$buildId.exe")
        if (Test-Path -LiteralPath $archivedInstaller) {
            throw "History installer already exists: $archivedInstaller"
        }
        Copy-Item -LiteralPath $installerItem.FullName -Destination $archivedInstaller
        $archivedItem = Get-Item -LiteralPath $archivedInstaller
        $archivedHash = (Get-FileHash -LiteralPath $archivedInstaller -Algorithm SHA256).Hash.ToLowerInvariant()
        if ($archivedHash -ne $installerInfo.sha256 -or $archivedItem.Length -ne $installerInfo.bytes) {
            throw 'Archived installer checksum mismatch.'
        }
        $installerInfo.archived_path = $archivedItem.FullName
        $installerInfo.archived_sha256 = $archivedHash
    }
    $files = @(Get-ChildItem -LiteralPath $output -Recurse -File | Sort-Object FullName | ForEach-Object {
        [ordered]@{
            path = $_.FullName.Substring($output.Length + 1).Replace('\', '/')
            bytes = $_.Length
            sha256 = (Get-FileHash -LiteralPath $_.FullName -Algorithm SHA256).Hash.ToLowerInvariant()
        }
    })
    $manifest = [ordered]@{
        version = $dependencies.version
        build_identity = (Get-Content -LiteralPath $buildInfoPath -Raw -Encoding UTF8 | ConvertFrom-Json)
        target = if ($Target -eq 'dir') { 'windows-x64-dir' } else { 'windows-x64-dir-and-nsis' }
        built_at_utc = [DateTime]::UtcNow.ToString('o')
        source_commit = (Invoke-BuildStep 'git' @('rev-parse', 'HEAD'))
        source_status = @(Invoke-BuildStep 'git' @(
            '--no-optional-locks', '-c', 'core.quotepath=false', 'status', '--porcelain=v1'
        ))
        build_directory = $build
        artifact_directory = $output
        installer = $installerInfo
        versions = [ordered]@{
            python = (Invoke-BuildStep $runtimePython @('--version'))
            python_embed_sha256 = $pythonEmbedSha256
            python_embed_signatures = $embedSignatures
            uv = (Invoke-BuildStep 'uv' @('--version'))
            node = (Invoke-BuildStep 'node' @('--version'))
            npm = (Invoke-BuildStep 'npm.cmd' @('--version'))
            electron = $dependencies.devDependencies.electron
            electron_builder = $dependencies.devDependencies.'electron-builder'
        }
        commands = @(
            ('uv ' + ($sync -join ' ')),
            'web: npm.cmd ci', 'web: npm.cmd run build',
            ("python-embed: $pythonEmbedUrl (sha256:$pythonEmbedSha256)"),
            'desktop: npm.cmd ci',
            ("desktop: ELECTRON_INSTALL_PLATFORM=win32 ELECTRON_INSTALL_ARCH=x64 npm.cmd run " + $(if ($Target -eq 'dir') { 'pack:dir' } else { 'pack:nsis' }))
        )
        locks = @('uv.lock', 'web/package-lock.json', 'desktop/package-lock.json' | ForEach-Object {
            [ordered]@{
                path = $_
                sha256 = (Get-FileHash -LiteralPath $_ -Algorithm SHA256).Hash.ToLowerInvariant()
            }
        })
        files = $files
    }
    $manifest | ConvertTo-Json -Depth 8 | Set-Content -LiteralPath $manifestPath -Encoding UTF8
    Write-Host "Unpacked desktop: $output"
    if ($installerInfo) {
        Write-Host "NSIS installer: $($installerInfo.full_path)"
    }
    Write-Host "Build manifest: $manifestPath"
} finally {
    $env:UV_PROJECT_ENVIRONMENT = $previousEnvironment
    $env:ELECTRON_INSTALL_PLATFORM = $previousElectronPlatform
    $env:ELECTRON_INSTALL_ARCH = $previousElectronArch
    $env:PAPERFLOW_BUILD_ID = $previousBuildId
    Pop-Location
}
