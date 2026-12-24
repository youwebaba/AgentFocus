[CmdletBinding()]
param([switch] $Preflight)

$ErrorActionPreference = 'Stop'

function Assert-PlainPath([string] $Path, [bool] $Directory) {
    $parent = [IO.Path]::GetDirectoryName($Path)
    if ($null -ne $parent) { Assert-PlainPath $parent $true }
    $item = Get-Item -LiteralPath $Path -Force
    if (($item.Attributes -band [IO.FileAttributes]::ReparsePoint) -or $item.PSIsContainer -ne $Directory) {
        throw 'A trial path has unexpected attributes or crosses a reparse point.'
    }
}

$root = [IO.Path]::GetFullPath((Split-Path -Parent $PSScriptRoot))
$build = Join-Path $root 'build'
$evidence = Join-Path $root 'evidence'
$name = 'remember-' + [Guid]::NewGuid().ToString('N')
$trial = Join-Path $build $name
$trialBin = Join-Path $trial 'bin'
$client = Join-Path $trial 'AgentFocusPermissionTest.exe'
$payload = @(
    'agentfocus.py', 'af_broker.py', 'af_windows.py', 'af_computer.py', 'af_canvas.py', 'af_messages.py',
    'bin\Consent.exe', 'bin\AgentFocusNative.exe', 'bin\CaptureWgc.exe'
)

$python = & py -3.14 -E -B -c 'import platform,sys; assert sys.version_info[:2] == (3,14) and platform.machine().upper() in ("AMD64", "X86_64"); print(sys.executable)'
if ($LASTEXITCODE -ne 0 -or $python -isnot [string] -or -not [IO.Path]::IsPathRooted($python)) {
    throw 'Python 3.14 x64 is required for the isolated MCP process.'
}
$compiler = Join-Path $env:WINDIR 'Microsoft.NET\Framework64\v4.0.30319\csc.exe'
$source = Join-Path $PSScriptRoot 'RememberTrial.cs'
Assert-PlainPath $source $false
Assert-PlainPath $root $true
if (-not (Test-Path -LiteralPath $build)) { New-Item -ItemType Directory -Path $build | Out-Null }
Assert-PlainPath $build $true
$report = $null
if (-not $Preflight) {
    Assert-PlainPath $root $true
    if (-not (Test-Path -LiteralPath $evidence)) { New-Item -ItemType Directory -Path $evidence | Out-Null }
    Assert-PlainPath $evidence $true
    $report = (New-Item -ItemType Directory -Path (Join-Path $evidence $name)).FullName
    Assert-PlainPath $report $true
}

$summary = [ordered]@{ passed = $false; payload_matches = $false; isolated_build_cleanup = $false }
$staged = [System.Collections.Generic.List[string]]::new()
$trialCreated = $false
$binCreated = $false
try {
    New-Item -ItemType Directory -Path $trial | Out-Null
    $trialCreated = $true
    Assert-PlainPath $trial $true
    New-Item -ItemType Directory -Path $trialBin | Out-Null
    $binCreated = $true
    Assert-PlainPath $trialBin $true
    foreach ($file in $payload) {
        $original = Join-Path $root $file
        $copy = Join-Path $trial $file
        Assert-PlainPath $original $false
        $staged.Add($copy)
        [IO.File]::Copy($original, $copy, $false)
        if ((Get-FileHash -LiteralPath $original).Hash -ne (Get-FileHash -LiteralPath $copy).Hash) {
            throw 'The isolated AgentFocus payload does not match the checkout.'
        }
    }
    $summary.payload_matches = $true
    $staged.Add($client)
    & $compiler /nologo /target:exe /platform:x64 /reference:System.Web.Extensions.dll "/out:$client" $source
    if ($LASTEXITCODE -ne 0) { throw 'Could not compile the fixed permission test client.' }
    Assert-PlainPath $client $false
    $mode = if ($Preflight) { '--preflight' } else { '--attended' }
    $clientResult = $null
    & $client $python $mode | ForEach-Object {
        if ($_.StartsWith('RESULT ')) {
            $clientResult = $_.Substring(7) | ConvertFrom-Json
        }
        else { Write-Host $_ }
    }
    $clientExit = $LASTEXITCODE
    if ($null -eq $clientResult) { throw 'The permission client did not produce a test result.' }
    foreach ($field in $clientResult.PSObject.Properties) { $summary[$field.Name] = $field.Value }
    if ($clientExit -ne 0 -or -not $summary.passed) { throw 'The permission test did not pass.' }
}
catch {
    $summary.passed = $false
    if (-not $summary.Contains('failure')) { $summary['failure'] = 'Permission trial setup or execution failed.' }
    throw
}
finally {
    try {
        if ($trialCreated) {
            # Delete only the exact files staged by this run. Nonempty directories are left alone.
            if (([IO.Path]::GetDirectoryName($trial) -ne $build) -or ([IO.Path]::GetFileName($trial) -cnotmatch '^remember-[a-f0-9]{32}$')) {
                throw 'The trial cleanup path did not match its isolated build directory.'
            }
            Assert-PlainPath $trial $true
            foreach ($file in $staged) {
                if (Test-Path -LiteralPath $file) {
                    Assert-PlainPath $file $false
                    [IO.File]::Delete($file)
                }
            }
            if ($binCreated) {
                Assert-PlainPath $trialBin $true
                [IO.Directory]::Delete($trialBin)
            }
            [IO.Directory]::Delete($trial)
        }
        $summary.isolated_build_cleanup = $true
    }
    catch {
        $summary.passed = $false
        $summary['build_cleanup_failure'] = 'The isolated build directory could not be safely removed.'
        Write-Warning $summary.build_cleanup_failure
    }
    if ($null -ne $report) {
        Assert-PlainPath $report $true
        $summaryPath = Join-Path $report 'summary.json'
        $stream = [IO.File]::Open($summaryPath, [IO.FileMode]::CreateNew)
        try {
            $bytes = [Text.Encoding]::UTF8.GetBytes(($summary | ConvertTo-Json))
            $stream.Write($bytes, 0, $bytes.Length)
        }
        finally { $stream.Dispose() }
        Write-Host "Evidence saved to evidence/$name/summary.json."
    }
}

if (-not $summary.passed) { throw 'The permission test was incomplete.' }
if (-not $Preflight) { Write-Host 'PASS: Always allow saved and restored access, and offline revoke cleared it.' }
