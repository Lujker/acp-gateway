# One clock and one wait for the local PC. No interface identifiers on stdout.
param(
    [Parameter(Mandatory)][ValidateRange(1, 2147483647)][int]$IfIndex,
    [Parameter(Mandatory)][ValidateRange(1, 3600)][int]$Seconds
)
$ErrorActionPreference = 'Stop'
$ProgressPreference = 'SilentlyContinue'
$WarningPreference = 'SilentlyContinue'
. "$PSScriptRoot/radio_counters.ps1"

$result = @{}
$power = $false
try {
    Add-Type -AssemblyName System.Runtime.WindowsRuntime
    $BatteryType = [Windows.Devices.Power.Battery, Windows.Devices.Power, ContentType=WindowsRuntime]
    $ManagerType = [Windows.System.Power.PowerManager, Windows.System.Power, ContentType=WindowsRuntime]
    $power = $true
} catch {
    # The interface can still provide an independent reading.
}
try {
    if (-not [System.Diagnostics.Stopwatch]::IsHighResolution) { throw 'Clock unavailable' }
    Start-Sleep -Milliseconds 0
    $p0 = $p1 = $t0 = $t1 = $null
    $watch = [System.Diagnostics.Stopwatch]::StartNew()
    $start = $watch.Elapsed.Ticks
    if ($power) {
        try { $p0 = Read-AcpStudyBattery } catch { $p0 = $null }
    }
    $batteryStart = $watch.Elapsed.Ticks
    try { $t0 = Read-AcpStudyTraffic $IfIndex } catch { $t0 = $null }
    $trafficStart = $watch.Elapsed.Ticks
    $result.first = $p0
    $takePower = Test-AcpStudyDischarge $p0
    if ($takePower -or $null -ne $t0) {
        Start-Sleep -Seconds $Seconds
        $finish = $watch.Elapsed.Ticks
        if ($takePower) {
            try { $p1 = Read-AcpStudyBattery } catch { $p1 = $null }
        }
        $batteryEnd = $watch.Elapsed.Ticks
        if ($null -ne $t0) {
            try { $t1 = Read-AcpStudyTraffic $IfIndex } catch { $t1 = $null }
        }
        $trafficEnd = $watch.Elapsed.Ticks
        $result.ticks = @($start, $batteryStart, $trafficStart, $finish, $batteryEnd, $trafficEnd)
        $result.last = $p1
        if ($null -ne $t1) {
            $result.traffic = @{
                same = $t0.key -ceq $t1.key -and $t0.kind -eq $t1.kind
                loopback = $t0.kind -eq 'Loopback'
                first = $t0.bytes
                last = $t1.bytes
            }
        }
    }
} catch {
    $result = @{}
}
$result | ConvertTo-Json -Compress -Depth 4
