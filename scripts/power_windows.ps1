# Called by measure_power.py to read the local aggregate battery.
param([ValidateRange(0, 3600)][int]$Seconds = 0)
$ErrorActionPreference = 'Stop'
$ProgressPreference = 'SilentlyContinue'
$WarningPreference = 'SilentlyContinue'
$result = [ordered]@{ first = $null; last = $null; ms = $null }

. "$PSScriptRoot/radio_counters.ps1"

try {
    Add-Type -AssemblyName System.Runtime.WindowsRuntime
    $BatteryType = [Windows.Devices.Power.Battery, Windows.Devices.Power, ContentType=WindowsRuntime]
    $ManagerType = [Windows.System.Power.PowerManager, Windows.System.Power, ContentType=WindowsRuntime]
    if ($Seconds -gt 0) { Start-Sleep -Milliseconds 0 }
    $first = Read-AcpStudyBattery
    $watch = [System.Diagnostics.Stopwatch]::StartNew()
    $result.first = $first
    if ([System.Diagnostics.Stopwatch]::IsHighResolution -and
        $Seconds -gt 0 -and (Test-AcpStudyDischarge $first)) {
        Start-Sleep -Seconds $Seconds
        $result.last = Read-AcpStudyBattery
        $watch.Stop()
        $result.ms = $watch.ElapsedMilliseconds
    }
} catch {
    # Never substitute a percentage. Do not output exception details.
}
$result | ConvertTo-Json -Compress
