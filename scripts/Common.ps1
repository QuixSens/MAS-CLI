# Shared helpers for the project's PowerShell entry points.
#
# Containment rule: nothing here assigns to $env:. Child processes get their own
# environment block built from a copy of the current one, so the caller's
# session is identical before and after any script in this folder runs.


$script:Root = Split-Path -Parent $PSScriptRoot

function Get-WtRoot { return $script:Root }

function Get-WtPython {
    $py = Join-Path $script:Root 'vendor\python\python.exe'
    if (-not (Test-Path -LiteralPath $py)) {
        throw "Portable Python is missing ($py). Run .\Setup-WatchTracker.ps1 first."
    }
    return $py
}

function Get-WtPythonW {
    return (Join-Path $script:Root 'vendor\python\pythonw.exe')
}

function ConvertTo-WtArgument {
    # Quote one argument for CreateProcess using the CommandLineToArgvW rules,
    # so paths with spaces, quotes or trailing backslashes survive intact.
    param([string]$Value)
    if ($null -eq $Value) { return '""' }
    if ($Value.Length -gt 0 -and $Value -notmatch '[\s"]') { return $Value }
    $sb = New-Object System.Text.StringBuilder
    [void]$sb.Append('"')
    $backslashes = 0
    foreach ($ch in $Value.ToCharArray()) {
        if ($ch -eq '\') { $backslashes++; continue }
        if ($ch -eq '"') {
            [void]$sb.Append('\' * ($backslashes * 2 + 1)); [void]$sb.Append('"')
        } else {
            if ($backslashes) { [void]$sb.Append('\' * $backslashes) }
            [void]$sb.Append($ch)
        }
        $backslashes = 0
    }
    if ($backslashes) { [void]$sb.Append('\' * ($backslashes * 2)) }
    [void]$sb.Append('"')
    return $sb.ToString()
}

function Invoke-WtChild {
    # Run a program in the current console with a process-local environment.
    #   -Environment  hashtable of variables to set (value $null removes one)
    #   -PrependPath  directories placed at the front of the child's PATH
    #   -ReplacePath  use exactly this PATH for the child
    #   -Quiet        discard the child's output (a check whose failure is an answer, not an error)
    param(
        [Parameter(Mandatory)] [string]$FilePath,
        [string[]]$ArgumentList = @(),
        [hashtable]$Environment = @{},
        [string[]]$PrependPath = @(),
        [string]$ReplacePath = $null,
        [string]$WorkingDirectory = $script:Root,
        [switch]$Quiet
    )
    $psi = New-Object System.Diagnostics.ProcessStartInfo
    $psi.FileName = $FilePath
    $psi.Arguments = (($ArgumentList | ForEach-Object { ConvertTo-WtArgument $_ }) -join ' ')
    $psi.UseShellExecute = $false
    $psi.WorkingDirectory = $WorkingDirectory
    foreach ($k in $Environment.Keys) {
        if ($null -eq $Environment[$k]) {
            if ($psi.EnvironmentVariables.ContainsKey($k)) { $psi.EnvironmentVariables.Remove($k) }
        } else {
            $psi.EnvironmentVariables[$k] = [string]$Environment[$k]
        }
    }
    if ($ReplacePath) {
        $psi.EnvironmentVariables['PATH'] = $ReplacePath
    } elseif ($PrependPath.Count -gt 0) {
        $psi.EnvironmentVariables['PATH'] = (($PrependPath -join ';') + ';' + $psi.EnvironmentVariables['PATH'])
    }
    if ($Quiet) { $psi.RedirectStandardOutput = $true; $psi.RedirectStandardError = $true }
    $proc = [System.Diagnostics.Process]::Start($psi)
    if ($Quiet) { $null = $proc.StandardOutput.ReadToEndAsync(); $null = $proc.StandardError.ReadToEndAsync() }
    $proc.WaitForExit()
    return $proc.ExitCode
}

function Invoke-WtPython {
    # Run the tracker CLI. -s skips the per-user site-packages, -E ignores
    # PYTHON* variables; the entry script puts .\src on sys.path itself.
    param([string[]]$ArgumentList = @())
    $py = Get-WtPython
    $entry = Join-Path $script:Root 'src\watchtracker_main.py'
    return (Invoke-WtChild -FilePath $py -ArgumentList (@('-s', '-E', $entry) + $ArgumentList))
}
