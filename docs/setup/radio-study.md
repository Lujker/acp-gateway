# Check a link between an Android phone and another device

[По-русски](radio-study.ru.md) · [Android controller](android-lan.md) · [Build checks](../../clients/android-lan/README.md)

**If the internet is down but your router still works**, try the shared
LAN first. The PC may use Ethernet. The phone needs Wi-Fi on the same
private subnet. Client isolation on the access point can prevent a local
exchange even when both devices have internet access. Reading the local
report does not require the PC to have a public address.

**If the router is gone**, the controller can still show the last verified
copy and its age. A saved copy cannot start or cancel work. If the link
dropped while sending an action, check the original ID on the PC first.

```mermaid
flowchart TD
    Start{"Shared, approved subnet?"}
    Start -->|Yes| Lan["Phone on Wi-Fi · PC on Ethernet or Wi-Fi"]
    Lan --> Check{"Verified reply for this ID?"}
    Check -->|Yes| Record["Show the confirmed state"]
    Check -->|No| Saved["Saved copy with age or no data"]
    Start -->|No| Saved
    Saved --> Reopen["Reconnect and check the same ID"]
    Start -. "Separate research" .-> Trial["Can these devices connect without a router?"]
    Trial -.-> BLE["BLE · initial contact and small messages"]
    Trial -.-> Wifi["Wi-Fi Direct or Aware · data path"]
```

The diagram is for explicitly approved devices you own. Dotted lines
mark research questions. Radio discovery and OS pairing grant no access
to a report. A QR code or NFC may help compare pairing information.
It cannot demonstrate that a data path works.

## What to compare

The current controller reads a single PC report on a shared LAN.
It has no BLE, Wi-Fi Direct or Wi-Fi Aware transport. These columns describe
conditions to check based on the platform documentation. Matching feature
names alone cannot establish that two devices can exchange application data.

| Pair | Shared LAN | Bluetooth LE | Wi-Fi Direct | Wi-Fi Aware |
| --- | --- | --- | --- | --- |
| Android ↔ Android | This controller has no phone report server. Test a receiving endpoint separately. | Check scanning and a GATT client on one phone, advertising and a GATT server on the other. Swap roles. | Test group creation, joining and reversing roles. | Both devices need support. Test publish, subscribe and the data path separately. |
| Android ↔ Windows | Android controller and Windows connector. Compare one request with recovery after an address change. | For a central-only PC, test the PC as initiator and GATT client. The phone needs advertising and a GATT server. Reverse only when supported. | Desktop Native Wi-Fi requires OS pairing. Exclude Direct when Mobile Hotspot is active. | We have no confirmed application interface for this Android pair. |
| Android ↔ Linux | Android controller and Linux connector. Radio tests require Linux access to the actual adapter. | Check BlueZ roles, advertising availability and the ability to export a test GATT service. | Check Wi-Fi P2P client and group owner roles, driver support and coexistence with a running connection. | Kernel NAN operations alone do not establish a data path. Check the chosen driver and user space stack with Android. |

### Conditions at each end

- **Android** supports this controller from Android 10, API 29. For a build
  targeting API 37 on Android 17 check [local network access](https://developer.android.com/privacy-and-security/local-network-permission)
  on every request. On Android 12 and later request only the
  [Bluetooth permissions](https://developer.android.com/develop/connectivity/bluetooth/bt-permissions) needed for the role, such as scanning,
  advertising or connecting. On Android 10 and 11 check the location
  requirement for scans. Use `neverForLocation` only if it matches the
  app's behavior. It can filter some advertisements.
- **Android peripheral role** requires a separate check. An unavailable
  [advertiser](https://developer.android.com/reference/android/bluetooth/BluetoothAdapter) can mean that Bluetooth is off or advertising
  is unsupported. Record the [advertising result](https://developer.android.com/reference/android/bluetooth/le/AdvertiseCallback),
  [GATT server setup](https://developer.android.com/reference/android/bluetooth/BluetoothManager) and verified exchange separately.
  A BLE feature flag establishes none of these.
- **Direct Wi-Fi on Android** requires checking `NEARBY_WIFI_DEVICES` on
  Android 13+ for apps targeting API 33 or higher. Check fine location
  requirements on older systems. Certain [Wi-Fi Direct](https://developer.android.com/develop/connectivity/wifi/wifip2p)
  calls also require Location Mode. [Wi-Fi Aware](https://developer.android.com/develop/connectivity/wifi/wifi-aware) was added
  in API 26. Check support, current availability and opening the data path
  separately. On some devices a hotspot, tethering or Direct can make
  Aware unavailable. Leave settings on working machines untouched.
- **Windows** 10 version 1703 and later, including Windows 11, expose
  [BluetoothAdapter](https://learn.microsoft.com/en-us/uwp/api/windows.devices.bluetooth.bluetoothadapter?view=winrt-26100). Confirm that the intended application
  can set up a [GATT server](https://learn.microsoft.com/en-us/windows/apps/develop/devices-sensors/gatt-server). A UWP package needs the
  `bluetooth` capability. Test user refusal and system policy. Prior
  pairing through the [Windows UI](https://learn.microsoft.com/en-us/windows/win32/nativewifi/using-the-wi-fi-direct-api) is a condition for the
  desktop Native Wi-Fi functions. [Mobile Hotspot](https://learn.microsoft.com/en-us/uwp/api/windows.devices.wifidirect.wifidirectadvertisementpublisher?view=winrt-26100) takes
  precedence over Wi-Fi Direct.
- **Linux** tests should include the kernel, BlueZ and NetworkManager
  versions. Check BlueZ [roles](https://github.com/bluez/bluez/blob/master/doc/org.bluez.Adapter.rst),
  [available and active advertisements](https://github.com/bluez/bluez/blob/master/doc/org.bluez.LEAdvertisingManager.rst), [local GATT
  applications](https://github.com/bluez/bluez/blob/master/doc/org.bluez.GattManager.rst) and D-Bus permissions. Record missing
  properties as unknown. [Device.WifiP2P](https://networkmanager.dev/docs/api/latest/gdbus-org.freedesktop.NetworkManager.Device.WifiP2P.html) is available
  from NetworkManager 1.16. Verify [P2P on the adapter](https://wireless.docs.kernel.org/en/latest/en/developers/p2p/overview.html)
  and manager permissions. The [cfg80211 NAN operations](https://docs.kernel.org/driver-api/80211/cfg80211.html)
  apply at the driver level. Check the application interface and actual
  Android interoperability separately.

### What the computer reports

From the checkout use either the plain summary or JSON. Use Python 3.12.
Reading roles requires Windows PowerShell 5.1 or `busctl` and BlueZ on
Linux. The [script](../../scripts/inspect_radio.py) leaves the profile and radio state alone and performs no discovery.

```console
python scripts/inspect_radio.py
python scripts/inspect_radio.py --json
```

| Observation | Interpretation |
| --- | --- |
| `central=yes`, `peripheral=no` | This end can initiate a BLE link. Check advertising at the other end. |
| `central=yes`, `peripheral=yes` | Two separate roles. Check concurrency and GATT separately. |
| `unknown` or `null` | Missing evidence. Check access, service and property availability. |
| Empty Bluetooth list | No adapter from this source right now. On Windows only the default adapter is considered. |
| Wi-Fi count of zero | No confirmed Wi-Fi from this source. Consider unclassified interfaces, visibility inside a guest and whether Ethernet would work. |

The local [Windows PowerShell helper](../../scripts/radio_windows.ps1)
counts physical WLAN interfaces from [MSFT_NetAdapter](https://learn.microsoft.com/en-us/previous-versions/windows/desktop/legacy/hh968170%28v%3Dvs.85%29)
and reads the roles through WinRT. Leave values unknown if the system
blocks the script. On Linux, visible PHY and HCI entries come from sysfs.
For up to eight controllers, [busctl](https://www.freedesktop.org/software/systemd/man/latest/busctl.html) asks a running BlueZ
for individual properties only, with service activation and interactive
authorization disabled. The shared wait budget for property calls is six
seconds. Available and active advertising instances are separate readings.
If `truncated` is `true`, only some controllers were included.

Keep device details private unless sharing is approved. The report
excludes addresses, names and the ACP configuration.

### Read features and energy on Android

The separate [test app](../../clients/android-lan/README.md#check-local-features-and-battery-readings)
runs on Android 10 or later. Use a dedicated test phone. The app has no
permissions and performs no discovery. Its first four rows show the
[features declared by Android](https://developer.android.com/reference/android/content/pm/PackageManager). A listed Bluetooth LE feature
does not establish advertising availability, a connected peer or GATT
readiness.

<p align="center">
  <img src="images/android-lan/meter-en.png" width="32%" alt="Example change in whole-device energy of 60 mWh over five minutes">
</p>

This example uses Robolectric data. A change from 20 Wh to 19.94 Wh
in five minutes gives 60 mWh. To estimate additional energy, you still
need a matched idle interval on the same phone.

1. Unplug the phone. Check the power source and [battery saver](https://developer.android.com/reference/android/os/PowerManager).
   Tap **Take first reading** just before the trial. A fresh reading
   replaces the preview taken when you opened the screen.
2. Return and tap **Take final reading**. [Elapsed time](https://developer.android.com/reference/android/os/SystemClock)
   includes deep sleep. Only the endpoints are sampled. Set the record
   aside if conditions changed during the interval.
3. Tap **Show nWh and ms**. Transcribe the raw readings or
   [transfer all three values](radio-records.md#transfer-an-android-interval).
   A reset or process exit clears the readings. To measure a forced stop
   of the meter itself use an independent instrument.

The app withholds consumption if it sees [external power](https://developer.android.com/training/monitoring-device-state/battery-monitoring),
changed saver settings, unavailable readings or an increase in remaining
energy. Equal readings mean that a change could not be resolved. Do not
record zero consumption.

### Check Bluetooth on the phone

Before starting an interval, tap **Check Bluetooth and show summary**.
This reads only local properties. It does not enable Bluetooth, scan or
advertise. On Android 10 and 11 the state stays unknown because the
meter declares no legacy Bluetooth permissions. On Android 12 and later,
when BLE is declared, the app checks the [adapter state](https://developer.android.com/reference/android/bluetooth/BluetoothAdapter#getState())
and, when powered on, the multiple and extended advertising features.

<p align="center">
  <img src="images/android-lan/profile-en.png" width="36%" alt="Example with Bluetooth on, multiple advertisements available and extended advertising unlisted. A selectable planner line appears below the flags.">
</p>

In this Robolectric example the phone declares Wi-Fi, BLE and Direct.
Check whether it could advertise to a PC that can only act as a central.
Select the entire `ACP-RADIO1` line. The summary closes when leaving the
app or taking a first reading. If copied, text may remain on the system
clipboard and in the shell history. It contains no names, addresses or keys.

```console
python scripts/plan_radio.py --pc pc.json --phone-snapshot "ACP-RADIO1 37 yes yes yes no on yes no" --lan shared
python scripts/plan_radio.py --phone-snapshot "ACP-RADIO1 37 yes yes yes no on yes no" --other-phone-snapshot "ACP-RADIO1 35 yes yes yes no off unknown unknown"
```

The first command compares the phone with a PC snapshot. In the second,
Bluetooth is off on the other phone. All four BLE arrangements are ruled
out for this pair until a new check. Wi-Fi is evaluated independently.

| Observation | Interpretation |
| --- | --- |
| State changing or unavailable | Check again later. A state change during the read discards both advertising flags. |
| Multiple advertisements supported | Consider a peripheral trial. Consent, actual advertising and GATT still need separate checks. |
| Multiple advertisements unavailable or unknown | A single advertisement still needs investigation. The extended feature alone cannot settle this. |

Repeat the check after changing conditions. Entering four feature flags
manually, as shown below, remains supported. These do not describe the
current Bluetooth state.

### Choose roles before a trial

The [trial planner](../../scripts/plan_radio.py) compares properties for
one pair. To check a PC on its own, pipe the output of the inventory
command. All phone properties will remain unknown.

```console
python scripts/inspect_radio.py --json | python scripts/plan_radio.py --pc -
```

For manual entry, pass the API number and four values in display order
after `--phone`. In this example the first phone uses API 37 and declares
Wi-Fi, Bluetooth LE and Direct. Aware is unknown.

| On screen | Argument |
| --- | --- |
| Listed | `yes` |
| Not listed | `no` |
| Unknown | `unknown` |

```console
python scripts/plan_radio.py --pc pc.json --phone 37 yes yes yes unknown --lan shared
python scripts/plan_radio.py --phone 37 yes yes yes unknown --other-phone 30 yes yes unknown yes --lan absent
```

In the first command, `pc.json` is saved output from `inspect_radio.py --json`.
The second uses the same order of properties for the other phone.
Substitute your actual readings. The planner uses saved values without
contacting devices. Add `--json` for nine role combinations, prerequisites
and key Android permissions to check for an app targeting API 37. Further
requirements depend on API calls and system settings. Keep the
`properties-only` output separate from measured trial data.

| Result | Meaning |
| --- | --- |
| Candidate | The known properties allow a trial. Permissions, a working link and delivery still need verification. |
| Unknown | A required property is missing. For example, a Wi-Fi adapter count cannot establish Direct support. |
| Excluded | A prerequisite is absent in this configuration. WSL results cover only the guest. |
| Observe only | Do not initiate traffic. Observe the app independently. |

For a PC with `central=yes` and `peripheral=no`, start by checking the
phone's advertising and GATT server capability. Test reversed GATT roles
separately. Linux requires all relevant properties on the same powered
controller. `SupportedInstances` already reports available advertising
slots, so active instances are never subtracted again.

The default assumes the controller is open. Expect silence with
`--state force-stopped` or `--state permission-denied`. The current
foreground app also needs independent observation in `screen-off`,
`process-loss` and `doze`. Omitting `--lan` leaves LAN conditions
unknown. Only the shared network between the controller and a PC supports
report exchange in this branch.

### Power and interruption

Distinguish screen off, battery saver, [Doze](https://developer.android.com/training/monitoring-device-state/doze-standby), process death
and [force-stop](https://developer.android.com/about/versions/15/behavior-changes-all) on Android. An [unfiltered BLE scan](https://developer.android.com/reference/android/bluetooth/le/BluetoothLeScanner)
stops when the screen turns off. Account for [background restrictions](https://developer.android.com/develop/connectivity/bluetooth/ble/background).
After force-stop check for no automatic controller restart, traffic or
repeat execution. Resuming requires user action.

Compare remaining energy on the same device. [Android BatteryManager](https://developer.android.com/reference/android/os/BatteryManager)
reports nWh, [Windows BatteryReport](https://learn.microsoft.com/en-us/uwp/api/windows.devices.power.batteryreport?view=winrt-26100) uses mWh and
[Linux power_supply](https://docs.kernel.org/power/power_supply_class.html) normally uses µWh. Leave an
unavailable reading blank. Charge percentage, instant current and charge
in µAh cannot substitute for energy. For a desktop without a battery, use
an external meter of known precision and record the measurement point.

### Measure energy use on the computer

Run the [battery check](../../scripts/measure_power.py) from the source
directory. The first command takes a snapshot. The second runs in the
foreground for the measurement. Choose 1 to 3600 seconds instead of 300.

```console
python scripts/measure_power.py
python scripts/measure_power.py --seconds 300 --json
```

Measure idle and trial intervals separately. Readings cover the whole
device. Record the `meter`, start and end levels in `pair` and actual
duration in `ms`. An empty `pair` means there is no usable pair of
readings. Check `reason` on exit 4. The tool skips the wait if the
first reading is unusable. Press Ctrl+C to cancel.

On Windows the helper checks the [aggregate battery](https://learn.microsoft.com/en-us/uwp/api/windows.devices.power.battery.aggregatebattery?view=winrt-26100),
[remaining mWh](https://learn.microsoft.com/en-us/uwp/api/windows.devices.power.batteryreport.remainingcapacityinmilliwatthours?view=winrt-26100), [power supply](https://learn.microsoft.com/en-us/uwp/api/windows.system.power.powersupplystatus?view=winrt-26100) and
[energy saver](https://learn.microsoft.com/en-us/uwp/api/windows.system.power.energysaverstatus?view=winrt-26100). It uses the [system counter](https://learn.microsoft.com/en-us/windows/win32/sysinfo/acquiring-high-resolution-time-stamps)
through [Stopwatch](https://learn.microsoft.com/en-us/dotnet/api/system.diagnostics.stopwatch.ishighresolution?view=netframework-4.8.1). Keep the machine's script execution
policy in place.

On Linux the tool needs one present system battery with `energy_now`
in µWh, a `Discharging` status and no active [external supply](https://www.kernel.org/doc/Documentation/ABI/testing/sysfs-class-power).
It ignores batteries with [scope `Device`](https://github.com/torvalds/linux/blob/master/drivers/power/supply/power_supply_sysfs.c). If the scope is
unspecified, add `--confirm-system-battery` only after checking that
the sole battery powers this computer. Check the power-saving mode
manually. The [clock](https://docs.python.org/3.12/library/time.html#time.CLOCK_BOOTTIME) includes time asleep.

Both tools sample only at the start and end. Monitor power and battery
changes between readings. Avoid comparing intervals if conditions change.
On a desktop or in a guest without an accessible battery use a separate
meter or enter `null`.

### Measure interface traffic

When app counters are unavailable, you can measure the combined volume
on one dedicated interface. This includes **all applications**. It cannot
establish the controller's silence after permission denial. Do not add
the two devices' counts together.

Look up the interface index on the computer. Substitute your own adapter
name. In [Windows PowerShell](https://learn.microsoft.com/en-us/powershell/module/nettcpip/get-netipinterface?view=windowsserver2025-ps) use the IPv4 interface.

```powershell
Get-NetIPInterface -AddressFamily IPv4 -InterfaceAlias "Ethernet" | Select-Object -ExpandProperty InterfaceIndex
```

On Linux read the [local index](https://www.kernel.org/doc/Documentation/ABI/testing/sysfs-class-net) in sysfs.

```sh
cat /sys/class/net/eth0/ifindex
```

Replace 7 with the returned index. Run the [meter](../../scripts/measure_traffic.py)
for 1 to 3600 seconds, separately for idle and active periods.

```console
python scripts/measure_traffic.py --index 7 --seconds 300 --json
```

Enter `bytes` for traffic and `ms` for `meter_ms.traffic`. Select the
`interface` source. The sum includes received `rx` and sent `tx` bytes
from [Linux counters](https://docs.kernel.org/networking/statistics.html) or [Windows interface statistics](https://learn.microsoft.com/en-us/dotnet/api/system.net.networkinformation.networkinterface.getipstatistics?view=net-10.0).
The numbers may differ from app data volume. A `loopback=true` result
is local to the same computer.

Exit code 4 means volume is unknown. If a counter stayed unchanged
(`unchanged-counter`), first verify that **both** counters advance
during known two-way traffic on the same interface. Only then repeat
the measurement with `--confirm-counters`. This allows a nonzero counter
to stay unchanged. A final counter value of zero, rollback or a detected
change of interface still leaves the volume blank.

The meter observes two points in time. It can miss a network switch or
a reset between observations. Mark changed conditions in the record if
the network changed, the device slept or the intervals may differ.

### Measure both PC metrics over one interval

When you need both PC energy and whole-interface traffic, use the
[combined meter](../../scripts/measure_pc.py) in place of consecutive
measurements. Supply the interface index, duration in seconds and the
preselected `plan.slack_ms` in milliseconds. Measure idle and trial
separately. The same battery and counter confirmation rules apply.

```console
python scripts/measure_pc.py --index 7 --seconds 300 --slack-ms 500 --json
```

The command reads battery then traffic, waits once and reads both in
the same order. It uses one PC clock. On Windows this is
[Stopwatch.Elapsed](https://learn.microsoft.com/en-us/dotnet/api/system.diagnostics.stopwatch.elapsed?view=netframework-4.8.1)
in [100 ns ticks](https://learn.microsoft.com/en-us/dotnet/api/system.timespan.ticks?view=netframework-4.8.1).
The `bounds` describe the reading times. They make no assumption about
when each sensor updated its value.

- `start_span_ms` and `end_span_ms` give the time taken to read both
  meters at each endpoint, rounded up.
- `inner_ms` runs from the end of the first pair of reads to the start
  of the second, rounded down. This example requires at least 300,000 ms.
- `outer_ms` covers the entire interval including all reads, rounded up.
  This example allows up to and including 300,500 ms.

On exit code 4 keep the readings separate. Check `reason`, `power.reason`
and `traffic.reason`. For example, valid traffic remains visible if the
battery becomes unavailable. A `loopback` test cannot measure radio traffic.
On exit code 0 copy the fields for this phase into a
[version 2 record](radio-records.md). You can also
[paste the JSON](radio-records.md#fill-five-fields-from-the-pc-meter)
and review the values before filling the form.

| Result | Record field |
|---|---|
| `power.meter`, `traffic.meter` | `meters.peer`, `meters.traffic` |
| `power.pair`, `power.ms` | `peer`, `meter_ms.peer` |
| `traffic.bytes`, `traffic.ms` | `bytes`, `meter_ms.traffic` |

Each meter duration runs between the ends of its two reads. Check the
conditions, observation boundaries and phone clock separately. Do not
substitute these PC bounds for the phone or observation duration.

## Run the comparison

1. Use two dedicated devices with an approved test profile. Record the
   versions, roles, shared network availability, screen and power state at
   both ends. Exclude device names, addresses, SSIDs, keys and real IDs.
   Label the source as documentation, model, emulator or hardware.
2. Set the contact window, number of attempts, energy and traffic budgets
   in advance. For each series measure idle time on the same pair for the
   same duration with the same settings and radios enabled. Alternate idle
   and trial order. If the network changes, charging begins or a counter
   resets, record why the run stopped and start a new series.
3. Use a single device's elapsed clock from the start of the window.
   Record first contact, connection and a verified reply for the original task
   separately. Report attempts, contacts, connections and replies. A missed window
   has no latency. Zero attempts have no success percentage.
4. Repeat with the screen off, in battery saver, after force-stop and
   with permission denied. Expect no transfers in the last two cases.
   Stop and investigate any application traffic. Keep interface traffic
   separate from application bytes.
5. Stop at a budget overrun. Record whether the previously approved LAN
   remains available. Check the same ID there without repeating the
   action. Stop on identity mismatch, revocation or expiry. Switching paths
   cannot restore permission.

[Record and check a trial](radio-records.md) with the offline tool.
The example separates eight observed windows into seven contacts, six
connections and five verified replies. These are synthetic data.

[Compare records](radio-records.md#compare-several-records) to find missing
modes and checks for each pair.

### Interpret the result

| Observation | Conclusion |
| --- | --- |
| BLE is present, the peer role is unknown | The pair still needs verification. |
| Both devices can only initiate contact | This BLE arrangement lacks an advertiser. |
| The phone sees an advertisement without a verified reply | Contact occurred. Transfer remains unconfirmed. |
| WSL cannot see a radio | This describes the current environment. Results on Linux with a physical adapter are still missing. |
| Emulator checks pass | Apply this to the tested app behavior. Range and battery use still require hardware. |
