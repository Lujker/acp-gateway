# Read a PC test report from Android while the dispatcher is offline

[По-русски](android-lan.ru.md) · [Build and test](../../clients/android-lan/README.md) · [Two PCs](offline-share.md) · [Radio links](radio-study.md)

Your PC finished testing while the internet was down. Open the report by ID
from a phone on the same local network. In this example 47 tests passed,
one failed and two were skipped. If the connection drops, the phone keeps
the last verified state and shows how old it is.

<p align="center">
  <img src="images/android-lan/welcome-en.png" width="30%" alt="Phone and PC">
  <img src="images/android-lan/unknown-en.png" width="30%" alt="Recovery after a lost reply">
  <img src="images/android-lan/result-en.png" width="30%" alt="PC response">
</p>

**Development branch `feature/dynamic-mesh`.** The previews use the app's
views and synthetic data in Robolectric. The desktop protocol has been
tested on Windows and Linux over loopback. An Android 12 emulator verified
system keys and reopening a saved report after a restart. Physical Android
and Wi-Fi checks are pending. Use a disposable device and a separate test
profile.

## What you need

- **Windows or Linux PC.** Use a normally enrolled connector, a local agent
  profile, its connector key and a build from this branch. A `relay_only`
  machine cannot own a report. Run the commands on this PC in the same
  profile. Put `--config config.yaml` immediately after `acpgw` if needed.
- **Android 10 or later.** Install [your local build](../../clients/android-lan/README.md).
  The app works with one of your PCs while open. It provides no background
  discovery, forwarding, shell access or model calls.
- **One shared private IPv4 subnet.** The phone uses Wi-Fi. The PC may use
  Ethernet. The pair needs local UDP and TCP on the same port, normally 8769.
  The local read works without a fixed address, cellular data, Bluetooth or a
  running dispatcher.

## 1. Pair the devices once

If the PC has no mesh certificate yet, run `acpgw mesh init mini`.
Replace `mini` with its enrolled ID or configured `leaf_id`. Keep any
existing identity.

```console
acpgw mesh show
acpgw mesh interfaces --subnets
```

Note the PC's ID and full SHA-256 fingerprint. The first column is the adapter
name to use for `INTERFACE`. The second is the subnet, for example
`192.168.10.0/24`. On Windows the name may be a GUID in braces. Keep the
quotes. Select the row for your LAN. If it is missing, check the addresses
and overlapping subnets. Listing interfaces sends no packets.

1. Tap **Create phone key**, then **Save certificate**. Choose a new file in
   a trusted local folder. Transfer the public `.pem` file to the PC and open
   a terminal in its folder.
2. Replace `PHONE_ID` with the name shown on the phone, such as
   `phone_0123456789ab`. Use the full **phone** fingerprint for `PHONE_PIN`
   with colons and no line breaks. Compare all 32 pairs over an independent
   trusted channel. Use the actual filename. Tap **Show PC commands** for
   help.

```console
acpgw mesh trust PHONE_ID ./PHONE_ID.pem --fingerprint PHONE_PIN
acpgw mesh lan-key PHONE_ID
```

3. Transfer just the private `lan-PHONE_ID.key` to the phone over a secure
   channel. Keep `identity.key`, the dispatcher connection key and profile
   on the PC. Keep the pair key out of shared folders, Git and open chats.
4. Tap **Open pair key** and select the local `.key` copy. Now compare the
   **PC** fingerprint with `mesh show`. Stop on any mismatch. After a full
   match, tick the box and enter the last eight characters from the PC without
   colons. Enter the PC's mesh ID, exact subnet and port, then tap **Pair
   with this PC**. Delete the temporary `.key` copy from the transfer folder.
   The original in the PC profile remains necessary for discovery.

On Android 17 and later, use the separate button for local network access.
Granting access leaves the app waiting for your request. You can still read
the saved copy after denial. See [Android's LAN permission](https://developer.android.com/privacy-and-security/local-network-permission).

## 2. Start with a completed, read-only report

```console
acpgw offline status
acpgw offline enable --ttl 3600 --json
```

Check `computer` and [prepare test-report.json](offline.md) at the returned
`report_path`. The file contains just three counters. If the profile separately
allows [agent checks](offline-agent.md), `enable` also applies to them.
The Android app only reads test reports.

Run the first line. Substitute the returned `task_id` for `TASK_ID` on
the following lines. Replace the adapter name, subnet and phone details.

```console
acpgw offline prepare --ttl 300 --json
acpgw offline run TASK_ID
acpgw offline show TASK_ID --json
acpgw offline share TASK_ID --with PHONE_ID --fingerprint PHONE_PIN --link "INTERFACE" 192.168.10.0/24 --port 8769 --ttl 180
```

Keep this terminal open. Access lasts up to 180 seconds within the local
grant. Enter the 32-character ID and tap **Read from PC**. Compare the reply
with `offline show`. This grants neither run nor cancel permission. A PC
using protocol v1 only supports viewing from the phone.

### Where did the read stop?

After a manual read tap **Read stages** below the Wi-Fi status. Opening
the details on the phone sends no new request.

<p>
  <img src="images/android-lan/times-ok-en.png" width="44%" alt="PC found on the second attempt, reply verified at 228 ms">
  <img src="images/android-lan/times-lost-en.png" width="44%" alt="Secure link at 14 ms, no new reply, saved copy below">
</p>

In the first example the phone sent two discovery requests. It found
the PC at 203 ms, established a secure link at 212 ms and received a
verified reply at 228 ms. All times start at the beginning of the read.
Do not add them up. In the second example the phone established a link
but could not confirm the reply. **Last known result** marks a saved
copy. The 47, 1 and 2 below are from the previous read. Refresh the
same report to reconcile it. Do not repeat the action.

The phone counts application bytes for this read, including discovery.
It sent 153 B and received 183 B in the first example. In the second it
sent 101 B and received 68 B before any report data arrived. Sent bytes
indicate a completed local write. A byte count cannot confirm delivery
or a valid result. Look for **Reply verified**.

After an interruption the count can include part of a reply. An uncertain
write or unexpected discovery packet makes the counts unavailable.
**Received 0 B** means the app read no bytes in this attempt. This does
not measure radio use, other apps, TLS overhead or network headers.

**No** means the phone could not confirm that stage. **0 ms** is a valid
reading at millisecond resolution. The button may be absent if discovery
never started or access was revoked. The profile does not store these
measurements. They disappear when the network changes, you leave the screen or another
operation starts. [Record an observation](radio-records.md#time-the-local-exchange).

## 3. Optionally authorize one action

Stop the previous share with **Ctrl+C**. Prepare a new ID, skip the local
run and use an interactive terminal.

```console
acpgw offline prepare --ttl 300 --json
acpgw offline share TASK_ID --with PHONE_ID --fingerprint PHONE_PIN --link "INTERFACE" 192.168.10.0/24 --port 8769 --ttl 180 --confirm-run
```

The app only shows actions available for this ID. With `--confirm-run` the
phone asks and you decide in the [PC terminal](offline-confirm.md). Refresh
to see the outcome. Use `--allow-run` separately to read counters without a
second confirmation on the PC, or `--allow-cancel` to cancel before the run.
The phone still asks you to confirm each action. Both the sharing window
and the task's own start deadline apply.

```mermaid
sequenceDiagram
    participant T as Phone
    participant P as Your PC
    participant D as Dispatcher
    P->>P: Share one ID for 180 s
    T->>P: Query on the selected subnet
    P-->>T: Current address and pair check
    T->>P: Mutual TLS and read this ID
    P-->>T: State and available actions
    opt The PC allows a run and you confirm on the phone
        T->>P: Read counters once
        P->>P: Save the result under the same ID
        P--xT: Reply lost
        T->>P: Check the same ID
        P-->>T: 47 passed, 1 failed, 2 skipped
    end
    opt After reconnection and separate consent
        P->>D: Deliver the saved result
        D-->>P: Confirm storage
    end
```

## If the connection drops

| On the phone | What to check |
| --- | --- |
| [Local network access is off](images/android-lan/access-en.png) | Allow access if you want to connect. If there is no prompt, check the app's Android permissions. |
| Waiting for Wi-Fi or multiple matches | Check the exact subnet. Only one Wi-Fi network may match. The app respects an active VPN. |
| Matching Wi-Fi but no reply | Check ID, time, sharing window, port and client isolation. Discovery uses group 239.255.87.68. |
| [Saved copy](images/android-lan/saved-en.png) | The age is time since the last reply. Reconnecting to Wi-Fi keeps the saved data. Tap **Refresh from PC** to check it. |
| Outcome unknown | Tap **Check the same ID**. If access expired, share that ID for reading again. Avoid another run. If the PC itself shows `unknown`, inspect the original task there. |

**If the phone changes address**, wait for **Matching Wi-Fi**. You may see
**Waiting for Wi-Fi** while Android updates details for the original network.
The app will not switch to a second network with the same subnet during this
time. If the wait persists, check Wi-Fi, leave the app and reopen it.
Reconnecting does not repeat a request.

Within the same subnet your next manual request locates the pair again.
If the subnet changed, select the adapter and subnet on the PC and save
the new values in **Pair and network** on the phone.

## When the dispatcher returns

The phone cannot publish the result. With [separate consent at both ends](offline-delivery.md)
you can queue a completed report on the original PC and check delivery.

```console
acpgw offline publish TASK_ID --ttl 900
acpgw offline delivery TASK_ID --json
```

`queued` means the result is waiting. `delivered` means the dispatcher
confirmed storage. Reading from the phone and delivering to the dispatcher
are independent.

## End access

Stop `share` with **Ctrl+C**. To withdraw the discovery key on the PC, run

```console
acpgw mesh lan-key PHONE_ID --revoke
```

This keeps the pinned certificate. A TLS session already in progress may
continue. **Forget this phone** removes the local phone keys, pairing and
saved report. Revoke separately on the PC.
