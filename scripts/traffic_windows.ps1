# Endpoint counters for measure_traffic.py. Keep identifiers inside this process.
param(
    [Parameter(Mandatory)][ValidateRange(1, 2147483647)][int]$IfIndex,
    [Parameter(Mandatory)][ValidateRange(1, 3600)][int]$Seconds
)
$ErrorActionPreference = 'Stop'
$ProgressPreference = 'SilentlyContinue'
$WarningPreference = 'SilentlyContinue'

. "$PSScriptRoot/radio_counters.ps1"

$result = @{}
try {
    # Keep first-use module loading outside the measurement interval.
    Start-Sleep -Milliseconds 0
    $first = Read-AcpStudyTraffic $IfIndex
    if ($null -ne $first -and [System.Diagnostics.Stopwatch]::IsHighResolution) {
        $watch = [System.Diagnostics.Stopwatch]::StartNew()
        Start-Sleep -Seconds $Seconds
        $last = Read-AcpStudyTraffic $IfIndex
        $watch.Stop()
        if ($null -ne $last) {
            $result = @{
                same = $first.key -ceq $last.key -and $first.kind -eq $last.kind
                loopback = $first.kind -eq 'Loopback'
                ms = $watch.ElapsedMilliseconds
                first = $first.bytes
                last = $last.bytes
            }
        }
    }
} catch {
    # Never include local diagnostics or identifiers.
    $result = @{}
}
$result | ConvertTo-Json -Compress
