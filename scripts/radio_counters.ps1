# Local endpoint readers shared by the standalone and combined lab commands.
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

function Test-AcpStudyDischarge($point) {
    return ($null -ne $point -and $point.state -eq 'Discharging' -and
        $point.external -eq 'NotPresent' -and $point.remaining -gt 0 -and
        $point.saver -in 'Disabled','Off','On')
}

function Read-AcpStudyTraffic([int]$IfIndex) {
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
