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

Push-Location $repo
try {
    $env:UV_PROJECT_ENVIRONMENT = $environment
    Invoke-BuildStep 'uv' $sync
    & $python -c "import platform, sys; sys.exit(0 if platform.machine() == 'AMD64' else 1)"
    if ($LASTEXITCODE -ne 0) { throw 'The build interpreter must be Windows x64.' }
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
    Pop-Location
}
