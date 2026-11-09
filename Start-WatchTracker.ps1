<#
.SYNOPSIS
    Starts the background tracker, then offers anime-sh, MovieBox-TUI or the
    bundled mpv.

.PARAMETER NoMenu
    Only start the background tracker.
.PARAMETER App
    Skip the menu: anime | moviebox | mpv.
.PARAMETER Target
    With -App mpv: the file or URL to play.
#>
[CmdletBinding()]
param(
    [switch]$NoMenu,
    [ValidateSet('anime', 'moviebox', 'mpv')] [string]$App,
    [string]$Target
)
. (Join-Path $PSScriptRoot 'scripts\Common.ps1')

$code = Invoke-WtPython -ArgumentList @('start', '--no-idle-exit')
if ($NoMenu) { exit $code }
switch ($App) {
    'anime'    { exit (Invoke-WtPython -ArgumentList @('launch', 'anime')) }
    'moviebox' { exit (Invoke-WtPython -ArgumentList @('launch', 'moviebox')) }
    'mpv'      {
        if (-not $Target) { $Target = Read-Host 'File path or URL' }
        exit (Invoke-WtPython -ArgumentList @('play', $Target.Trim('"')))
    }
    default    { exit (Invoke-WtPython -ArgumentList @('launch', 'menu')) }
}
