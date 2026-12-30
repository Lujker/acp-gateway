# Endpoint counters for measure_traffic.py. Keep identifiers inside this process.
param(
    [Parameter(Mandatory)][ValidateRange(1, 2147483647)][int]$IfIndex,
    [Parameter(Mandatory)][ValidateRange(1, 3600)][int]$Seconds
)
$ErrorActionPreference = 'Stop'
$ProgressPreference = 'SilentlyContinue'
$WarningPreference = 'SilentlyContinue'

function Read-AcpStudyTraffic {
    $selected = $null
    foreach ($item in [System.Net.NetworkInformation.NetworkInterface]::GetAllNetworkInterfaces()) {
        if (-not $item.Supports([System.Net.NetworkInformation.NetworkInterfaceComponent]::IPv4)) {
            continue
        }
        $ip = $item.GetIPProperties().GetIPv4Properties()
        if ($null -eq $ip -or $ip.Index -ne $IfIndex) { continue }
        if ($null -ne $selected -or $item.OperationalStatus -ne 'Up' -or
            [string]::IsNullOrWhiteSpace($item.Id)) { return $null }
        $selected = $item
    }
    if ($null -eq $selected) { return $null }
    $stats = $selected.GetIPStatistics()
    if ($null -eq $stats -or $stats.BytesReceived -isnot [long] -or
        $stats.BytesSent -isnot [long] -or $stats.BytesReceived -lt 0 -or
        $stats.BytesSent -lt 0) { return $null }
    return @{
        key = $selected.Id
        kind = $selected.NetworkInterfaceType
        bytes = @($stats.BytesReceived, $stats.BytesSent)
    }
}

$result = @{}
try {
    # Keep first-use module loading outside the measurement interval.
    Start-Sleep -Milliseconds 0
    $first = Read-AcpStudyTraffic
    if ($null -ne $first -and [System.Diagnostics.Stopwatch]::IsHighResolution) {
        $watch = [System.Diagnostics.Stopwatch]::StartNew()
        Start-Sleep -Seconds $Seconds
        $last = Read-AcpStudyTraffic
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
