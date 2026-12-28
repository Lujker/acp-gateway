# Install an extracted release on native Windows without a Git checkout.
[CmdletBinding()]
param(
    [string]$From,
    [string]$ConfigDir
)
$ErrorActionPreference = 'Stop'
function Invoke-Checked {
    param([string]$Program, [string[]]$Arguments)
    & $Program @Arguments
    if ($LASTEXITCODE -ne 0) { throw "Command failed (exit $LASTEXITCODE)." }
}
function ConvertTo-LocalUri([string]$Path) {
    # Encode each path segment once. A literal "%20" must not become a space.
    $parts = $Path.Replace('\', '/').Split('/')
    for ($i = 1; $i -lt $parts.Length; $i++) {
        $parts[$i] = [Uri]::EscapeDataString($parts[$i])
    }
    $prefix = if ($parts[0]) { 'file:///' } elseif ($parts[1]) { 'file://' } else { 'file:' }
    return $prefix + ($parts -join '/')
}
$uv = (Get-Command uv -ErrorAction Stop).Source
if (-not $From) {
    $wheels = @(Get-ChildItem -LiteralPath $PSScriptRoot -Filter 'acp_gateway-*.whl')
    if ($wheels.Count -ne 1) { throw 'Expected one release wheel; specify -From explicitly.' }
    $From = $wheels[0].FullName
}
# uv writes UTF-8 even in a legacy Windows console. Scope the change to
# reading the path and restore the caller's encoding on failure too.
$previousEncoding = [Console]::OutputEncoding
try {
    [Console]::OutputEncoding = [System.Text.UTF8Encoding]::new($false)
    $binDir = (& $uv tool dir --bin).Trim()
    if ($LASTEXITCODE -ne 0) { throw 'Cannot locate uv tool executables.' }
} finally {
    [Console]::OutputEncoding = $previousEncoding
}
$entry = Join-Path $binDir 'acpgw.exe'
$constraints = Join-Path $PSScriptRoot 'requirements.lock.txt'
if (Test-Path -LiteralPath $entry) {
    $arguments = @()
    if ($ConfigDir) {
        $arguments += @('--config', (Join-Path $ConfigDir 'config.yaml'), '--env-file', (Join-Path $ConfigDir '.env'))
    }
    $arguments += @('update', '--from', $From)
    if (Test-Path -LiteralPath $constraints) { $arguments += @('--constraints', $constraints) }
    $handoff = Join-Path ([System.IO.Path]::GetTempPath()) ([System.Guid]::NewGuid().ToString() + '.acpgw.json')
    try {
        $arguments += @('--handoff-file', $handoff)
        Invoke-Checked $entry $arguments
        $plan = Get-Content -LiteralPath $handoff -Raw | ConvertFrom-Json
        Invoke-Checked $plan.python @($plan.worker, $plan.manifest)
    } finally {
        Remove-Item -LiteralPath $handoff -Force -ErrorAction SilentlyContinue
    }
} else {
    if ($From -like '*.whl' -and (Test-Path -LiteralPath $From -PathType Leaf -ErrorAction SilentlyContinue)) {
        $wheel = (Get-Item -LiteralPath $From).FullName
        $From = 'acp-gateway @ ' + (ConvertTo-LocalUri $wheel)
    }
    $arguments = @('tool', 'install', '--python', '3.12', $From)
    if (Test-Path -LiteralPath $constraints) {
        # uv before 0.13 splits even quoted constraint paths at spaces.
        $arguments += @('--constraints', (ConvertTo-LocalUri $constraints))
    }
    Invoke-Checked $uv $arguments
}
$setup = @('setup')
if ($ConfigDir) { $setup += @('--config-dir', $ConfigDir) }
Invoke-Checked $entry $setup
Write-Output "Installed: $entry"
Write-Output 'Run uv tool update-shell if the tool directory is not on PATH.'
