<#
.SYNOPSIS
    Runs anime-sh's pytest suite (or selected tests) against apps\anime-sh with
    the bundled Python, keeping every temporary file inside the project.

.EXAMPLE
    .\scripts\Test-AnimeSh.ps1 tests/tui/test_sub_dub_and_forget.py
#>
param([Parameter(ValueFromRemainingArguments = $true)] [string[]]$PytestArgs)
. (Join-Path $PSScriptRoot 'Common.ps1')
$Root = Get-WtRoot
$tmp = Join-Path $Root 'tmp\anime-sh-tests'
New-Item -ItemType Directory -Force -Path $tmp | Out-Null
$args2 = @('-s', '-m', 'pytest', '-p', 'no:cacheprovider', "--basetemp=$tmp\pytest", '-q') + $PytestArgs
exit (Invoke-WtChild -FilePath (Get-WtPython) -ArgumentList $args2 -WorkingDirectory (Join-Path $Root 'apps\anime-sh') -Environment @{
    TMP = $tmp; TEMP = $tmp; ANIME_SH_HOME = (Join-Path $tmp 'home')
    PYTHONPYCACHEPREFIX = (Join-Path $Root 'cache\pycache'); PYTHONNOUSERSITE = '1'
    PYTHONPATH = "$Root\apps\anime-sh\src;$Root\envs\anime-sh;$Root\envs\anime-sh-test"
    PATH = "$Root\vendor\mpv;$Root\vendor\ffmpeg;$env:PATH"
    WATCHTRACKER_SPOOL_DIR = (Join-Path $tmp 'spool'); WATCHTRACKER_AUTOSTART = '0'; WATCHTRACKER_TEST_HEADLESS = '1'
})
