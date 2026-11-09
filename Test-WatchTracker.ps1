<#
.SYNOPSIS
    Runs the automated test suites with the bundled Python and mpv.

.DESCRIPTION
    Results: tests\results\summary.txt / summary.json (+ a full log).
    The integration tests play generated test videos in real time with mpv's
    output disabled (no window, no sound), so a full run takes a few minutes.

.PARAMETER Perf
    Also run the performance measurements (adds ~3 minutes).
.PARAMETER AnimeSh
    Also run anime-sh's own pytest suite on the patched source
    (needs Setup-WatchTracker.ps1 -WithTests once).
.PARAMETER Only
    unit | integration | web | perf | anime-sh
#>
[CmdletBinding()]
param([switch]$Perf, [switch]$AnimeSh, [ValidateSet('unit', 'integration', 'web', 'perf', 'anime-sh')] [string]$Only)
. (Join-Path $PSScriptRoot 'scripts\Common.ps1')
$Root = Get-WtRoot
$a = @('-s', (Join-Path $Root 'tests\run_all.py'))
if ($Perf) { $a += '--perf' }
if ($AnimeSh) { $a += '--anime-sh' }
if ($Only) { $a += @('--only', $Only) }
$tmp = Join-Path $Root 'tmp\tests'
New-Item -ItemType Directory -Force -Path $tmp | Out-Null
exit (Invoke-WtChild -FilePath (Get-WtPython) -ArgumentList $a -Environment @{
    TMP = $tmp; TEMP = $tmp; PYTHONPYCACHEPREFIX = (Join-Path $Root 'cache\pycache'); PYTHONNOUSERSITE = '1'
})
