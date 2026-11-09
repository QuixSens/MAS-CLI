<#
.SYNOPSIS
    Installs the Android SDK packages needed to build the Android TV app (android\).

.DESCRIPTION
    Prerequisite: .\Setup-WatchTracker.ps1 -Groups android  (JDK 21, Android command-line tools,
    build Python 3.11, Rust armv7 Android target; pinned and hash-checked in config\dependencies.json).

    Uses Google's sdkmanager (which verifies every package's checksum itself) to install the pinned
    packages into tools\android\sdk. No emulator: the app is tested on the real TV over ADB
    (Sony Bravia 4K VH22: Android 12, 32-bit armeabi-v7a). Nothing is written outside tools\android
    (sdkmanager/adb state goes to ANDROID_USER_HOME, also under tools\android). No permanent environment
    changes.
#>
[CmdletBinding()]
param()

$ErrorActionPreference = 'Stop'
. (Join-Path $PSScriptRoot 'AndroidEnv.ps1')

$packages = @(
    'platform-tools',
    'platforms;android-36',
    'build-tools;36.0.0',
    'ndk;29.0.14206865'      # Rust bridge cross-compile (clang + sysroot for armv7a-linux-androideabi)
)

$sdkmanager = Join-Path $env:ANDROID_HOME 'cmdline-tools\latest\bin\sdkmanager.bat'
if (-not (Test-Path -LiteralPath $sdkmanager)) { throw 'Android command-line tools missing: run .\Setup-WatchTracker.ps1 -Groups android' }

# sdkmanager is a .bat: cmd.exe would split "platforms;android-36" at the ';' unless quoted.
# Windows PowerShell 5.1 also turns a native tool's stderr into error records; judge by exit code.
function Invoke-SdkManager([string[]]$Arguments, [string]$StdIn) {
    $prev = $ErrorActionPreference; $ErrorActionPreference = 'Continue'
    try {
        $quoted = $Arguments | ForEach-Object { if ($_ -match ';') { '"' + $_ + '"' } else { $_ } }
        if ($StdIn) { $StdIn | & $sdkmanager @quoted 2>&1 | ForEach-Object { "$_" } }
        else { & $sdkmanager @quoted 2>&1 | ForEach-Object { "$_" } }
        if ($LASTEXITCODE -ne 0) { throw "sdkmanager $($Arguments -join ' ') failed ($LASTEXITCODE)" }
    } finally { $ErrorActionPreference = $prev }
}

Write-Host '==> Accepting the Android SDK licenses (free; newer command-line tools no longer need this)' -ForegroundColor Cyan
try { Invoke-SdkManager @('--licenses') ("y`n" * 30) | Out-Null } catch { Write-Host "        $($_.Exception.Message) (ignored)" -ForegroundColor DarkGray }

Write-Host "==> Installing: $($packages -join ', ')" -ForegroundColor Cyan
Invoke-SdkManager (@('--install') + $packages) |
    Where-Object { $_ -notmatch '\[[#=. ]*\]|^\s*$|RemoteException' }

foreach ($p in $packages) {
    $dir = Join-Path $env:ANDROID_HOME ($p -replace ';', '\')
    if (-not (Test-Path -LiteralPath $dir)) { throw "package $p did not install ($dir missing)" }
}
Write-Host '    ok  Android SDK ready' -ForegroundColor Green
