<#
.SYNOPSIS
    Builds the Matinee Android app (android\) and optionally installs/launches it on the TV.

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
.PARAMETER Phone     Build for 64-bit Android phones (arm64-v8a) -> WatchTrackerPhone-<variant>.apk. Same app: it notices
                     whether it runs on a TV or a phone. -Install / -Run then use the only device connected by USB.
                     Both variants are signed with data\android\phone.keystore, so either installs over the other.
.PARAMETER Publish   With -Phone: build the release variant and put it into the app's private Drive folder, where the
                     phone finds it (watchtracker.app_update). Needs sync to be connected on this PC.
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
    [switch]$Phone,
    [switch]$Publish,
    [string]$Device
)
$ErrorActionPreference = 'Stop'
$Root = Split-Path -Parent $PSScriptRoot
. (Join-Path $PSScriptRoot 'AndroidEnv.ps1')
$sw = [Diagnostics.Stopwatch]::StartNew()
if ($Publish) { if (-not $Phone) { throw '-Publish is for the phone app: add -Phone' }; $Release = $true }
$now = Get-Date
$env:WT_VERSION_CODE = [string][int][Math]::Floor([DateTimeOffset]::new($now).ToUnixTimeSeconds() / 60)
$env:WT_VERSION_NAME = $now.ToString('yyyy.MM.dd.HHmm')
$env:WT_KEYSTORE = $null; $env:WT_KEYSTORE_PASS = $null; $env:WT_KEY_ALIAS = $null
$abi, $label = if ($Phone) { 'arm64-v8a', 'Phone' } else { 'armeabi-v7a', 'TV' }
if (-not $Device -and $abi -eq 'armeabi-v7a') { $Device = if ($env:WT_TV_SERIAL) { $env:WT_TV_SERIAL } else { '192.168.1.9:5555' } }   # the TV's address can change (DHCP)
$env:WT_ABIS = $abi
$bridge = Join-Path $Root "android\app\src\main\jniLibs\$abi\libmoviebox_bridge.so"
if (-not (Test-Path $bridge)) { throw "The MovieBox bridge for $abi is not built: .\scripts\Build-MovieBoxBridge-Android.ps1 -Abi $abi" }
if ($Phone -and -not (Test-Path (Join-Path $Root "android\app\src\main\jniLibs\$abi\libqjs.so"))) {
    & (Join-Path $PSScriptRoot 'Build-QuickJS-Android.ps1')      # yt-dlp's engine for age-restricted videos
}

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
# YouTube: yt-dlp's pure-Python archive (the version this PC uses), checked against the release's SHA-256 list. The app
# imports it (watchtracker.ytdlp.library); newer releases are fetched on the phone itself.
$py = Join-Path $Root 'vendor\python\python.exe'
$env:PYTHONPATH = Join-Path $Root 'src'
$ytArchive = & $py -s -c "from watchtracker import ytdlp; from watchtracker.paths import Paths; print(ytdlp.fetch_archive(Paths.default()))"
Remove-Item Env:PYTHONPATH
if ($LASTEXITCODE -or -not $ytArchive -or -not (Test-Path $ytArchive)) { throw 'could not get the yt-dlp archive for YouTube' }
$ytDest = Join-Path $StageAssets 'vendor\yt-dlp'
New-Item -ItemType Directory -Force -Path $ytDest | Out-Null
Copy-Item $ytArchive (Join-Path $ytDest 'yt-dlp') -Force
"staged: python $((Get-ChildItem $StagePy -Recurse -File | Measure-Object).Count) files, assets $((Get-ChildItem $StageAssets -Recurse -File | Measure-Object).Count) files"

# ---- signing (release) ---------------------------------------------------------------------
$variant = if ($Release) { 'release' } else { 'debug' }
if ($Phone) {
    # The key the phone's app was first installed with (2026-12-13, Android's debug key made on this PC), kept with the
    # data because tools\ can be set up again: without this very file every update would need an uninstall.
    $ks = Join-Path $Root 'data\android\phone.keystore'
    if (-not (Test-Path $ks)) {
        $first = Join-Path $env:ANDROID_USER_HOME 'debug.keystore'
        if (-not (Test-Path $first)) { throw "No signing key: $ks is missing. Restore it from a backup; a new key means uninstalling the app on the phone first." }
        New-Item -ItemType Directory -Force -Path (Split-Path $ks) | Out-Null
        Copy-Item $first $ks
    }
    $env:WT_KEYSTORE = $ks; $env:WT_KEYSTORE_PASS = 'android'; $env:WT_KEY_ALIAS = 'androiddebugkey'
}
elseif ($Release) {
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
$dest = Join-Path $out "WatchTracker$label-$variant.apk"
Copy-Item $apk $dest -Force
"APK: $dest ({0:N1} MB), build took {1:N0} s" -f ((Get-Item $dest).Length / 1MB), $sw.Elapsed.TotalSeconds

# ---- adb -----------------------------------------------------------------------------------
if ($Install -or $Run) {
    $adb = Join-Path $env:ANDROID_HOME 'platform-tools\adb.exe'
    if (-not $Device) {
        $found = @((& $adb devices) -match '\tdevice$' | ForEach-Object { ($_ -split '\t')[0] } | Where-Object { $_ -notmatch '^192\.168\.1\.8:' })
        if ($found.Count -ne 1) { throw "Expected one connected device, found $($found.Count). Connect the phone by USB with USB debugging on, or give -Device." }
        $Device = $found[0]
    }
    elseif (-not ((& $adb devices) -match [regex]::Escape($Device) + '\s+device')) { & $adb connect $Device | Out-Host }
    if ($Install) { & $adb -s $Device install -r $dest; if ($LASTEXITCODE) { throw 'adb install failed' } }
    if ($Run) { & $adb -s $Device shell am start -n com.watchtracker.tv/.MainActivity | Out-Host }
}

# ---- publish (phone) -----------------------------------------------------------------------
if ($Publish) {
    "uploading version $env:WT_VERSION_NAME"
    $env:PYTHONPATH = Join-Path $Root 'src'
    & (Join-Path $Root 'vendor\python\python.exe') -m watchtracker.app_update publish $dest phone $env:WT_VERSION_CODE $env:WT_VERSION_NAME
    if ($LASTEXITCODE) { throw 'the new version was built but not published' }
}
