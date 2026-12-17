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
$environment = Join-Path $build 'python312'
$python = Join-Path $environment 'Scripts/python.exe'
$pythonVersion = '3.12.10'
$sync = @('sync', '--locked', '--python', $pythonVersion, '--no-default-groups',
    '--group', 'desktop-build', '--extra', 'web', '--no-install-project')
$freeze = @('-m', 'PyInstaller', '--noconfirm', '--workpath', (Join-Path $build 'pyinstaller'),
    '--distpath', (Join-Path $build 'runtime'), (Join-Path $PSScriptRoot 'paperflow.spec'))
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
    Invoke-BuildStep $python $freeze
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
            python = (Invoke-BuildStep $python @('--version'))
            uv = (Invoke-BuildStep 'uv' @('--version'))
            pyinstaller = (Invoke-BuildStep $python @('-m', 'PyInstaller', '--version'))
            node = (Invoke-BuildStep 'node' @('--version'))
            npm = (Invoke-BuildStep 'npm.cmd' @('--version'))
            electron = $dependencies.devDependencies.electron
            electron_builder = $dependencies.devDependencies.'electron-builder'
        }
        commands = @(
            ('uv ' + ($sync -join ' ')),
            'web: npm.cmd ci', 'web: npm.cmd run build',
            ('"' + $python + '" ' + ($freeze -join ' ')),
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
