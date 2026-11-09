@echo off
rem Runs Stop-WatchTracker.ps1 with a process-only execution-policy bypass (nothing persistent).
powershell.exe -NoProfile -ExecutionPolicy Bypass -File "%~dp0Stop-WatchTracker.ps1" %*
exit /b %ERRORLEVEL%
