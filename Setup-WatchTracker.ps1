<#
.SYNOPSIS
    Prepares the portable watch tracker inside this folder. Nothing is installed
    into Windows.

.DESCRIPTION
    Downloads each pinned artifact listed in config\dependencies.json into
    tmp\downloads, verifies its SHA-256, and extracts it under vendor\ or tools\.
    Then it:
      * installs the bundled mpv configuration and tracker script,
      * installs anime-sh and its Python dependencies into envs\anime-sh
        (pip --target, using the bundled Python),
      * builds the patched MovieBox-TUI with the bundled Rust toolchain into
        build\moviebox\,
      * initialises data\watch.db and the app-local configuration,
      * runs the diagnostics.

    It never registers software with Windows, never edits PATH, the registry,
    file associations, profiles, services or scheduled tasks, and never writes
    application state outside this folder. Caches (pip, cargo) and temporary
    files are redirected into this folder for every child process.

    Re-running is safe: verified artifacts are skipped, and patches already
    applied are left alone.

.PARAMETER Groups
    Which artifact groups to fetch. Default: core, streams, ffmpeg, drive, rust.
      core     mpv + Python (required)
      streams  yt-dlp for mpv's streaming-page support
      ffmpeg   ffmpeg for anime-sh downloads and the test media generator
      drive    rclone for My Drive (videos in your own Google Drive)
      rust     Rust + llvm-mingw toolchain to build MovieBox-TUI
.PARAMETER SkipAnimeSh
    Do not install anime-sh's Python dependencies.
.PARAMETER SkipMovieBoxBuild
    Do not build MovieBox-TUI.
.PARAMETER Offline
    Never download; fail if an artifact is missing.
.PARAMETER FetchOnly
    Download, verify and extract the artifacts, then stop.
.PARAMETER WithTests
    Also install anime-sh's test tools (envs\anime-sh-test) and build the
    MovieBox test probe, which Test-WatchTracker.ps1 uses.
#>
[CmdletBinding()]
param(
    [string[]]$Groups = @('core', 'streams', 'ffmpeg', 'drive', 'rust'),
    [switch]$SkipAnimeSh,
    [switch]$SkipMovieBoxBuild,
    [switch]$Offline,
    [switch]$FetchOnly,
    [switch]$WithTests
)

$ErrorActionPreference = 'Stop'
. (Join-Path $PSScriptRoot 'scripts\Common.ps1')
$Root = Get-WtRoot

function Step($m) { Write-Host "==> $m" -ForegroundColor Cyan }
function Ok($m)   { Write-Host "    ok  $m" -ForegroundColor Green }
function Note($m) { Write-Host "        $m" -ForegroundColor DarkGray }

$Sys32 = Join-Path $env:SystemRoot 'System32'
$Curl  = Join-Path $Sys32 'curl.exe'
$Tar   = Join-Path $Sys32 'tar.exe'
foreach ($t in @($Curl, $Tar)) {
    if (-not (Test-Path -LiteralPath $t)) { throw "Required Windows tool not found: $t" }
}

$Tmp       = Join-Path $Root 'tmp'
$Downloads = Join-Path $Tmp 'downloads'
$Extract   = Join-Path $Tmp 'extract'
foreach ($d in @('vendor', 'tools', 'build', 'envs', 'data', 'data\spool', 'data\run',
                 'data\backups', 'logs', 'tmp', 'tmp\downloads', 'tmp\extract', 'cache',
                 'downloads')) {
    New-Item -ItemType Directory -Force -Path (Join-Path $Root $d) | Out-Null
}

# Every child process of this script sees these, and only those children.
$ChildEnv = @{
    TMP = $Tmp; TEMP = $Tmp
    PIP_CACHE_DIR = (Join-Path $Root 'cache\pip')
    PIP_CONFIG_FILE = 'NUL'                 # ignore user/global pip.ini
    PIP_DISABLE_PIP_VERSION_CHECK = '1'
    PIP_NO_INPUT = '1'
    PYTHONNOUSERSITE = '1'
    PYTHONPYCACHEPREFIX = (Join-Path $Root 'cache\pycache')
    CARGO_HOME = (Join-Path $Root 'tools\cargo-home')
    RUSTUP_HOME = (Join-Path $Root 'tools\rustup-home')
    CARGO_TARGET_DIR = (Join-Path $Root 'build\moviebox-target')
    XDG_CACHE_HOME = (Join-Path $Root 'cache')
}

$Manifest = Get-Content -Raw -LiteralPath (Join-Path $Root 'config\dependencies.json') | ConvertFrom-Json
$InstallRecordPath = Join-Path $Root 'data\install-manifest.json'
$InstallRecord = @{}
if (Test-Path -LiteralPath $InstallRecordPath) {
    $obj = Get-Content -Raw -LiteralPath $InstallRecordPath | ConvertFrom-Json
    foreach ($p in $obj.PSObject.Properties) { $InstallRecord[$p.Name] = $p.Value }
}

function Get-Sha256([string]$Path) {
    return (Get-FileHash -Algorithm SHA256 -LiteralPath $Path).Hash.ToLowerInvariant()
}

function Get-Artifact($a) {
    $name = [System.Uri]::UnescapeDataString(($a.url -split '/')[-1])
    $file = Join-Path $Downloads $name
    if ((Test-Path -LiteralPath $file) -and ((Get-Sha256 $file) -eq $a.sha256)) {
        Note "cached $name"
        return $file
    }
    if ($Offline) { throw "Offline and $name is not in tmp\downloads" }
    Note "downloading $name"
    $part = "$file.part"
    # -q first: do not read a user .curlrc. --fail: HTTP errors are errors.
    $code = Invoke-WtChild -FilePath $Curl -ArgumentList @('-q', '-L', '--fail', '--retry', '3',
        '--silent', '--show-error', '-o', $part, $a.url) -Environment $ChildEnv
    if ($code -ne 0) { throw "download failed ($code): $($a.url)" }
    $actual = Get-Sha256 $part
    if ($actual -ne $a.sha256) {
        Remove-Item -LiteralPath $part -Force
        throw "SHA-256 mismatch for $name`n  expected $($a.sha256)`n  actual   $actual"
    }
    Move-Item -LiteralPath $part -Destination $file -Force
    return $file
}

function Expand-Into($archive, $dest, [int]$strip) {
    $work = Join-Path $Extract ([System.IO.Path]::GetFileNameWithoutExtension($archive) + '-' + [guid]::NewGuid().ToString('N').Substring(0, 8))
    New-Item -ItemType Directory -Force -Path $work | Out-Null
    $code = Invoke-WtChild -FilePath $Tar -ArgumentList @('-xf', $archive, '-C', $work) -Environment $ChildEnv
    if ($code -ne 0) { throw "extraction failed ($code): $archive" }
    $src = $work
    for ($i = 0; $i -lt $strip; $i++) {
        $kids = @(Get-ChildItem -LiteralPath $src -Force)
        if ($kids.Count -ne 1 -or -not $kids[0].PSIsContainer) { throw "cannot strip a level from $archive" }
        $src = $kids[0].FullName
    }
    New-Item -ItemType Directory -Force -Path $dest | Out-Null
    Get-ChildItem -LiteralPath $src -Force | ForEach-Object {
        $target = Join-Path $dest $_.Name
        if (Test-Path -LiteralPath $target) { Remove-Item -LiteralPath $target -Recurse -Force }
        Move-Item -LiteralPath $_.FullName -Destination $target
    }
    Remove-Item -LiteralPath $work -Recurse -Force
}

function Install-RustComponent($archive, $dest) {
    # A rust-lang dist tarball holds <pkg>/components plus one directory per
    # component whose contents map 1:1 onto the toolchain root.
    $work = Join-Path $Extract ('rust-' + [guid]::NewGuid().ToString('N').Substring(0, 8))
    New-Item -ItemType Directory -Force -Path $work | Out-Null
    $code = Invoke-WtChild -FilePath $Tar -ArgumentList @('-xf', $archive, '-C', $work) -Environment $ChildEnv
    if ($code -ne 0) { throw "extraction failed ($code): $archive" }
    $pkg = @(Get-ChildItem -LiteralPath $work -Directory)[0].FullName
    $components = Get-Content -LiteralPath (Join-Path $pkg 'components') | Where-Object { $_.Trim() }
    New-Item -ItemType Directory -Force -Path $dest | Out-Null
    foreach ($c in $components) {
        $cdir = Join-Path $pkg $c.Trim()
        Get-ChildItem -LiteralPath $cdir -Recurse -File | ForEach-Object {
            $rel = $_.FullName.Substring($cdir.Length).TrimStart('\')
            if ($rel -eq 'manifest.in') { return }
            $target = Join-Path $dest $rel
            New-Item -ItemType Directory -Force -Path (Split-Path -Parent $target) | Out-Null
            Copy-Item -LiteralPath $_.FullName -Destination $target -Force
        }
    }
    Remove-Item -LiteralPath $work -Recurse -Force
}

# --------------------------------------------------------------------------
Step "Fetching pinned artifacts ($($Groups -join ', '))"
foreach ($a in $Manifest.artifacts) {
    if ($Groups -notcontains $a.group) { continue }
    $destPath = Join-Path $Root $a.dest
    # Per-artifact marker: several artifacts share a destination (the Rust
    # components all go into tools\rust), so "the folder exists" proves nothing.
    if ($a.kind -eq 'file') {
        $installed = (Test-Path -LiteralPath $destPath) -and ((Get-Sha256 $destPath) -eq $a.sha256)
    } else {
        $marker = Join-Path $destPath ".installed-$($a.id)"
        $installed = (Test-Path -LiteralPath $marker) -and ((Get-Content -Raw -LiteralPath $marker).Trim() -eq $a.sha256)
    }
    if ($installed) {
        Ok "$($a.id) $($a.version) already installed"
        continue
    }
    $file = Get-Artifact $a
    switch ($a.kind) {
        'archive'        { Expand-Into $file $destPath ([int]$a.strip) }
        'rust-component' { Install-RustComponent $file $destPath }
        'file'           {
            New-Item -ItemType Directory -Force -Path (Split-Path -Parent $destPath) | Out-Null
            Copy-Item -LiteralPath $file -Destination $destPath -Force
        }
        default { throw "unknown artifact kind $($a.kind)" }
    }
    if ($a.kind -ne 'file') {
        Set-Content -LiteralPath (Join-Path $destPath ".installed-$($a.id)") -Value $a.sha256 -Encoding ASCII
    }
    $InstallRecord[$a.id] = [ordered]@{
        version = $a.version; url = $a.url; sha256 = $a.sha256
        installed_at = (Get-Date).ToUniversalTime().ToString('o'); dest = $a.dest
    }
    Ok "$($a.id) $($a.version) verified and extracted to $($a.dest)"
}

# Record the hash of the executables actually launched.
foreach ($exe in @('vendor\mpv\mpv.exe', 'vendor\python\python.exe', 'vendor\mpv\yt-dlp.exe', 'vendor\ffmpeg\ffmpeg.exe')) {
    $p = Join-Path $Root $exe
    if (Test-Path -LiteralPath $p) {
        $InstallRecord["file:$exe"] = [ordered]@{ sha256 = (Get-Sha256 $p); size = (Get-Item -LiteralPath $p).Length }
    }
}
($InstallRecord | ConvertTo-Json -Depth 5) | Set-Content -LiteralPath $InstallRecordPath -Encoding UTF8
if ($FetchOnly) { Ok 'artifacts ready (-FetchOnly)'; return }

# --------------------------------------------------------------------------
Step 'Installing the bundled mpv configuration'
$portable = Join-Path $Root 'vendor\mpv\portable_config'
$srcCfg = Join-Path $Root 'src\mpv\portable_config'
New-Item -ItemType Directory -Force -Path $portable | Out-Null
Get-ChildItem -LiteralPath $srcCfg -Recurse -File | ForEach-Object {
    $rel = $_.FullName.Substring($srcCfg.Length).TrimStart('\')
    $target = Join-Path $portable $rel
    New-Item -ItemType Directory -Force -Path (Split-Path -Parent $target) | Out-Null
    Copy-Item -LiteralPath $_.FullName -Destination $target -Force
}
$localConf = Join-Path $portable 'local.conf'
if (-not (Test-Path -LiteralPath $localConf)) {
    Set-Content -LiteralPath $localConf -Encoding UTF8 -Value '# Your own mpv options. Setup never overwrites this file.'
}
Ok "vendor\mpv\portable_config (mpv ignores %APPDATA%\mpv when this folder exists)"

# The upstream fontconfig file caches under %LOCALAPPDATA%; ours uses ROOT\cache.
$fontsConf = Join-Path $Root 'vendor\mpv\mpv\fonts.conf'
if ((Test-Path -LiteralPath $fontsConf) -and -not (Test-Path -LiteralPath "$fontsConf.orig")) {
    Copy-Item -LiteralPath $fontsConf -Destination "$fontsConf.orig"
}
Copy-Item -LiteralPath (Join-Path $Root 'src\mpv\mpv\fonts.conf') -Destination $fontsConf -Force
Ok 'fontconfig cache redirected to cache\fontconfig'

# The archive ships scripts that register file associations (registry) or
# replace the pinned build. They are never used by this project; move them
# aside so they cannot be run by accident.
$quarantine = Join-Path $Root 'vendor\mpv\_not-used'
foreach ($item in @('installer', 'mpv-register.bat', 'mpv-unregister.bat', 'updater.bat')) {
    $p = Join-Path $Root "vendor\mpv\$item"
    if (Test-Path -LiteralPath $p) {
        New-Item -ItemType Directory -Force -Path $quarantine | Out-Null
        Move-Item -LiteralPath $p -Destination (Join-Path $quarantine $item) -Force
        Note "quarantined vendor\mpv\$item (registers file associations / self-updates)"
    }
}

# --------------------------------------------------------------------------
Step 'Application sources (pinned commits + integration patches)'
$Git = (Get-Command git.exe -ErrorAction SilentlyContinue)
# git reads (never writes) the user's git config here, so clone and apply see
# the same line-ending settings (core.autocrlf) the working tree was made with.
$GitEnv = $ChildEnv.Clone()
$GitEnv['GIT_TERMINAL_PROMPT'] = '0'
foreach ($src in $Manifest.sources) {
    $repo = Join-Path $Root $src.dest
    $patch = Join-Path $Root $src.patch
    if (-not $Git) { Note "git not found; $($src.id) must be present in $($src.dest) and patched with $($src.patch)"; continue }
    if (-not (Test-Path -LiteralPath $repo)) {
        if ($Offline) { throw "Offline and $($src.dest) is missing" }
        Note "cloning $($src.repo) at $($src.commit.Substring(0, 10))"
        if ((Invoke-WtChild -FilePath $Git.Source -ArgumentList @('clone', '--quiet', $src.repo, $repo) -Environment $GitEnv) -ne 0) { throw "clone of $($src.repo) failed" }
        if ((Invoke-WtChild -FilePath $Git.Source -ArgumentList @('-C', $repo, 'checkout', '--quiet', '--detach', $src.commit) -Environment $GitEnv) -ne 0) { throw "checkout of $($src.commit) failed" }
    }
    if (-not (Test-Path -LiteralPath $patch)) { continue }
    $rev = Invoke-WtChild -FilePath $Git.Source -ArgumentList @('-C', $repo, 'apply', '--reverse', '--check', $patch) -Environment $GitEnv -Quiet
    if ($rev -eq 0) { Ok "$($src.id): integration patch already applied"; continue }
    $fwd = Invoke-WtChild -FilePath $Git.Source -ArgumentList @('-C', $repo, 'apply', '--whitespace=nowarn', $patch) -Environment $GitEnv
    if ($fwd -ne 0) { throw "could not apply $($src.patch) to $($src.dest); it has local changes - inspect with git -C $($src.dest) status" }
    Ok "$($src.id): applied $($src.patch)"
}

$Python = Get-WtPython

# --------------------------------------------------------------------------
if (-not $SkipAnimeSh -and (Test-Path -LiteralPath (Join-Path $Root 'apps\anime-sh'))) {
    Step 'Installing anime-sh into envs\anime-sh (pip --target, bundled Python)'
    $target = Join-Path $Root 'envs\anime-sh'
    if (Test-Path -LiteralPath $target) { Remove-Item -LiteralPath $target -Recurse -Force }
    # The exact versions and file hashes upstream locked in uv.lock, so that pip
    # refuses anything else. anime-sh itself is built from the local source.
    $requirements = Join-Path $Tmp 'anime-sh-requirements.txt'
    $code = Invoke-WtChild -FilePath $Python -ArgumentList @('-s', '-E', (Join-Path $Root 'scripts\uvlock_requirements.py'),
        (Join-Path $Root 'apps\anime-sh\uv.lock'), $requirements, 'tui') -Environment $ChildEnv
    if ($code -ne 0) { throw "could not read anime-sh's uv.lock ($code)" }
    $code = Invoke-WtChild -FilePath $Python -ArgumentList @('-s', '-E', '-m', 'pip', 'install', '--require-hashes', '--no-deps',
        '--target', $target, '--no-warn-script-location', '--disable-pip-version-check', '-r', $requirements) -Environment $ChildEnv
    if ($code -ne 0) { throw "pip install of anime-sh's dependencies failed ($code)" }
    $code = Invoke-WtChild -FilePath $Python -ArgumentList @('-s', '-E', '-m', 'pip', 'install', '--no-deps',
        '--target', $target, '--no-warn-script-location', '--disable-pip-version-check',
        (Join-Path $Root 'apps\anime-sh')) -Environment $ChildEnv
    if ($code -ne 0) { throw "pip install of anime-sh failed ($code)" }
    Ok 'anime-sh installed'
}

# --------------------------------------------------------------------------
if ($WithTests -and -not $SkipAnimeSh) {
    Step "Installing anime-sh's test tools into envs\anime-sh-test (for Test-WatchTracker.ps1)"
    $target = Join-Path $Root 'envs\anime-sh-test'
    $constraints = Join-Path $Tmp 'anime-sh-constraints.txt'
    $code = Invoke-WtChild -FilePath $Python -ArgumentList @('-s', '-E', (Join-Path $Root 'scripts\uvlock_constraints.py'),
        (Join-Path $Root 'apps\anime-sh\uv.lock'), $constraints) -Environment $ChildEnv
    if ($code -ne 0) { throw "could not read anime-sh's uv.lock ($code)" }
    $code = Invoke-WtChild -FilePath $Python -ArgumentList @('-s', '-E', '-m', 'pip', 'install', '--upgrade',
        '--target', $target, '--no-warn-script-location', '-c', $constraints,
        'pytest', 'pytest-asyncio', 'import-linter', 'anyio', 'pyyaml') -Environment $ChildEnv
    if ($code -ne 0) { throw "pip install of test tools failed ($code)" }
    Ok 'test tools installed'
}

# --------------------------------------------------------------------------
if (-not $SkipMovieBoxBuild -and ($Groups -contains 'rust') -and (Test-Path -LiteralPath (Join-Path $Root 'apps\MovieBox-Tui'))) {
    Step 'Building MovieBox-TUI with the bundled toolchain (first build takes several minutes)'
    $build = Join-Path $Root 'scripts\Build-MovieBox.ps1'
    & $build
    if ($WithTests) { & $build -Probe }
    Ok 'build\moviebox\moviebox-tui.exe'
}

# --------------------------------------------------------------------------
Step 'Initialising the tracker database and app-local configuration'
$code = Invoke-WtPython -ArgumentList @('init')
if ($code -ne 0) { throw "tracker init failed ($code)" }

Step 'Running diagnostics'
[void](Invoke-WtPython -ArgumentList @('doctor'))

# Update-Web.cmd re-runs this setup only when the patches or pinned downloads change after this commit.
$GitExe = Get-Command git.exe -ErrorAction SilentlyContinue
if ($GitExe) {
    $head = (& $GitExe.Source -C $Root rev-parse HEAD 2>$null) -as [string]
    if ($LASTEXITCODE -eq 0 -and $head) { Set-Content -LiteralPath (Join-Path $Root 'data\last-full-setup.txt') -Value $head.Trim() -Encoding ASCII }
}

Write-Host ''
Write-Host 'Setup complete. Try:' -ForegroundColor Green
Write-Host '  .\Start-WatchTracker.ps1        # pick anime-sh, MovieBox-TUI or mpv'
Write-Host '  .\watch.ps1 play "D:\Path\To\Movie.mkv"'
Write-Host '  .\watch.ps1 status'
