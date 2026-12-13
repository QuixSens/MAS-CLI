@echo off
rem Builds the phone app from this folder and sends it to the phone, without USB.
rem Double-click it. The phone then offers the update by itself (or: More, Settings,
rem Check for updates). Needs Settings, Sync to be connected on this PC.
setlocal
title Updating the phone app
cd /d "%~dp0"
powershell -NoProfile -ExecutionPolicy Bypass -Command "$ErrorActionPreference='Stop'; .\scripts\Build-MovieBoxBridge-Android.ps1 -Abi arm64-v8a; .\scripts\Build-AndroidTV.ps1 -Phone -BuildWeb -Publish"
if errorlevel 1 (
    echo.
    echo FAILED - see the messages above.
    pause
    exit /b 1
)
echo.
echo Done. Open Watch Tracker on the phone to install the update.
timeout /t 15
