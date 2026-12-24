[CmdletBinding()]
param()

$ErrorActionPreference = 'Stop'
$version = '1.91.9b'
$expectedHash = 'FD37507C8476A6D14CC7C4B352401F31BCBD0F0D995D35390811E968C466F46E'
$buildDir = Join-Path (Split-Path -Parent $PSScriptRoot) 'build\imgui'
$archive = Join-Path $buildDir "imgui-v$version.zip"
$source = "imgui-$version"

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
    $url = "https://codeload.github.com/ocornut/imgui/zip/refs/tags/v$version"
    Invoke-WebRequest -UseBasicParsing -Uri $url -OutFile $archive
}
if ((Get-FileHash -LiteralPath $archive -Algorithm SHA256).Hash -ne $expectedHash) {
    throw "Dear ImGui archive SHA-256 mismatch. Remove the invalid archive and retry: $archive"
}
Expand-Archive -LiteralPath $archive -DestinationPath $buildDir -Force

Push-Location -LiteralPath $buildDir
try {
    $sources = @(
        "$source\examples\example_win32_directx11\main.cpp"
        "$source\backends\imgui_impl_dx11.cpp"
        "$source\backends\imgui_impl_win32.cpp"
        "$source\imgui.cpp"
        "$source\imgui_demo.cpp"
        "$source\imgui_draw.cpp"
        "$source\imgui_tables.cpp"
        "$source\imgui_widgets.cpp"
    )
    $exe = 'example_win32_directx11.exe'
    $compile = 'call "' + $vcvars + '" && cl /nologo /EHsc /O2 /MT /utf-8 /DUNICODE /D_UNICODE ' +
        "/I$source /I$source\backends " + ($sources -join ' ') +
        " /Fe:$exe /link /SUBSYSTEM:CONSOLE d3d11.lib d3dcompiler.lib"
    & $env:ComSpec /d /c $compile
    if ($LASTEXITCODE -ne 0) {
        throw 'Compilation failed for the Dear ImGui Win32 DirectX11 example.'
    }
    Get-Item -LiteralPath $exe
}
finally {
    Pop-Location
}
