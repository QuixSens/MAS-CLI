<#
.SYNOPSIS
    Process-local environment for the Android TV build (dot-source it: . .\scripts\AndroidEnv.ps1).

    Everything lives under the project's tools\ folder; nothing is written to the
    user's permanent environment or registry. Installed by
    Setup-WatchTracker.ps1 -Groups android (JDK, command-line tools, build Python,
    Rust Android targets) and scripts\Setup-AndroidTV.ps1 (SDK packages, emulator).
#>
$Root = Split-Path -Parent $PSScriptRoot
$AndroidTools = Join-Path $Root 'tools\android'
$env:JAVA_HOME          = Join-Path $AndroidTools 'jdk'
$env:ANDROID_HOME       = Join-Path $AndroidTools 'sdk'
$env:ANDROID_SDK_ROOT   = $env:ANDROID_HOME
# sdkmanager/emulator/adb keep their own state under ANDROID_USER_HOME (default %USERPROFILE%\.android).
$env:ANDROID_USER_HOME  = Join-Path $AndroidTools 'user-home'
$env:ANDROID_AVD_HOME   = Join-Path $AndroidTools 'avd'
# Gradle's distribution and dependency cache (a shared tool cache, kept with the tools).
$env:GRADLE_USER_HOME   = Join-Path $AndroidTools 'gradle-home'
$env:WT_BUILD_PYTHON    = Join-Path $Root 'tools\python311\python.exe'
New-Item -ItemType Directory -Force -Path $env:ANDROID_USER_HOME, $env:ANDROID_AVD_HOME, $env:GRADLE_USER_HOME | Out-Null
$sdkPaths = @(
    (Join-Path $env:JAVA_HOME 'bin'),
    (Join-Path $env:ANDROID_HOME 'cmdline-tools\latest\bin'),
    (Join-Path $env:ANDROID_HOME 'platform-tools'),
    (Join-Path $env:ANDROID_HOME 'emulator')
)
$env:PATH = (($sdkPaths + ($env:PATH -split ';')) | Where-Object { $_ } | Select-Object -Unique) -join ';'
