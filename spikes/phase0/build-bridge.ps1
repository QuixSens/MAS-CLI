<#
.SYNOPSIS
    Phase 0 spike: builds spikes\phase0\moviebox-bridge with the project's
    existing Rust toolchain (tools\rust gnullvm + tools\llvm-mingw), offline,
    from the crates already in tools\cargo-home.

.DESCRIPTION
    Same process-local environment as scripts\Build-MovieBox.ps1. The lockfile
    starts as a copy of MovieBox-TUI's own Cargo.lock so every shared crate
    resolves to the version upstream locked. Output stays in
    spikes\phase0\moviebox-bridge\target and spikes\phase0\bin.
#>
[CmdletBinding()]
param()
$ErrorActionPreference = 'Stop'
. (Join-Path $PSScriptRoot '..\..\scripts\Common.ps1')
$Root = Get-WtRoot
$Spike = $PSScriptRoot
$crate = Join-Path $Spike 'moviebox-bridge'
$lock = Join-Path $crate 'Cargo.lock'
if (-not (Test-Path -LiteralPath $lock)) {
    Copy-Item -LiteralPath (Join-Path $Root 'apps\MovieBox-Tui\Cargo.lock') -Destination $lock
}
$rustBin = Join-Path $Root 'tools\rust\bin'
$llvmBin = Join-Path $Root 'tools\llvm-mingw\bin'
$buildTmp = Join-Path $Spike 'state\tmp-build'
New-Item -ItemType Directory -Force -Path $buildTmp | Out-Null
$envs = @{
    TMP = $buildTmp; TEMP = $buildTmp
    CARGO_HOME = (Join-Path $Root 'tools\cargo-home')
    RUSTUP_HOME = (Join-Path $Root 'tools\rustup-home')
    CARGO_TARGET_DIR = (Join-Path $crate 'target')
    CC_x86_64_pc_windows_gnullvm = 'x86_64-w64-mingw32-clang'
    CXX_x86_64_pc_windows_gnullvm = 'x86_64-w64-mingw32-clang++'
    AR_x86_64_pc_windows_gnullvm = 'llvm-ar'
    CARGO_TARGET_X86_64_PC_WINDOWS_GNULLVM_LINKER = 'x86_64-w64-mingw32-clang'
    CARGO_TERM_COLOR = 'never'
    RUSTFLAGS = $null; CARGO_BUILD_TARGET = $null; CC = $null; CXX = $null; AR = $null
}
$path = "$rustBin;$llvmBin;$(Join-Path $env:SystemRoot 'System32');$env:SystemRoot"
$code = Invoke-WtChild -FilePath (Join-Path $rustBin 'cargo.exe') `
    -ArgumentList @('build', '--release', '--offline', '--manifest-path', (Join-Path $crate 'Cargo.toml')) `
    -Environment $envs -ReplacePath $path
if ($code -ne 0) { throw "cargo build failed ($code)" }
$out = Join-Path $Spike 'bin'
New-Item -ItemType Directory -Force -Path $out | Out-Null
Copy-Item -LiteralPath (Join-Path $crate 'target\release\moviebox-bridge.exe') -Destination $out -Force
Copy-Item -LiteralPath (Join-Path $Root 'tools\llvm-mingw\x86_64-w64-mingw32\bin\libunwind.dll') -Destination $out -Force
Write-Host "built $out\moviebox-bridge.exe"
