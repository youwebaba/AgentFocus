[CmdletBinding()]
param()

$ErrorActionPreference = 'Stop'

$framework = Join-Path $env:WINDIR 'Microsoft.NET\Framework64\v4.0.30319'
$csc = Join-Path $framework 'csc.exe'
$wpf = Join-Path $framework 'WPF'
$installer = Join-Path ${env:ProgramFiles(x86)} 'Microsoft Visual Studio\Installer\vswhere.exe'
if (!(Test-Path -LiteralPath $csc) -or !(Test-Path -LiteralPath $installer)) {
    throw 'Install .NET Framework 4.8 and Visual Studio Build Tools with Desktop development with C++ and a Windows 10/11 SDK.'
}

$vs = & $installer -latest -products '*' -requires Microsoft.VisualStudio.Component.VC.Tools.x86.x64 -property installationPath
if (!$vs) {
    throw 'No Visual Studio x64 C++ toolchain found.'
}
$vcvars = Join-Path $vs 'VC\Auxiliary\Build\vcvars64.bat'
if (!(Test-Path -LiteralPath $vcvars)) {
    throw 'Visual Studio vcvars64.bat is missing.'
}

function Build-Managed {
    param([string] $Name, [string] $Type, [string[]] $References)
    $sources = @("native\$Name.cs")
    if ($Name -in @('Consent', 'Fixture')) {
        $sources += 'native\Neumorphism.cs'
    }
    if ($Name -eq 'Consent') {
        $sources += @('native\ComputerConsent.cs', 'native\ComputerGrant.cs', 'native\ComputerTargets.cs')
    }
    & $csc /nologo /optimize+ /platform:x64 "/target:$Type" "/out:bin\$Name.exe" @References @sources
    if ($LASTEXITCODE -ne 0) { throw "Compilation failed for $Name." }
}

Push-Location -LiteralPath $PSScriptRoot
try {
    New-Item -ItemType Directory -Path bin -Force | Out-Null
    Build-Managed AgentFocusNative exe @(
        '/reference:System.Drawing.dll'
        '/reference:System.Web.Extensions.dll'
        "/reference:$wpf\UIAutomationClient.dll"
        "/reference:$wpf\UIAutomationTypes.dll"
        "/reference:$wpf\WindowsBase.dll"
    )
    Build-Managed Fixture winexe @('/reference:System.Drawing.dll', '/reference:System.Windows.Forms.dll')
    Build-Managed Consent winexe @('/reference:System.Drawing.dll', '/reference:System.Windows.Forms.dll', '/reference:System.Web.Extensions.dll', '/reference:System.Security.dll')
    if (Test-Path -LiteralPath 'native\CanvasFixture.cs') {
        Build-Managed CanvasFixture winexe @('/reference:System.Drawing.dll', '/reference:System.Windows.Forms.dll')
    }
    $compile = 'call "' + $vcvars + '" && cl /nologo /EHsc /std:c++20 /O2 /MT /Fo:bin\CaptureWgc.obj /Fe:bin\CaptureWgc.exe native\CaptureWgc.cpp /link d3d11.lib windowsapp.lib user32.lib'
    & $env:ComSpec /d /c $compile
    if ($LASTEXITCODE -ne 0) { throw 'Compilation failed for CaptureWgc.' }
}
finally {
    Pop-Location
}
