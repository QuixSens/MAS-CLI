@echo off
rem Runs Start-WatchTracker.ps1 with a process-only execution-policy bypass (nothing persistent).
powershell.exe -NoProfile -ExecutionPolicy Bypass -File "%~dp0Start-WatchTracker.ps1" %*
exit /b %ERRORLEVEL%
