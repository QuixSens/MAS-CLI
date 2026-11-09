@echo off
rem Runs Stop-Web.ps1 with a process-only execution-policy bypass (nothing persistent).
powershell.exe -NoProfile -ExecutionPolicy Bypass -File "%~dp0Stop-Web.ps1" %*
exit /b %ERRORLEVEL%
