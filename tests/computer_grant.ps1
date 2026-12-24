[CmdletBinding()]
param()

$ErrorActionPreference = 'Stop'
$root = Split-Path -Parent $PSScriptRoot
$csc = Join-Path $env:WINDIR 'Microsoft.NET\Framework64\v4.0.30319\csc.exe'
$tempRoot = [IO.Path]::GetFullPath([IO.Path]::GetTempPath()).TrimEnd('\')
$scratch = Join-Path $tempRoot ('AFG-' + [Guid]::NewGuid().ToString('N'))
New-Item -ItemType Directory -Path $scratch | Out-Null
try {
    $testExe = Join-Path $scratch 'ComputerGrantTest.exe'
    $sources = @(
        (Join-Path $PSScriptRoot 'ComputerGrantTest.cs')
        (Join-Path $root 'native\ComputerGrant.cs')
    )
    & $csc /nologo /target:exe /platform:x64 /define:AF_GRANT_TEST "/out:$testExe" /reference:System.Security.dll @sources
    if ($LASTEXITCODE -ne 0) { throw 'Could not compile the isolated grant test.' }
    & $testExe $scratch
    if ($LASTEXITCODE -ne 0) { throw 'The isolated grant test failed.' }
}
finally {
    $resolved = (Resolve-Path -LiteralPath $scratch).Path
    if ((Split-Path -Parent $resolved) -eq $tempRoot -and
        (Split-Path -Leaf $resolved) -cmatch '^AFG-[a-f0-9]{32}$') {
        Remove-Item -LiteralPath $resolved -Recurse
    }
}
