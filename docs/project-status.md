# Project status

[Documentation](README.md) · [Roadmap and current queue](../road-map.md)

Release snapshot: **2026-10-27**. Stable was **0.2.8**, published to GitHub, PyPI and GHCR. The architecture direction changed on **2026-10-29**; deployments were not checked during that discussion. [Owner decisions](plans/p4.20-paperclip-direction.ru.md).

## Development snapshot · 2026-12-28

The [project website](https://lujker.github.io/acp-gateway/) and both READMEs
are live. The latest published version is **0.2.8**. Branch
`release/p419-030` combines the P4.19 work with those guides and prepares
[0.3.0](releases/0.3.0.md) for review. Its first database open upgrades the
schema. [Plan the backup and rollback](setup/update-0.3.0.ru.md) first.

- [Telegram guide in Russian](setup/telegram-operations.ru.md) covers the new
  help menu, process list, computer diagnostics and recovering saved results.
  It identifies the commands already available in 0.2.8.
- [Git connector updates](setup/updates-out-of-box.md#editable-git-connector-p419-development-builds)
  require an explicit local choice. [Docker replacements](setup/updates-out-of-box.md#how-a-docker-replacement-starts)
  check the new container before it can accept work.
- [Release preparation](setup/distribution.md#prepare-a-stable-release) now
  supports a local build and verification without publishing. Both installers
  were exercised in temporary Windows and Linux profiles with Cyrillic paths.

The [work log](plans/p4.19-progress.ru.md) records the fixes from independent
review and the local test results. Live testing on the owner's dispatcher
and connected computers is still pending.

### Personal client preview

A separate `feature/client-hub` branch adds a [terminal inbox](setup/client-hub.md),
a [versioned local reader API](client-v1.openapi.json) and optional dispatcher
and computer names. It keeps the owner API on loopback. A domain identifies the
connector listener, and configured computer names resolve to existing IDs.
The development branch builds on the 0.3.0 candidate, with no additional schema
migration. The public website and stable installation examples still target 0.2.8.

## Versions and deployment

| Component | State and evidence |
| --- | --- |
| Dispatcher | Docker 0.2.8 by immutable GHCR digest; backup and health checks recorded in the [publication journal](releases/0.2.8-publication.md) |
| home connector | 0.2.8, editable Git/Python venv; reconnected after update, per the publication journal |
| work connector | Owner reports a successful update to 0.2.8 on 2026-10-27; method and live connection were not independently checked |

Both ends need 0.2.8 for stream recovery and interrupted Claude dialogue resume.
Ordinary upgrades preserve pairing and stored data. [Upgrade guide](setup/update-0.2.8.ru.md).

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

1. **Finish and verify P4.19 first.** Consult the actual Git state and [checkpoint](plans/p4.19-progress.ru.md); release and deployment require separate authorization. Previously closed acceptance is not automatically reopened.
2. After P4.19, research **P4.20**: ACP Gateway remains independent, with optional Paperclip integration and its SSH execution path. The first proposed vertical slice observes Home-wsl from Telegram without changing SSH. See the [owner decisions and boundaries](plans/p4.20-paperclip-direction.ru.md).
3. Direct ACP sessions and prior planned improvements remain; their later priority is not yet decided. Channels become connectors and PC programs become nodes, with compatibility and migration to be designed.

The [roadmap queue](../road-map.md#9-очередь-дальнейшей-разработки) is canonical.

## Process lifetime and limits

Switching agent or dialogue changes where subsequent messages go. It does not
cancel the previous job or close its native process. Claude uses a dedicated
child per dialogue; Codex uses an app-server process per transport, which can
host multiple dialogues. Idle processes can remain alive, including inside WSL;
stable 0.2.8 has no idle timeout. `running_sessions: 0` counts active turns, not
resident processes. [User-facing explanation](setup/telegram.md#switching-and-background-processes).

In the [P4.19 development build](plans/p4.19-progress.ru.md), the connector
can close a fully idle managed Codex or Claude transport after 30 minutes by
default. Set `idle_timeout: 0` in the agent settings to disable this behavior.
Individual Claude children on a busy transport are outside this policy.

Registry updates require a supported uv install. Docker replacement needs a host
companion and an allowed immutable image. Stable 0.2.8 requires manual Git
updates. P4.19 adds [local opt-in for a dedicated editable connector](setup/updates-out-of-box.md#editable-git-connector-p419-development-builds).
Native chat import/shared Desktop attachment, VK and multi-user are not implemented.
OS actions/modules and schedules remain deferred. Hermes cold resume has limits.

Agents execute on their own computers. The dispatcher stores dialogue/job data and
routes messages, results and approvals. Credentials are redacted. Native agent
permissions are not an OS sandbox. [Architecture](architecture.md).
