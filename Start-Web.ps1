<#
.SYNOPSIS
    Opens the Watch Tracker website (starting its local server if needed).

.DESCRIPTION
    The server listens on 127.0.0.1 only and keeps running in the background
    until .\Stop-Web.ps1, or until it has been idle (no page open, nothing
    playing) for 30 minutes. First time: run .\scripts\Setup-Web.ps1.

.PARAMETER Browser
    edge (default): an Edge app window with the project's own profile in data\browser.
    default: your default browser.  none: only print the sign-in link.
#>
[CmdletBinding()]
param([ValidateSet('edge', 'default', 'none')] [string]$Browser = 'edge')
. (Join-Path $PSScriptRoot 'scripts\Common.ps1')
$Root = Get-WtRoot
exit (Invoke-WtChild -FilePath (Get-WtPython) -ArgumentList @('-s', '-E', (Join-Path $Root 'src\watchweb_main.py'), 'start', '--browser', $Browser) -Environment @{
    PYTHONPYCACHEPREFIX = (Join-Path $Root 'cache\pycache'); PYTHONNOUSERSITE = '1'
})
