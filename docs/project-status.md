# Project status

[Documentation](README.md) · [Roadmap and current queue](../road-map.md)

## Dynamic mesh branch · under development

The first [offline connector task](setup/offline.md) records three counters
from a fixed report on a paired Windows or Linux PC. The owner can run it
locally or explicitly queue it for the running connector. The grant and the
worker are both off by default. The released packages remain unchanged.

A [temporary direct session](setup/offline-share.md) can authorize a
second computer to read one prepared report in the same LAN. Running the
read and cancelling it are separate opt-ins. The owner checks both devices
and their fingerprints. No shell, model call, dispatcher history sync or
third-party forwarding is available in this mode.

With [local confirmation](setup/offline-confirm.md) the second PC
can ask once. The owner has up to 30 seconds to decide on the original
PC. The network request ends before the owner needs to answer. Only
the open share holds the question. Use the same ID to check the outcome.

A separate [agent check](setup/offline-agent.md) can ask an already
running Goose or Hermes endpoint on the original PC for a protocol response.
The grant covers one locally selected profile and check ID. The other
computer sees the status and the source computer's update time. An agent
that answered earlier may have disconnected. Model access remains unverified.

[Optional delivery](setup/offline-delivery.md) lets the PC owner select one
test report outcome for the dispatcher over WSS. To [send a saved agent
check](setup/offline-agent-delivery.md), enable separate permissions on both
machines and select a settled ID on the original PC. An unknown check
stays local until its outcome is known. The receiving listener must
also use TLS, including behind a reverse proxy. The dispatcher confirms
storage before the PC marks a delivery complete. The dynamic mesh branch
requires a [consistent backup before migrating to schema 18](setup/standby.md),
even when delivery is disabled.

An early offline journal upgrades from v1 to v2 on first access, including
a status check. Previous grants close because elapsed time cannot be
reconstructed. Review the [transition and recovery guidance](setup/offline.md)
before updating. Known and unknown outcomes remain available within retention.

[LAN discovery](setup/mesh-lan.md) allows a configured fallback hop to
change its address on selected local IPv4 interfaces. Each side must
approve the path and pin its neighbor's certificate. A separate pair key
lets an address change without publishing a stable computer name in the
query. A two-hop WSS recovery test used loopback in place of multicast
delivery. Physical router and radio acceptance are still open.

A [signed group of the owner's devices](setup/mesh-groups.md) defines roles
and offline deadlines. Two pinned members can [agree on a discovery
key](setup/mesh-links.md) by carrying documents and then [enable the group
on one LAN hop](setup/mesh-group-lan.md). The first agreement or forwarding
operation upgrades the separate local group registry to v2. Earlier builds
cannot open that registry. Address changes and withdrawals were exercised
on loopback. Acceptance on two physical computers is still open.

[Adaptive ordering](setup/mesh-adaptive.md) can compare two previously
approved relays after direct WSS fails. It uses existing connection attempts
with no background checks by default. The [offline experiment](development.md#reproduce-the-fallback-ordering-experiment)
includes common exits, missing measurements and reversed link speeds.
An interrupted test stream kept a single agent request across five breaks.

During an outage the [reconnect timer](setup/mesh.md#when-a-connection-returns)
can act on a local address change or a long pause. A single early attempt is
spread over time. An absent signal leaves the timer in place. The
[contact window study](development.md#reproduce-the-contact-window-experiment)
measures when attempts begin. The physical Wi-Fi handover and suspend
cycle still need a device check.

[Connection diagnostics](setup/diagnostics.md) separate visible route samples,
agent checks, execution and delivery. A local lookup by ID works without
the dispatcher service. An explicit inbox request uses scoped metadata
and never needs permission to read prompts or answers.

The [Android controller](setup/android-lan.md) displays one report from an
approved PC. A shared LAN is required for a fresh observation. Two desktop
hosts exercised the UI with real loopback sockets and simulated network
notifications. An [Android 12 emulator](../road-notes.md#p42313v) reopened
the saved reports without network permissions. Neither exercise establishes
physical range, power use or interoperability over Wi-Fi.

## Reliability branch · under review

The [implementation and fault checks](../road-notes.md#p422) cover seven
steps after the WebView and mesh merge. No release number has been assigned.
The published 0.3.0 packages and the owner's installation are unchanged.

| What the owner needs to know | Where to look |
| --- | --- |
| What happened during a disconnect? | [Task timeline](setup/client-hub.md#follow-one-task-through-a-disconnect) and [verified answers from the original PC](setup/result-recovery.md) |
| Which routes can reach my PC? | [Dedicated relay](setup/mesh.md#dedicated-vps), [diagnostics](setup/mesh.md#mesh-diagnostics) and [measured fallback order](setup/mesh.md#choosing-fallbacks-by-link-quality) |
| Can I decide on another device? | [Send a task link or explicitly transfer one approval](setup/webview.md#open-one-task-on-another-device) |
| What survives a dispatcher crash? | [Local standby, recovery and rollback](setup/standby.md) on one native Linux or Windows host |

Back up the existing database before the first normal start. The earlier
reliability branch upgrades schema 12 from 0.3.0 to **16**. Dynamic mesh
adds offline reports in **17** and distinguishes agent checks in **18**.
An observed PC answer may complete the history of an interrupted turn.
An unknown outcome requires checking the original computer. Neither a route
change nor a standby promotion authorizes another execution.

## Merged into main · 0.4.0 and 0.5.0

The [personal WebView](setup/webview.md) has its own optional HTTPS ingress,
one-time pairing, explicit computer grants and revocation. Test coverage
uses isolated fixtures. The feature has not been installed on the owner's
systems or included in the stable release below.

[Connector mesh](setup/mesh.md) adds an optional path through explicitly
trusted neighbors and a route map. A connection can resume while the original
dispatcher still has the stream. If that process stops, a local action may
finish even when the restarted dispatcher marks the job as interrupted.
Check the result on the computer before repeating an uncertain operation.

## ACP Gateway 0.3.0

Published on **2026-12-29** to [GitHub](https://github.com/Lujker/acp-gateway/releases/tag/v0.3.0),
[PyPI](https://pypi.org/project/acp-gateway/0.3.0/) and GHCR.
[Checksums, image digest and verification](releases/0.3.0-publication.md).

Start with the [release notes](releases/0.3.0.md). **Back up the dispatcher
before starting the new version.** The first database open upgrades the
schema from 10 to 12. [Plan the backup and rollback](setup/update-0.3.0.ru.md).

- The [task inbox](setup/client-hub.md) shows tasks and saved answers across
  Telegram, CLI and MCP for one owner. The [v1 API](client-v1.openapi.json)
  provides revocable, temporary read access to local clients. Remote client
  sign-in and multi-user access are outside its scope.
- The [address guide](setup/client-hub.md#dispatcher-address-and-computer-names)
  covers the advertised WSS endpoint and aliases for paired computers. Keep
  the owner and reader endpoints local.
- The [Telegram guide in Russian](setup/telegram-operations.ru.md) covers the
  help menu, process list, computer diagnostics and saved results.
- [Git connector updates](setup/updates-out-of-box.md#editable-git-connector)
  require an explicit local choice. [Docker replacements](setup/updates-out-of-box.md#how-a-docker-replacement-starts)
  check the new container before it can accept work.

[Release preparation](setup/distribution.md#prepare-a-stable-release) supports
local verification without publishing. See the [work log](plans/p4.19-progress.ru.md)
for test evidence. On the combined feature revision, the [five platform checks](https://github.com/Lujker/acp-gateway/actions/runs/52329081668)
passed. Testing on the owner's dispatcher and connected PCs is still pending.

## Last recorded deployment · 2026-10-27

| Component | State and evidence |
| --- | --- |
| Dispatcher | Docker 0.2.8 by immutable GHCR digest; backup and health checks recorded in the [publication journal](releases/0.2.8-publication.md) |
| home connector | 0.2.8, editable Git/Python venv; reconnected after update, per the publication journal |
| work connector | Owner reports a successful update to 0.2.8 on 2026-10-27; method and live connection were not independently checked |

Both ends need 0.2.8 or later for stream recovery and interrupted Claude dialogue resume.
[Historical 0.2.8 upgrade guide](setup/update-0.2.8.ru.md).

## Available paths

- Dispatcher and outgoing PC connectors; stored dialogues/jobs, results and approvals.
- Hermes Desktop dedicated conversations; basic Telegram use on both Windows PCs confirmed by the owner.
- Experimental managed Codex and Claude Code: safe/work profiles, Windows→WSL,
  cancellation and scoped persisted resume. The owner confirmed WSL use and Telegram profile edits.
- Telegram computer/job cards, agent/dialogue/model controls, approvals,
  recent/favorite dialogues, automatic titles, work updates and multipart answers.
- Connector-owned CLI discovery and agent profile creation from Telegram.
  Executable paths and accounts remain local. [Guide](setup/telegram-agent-profiles.md).
- CLI, local HTTP/SSE and MCP; MCP has no human approval controls.

0.2.8 keeps streams across a short computer-link drop (up to five minutes, within
bounded replay buffers). Claude-reported API errors fail only the turn; interrupted
Claude dialogues can be explicitly resumed after confirmed process cleanup, without
replaying the request. Codex retains its strict interruption fence. Large native
output lines no longer hit the old 256 KiB reader limit. [Release notes](releases/0.2.8.md).

## Acceptance and verification for 0.2.8

On **2026-10-27** the owner provisionally closed outstanding acceptance of shipped
managed-agent, onboarding, pairing, updater and recovery behaviour. These checks
are removed from the active queue; reopen only on concrete problems. This decision
adds no live test evidence and does not mark unimplemented features as delivered.
Earlier checklists remain historical references, not instructions to restart testing.

The release records **2319 passed / 229 skipped** locally and successful
Linux/Windows/macOS/ARM/Docker CI; one maintenance-IPC race required a rerun.
During the status review, 128 targeted tests passed and Ruff check/format were clean.
The review's full local run was stopped before completion. Historical native Windows
baseline failures remain recorded; revisit when they cause a concrete problem.
No new deployed model/drop/resume scenarios were run during this documentation update.

## Next development

[Dynamic mesh, P4.23](../road-map.md#p423) is the priority. The branch
keeps the identity of a local task across a partition and can reconcile
its delivery after a missed confirmation. The network needs one stable
dispatcher address.

Group membership, revocation, adaptive routing and the Android controller
now have local checks. The [radio study](setup/radio-study.md) compares
Android with another phone, Windows and Linux. It separates documented
support and local observations from measured contact, delivery and power
on physical pairs. Direct radio transports, carrying a result on a personal
device, voluntary exchange between owners and cross-host recovery each
need separate implementation and checks. The original
[planning evidence](../road-notes.md#p423-priority) covers simulations only.
The stable release and existing mesh configuration are unchanged.

All seven **P4.22** steps have local fault coverage. Owner acceptance,
merge, installation and publication are separate decisions. Replacing a
failed host would require a separate design for ownership and replicated
history. Local standby provides no cross-host takeover.

Earlier work still on the backlog includes the following items.

1. **P4.19** has outstanding live checks. See the [checkpoint](plans/p4.19-progress.ru.md). Publishing 0.3.0 does not change installed systems or reopen earlier acceptance.
2. After P4.19, research **P4.20**: ACP Gateway remains independent, with optional Paperclip integration and its SSH execution path. The first proposed vertical slice observes Home-wsl from Telegram without changing SSH. See the [owner decisions and boundaries](plans/p4.20-paperclip-direction.ru.md).
3. Direct ACP sessions and prior planned improvements remain; their later priority is not yet decided. Channels become connectors and PC programs become nodes, with compatibility and migration to be designed.

The [roadmap queue](../road-map.md#9-очередь-дальнейшей-разработки) is canonical.

## Process lifetime and limits

Switching agent or dialogue changes where subsequent messages go. It does not
cancel the previous job or close its native process. Claude uses a dedicated
child per dialogue; Codex uses an app-server process per transport, which can
host multiple dialogues. Idle processes can remain alive, including inside WSL;
version 0.2.8 had no idle timeout. `running_sessions: 0` counts active turns, not
resident processes. [User-facing explanation](setup/telegram.md#switching-and-background-processes).

In [0.3.0](releases/0.3.0.md), the connector
can close a fully idle managed Codex or Claude transport after 30 minutes by
default. Set `idle_timeout: 0` in the agent settings to disable this behavior.
Individual Claude children on a busy transport are outside this policy.

Registry updates require a supported uv install. Docker replacement needs a host
companion and an allowed immutable image. Version 0.2.8 requires manual Git
updates. Version 0.3.0 adds [local opt-in for a dedicated editable connector](setup/updates-out-of-box.md#editable-git-connector-p419-development-builds).
Native chat import/shared Desktop attachment, VK and multi-user are not implemented.
OS actions/modules and schedules remain deferred. Hermes cold resume has limits.

Agents execute on their own computers. The dispatcher stores dialogue/job data and
routes messages, results and approvals. Credentials are redacted. Native agent
permissions are not an OS sandbox. [Architecture](architecture.md).
