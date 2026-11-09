<#
.SYNOPSIS
    Builds src\moviebox-bridge (MovieBox-TUI's library behind a JSON-lines stdio
    protocol, used by the website) with the toolchain in tools\, offline.
    Output: build\moviebox-bridge\moviebox-bridge.exe.

.DESCRIPTION
    Same process-local environment as Build-MovieBox.ps1: minimal PATH
    (tools\rust\bin, tools\llvm-mingw\bin, System32), CARGO_HOME / target / TMP
    inside the project, the caller's environment untouched. --locked --offline:
    the lockfile is MovieBox-TUI's own plus the bridge crate, so every shared
    crate is the version upstream locked and nothing is downloaded.
.PARAMETER UpdateLock
    Let cargo record a changed bridge crate in Cargo.lock (offline; shared crates stay pinned).
#>
[CmdletBinding()]
param([switch]$UpdateLock)

$ErrorActionPreference = 'Stop'
. (Join-Path $PSScriptRoot 'Common.ps1')
$Root = Get-WtRoot
$rustBin = Join-Path $Root 'tools\rust\bin'
$llvmBin = Join-Path $Root 'tools\llvm-mingw\bin'
$unwindDll = Join-Path $Root 'tools\llvm-mingw\x86_64-w64-mingw32\bin\libunwind.dll'
$targetDir = Join-Path $Root 'build\moviebox-bridge-target'
if (-not (Test-Path -LiteralPath (Join-Path $rustBin 'cargo.exe'))) { throw 'tools\rust is missing; run Setup-WatchTracker.ps1 -Groups rust' }

$buildTmp = Join-Path $Root 'tmp\build'
New-Item -ItemType Directory -Force -Path $buildTmp | Out-Null
$envs = @{
    TMP = $buildTmp; TEMP = $buildTmp
    CARGO_HOME = (Join-Path $Root 'tools\cargo-home')
    RUSTUP_HOME = (Join-Path $Root 'tools\rustup-home')
    CARGO_TARGET_DIR = $targetDir
    CC_x86_64_pc_windows_gnullvm = 'x86_64-w64-mingw32-clang'
    CXX_x86_64_pc_windows_gnullvm = 'x86_64-w64-mingw32-clang++'
    AR_x86_64_pc_windows_gnullvm = 'llvm-ar'
    CARGO_TARGET_X86_64_PC_WINDOWS_GNULLVM_LINKER = 'x86_64-w64-mingw32-clang'
    CARGO_TERM_COLOR = 'never'
    RUSTFLAGS = $null; CARGO_BUILD_TARGET = $null; CC = $null; CXX = $null; AR = $null
}
$path = "$rustBin;$llvmBin;$(Join-Path $env:SystemRoot 'System32');$env:SystemRoot"
$manifest = Join-Path $Root 'src\moviebox-bridge\Cargo.toml'
$code = Invoke-WtChild -FilePath (Join-Path $rustBin 'cargo.exe') `
    -ArgumentList (@('build', '--release', '--offline', '--manifest-path', $manifest) + $(if ($UpdateLock) { @() } else { @('--locked') })) `
    -Environment $envs -ReplacePath $path
if ($code -ne 0) { throw "cargo build failed ($code)" }

$out = Join-Path $Root 'build\moviebox-bridge'
New-Item -ItemType Directory -Force -Path $out | Out-Null
try {
    Copy-Item -LiteralPath (Join-Path $targetDir 'release\moviebox-bridge.exe') -Destination $out -Force -ErrorAction Stop
} catch [System.IO.IOException] {
    throw "the website's MovieBox bridge is running, so build\moviebox-bridge\moviebox-bridge.exe cannot be replaced. Run .\Stop-Web.ps1 and build again."
}
Copy-Item -LiteralPath $unwindDll -Destination (Join-Path $out 'libunwind.dll') -Force
Write-Host "built $out\moviebox-bridge.exe"
