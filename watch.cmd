@echo off
rem Runs watch.ps1 with a process-only execution-policy bypass (nothing persistent).
powershell.exe -NoProfile -ExecutionPolicy Bypass -File "%~dp0watch.ps1" %*
exit /b %ERRORLEVEL%
