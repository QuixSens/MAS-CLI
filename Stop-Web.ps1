<#
.SYNOPSIS
    Stops the Watch Tracker website's local server. Anime it is playing closes too,
    with progress saved, because anime-sh runs inside the website. MovieBox and
    local-file players stay open and are still tracked. The background tracker is
    not affected.
#>
. (Join-Path $PSScriptRoot 'scripts\Common.ps1')
$Root = Get-WtRoot
exit (Invoke-WtChild -FilePath (Get-WtPython) -ArgumentList @('-s', '-E', (Join-Path $Root 'src\watchweb_main.py'), 'stop') -Environment @{
    PYTHONPYCACHEPREFIX = (Join-Path $Root 'cache\pycache'); PYTHONNOUSERSITE = '1'
})
