<#
.SYNOPSIS
    Gives the phone app the YouTube sign-in saved on this computer (for age-restricted videos), by USB.

.DESCRIPTION
    Sign in on the website first (YouTube > Manage > Sign in). The file goes into the app's own folder on the
    phone, which other apps cannot reach; the app takes it into its private storage and deletes it.
#>
[CmdletBinding()]
param()
$ErrorActionPreference = 'Stop'
$Root = Split-Path -Parent $PSScriptRoot
$cookies = Join-Path $Root 'data\web\youtube-cookies.txt'
if (-not (Test-Path -LiteralPath $cookies)) { throw 'No sign-in is saved here. In Matinee: YouTube > Manage > Sign in.' }
$adb = Join-Path $Root 'tools\android\sdk\platform-tools\adb.exe'
$dir = '/sdcard/Android/data/com.watchtracker.tv/files'
& $adb shell mkdir -p $dir
& $adb push $cookies "$dir/youtube-cookies.txt"
if ($LASTEXITCODE) { throw 'The phone did not take the file. Connect it by USB with USB debugging on.' }
'Sent. The app takes it over the next time the YouTube page is opened.'
