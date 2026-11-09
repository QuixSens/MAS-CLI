<#
.SYNOPSIS
    Runs anime-sh from this folder with the bundled mpv and tracker.

.DESCRIPTION
    Any arguments are passed to anime-sh, e.g.:
      .\run-anime.ps1                      # the TUI
      .\run-anime.ps1 play "frieren" -e 3
      .\run-anime.ps1 continue

    Before anime-sh starts, newer canonical progress is written into its own
    resume data; afterwards the session is ingested. anime-sh's config, data and
    cache live in data\apps\anime-sh. Your session's environment is not changed.
#>
. (Join-Path $PSScriptRoot 'scripts\Common.ps1')
exit (Invoke-WtPython -ArgumentList (@('launch', 'anime') + $args))
