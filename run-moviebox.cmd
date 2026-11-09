@echo off
rem Runs run-moviebox.ps1 with a process-only execution-policy bypass (nothing persistent).
powershell.exe -NoProfile -ExecutionPolicy Bypass -File "%~dp0run-moviebox.ps1" %*
exit /b %ERRORLEVEL%
