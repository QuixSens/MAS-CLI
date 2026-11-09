<#
.SYNOPSIS
    Builds the Watch Tracker Android TV app (android\) and optionally installs/launches it on the TV.

.DESCRIPTION
    1. stages the Python sources for Chaquopy  -> android\app\build\wt-staging\python
         src\watchtracker, src\watchweb (no __pycache__), envs\anime-sh\anime_sh, android\python-shims\*
    2. stages the assets                       -> android\app\build\wt-staging\assets\wt
         web\dist (-> wt\web\dist), config\watchtracker.toml + metadata.toml (-> wt\config)
    3. runs the Gradle wrapper (assembleDebug, or assembleRelease with -Release)
    4. copies the APK to build\android\WatchTrackerTV-<variant>.apk

    Release builds are signed with data\android\wt-release.jks (created once with keytool; the random
    password is in data\android\keystore.properties - keep both, they are the app's update identity,
    and neither is committed or copied anywhere else).

.PARAMETER Release   Build a signed release APK instead of a debug APK.
.PARAMETER BuildWeb  Run `npm run build` in web\ first (needs D:\Softwares\NodeJS).
.PARAMETER Install   adb install -r the APK on the TV.
.PARAMETER Run       Launch the app on the TV afterwards.
.PARAMETER Device    adb device (default 192.168.1.8:5555).
.PARAMETER Clean     `gradlew clean` first.
#>
[CmdletBinding()]
param(
    [switch]$Release,
    [switch]$BuildWeb,
    [switch]$Install,
    [switch]$Run,
    [switch]$Clean,
    [string]$Device = '192.168.1.8:5555'
)
$ErrorActionPreference = 'Stop'
$Root = Split-Path -Parent $PSScriptRoot
. (Join-Path $PSScriptRoot 'AndroidEnv.ps1')
$sw = [Diagnostics.Stopwatch]::StartNew()

function Sync-Dir([string]$From, [string]$To, [string[]]$ExcludeDirs = @('__pycache__')) {
    if (-not (Test-Path $From)) { throw "Missing source folder: $From" }
    New-Item -ItemType Directory -Force -Path $To | Out-Null
    $args = @($From, $To, '/E', '/NFL', '/NDL', '/NJH', '/NJS', '/NP', '/XD') + $ExcludeDirs + @('/XF', '*.pyc')
    & robocopy @args | Out-Null
    if ($LASTEXITCODE -ge 8) { throw "robocopy failed ($LASTEXITCODE): $From -> $To" }
    $global:LASTEXITCODE = 0
}

$Android = Join-Path $Root 'android'
$Staging = Join-Path $Android 'app\build\wt-staging'
$StagePy = Join-Path $Staging 'python'
$StageAssets = Join-Path $Staging 'assets\wt'

# ---- web build (optional) ------------------------------------------------------------------
if ($BuildWeb) {
    $node = 'D:\Softwares\NodeJS'
    if (-not (Test-Path $node)) { throw "Node.js not found at $node" }
    $env:PATH = "$node;$env:PATH"
    Push-Location (Join-Path $Root 'web')
    try { & npm run build; if ($LASTEXITCODE) { throw "npm run build failed" } } finally { Pop-Location }
}
if (-not (Test-Path (Join-Path $Root 'web\dist\index.html'))) {
    Write-Warning 'web\dist is not built; the APK will not contain the website (use -BuildWeb).'
}

# ---- stage python --------------------------------------------------------------------------
if (Test-Path $Staging) { Remove-Item -Recurse -Force $Staging }
New-Item -ItemType Directory -Force -Path $StagePy, $StageAssets | Out-Null
Sync-Dir (Join-Path $Root 'src\watchtracker') (Join-Path $StagePy 'watchtracker')
Sync-Dir (Join-Path $Root 'src\watchweb')     (Join-Path $StagePy 'watchweb')
Sync-Dir (Join-Path $Root 'envs\anime-sh\anime_sh') (Join-Path $StagePy 'anime_sh')
# anime-sh finds its providers and resolvers through entry points (importlib.metadata), i.e. its dist-info:
# without it the TV app had no anime sources at all ("no source has this show", found 2026-11-08).
Get-ChildItem -LiteralPath $StagePy -Directory -Filter 'anime_sh-*.dist-info' | Remove-Item -Recurse -Force
$animeDist = Get-ChildItem -LiteralPath (Join-Path $Root 'envs\anime-sh') -Directory -Filter 'anime_sh-*.dist-info' | Select-Object -First 1
if (-not $animeDist) { throw 'envs\anime-sh has no anime_sh-*.dist-info (needed for its provider entry points)' }
Sync-Dir $animeDist.FullName (Join-Path $StagePy $animeDist.Name)
$shims = Join-Path $Android 'python-shims'
if (Test-Path $shims) { Sync-Dir $shims $StagePy } else { Write-Warning 'android\python-shims not present yet (WP-P).' }

# ---- stage assets --------------------------------------------------------------------------
if (Test-Path (Join-Path $Root 'web\dist')) { Sync-Dir (Join-Path $Root 'web\dist') (Join-Path $StageAssets 'web\dist') @() }
$cfg = Join-Path $StageAssets 'config'
New-Item -ItemType Directory -Force -Path $cfg | Out-Null
foreach ($f in 'watchtracker.toml', 'metadata.toml') {
    $src = Join-Path $Root "config\$f"
    if (Test-Path $src) { Copy-Item $src $cfg }
}
"staged: python $((Get-ChildItem $StagePy -Recurse -File | Measure-Object).Count) files, assets $((Get-ChildItem $StageAssets -Recurse -File | Measure-Object).Count) files"

# ---- signing (release) ---------------------------------------------------------------------
$variant = if ($Release) { 'release' } else { 'debug' }
if ($Release) {
    $ksDir = Join-Path $Root 'data\android'
    $ks = Join-Path $ksDir 'wt-release.jks'
    $kp = Join-Path $ksDir 'keystore.properties'
    if (-not (Test-Path $ks)) {
        New-Item -ItemType Directory -Force -Path $ksDir | Out-Null
        $bytes = New-Object byte[] 24
        [Security.Cryptography.RandomNumberGenerator]::Create().GetBytes($bytes)
        $pass = [Convert]::ToBase64String($bytes).Replace('+', 'A').Replace('/', 'B').Replace('=', '')
        & (Join-Path $env:JAVA_HOME 'bin\keytool.exe') -genkeypair -v -keystore $ks -alias watchtracker -keyalg RSA `
            -keysize 2048 -validity 10950 -storepass $pass -keypass $pass -dname 'CN=Watch Tracker TV, O=local' | Out-Null
        if ($LASTEXITCODE) { throw 'keytool failed' }
        Set-Content -Path $kp -Value @("storeFile=$ks", "storePassword=$pass", "keyAlias=watchtracker", "keyPassword=$pass") -Encoding ascii
        "created release keystore: $ks (password in $kp)"
    }
    $props = @{}
    Get-Content $kp | ForEach-Object { $k, $v = $_ -split '=', 2; $props[$k] = $v }
    $env:WT_KEYSTORE = $props['storeFile']; $env:WT_KEYSTORE_PASS = $props['storePassword']; $env:WT_KEY_ALIAS = $props['keyAlias']
}

# ---- gradle --------------------------------------------------------------------------------
Push-Location $Android
try {
    $tasks = @()
    if ($Clean) { $tasks += 'clean' }
    $tasks += $(if ($Release) { 'assembleRelease' } else { 'assembleDebug' })
    & .\gradlew.bat @tasks --console=plain
    if ($LASTEXITCODE) { throw "gradle failed ($LASTEXITCODE)" }
} finally { Pop-Location }

$apk = Join-Path $Android "app\build\outputs\apk\$variant\app-$variant.apk"
if (-not (Test-Path $apk)) { throw "APK not found: $apk" }
$out = Join-Path $Root 'build\android'
New-Item -ItemType Directory -Force -Path $out | Out-Null
$dest = Join-Path $out "WatchTrackerTV-$variant.apk"
Copy-Item $apk $dest -Force
"APK: $dest ({0:N1} MB), build took {1:N0} s" -f ((Get-Item $dest).Length / 1MB), $sw.Elapsed.TotalSeconds

# ---- adb -----------------------------------------------------------------------------------
if ($Install -or $Run) {
    $adb = Join-Path $env:ANDROID_HOME 'platform-tools\adb.exe'
    if (-not ((& $adb devices) -match [regex]::Escape($Device) + '\s+device')) { & $adb connect $Device | Out-Host }
    if ($Install) { & $adb -s $Device install -r $dest; if ($LASTEXITCODE) { throw 'adb install failed' } }
    if ($Run) { & $adb -s $Device shell am start -n com.watchtracker.tv/.MainActivity | Out-Host }
}
