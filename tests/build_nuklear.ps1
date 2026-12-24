[CmdletBinding()]
param()

$ErrorActionPreference = 'Stop'
$version = '4.13.3'
$expectedHash = '6236873CF9D1CFFBAFD55F8CD3C13E29FCA7FE21B4A9BAC5EE13E3830788C0F6'
$buildDir = Join-Path (Split-Path -Parent $PSScriptRoot) 'build\nuklear'
$archive = Join-Path $buildDir "nuklear-v$version.zip"
$source = "Nuklear-$version\demo\d3d11\main.c"

$installer = Join-Path ${env:ProgramFiles(x86)} 'Microsoft Visual Studio\Installer\vswhere.exe'
if (!(Test-Path -LiteralPath $installer)) {
    throw 'Install Visual Studio Build Tools with Desktop development with C++ and a Windows 10/11 SDK.'
}
$vs = & $installer -latest -products '*' -requires Microsoft.VisualStudio.Component.VC.Tools.x86.x64 -property installationPath
if (!$vs) {
    throw 'No Visual Studio x64 C++ toolchain found.'
}
$vcvars = Join-Path $vs 'VC\Auxiliary\Build\vcvars64.bat'
if (!(Test-Path -LiteralPath $vcvars)) {
    throw 'Visual Studio vcvars64.bat is missing.'
}

New-Item -ItemType Directory -Path $buildDir -Force | Out-Null
if (!(Test-Path -LiteralPath $archive -PathType Leaf)) {
    $url = "https://codeload.github.com/Immediate-Mode-UI/Nuklear/zip/refs/tags/v$version"
    Invoke-WebRequest -UseBasicParsing -Uri $url -OutFile $archive
}
if ((Get-FileHash -LiteralPath $archive -Algorithm SHA256).Hash -ne $expectedHash) {
    throw "Nuklear archive SHA-256 mismatch. Remove the invalid archive and retry: $archive"
}
Expand-Archive -LiteralPath $archive -DestinationPath $buildDir -Force

Push-Location -LiteralPath $buildDir
try {
    $exe = 'nuklear_d3d11_demo.exe'
    $compile = 'call "' + $vcvars + '" && cl /nologo /O2 /MT /utf-8 /D_CRT_SECURE_NO_DEPRECATE ' +
        "$source /Fe:$exe user32.lib dxguid.lib d3d11.lib /link /SUBSYSTEM:CONSOLE"
    & $env:ComSpec /d /c $compile
    if ($LASTEXITCODE -ne 0) {
        throw 'Compilation failed for the Nuklear Direct3D 11 demo.'
    }
    Get-Item -LiteralPath $exe
}
finally {
    Pop-Location
}
