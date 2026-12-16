<#
.SYNOPSIS
    Builds the phone's JavaScript engine for yt-dlp: android\app\src\main\jniLibs\arm64-v8a\libqjs.so.

.DESCRIPTION
    QuickJS-ng's single-file source release (pinned by SHA-256, downloaded once into tools\quickjs-src) and
    src\qjs-android\main.c, compiled with the NDK in tools\android.
#>
[CmdletBinding()]
param()
$ErrorActionPreference = 'Stop'
$Root = Split-Path -Parent $PSScriptRoot
$version = 'v0.18.0'
$sha = '6c05066a6b62b483e2ba0f83d7a16688c6958182b214bfd693529434cef84a9e'
$dir = Join-Path $Root "tools\quickjs-src\$version"
$zip = Join-Path $dir 'quickjs-amalgam.zip'
if (-not (Test-Path -LiteralPath $zip)) {
    New-Item -ItemType Directory -Force -Path $dir | Out-Null
    [Net.ServicePointManager]::SecurityProtocol = [Net.SecurityProtocolType]::Tls12
    Invoke-WebRequest -UseBasicParsing -Uri "https://github.com/quickjs-ng/quickjs/releases/download/$version/quickjs-amalgam.zip" -OutFile $zip
}
if ((Get-FileHash -LiteralPath $zip -Algorithm SHA256).Hash -ne $sha) { Remove-Item -LiteralPath $zip; throw 'quickjs-amalgam.zip: checksum mismatch' }
Expand-Archive -LiteralPath $zip -DestinationPath (Join-Path $dir 'src') -Force

$ndk = Get-ChildItem (Join-Path $Root 'tools\android\sdk\ndk') -Directory | Sort-Object Name | Select-Object -Last 1
$clang = Join-Path $ndk.FullName 'toolchains\llvm\prebuilt\windows-x86_64\bin\aarch64-linux-android24-clang.cmd'
$out = Join-Path $Root 'android\app\src\main\jniLibs\arm64-v8a'
New-Item -ItemType Directory -Force -Path $out | Out-Null
$lib = Join-Path $out 'libqjs.so'
& $clang -O2 -DNDEBUG -DQJS_BUILD_LIBC -fPIE -pie -s '-Wl,-z,max-page-size=16384' -w "-I$(Join-Path $dir 'src')" `
    (Join-Path $dir 'src\quickjs-amalgam.c') (Join-Path $Root 'src\qjs-android\main.c') -lm -o $lib
if ($LASTEXITCODE) { throw "clang failed ($LASTEXITCODE)" }
"built $lib ($([math]::Round((Get-Item $lib).Length / 1MB, 1)) MB)"
