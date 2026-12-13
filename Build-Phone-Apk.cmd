@echo off
rem Builds the phone app from this folder as one file to share: build\android\Matinee.apk
rem Double-click it. Nothing is uploaded; to update your own phone use Update-Phone.cmd.
setlocal
title Building the phone app
cd /d "%~dp0"
powershell -NoProfile -ExecutionPolicy Bypass -Command "$ErrorActionPreference='Stop'; .\scripts\Build-MovieBoxBridge-Android.ps1 -Abi arm64-v8a; .\scripts\Build-AndroidTV.ps1 -Phone -Release -BuildWeb; Copy-Item build\android\WatchTrackerPhone-release.apk build\android\Matinee.apk -Force"
if errorlevel 1 (
    echo.
    echo The build FAILED - see the messages above.
    pause
    exit /b 1
)
echo.
echo Done. The file to share: %~dp0build\android\Matinee.apk
explorer /select,"%~dp0build\android\Matinee.apk"
pause
