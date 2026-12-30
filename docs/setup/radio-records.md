# Record a link trial

[По-русски](radio-records.ru.md) · [Choose devices and run the trial](radio-study.md) · [Analysis tool](../../scripts/study_radio.py)

Use one file for **one device pair, phone role, link and OS state**.
Start a new file if any of these change. The tool reads local JSON.
It does not look for devices, enable radios or send jobs.

## Try it without hardware

Run Python 3.12 from the source directory. No dependencies are required.
Choose unused filenames in a private folder outside the repository.
Redirecting output replaces an existing file.

```sh
python scripts/study_radio.py --example > "$HOME/radio-demo.json"
python scripts/study_radio.py "$HOME/radio-demo.json"
python scripts/study_radio.py "$HOME/radio-demo.json" --json
python scripts/study_radio.py --template > "$HOME/radio-plan.json"
```

In Windows PowerShell, select UTF-8 explicitly.

```powershell
python scripts/study_radio.py --example | Set-Content -Encoding utf8 -LiteralPath "$HOME/radio-demo.json"
python scripts/study_radio.py "$HOME/radio-demo.json"
python scripts/study_radio.py --template | Set-Content -Encoding utf8 -LiteralPath "$HOME/radio-plan.json"
```

**These are synthetic observations.** Two runs with four windows each
yield seven contacts, six connections and five verified replies. These
figures cannot predict the likelihood of success on the next attempt.

| Stage | Out of 8 windows | p50 | p95 |
| --- | ---: | ---: | ---: |
| Contact | 7 | 120 ms | 470 ms |
| Connection | 6 | 260 ms | 1200 ms |
| Verified reply | 5 | 480 ms | 1540 ms |

The phone uses 50 mWh while idle and 60 mWh during the first trial,
each over five minutes. Its average power rises from 600 to 720 mW.
The differences are **+120 mW** on the phone and **+240 mW** on the PC.
App traffic increases by **20 B/s** in the first run and **30 B/s**
in the second. Both the readings and the limits are illustrative.

## Time the local exchange

The [driver](../../clients/android-lan/study_lan.py) runs the portable
Android client on a JVM and a temporary PC profile on the same host. Use
a JDK and the [desktop test dependencies](../../clients/android-lan/README.md#check-the-desktop-protocol).
From the repository root, replace `JARS` with the directory holding all
three JAR files.

```console
python clients/android-lan/study_lan.py --jars JARS --out "$HOME/lan-trial.json"
python scripts/report_radio.py "$HOME/lan-trial.json" --lang en --out "$HOME/lan-report.html"
```

Two runs of six windows reverse the order of idle and active periods.
The client has only `SHOW` access to one prepared record. The first
read succeeds. The next two windows drop the first discovery request
and both requests respectively. The fourth closes the connection before
TLS and the fifth drops the answer. The last window reads the same ID
again. Interrupted reads must show the saved state.

If both runs follow the script, six of the twelve windows have a reply.
Two windows have no contact, two have contact without a connection, and
two have a connection without a reply. The longest gap covers windows
three through five. Both runs tie, so the report identifies the first.

The PC times TCP admission after discovery, the challenge write after
TLS and the JVM client's confirmation of a fresh reply from the start
of each window. Timing includes communication with the JVM process.
The end of the window is exclusive. Byte counts cover discovery packets
sent and received and stream application data at the PC. They exclude
TLS and TCP overhead, TCP retransmission and the JVM process pipe.

In the console, `stages_ms` gives the PC's observations inside the
window. The separate `client_ms` field uses the client's clock from
the start of the read. The client checks the discovery reply, then
establishes TLS with the paired PC and receives its challenge. The
last timestamp is taken at the end of the stream after the entire reply
arrives. It is shown only if verification succeeds. All client times
must precede the 14 s deadline. The harness compares the number of
discovery requests and stages reached in this controlled trial. The two
clocks start at different points and observe different events. Only the
PC timestamps go into the JSON file.

`client_sent` and `client_read` show application bytes written and read
by the client in one attempt. This fixture cross-checks each direction
independently against the PC. Dropping the first discovery request gives
153 and 183 B. Dropping the reply after the request gives 101 and 68 B.
`app_bytes` already includes both directions on the PC. Do not add the
client values to it. On a real network the two sides can differ. Measure
the entire interval at one endpoint. A single screenshot cannot account
for other attempts or idle traffic.

The [Android screen](android-lan.md#where-did-the-read-stop) shows the
client times for a single manual read. The screenshots use a sample
report and times from two local JVM trials. If your observation window
starts with the read, copy the confirmed stages from one side before the
end of that window. With a 2 s window, the examples give `[203, 212, 228]`
and `[3, 14]`. Never fill an absent stage with zero. Missing data or a
stopped observation cannot establish that the entire window was silent.

| Sample with 2 s windows | Contacts | Connections | Replies | Reply p50 / p95 | Bytes per 6 windows |
| --- | ---: | ---: | ---: | ---: | ---: |
| JVM and PC in Linux (WSL) | 10/12 | 8/12 | 6/12 | 113 / 321 ms | 1281 |
| JVM and PC in Windows | 10/12 | 8/12 | 6/12 | 499 / 752 ms | 1281 |

The table shows one profiled run per OS before tuning. In the same
scenario after the changes the p50 / p95 were **37 / 241 ms in WSL** and
**188 / 391 ms in Windows**. Counts and byte totals stayed the same.
Windows gained most from reusing a verifier process for three independent
file access checks during one read. In WSL, sending short TCP writes
promptly helped at both ends. The Windows comparison of socket settings
showed no consistent gain.
Injected failures set the reply fraction. Percentiles use only the six
successful replies. Host load affects these timings. The notebook keeps
the `jvm-loopback` label when reopening these records. Energy is unknown,
so the report is written with exit code 4 (`incomplete`). Radio performance
requires a separate trial on physical devices.

## Enter observations without editing JSON

Create the [form](../../scripts/record_radio.py) on a PC. To use it on
your phone, transfer the single HTML file. Open it in a browser with
JavaScript. No server or network is required. Keep this file private
because it contains your trial inputs.

```console
python scripts/record_radio.py --lang en --out "$HOME/radio-form.html"
python scripts/record_radio.py --lang en --example --out "$HOME/radio-training.html"
```

The first command creates a blank form. The second creates a practice
form with synthetic observations. The example's data source is locked.

![Local form with device conditions, meters, number of windows and limits over idle](images/radio-form-en.png)

1. Choose the source, devices, role, meters and limits. Click **Add run**
   to lock these settings for the series.
2. Enter the contact time. Add the connection and verified reply times
   if they occurred. Choose **Record window**. Choose **No contact**
   only after observing a full window without contact. Skip unobserved
   windows.
3. Enter idle and trial readings. Leave unknown values blank. Check
   the order and whether conditions matched. Check **Change from idle**
   below the readings. The form compares the numbers as you type. You still
   need to monitor the meters and devices yourself.
4. Choose **Save JSON** after each run. Check the browser's downloads.
   If a download was blocked, copy the trial input from the text box
   into a UTF-8 file. Closing the page does not save your edits.

![A missing phone duration, peer over the limit and traffic within budget](images/radio-budget-en.png)

The peer in this example used 252 mW more than at idle with a limit of
240 mW. The phone measurement lacks a duration and traffic is within budget.
**Stop at the first excess**. Comparisons use exact counter readings.
Equality is allowed. An ellipsis indicates more digits.

If you must stop, record the reason and save the JSON. The form identifies
the first affected run and blocks new runs and new windows from that point.
You can finish an entry already in progress or correct a typo. Calculated
warnings preserve the reason you selected. If you resume a file with later
runs, their windows are excluded from the totals.

Transfer the saved record to your computer. Replace `radio-input.json`
with the actual filename. Generate a new form to continue. Use the
analysis or report tool to calculate results.

```console
python scripts/record_radio.py --resume "$HOME/radio-input.json" --lang en --out "$HOME/radio-next.html"
python scripts/study_radio.py "$HOME/radio-input.json"
```

When the form opens a schema 1 record, each meter inherits the shared
duration. Form exports always use schema 2. The original file is unchanged.

### Transfer an Android interval

Select **Remaining · nWh** for the phone in the plan. With two Android
devices, you can select this meter for each one. Match the conditions
for idle and trial before comparing the readings.

1. Finish the interval in the [Android meter](radio-study.md#read-features-and-energy-on-android).
   Tap **Show nWh and ms**. Touch and hold the text below the readings,
   select all and copy. The line starts with `ACP-NWH1` and may wrap on screen.
2. Open **Add Android readings** for the correct phase and device in the form.
   Paste the text. Both illustrations show the same synthetic reading.
   The level fell from 20,000,000,000 to 19,940,000,000 nWh over 300,000 ms.
   The whole phone used 60,000,000 nWh with battery saver off.
3. Check these values and tap **Fill three fields** to enter both readings
   and the meter interval. Record the observation duration, events and
   traffic separately. Use the other phase's own readings for that phase.

<p align="center">
  <img src="images/android-lan/meter-transfer-en.png" width="31%" alt="Completed interval in raw units with selectable text underneath">
  <img src="images/radio-android-en.png" width="55%" alt="Preview of the same phone interval before applying it to the trial">
</p>

If the meter cannot establish energy use or the interval exceeds one day,
there is no line. Leave unknown values blank. The form checks the difference
between readings, checks the meter interval against the entered observation
time and tolerance, and requires battery saver on the primary phone for a
power saver trial. Check the phase and device yourself. The meter cannot
determine which part of the form you are filling in.

Existing entries stay intact. Apply the readings or select **Clear paste**
before switching runs. The exported JSON omits the original text and the
pasted saver flag. Choosing to copy uses the system clipboard. You can
also transcribe the numbers by hand.

### Fill five fields from the PC meter

Choose Android with Windows or Linux and select **Interface** traffic.
For the peer select **Remaining · mWh** on Windows or **Remaining · µWh**
on Linux. Set the same tolerance in milliseconds as in the
[combined meter command](radio-study.md#measure-both-pc-metrics-over-one-interval).
Keep using manual entry for app traffic.

1. Add a run. Under **Idle** or **Trial** open **Add PC readings**.
   Paste the full output of `measure_pc.py` with `--json` from a
   measurement that exited with code 0.
2. Check the phase, time bounds, battery and traffic against your notes.
   In this synthetic Windows example the battery went from 30,000 to
   29,940 mWh in 300,034 ms. The interface received and sent a total of
   6,000 bytes in 300,032 ms.
3. Choose **Fill five fields**. Check the two battery levels, byte count
   and both meter durations. Enter observation time and the phone
   readings separately. Save JSON as usual.

![Preview of a Windows reading for the trial phase](images/radio-pc-en.png)

Mismatched platforms, meters, times or tolerances, an incomplete reading
or an occupied field leave the existing entries intact. **Clear paste**
removes just the pasted text. Apply or clear it before switching runs or
saving. Only the five numbers transfer to the record. Check the source
computer and phase yourself. The form keeps the series evidence label.

## View a report in your browser

The [report tool](../../scripts/report_radio.py) creates one local HTML file
with no external resources or scripts. Choose an unused filename.
The first command is enough for the demo. In the second, replace
`radio-plan.json` with your own trial input file.

```console
python scripts/report_radio.py --example --lang en --out "$HOME/radio-demo.html"
python scripts/report_radio.py "$HOME/radio-plan.json" --lang en --out "$HOME/radio-results.html"
```

Open the file on your device. Check the source and first stop reason
at the top. The example has five replies in eight windows.
**Unanswered windows** accounts for the remaining three. One window had
no contact, another ended before a connection, and the third had a
connection without a verified reply. Within each run these gaps were
isolated, with at most one unanswered window in a row.

Each run below shows the average power of the phone and peer.
Compare **Change** with **Limit**. The report
is also saved on exits 3 and 4. Both tools read the same input record.

![Example report. Five of eight windows have verified replies. The increase of 120 mW on the phone is within the 200 mW limit.](images/radio-report-en.png)

## Compare several records

The [index](../../scripts/matrix_radio.py) covers all 12 combinations of
three device pairs and four links. Try the first command with synthetic
data. For the second, substitute your original study files.

```console
python scripts/matrix_radio.py --example --lang en
python scripts/matrix_radio.py --lang en "$HOME/open.json" "$HOME/screen-off.json"
```

For a phone or a printout, add `--out` and an unused filename to your
command. This example creates a standalone HTML file without hardware.

```console
python scripts/matrix_radio.py --example --lang en --out "$HOME/channel-index.html"
```

[![Twelve pair and link combinations with one synthetic example and no field records.](images/radio-matrix-en.png)](images/radio-matrix-en.png)

Choose a count to see the conditions and results. The warning links to
the first stopped record. The page omits filenames and has no external
resources. The command keeps any existing file intact.

- File numbers follow input order. Identical content counts once even if
  the key order differs. The index lists both numbers. If two independent
  trials happen to match, keep both originals for manual review.
- Each record keeps its own windows, reply count and p95 reply time.
  Blocked modes test for silence. Missing readings stay unknown. Runs
  after a mandatory stop within a study are excluded from totals.
- Only files the observer marked `hardware` enter field groups. Pair,
  link, role, network, schema, meters and the entire plan including
  limits must match. Emulator, synthetic and JVM loopback records remain
  separate and never fill gaps in hardware evidence.
- Look for missing complete records in the foreground, with the screen
  off, in power saver, after permission denial and after force stop.
  The index also flags a missing foreground check of the original ID.
  Doze and process loss remain separate cases.

Use one physical pair and one set of software versions per comparison.
Check these in your own log. Records without identifiers cannot establish
that devices match. The index keeps measurements separate. It neither
selects a route nor grants permission to transfer data.

Use `--json` for all reasons, both roles and file numbers without paths.
Supply up to 192 files of at most 1 MiB each. Exit codes apply only to the
supplied records. `0` means all records are complete, `2` invalid input,
`3` at least one stop and `4` incomplete data or no files. A stop takes
priority.

## Prepare a record

Start with `--template`. Use `--example` for the layout of a run.
Both schemas accept up to 1 MiB of UTF-8. Use only the fields listed here
and integers for numbers. Enter `null` for a missing reading. Leave out
device and network names, addresses, keys and task IDs. Keep OS and
driver versions, workload, meter resolution and test conditions in a
separate private lab notebook.

| Field | Allowed values |
| --- | --- |
| `schema`, `evidence` | `1` (shared duration) or `2` (independent meters) and the source declared by the observer — `synthetic`, `emulator` or `hardware`. |
| `pair` | `android-android`, `android-windows` or `android-linux`. The first device is the phone. |
| `link` and `role` | Use `client` for `lan`. For `ble` choose `central-client`, `peripheral-server`, `central-server` or `peripheral-client`. The first part is the BLE role, the second is the GATT role. Use `group-owner` or `group-client` for `direct` and `publisher` or `subscriber` for `aware`. |
| `state` | `foreground`, `screen-off`, `saver`, `doze`, `process-loss`, `permission-denied` or `force-stopped`. |
| `lan` | `shared`, `phone-hotspot`, `peer-hotspot` or `absent`. |
| `meters.phone`, `meters.peer` | Battery level in `remaining-nWh`, `remaining-uWh`, `remaining-mWh` or cumulative energy use in `used-nWh`, `used-uWh`, `used-mWh`. Select `unknown` if unavailable. |
| `meters.traffic` | `app`, `interface` or `unknown`. Count received and sent bytes at a single observation point. Avoid adding both ends of a transfer. |

[Measure interface traffic](radio-study.md#measure-interface-traffic) on Windows and Linux.

### Plan

Set `plan` before the trial. Specify 1 to 128 paired runs in `runs`.
Set `windows` to the number of non-overlapping windows per run.
The whole series can contain up to 4096 windows. Set a positive
`window_ms` and allow at most one day of windows per run. Use
`slack_ms` for the permitted difference in milliseconds between
idle and active durations.

`phone_mw`, `peer_mw` and `bytes_per_second` limit the **increase
over idle** in each run. A zero limit permits no increase. A missing
limit of `null` makes the record incomplete. This tool checks a file
after the fact. The observer must stop the trial if limits are exceeded.

### One paired run in the `runs` array

- Start `number` at 1. Alternate `order` between `idle-first` and
  `trial-first`. Set `setup` to `matched` for comparable conditions.
  Otherwise choose `changed`, `unknown`, `charging`, `clock-reset`
  or `interrupted`.
- For `idle` and `trial` specify `ms` from 1 to 86,400,000, readings
  for `phone` and `peer` as `[start, end]` and `bytes` as the interval
  total. Use `null` for an unavailable reading. Use `null` for the
  entire object if the interval was lost. Independent window
  observations can still be recorded.
- Add an array to `events` for each observed window. An inner `[]`
  means a whole window passed without contact. Record `[120]` for
  contact, `[120, 340]` for a subsequent connection, or
  `[120, 340, 500]` if a verified reply for the original ID also
  arrived. All three are elapsed milliseconds since the window began,
  on one clock. Its right endpoint is outside the window. Avoid padding
  a partial run with empty rows.
- Set `reason` to `none`, `manual` or `interrupted`. Mandatory stops
  include `identity-mismatch`, `revoked`, `expired`, `budget` and
  `unexpected-traffic`.
- `recovery` records a separate status check over an approved LAN —
  `not-tried`, `unavailable` or `same-id`. Do not repeat the action.
  If the ID changed or work was repeated, enter `different-id` or
  `replayed` and stop. Never switch links to recover from an identity
  mismatch or an expired or revoked grant.

### When meters have independent clocks

Use schema 2 to record independent durations. Inspect the example or
begin with an empty plan.

```console
python scripts/study_radio.py --example --separate-clocks
python scripts/study_radio.py --template --separate-clocks
```

In each `idle` and `trial` object keep `ms` for the observation interval.
Add `meter_ms` with the actual duration recorded by the phone, peer
and traffic meters on their own clocks. When using the
[PC meter](radio-study.md), copy its `meter` into `meters.peer`,
`pair` into `peer` and `ms` into `meter_ms.peer`.
Here is one interval with three independent readings.

```json
{
  "ms": 300000,
  "phone": [20000000000, 19940000000],
  "peer": [30000, 29940],
  "bytes": 6000,
  "meter_ms": {"phone": 300018, "peer": 299997, "traffic": 300055}
}
```

Here the phone reports remaining nWh and the PC reports remaining mWh.
Clock differences cannot tell you how long a message took. Verify actual
start and end alignment when choosing `setup`. Use a single clock for
event times in `events`.

- Enter `null` for any unknown duration. A missing meter time prevents
  its rate calculation. A missing observation duration preserves individual
  readings without a comparison.
- `slack_ms` applies between the meter and observation durations and
  between idle and trial durations on each meter. A mismatch suppresses
  the affected difference. Other limits still apply.
- To check for silence, monitor app traffic over the entire interval.
  Even one unobserved millisecond leaves silence unverified.

## Read the result

| Exit | Result | What to do |
| ---: | --- | --- |
| 0 | `recorded` | All fields are accounted for. Check the source and sample size. Printing the example or template also returns 0. |
| 2 | Read or format error | Fix the indicated fields. Duplicate and extra keys are rejected. |
| 3 | `stop` | Halt the trial. Review per-run `stop` reasons. Windows in subsequent runs count as `excluded` and do not enter the totals. |
| 4 | `incomplete` | Look at `issues` for missing readings, changed conditions or a lack of replies. |

The JSON field `unanswered` groups windows by the last stage reached.
The counts `no_contact`, `contact_only` and `connection_only`, plus
the number of verified replies, add up to `observed`. For the longest
streak of unanswered windows, `longest` identifies the one-based `run`
and `first` window and gives the length in `windows`. Ties use the
first occurrence. A run boundary always breaks a streak. Time between
windows is unknown, so a streak gives no duration for an outage.

If every observed window had a reply, `longest` is `null`. With no
observations or when silence is expected, `unanswered` itself is
`null`. Missing observations and windows after a required stop do
not enter this calculation.

`reply_percent` uses observed windows. For each stage, p50 and p95 use
the nearest rank in that stage's sorted sample, rounding the position up.
Without observations, the result is unknown. A denial or a forced stop
requires evidence of silence. Measure app traffic in both intervals.
Contact, a verified recovery or app traffic requires a stop.

An increasing or zero battery level, a stationary counter or a decrease
in cumulative use makes the power reading unknown. Unmatched intervals
produce no difference. Limits apply before rounding, to each run
separately. No result enables a transport or approves a device pair.
