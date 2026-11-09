<#
.SYNOPSIS
    Builds apps\MovieBox-Tui with the toolchain in tools\ (Rust gnullvm +
    llvm-mingw). Output: build\moviebox\moviebox-tui.exe.

.DESCRIPTION
    The child process gets a minimal PATH (tools\rust\bin, tools\llvm-mingw\bin,
    System32), so no compiler or linker installed elsewhere on the machine is
    used, and CARGO_HOME / CARGO_TARGET_DIR / TMP point inside the project.
    The caller's environment is not modified.

.PARAMETER Test
    Run MovieBox-TUI's own test suite (cargo test) instead of building.
.PARAMETER Probe
    Build the test-only examples\watchtracker_probe into build\moviebox-test.
.PARAMETER Manifest
    Build/test a different checkout (used to compare against pristine upstream).
.PARAMETER TargetDir
    Cargo target directory (default build\moviebox-target).
#>
[CmdletBinding()]
param([switch]$Test, [switch]$Probe, [string]$Manifest, [string]$TargetDir, [string[]]$TestArgs = @())

$ErrorActionPreference = 'Stop'
. (Join-Path $PSScriptRoot 'Common.ps1')
$Root = Get-WtRoot
$Sys32 = Join-Path $env:SystemRoot 'System32'
$rustBin = Join-Path $Root 'tools\rust\bin'
$llvmBin = Join-Path $Root 'tools\llvm-mingw\bin'
$unwindDll = Join-Path $Root 'tools\llvm-mingw\x86_64-w64-mingw32\bin\libunwind.dll'
if (-not $TargetDir) { $TargetDir = Join-Path $Root 'build\moviebox-target' }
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
$path = "$rustBin;$llvmBin;$Sys32;$env:SystemRoot"
$manifest = if ($Manifest) { $Manifest } else { Join-Path $Root 'apps\MovieBox-Tui\Cargo.toml' }
$cargo = Join-Path $rustBin 'cargo.exe'

$verb = if ($Test) { 'test' } else { 'build' }
$cargoArgs = @($verb, '--release', '--locked', '--manifest-path', $manifest)
if ($Probe) { $cargoArgs += @('--example', 'watchtracker_probe') }
if ($Test) { $cargoArgs += @('--no-fail-fast') }
if ($Test -and $TestArgs.Count -gt 0) { $cargoArgs += @('--') + $TestArgs }
$code = Invoke-WtChild -FilePath $cargo -ArgumentList $cargoArgs -Environment $envs -ReplacePath $path
if ($code -ne 0) { throw "cargo $verb failed ($code)" }

$release = Join-Path $targetDir 'release'
if ($Probe) {
    $out = Join-Path $Root 'build\moviebox-test'
    New-Item -ItemType Directory -Force -Path $out | Out-Null
    Copy-Item -LiteralPath (Join-Path (Join-Path $release 'examples') 'watchtracker_probe.exe') -Destination $out -Force
    Copy-Item -LiteralPath $unwindDll -Destination $out -Force
    Write-Host "built $out\watchtracker_probe.exe"
} elseif (-not $Test) {
    $out = Join-Path $Root 'build\moviebox'
    New-Item -ItemType Directory -Force -Path $out | Out-Null
    try {
        Copy-Item -LiteralPath (Join-Path $release 'moviebox-tui.exe') -Destination (Join-Path $out 'moviebox-tui.exe') -Force -ErrorAction Stop
    } catch [System.IO.IOException] {
        throw "MovieBox-TUI is running, so build\moviebox\moviebox-tui.exe cannot be replaced. Close it and run .\scripts\Build-MovieBox.ps1 again (the compiled build is kept; this takes seconds)."
    }
    # gnullvm binaries load the LLVM unwinder from a DLL; ship it beside the exe.
    Copy-Item -LiteralPath $unwindDll -Destination (Join-Path $out 'libunwind.dll') -Force
    Write-Host "built $out\moviebox-tui.exe"
}
