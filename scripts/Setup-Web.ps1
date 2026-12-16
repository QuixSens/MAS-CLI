<#
.SYNOPSIS
    Installs the website's Python packages and builds its frontend.

.DESCRIPTION
    * envs\web       starlette + uvicorn (config\web-requirements.txt), hash-checked,
                     installed with the bundled Python (pip --target, no dependency
                     resolution, wheels only). Never into a global or user site.
    * envs\web-test  with -WithTests: httpx + psutil for the website tests.
    * web\dist       the built frontend (npm ci + npm run build in web\, using the
                     npm installed on this machine; packages stay in web\node_modules).
    * build\moviebox-bridge  Movies & Series: MovieBox-TUI's library behind the website
                     (scripts\Build-MovieBoxBridge.ps1: the project's Rust toolchain in
                     tools\, offline). Skipped with a note when tools\rust is missing;
                     the website then lists MovieBox titles but does not play them.

    pip's cache and temp files stay inside the project. npm uses its normal shared
    cache (%LOCALAPPDATA%\npm-cache), as the dependency policy allows. The caller's
    environment is not modified.

.PARAMETER WithTests
    Also install envs\web-test.
.PARAMETER SkipFrontend
    Do not build the frontend.
.PARAMETER SkipBridge
    Do not build the MovieBox bridge.
#>
[CmdletBinding()]
param([switch]$WithTests, [switch]$SkipFrontend, [switch]$SkipBridge)
$ErrorActionPreference = 'Stop'
. (Join-Path $PSScriptRoot 'Common.ps1')
$Root = Get-WtRoot
$Python = Get-WtPython
$tmp = Join-Path $Root 'tmp\web-setup'
New-Item -ItemType Directory -Force -Path $tmp | Out-Null
$pipEnv = @{
    PIP_CACHE_DIR = (Join-Path $Root 'cache\pip'); PIP_CONFIG_FILE = 'NUL'; PIP_DISABLE_PIP_VERSION_CHECK = '1'
    PIP_NO_INPUT = '1'; PYTHONNOUSERSITE = '1'; TMP = $tmp; TEMP = $tmp
}

# Update-Web runs this after every pull: work whose inputs did not change is skipped (a stamp file records
# what it was done from), so an update that changed a page takes seconds, not minutes (2026-12-15).
function Test-Stamp([string]$Stamp, [string]$Value) {
    (Test-Path -LiteralPath $Stamp) -and ((Get-Content -LiteralPath $Stamp -Raw -ErrorAction SilentlyContinue) -as [string]).Trim() -eq $Value
}

function Install-Target([string]$Requirements, [string]$Target) {
    $hash = (Get-FileHash -LiteralPath $Requirements -Algorithm SHA256).Hash
    $stamp = Join-Path $Target '.wt-requirements'
    if (Test-Stamp $stamp $hash) { Write-Host "up to date: $Target"; return }
    $staging = "$Target.new"
    if (Test-Path -LiteralPath $staging) { Remove-Item -Recurse -Force -LiteralPath $staging }
    $code = Invoke-WtChild -FilePath $Python -Environment $pipEnv -ArgumentList @(
        '-s', '-E', '-m', 'pip', 'install', '--require-hashes', '--no-deps', '--only-binary=:all:',
        '--no-compile', '--target', $staging, '-r', $Requirements)
    if ($code -ne 0) { throw "pip install -r $Requirements failed ($code)" }
    # Swap only once the new set is complete, so a failed install never leaves a half environment.
    if (Test-Path -LiteralPath $Target) { Remove-Item -Recurse -Force -LiteralPath $Target }
    Move-Item -LiteralPath $staging -Destination $Target
    Set-Content -LiteralPath $stamp -Value $hash -Encoding ASCII
    Write-Host "installed $Target"
}

Install-Target (Join-Path $Root 'config\web-requirements.txt') (Join-Path $Root 'envs\web')
if ($WithTests) {
    Install-Target (Join-Path $Root 'config\web-test-requirements.txt') (Join-Path $Root 'envs\web-test')
}

if (-not $SkipFrontend) {
    $web = Join-Path $Root 'web'
    $npm = Get-Command npm.cmd -ErrorAction SilentlyContinue
    if (-not $npm) { throw 'npm was not found. Install Node.js (it includes npm), or use -SkipFrontend.' }
    $cmd = Join-Path $env:SystemRoot 'System32\cmd.exe'
    $nodeEnv = @{ TMP = $tmp; TEMP = $tmp; npm_config_fund = 'false'; npm_config_audit = 'false';
                  npm_config_update_notifier = 'false' }
    # npm ci deletes and re-creates node_modules (tens of thousands of files, slow under antivirus scanning):
    # only when the lock file changed. The build: only when the web sources differ from the last build.
    $lockHash = (Get-FileHash -LiteralPath (Join-Path $web 'package-lock.json') -Algorithm SHA256).Hash
    $lockStamp = Join-Path $web 'node_modules\.wt-lock'
    $tree = ''
    $git = Get-Command git.exe -ErrorAction SilentlyContinue
    if ($git) {
        $tree = (& $git.Source -C $Root rev-parse HEAD:web 2>$null) -as [string]
        $dirty = (& $git.Source -C $Root status --porcelain -- web 2>$null) -as [string]
        if ($LASTEXITCODE -ne 0 -or $dirty) { $tree = '' }          # local edits: always build
    }
    $buildStamp = Join-Path $web 'dist\.wt-tree'
    $steps = @()
    if (-not (Test-Stamp $lockStamp $lockHash)) { $steps += 'ci' } else { Write-Host 'up to date: web\node_modules' }
    if (-not $tree -or ($steps.Count -gt 0) -or -not (Test-Stamp $buildStamp $tree)) { $steps += 'run build' } else { Write-Host 'up to date: web\dist' }
    foreach ($step in $steps) {
        $code = Invoke-WtChild -FilePath $cmd -ArgumentList @('/d', '/c', "npm $step") -Environment $nodeEnv -WorkingDirectory $web
        if ($code -ne 0) { throw "npm $step failed ($code)" }
        if ($step -eq 'ci') { Set-Content -LiteralPath $lockStamp -Value $lockHash -Encoding ASCII }
        if ($step -eq 'run build' -and $tree) { Set-Content -LiteralPath $buildStamp -Value $tree -Encoding ASCII }
    }
    if ($steps -contains 'run build') { Write-Host "built $web\dist" }
}

if (-not $SkipBridge) {
    if (Test-Path -LiteralPath (Join-Path $Root 'tools\rust\bin\cargo.exe')) {
        & (Join-Path $PSScriptRoot 'Build-MovieBoxBridge.ps1')
    } else {
        Write-Host 'tools\rust is not installed, so Movies & Series playback stays off (Setup-WatchTracker.ps1 -Groups rust, then scripts\Build-MovieBoxBridge.ps1).'
    }
}
