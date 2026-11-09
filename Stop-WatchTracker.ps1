<#
.SYNOPSIS
    Stops the background tracker after it has ingested every queued event.
    Players that are still open keep queueing events in data\spool; they are
    ingested the next time the tracker or any watch.ps1 command runs.
#>
. (Join-Path $PSScriptRoot 'scripts\Common.ps1')
exit (Invoke-WtPython -ArgumentList @('stop'))
