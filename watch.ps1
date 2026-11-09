<#
.SYNOPSIS
    Portable watch tracker CLI.  .\watch.ps1 <command> [options]

.DESCRIPTION
    status | history [--incomplete] [--type anime|movie|series|video] [--sessions]
    resume [<media-id>] | play <file-or-url> [--start S]
    watchlist add|list|remove | stats [--period day|week|month|year]
    search <query> | media show|edit|merge|split|link|tag|note|mark
    export --format json|csv | backup | restore <backup> | doctor
    start | stop | sync | pending | rebuild | ingest

    Run `.\watch.ps1 <command> --help` for the options of a command.
    Everything runs with the bundled Python; your session's environment is not
    changed.
#>
. (Join-Path $PSScriptRoot 'scripts\Common.ps1')
exit (Invoke-WtPython -ArgumentList $args)
