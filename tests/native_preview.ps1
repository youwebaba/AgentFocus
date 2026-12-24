[CmdletBinding()]
param(
    [switch] $ConfirmInertPreview,
    [string] $OutputDirectory
)

$ErrorActionPreference = 'Stop'
if (!$ConfirmInertPreview) { throw 'Explicit inert preview confirmation is required.' }
$root = Split-Path -Parent $PSScriptRoot
if (!$OutputDirectory) { $OutputDirectory = Join-Path $root 'evidence\native-preview-wgc' }
$csc = Join-Path $env:WINDIR 'Microsoft.NET\Framework64\v4.0.30319\csc.exe'
$wgc = Join-Path $root 'bin\CaptureWgc.exe'
if (!(Test-Path -LiteralPath $wgc -PathType Leaf)) { throw 'Build CaptureWgc.exe before running the preview.' }
$privatePreview = Join-Path ([IO.Path]::GetTempPath()) ('AgentFocus-preview-' + [Guid]::NewGuid().ToString('N') + '.exe')

try {
    $sources = @(
        (Join-Path $PSScriptRoot 'NativePreview.cs')
        (Join-Path $root 'native\Neumorphism.cs')
        (Join-Path $root 'native\Consent.cs')
        (Join-Path $root 'native\ComputerConsent.cs')
        (Join-Path $root 'native\ComputerGrant.cs')
        (Join-Path $root 'native\ComputerTargets.cs')
        (Join-Path $root 'native\Fixture.cs')
    )
    & $csc /nologo /target:exe /platform:x64 /define:AF_PREVIEW /main:NativePreview "/out:$privatePreview" /reference:System.Drawing.dll /reference:System.Windows.Forms.dll /reference:System.Web.Extensions.dll /reference:System.Security.dll @sources
    if ($LASTEXITCODE -ne 0) { throw 'Could not compile the private native preview.' }
    & $privatePreview $wgc $OutputDirectory
    if ($LASTEXITCODE -ne 0) { throw 'Native preview regression did not pass.' }
}
finally {
    if (Test-Path -LiteralPath $privatePreview -PathType Leaf) { Remove-Item -LiteralPath $privatePreview }
}
