@echo off
rem Runs Start-Web.ps1 with a process-only execution-policy bypass (nothing persistent).
powershell.exe -NoProfile -ExecutionPolicy Bypass -File "%~dp0Start-Web.ps1" %*
exit /b %ERRORLEVEL%
