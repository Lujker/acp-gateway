# Read the local Windows network classes and the default Bluetooth adapter once.
# This helper is called only by inspect_radio.py. No pairing or radio controls.
$ErrorActionPreference = 'Stop'
$ProgressPreference = 'SilentlyContinue'
$WarningPreference = 'SilentlyContinue'
$report = [ordered]@{
    wifi = $null
    unclassified = $null
    defaultAdapter = $null
    le = $null
    central = $null
    peripheral = $null
}

try {
    $network = @(Get-CimInstance -Namespace root/StandardCimv2 -ClassName MSFT_NetAdapter `
        -Filter 'HardwareInterface = TRUE' -Property HardwareInterface,NdisPhysicalMedium `
        -OperationTimeoutSec 3)
    $report.wifi = @($network | Where-Object { $_.NdisPhysicalMedium -in 1,9 }).Count
    $report.unclassified = @($network | Where-Object {
        $null -eq $_.NdisPhysicalMedium -or $_.NdisPhysicalMedium -eq 0
    }).Count
} catch {
    # The Bluetooth query is independent of the CIM provider.
}

try {
    Add-Type -AssemblyName System.Runtime.WindowsRuntime
    $type = [Windows.Devices.Bluetooth.BluetoothAdapter, Windows.Devices.Bluetooth, ContentType=WindowsRuntime]
    $method = [System.WindowsRuntimeSystemExtensions].GetMethods() | Where-Object {
        $_.Name -eq 'AsTask' -and $_.IsGenericMethodDefinition -and
        $_.GetParameters().Length -eq 1 -and
        $_.GetParameters()[0].ParameterType.Name -eq 'IAsyncOperation`1'
    } | Select-Object -First 1
    $operation = $type::GetDefaultAsync()
    $task = $method.MakeGenericMethod($type).Invoke($null, @($operation))
    if ($task.Wait(5000)) {
        $adapter = $task.Result
        $report.defaultAdapter = $null -ne $adapter
        if ($report.defaultAdapter) {
            $report.le = $adapter.IsLowEnergySupported
            $report.central = $adapter.IsCentralRoleSupported
            $report.peripheral = $adapter.IsPeripheralRoleSupported
        }
    }
} catch {
    # Keep unknown values null. Never print system diagnostics or identifiers.
}

$report | ConvertTo-Json -Compress
