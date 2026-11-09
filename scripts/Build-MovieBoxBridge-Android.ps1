<#
.SYNOPSIS
    Cross-compiles src\moviebox-bridge for the Android TV app (armv7-linux-androideabi, the
    32-bit ABI of the target TV) and stages it as a native library:
    android\app\src\main\jniLibs\armeabi-v7a\libmoviebox_bridge.so (an executable that the app
    launches as a subprocess; Android extracts it into nativeLibraryDir).

.DESCRIPTION
    Same process-local environment as Build-MovieBoxBridge.ps1 (minimal PATH, CARGO_HOME / target /
    TMP inside the project, caller's environment untouched), but linker and C compiler come from
    the NDK in tools\android\sdk\ndk. Separate target dir (build\moviebox-bridge-android-target),
    so the Windows build (build\moviebox-bridge) is never touched.
.PARAMETER UpdateLock
    Let cargo record a changed bridge crate in Cargo.lock (shared crates stay pinned).
.PARAMETER Online
    Allow cargo to download crates (default: --offline).
.PARAMETER ApiLevel
    NDK clang API level (minSdk of the app). Default 24.
#>
[CmdletBinding()]
param([switch]$UpdateLock, [switch]$Online, [int]$ApiLevel = 24)

$ErrorActionPreference = 'Stop'
. (Join-Path $PSScriptRoot 'Common.ps1')
$Root = Get-WtRoot
$triple = 'armv7-linux-androideabi'
$tripleEnv = $triple.Replace('-', '_')
$tripleUp = $tripleEnv.ToUpperInvariant()
$rustBin = Join-Path $Root 'tools\rust\bin'
$llvmBin = Join-Path $Root 'tools\llvm-mingw\bin'
$ndkBin = Join-Path $Root 'tools\android\sdk\ndk\29.0.14206865\toolchains\llvm\prebuilt\windows-x86_64\bin'
$targetDir = Join-Path $Root 'build\moviebox-bridge-android-target'
if (-not (Test-Path -LiteralPath (Join-Path $rustBin 'cargo.exe'))) { throw 'tools\rust is missing; run Setup-WatchTracker.ps1 -Groups rust' }
if (-not (Test-Path -LiteralPath (Join-Path $Root "tools\rust\lib\rustlib\$triple"))) { throw 'rust-std for armv7-linux-androideabi is missing; run Setup-WatchTracker.ps1 -Groups android' }
$clang = Join-Path $ndkBin "armv7a-linux-androideabi$ApiLevel-clang.cmd"
if (-not (Test-Path -LiteralPath $clang)) { throw "NDK clang not found: $clang (run Setup-AndroidTV.ps1)" }

$buildTmp = Join-Path $Root 'tmp\build'
New-Item -ItemType Directory -Force -Path $buildTmp | Out-Null
$envs = @{
    TMP = $buildTmp; TEMP = $buildTmp
    CARGO_HOME = (Join-Path $Root 'tools\cargo-home')
    RUSTUP_HOME = (Join-Path $Root 'tools\rustup-home')
    CARGO_TARGET_DIR = $targetDir
    CARGO_TERM_COLOR = 'never'
    # host (Windows) build scripts and proc-macros still need the mingw linker
    CC_x86_64_pc_windows_gnullvm = 'x86_64-w64-mingw32-clang'
    CXX_x86_64_pc_windows_gnullvm = 'x86_64-w64-mingw32-clang++'
    AR_x86_64_pc_windows_gnullvm = 'llvm-ar'
    CARGO_TARGET_X86_64_PC_WINDOWS_GNULLVM_LINKER = 'x86_64-w64-mingw32-clang'
    RUSTFLAGS = $null; CARGO_BUILD_TARGET = $null; CC = $null; CXX = $null; AR = $null
}
$envs["CC_$tripleEnv"] = $clang
$envs["AR_$tripleEnv"] = (Join-Path $ndkBin 'llvm-ar.exe')
$envs["CARGO_TARGET_${tripleUp}_LINKER"] = $clang
$envs["CARGO_TARGET_${tripleUp}_AR"] = (Join-Path $ndkBin 'llvm-ar.exe')
$path = "$rustBin;$llvmBin;$ndkBin;$(Join-Path $env:SystemRoot 'System32');$env:SystemRoot"
$manifest = Join-Path $Root 'src\moviebox-bridge\Cargo.toml'
$cargoArgs = @('build', '--release', '--target', $triple, '--manifest-path', $manifest)
if (-not $Online) { $cargoArgs += '--offline' }
if (-not $UpdateLock) { $cargoArgs += '--locked' }
$code = Invoke-WtChild -FilePath (Join-Path $rustBin 'cargo.exe') -ArgumentList $cargoArgs -Environment $envs -ReplacePath $path
if ($code -ne 0) { throw "cargo build failed ($code)" }

$outDir = Join-Path $Root 'android\app\src\main\jniLibs\armeabi-v7a'
New-Item -ItemType Directory -Force -Path $outDir | Out-Null
Copy-Item -LiteralPath (Join-Path $targetDir "$triple\release\moviebox-bridge") -Destination (Join-Path $outDir 'libmoviebox_bridge.so') -Force
Write-Host "built $outDir\libmoviebox_bridge.so"
