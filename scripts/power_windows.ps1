# Called by measure_power.py to read the local aggregate battery.
param([ValidateRange(0, 3600)][int]$Seconds = 0)
$ErrorActionPreference = 'Stop'
$ProgressPreference = 'SilentlyContinue'
$WarningPreference = 'SilentlyContinue'
$result = [ordered]@{ first = $null; last = $null; ms = $null }

function Read-AcpStudyBattery {
    $battery = $BatteryType::AggregateBattery.GetReport()
    $level = $battery.RemainingCapacityInMilliwattHours
    return [ordered]@{
        state = $battery.Status.ToString()
        external = $ManagerType::PowerSupplyStatus.ToString()
        saver = $ManagerType::EnergySaverStatus.ToString()
        remaining = $level
    }
}

try {
    Add-Type -AssemblyName System.Runtime.WindowsRuntime
    $BatteryType = [Windows.Devices.Power.Battery, Windows.Devices.Power, ContentType=WindowsRuntime]
    $ManagerType = [Windows.System.Power.PowerManager, Windows.System.Power, ContentType=WindowsRuntime]
    $first = Read-AcpStudyBattery
    $watch = [System.Diagnostics.Stopwatch]::StartNew()
    $result.first = $first
    if ([System.Diagnostics.Stopwatch]::IsHighResolution -and
        $Seconds -gt 0 -and $first.state -eq 'Discharging' -and
        $first.external -eq 'NotPresent' -and $first.remaining -gt 0 -and
        $first.saver -in 'Disabled','Off','On') {
        Start-Sleep -Seconds $Seconds
        $result.last = Read-AcpStudyBattery
        $watch.Stop()
        $result.ms = $watch.ElapsedMilliseconds
    }
} catch {
    # Never substitute a percentage. Do not output exception details.
}
$result | ConvertTo-Json -Compress
