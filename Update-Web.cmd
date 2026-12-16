@echo off
rem Updates this copy of Matinee to the latest code on GitHub and restarts
rem the website. Double-click it. Your own data (data\) is never touched.
rem
rem Website-only changes: pull + rebuild what changed (seconds; unchanged parts are skipped).
rem Player scripts changed: they are copied into the player (seconds).
rem MovieBox/anime-sh patches or the pinned downloads changed: also re-runs
rem Setup-WatchTracker (several minutes; rare).

rem "git pull" may replace this very file while cmd is still reading it, so the
rem work is done by a copy in %TEMP%.
if /i not "%~1"=="--from-copy" (
    copy /y "%~f0" "%TEMP%\WatchTracker-Update.cmd" >nul
    "%TEMP%\WatchTracker-Update.cmd" --from-copy "%~dp0."
)

setlocal EnableExtensions
title Updating Matinee
cd /d "%~2" || goto :fail
if not exist "Setup-WatchTracker.cmd" (
    echo This file must stay in the MAS-CLI folder.
    goto :fail
)
where git >nul 2>nul || (echo git was not found. Install Git for Windows first. & goto :fail)

echo ==^> Stopping the website
call Stop-Web.cmd >nul 2>nul

set "BEFORE="
for /f %%h in ('git rev-parse HEAD 2^>nul') do set "BEFORE=%%h"

echo ==^> Downloading the latest code
git pull --ff-only
if errorlevel 1 (
    echo.
    echo git pull failed. If it says local changes would be overwritten, run
    echo   git stash
    echo in this folder, double-click Update-Web.cmd again, then run  git stash pop
    goto :fail
)

rem Full setup when the patches or pinned downloads changed since the last full
rem setup. Without a record of one (a copy set up before records were kept), what
rem this pull brought decides: the copy worked before it.
set "MARK=data\last-full-setup.txt"
set "LAST="
if exist "%MARK%" set /p LAST=<"%MARK%"
if not defined LAST set "LAST=%BEFORE%"
set "FULL=1"
if defined LAST (
    git cat-file -e "%LAST%^{commit}" 2>nul && (
        git diff --quiet %LAST% HEAD -- patches config/dependencies.json && set "FULL="
    )
)

rem The player's scripts and settings: a copy, no setup needed.
if not defined FULL (
    set "MPVSYNC=1"
    if defined BEFORE git diff --quiet %BEFORE% HEAD -- src/mpv && set "MPVSYNC="
)
if defined MPVSYNC (
    echo ==^> Updating the player
    robocopy "src\mpv\portable_config" "vendor\mpv\portable_config" /E /NJH /NJS /NFL /NDL /NP >nul
    if errorlevel 8 goto :fail
    copy /y "src\mpv\mpv\fonts.conf" "vendor\mpv\mpv\fonts.conf" >nul
)

if defined FULL (
    echo ==^> Player, MovieBox or anime-sh changed: running the full setup
    rem Put the upstream apps back to their pinned state, so the new patches apply.
    if exist "apps\MovieBox-Tui\.git" (
        git -C apps\MovieBox-Tui checkout -- . && git -C apps\MovieBox-Tui clean -fdq || goto :fail
    )
    if exist "apps\anime-sh\.git" (
        git -C apps\anime-sh checkout -- . && git -C apps\anime-sh clean -fdq || goto :fail
    )
    call Setup-WatchTracker.cmd
    if errorlevel 1 goto :fail
    if not exist data mkdir data
    git rev-parse HEAD>"%MARK%"
)

echo ==^> Rebuilding the website
powershell -NoProfile -ExecutionPolicy Bypass -File scripts\Setup-Web.ps1
if errorlevel 1 goto :fail

echo ==^> Starting the website
call Start-Web.cmd
echo.
echo Update finished.
timeout /t 10
exit

:fail
echo.
echo Update FAILED - see the messages above.
pause
exit
