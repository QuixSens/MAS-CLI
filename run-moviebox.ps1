<#
.SYNOPSIS
    Runs the locally built MovieBox-TUI with the bundled mpv and tracker.

.DESCRIPTION
    MovieBox-TUI's config, history, favorites, cache and logs live under
    data\apps\moviebox, cache\moviebox and logs\moviebox. Before it starts,
    newer canonical progress is queued into its own resume inbox; afterwards
    the session is ingested. Your session's environment is not changed.
#>
. (Join-Path $PSScriptRoot 'scripts\Common.ps1')
exit (Invoke-WtPython -ArgumentList (@('launch', 'moviebox') + $args))
