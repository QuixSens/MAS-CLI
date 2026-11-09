@echo off
rem Runs run-anime.ps1 with a process-only execution-policy bypass (nothing persistent).
powershell.exe -NoProfile -ExecutionPolicy Bypass -File "%~dp0run-anime.ps1" %*
exit /b %ERRORLEVEL%
