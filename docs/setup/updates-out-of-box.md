# Updates out of the box

[Documentation](../README.md) · [Updater operations and recovery](remote-updates.md)

Included in stable **0.2.2**. Published 0.2.1 retains the manual setup in the
companion guide. These updates replace ACP Gateway dispatcher/connector code,
not Hermes, Goose, Codex or other harness binaries.

## Normal setup and first start

Supported registry `uv tool` installations prepare a private policy, independent
helper runtime and autostart during normal setup/actual component start. The selected managed application service must already exist with matching
config/env paths; setup calls bootstrap after service installation, and an actual
first start provides the fallback. A foreground/unmanaged lifecycle is not
reported as a ready managed updater. The
selected role alone is prepared: Linux dispatcher or connector, Windows connector.
The helper runs with the base Python interpreter outside the replaced uv tool
environment. It is not a child whose lifetime follows the gateway/connector.
Existing config/env paths and enrollment/binding stay selected; bootstrap refuses
a conflicting existing policy rather than rewriting it.

Bootstrap is not called by version, status, inventory, `update --check`, history,
or other read-only commands. Preparing a helper does not install a new application
version. A package/container update still requires an explicit command or an exact
target/version Telegram confirmation. Worker readiness means a recent heartbeat
with the matching role, target and backend, not merely a successful service command.
Preparation without observed readiness is reported separately from success.

The normal commands are `acpgw update --check`, `acpgw update --stable` and
`acpgw update --version X.Y.Z`. CLI and Telegram use the same artifact-availability
function. uv availability additionally checks release-specific PyPI metadata
(repository identity, exact version, non-yanked universal wheel/matching sdist
and Python 3.12 compatibility) before service replacement. Release metadata is
bounded to 256 KiB and 100 file entries. A PyPI version without a corresponding supported Docker artifact is not
offered as an available Docker update. A registry/network error is not evidence
that an update exists or succeeded. Source, file and binary installs normally use
their original package manager. Managed Windows dispatchers and macOS remain
unsupported.

<a id="editable-git-connector-p419-development-builds"></a>

### Editable Git connector

Install 0.3.0 locally before enabling Git updates. Version 0.2.8 cannot
bootstrap the updater. This is an optional way to maintain **one dedicated
connector checkout** on Windows or Linux. A developer checkout stays manual
unless its owner creates and enables a policy on that PC.

Use a normal clone of `Lujker/acp-gateway` with a clean `main` tracking
`origin/main`, an editable installation in its own `.venv`, and the matching
managed connector service. Use the official GitHub HTTPS or SSH origin, without
embedded credentials. Git must work non-interactively. Install uv and make sure
its cache contains the build backend. Keep the private policy, spool, config
and data outside the repository. No other session should edit the checkout
during updates.

Run the following from the selected checkout with its virtual environment
active. Replace the three paths with your own absolute paths. On Windows,
`scripts/run-source.ps1` can be used in place of `acpgw`.

```sh
acpgw --config /private/config.yaml --env-file /private/gateway.env updater --policy /private/git-updater/updater.json --init --role connector --git-checkout .
acpgw updater --policy /private/git-updater/updater.json install
acpgw updater --policy /private/git-updater/updater.json enable
acpgw updater --policy /private/git-updater/updater.json diagnose
```

Open `/updates_check` in the owner's private Telegram chat. Select the PC and
confirm the exact version. The dispatcher checks the stable package. The PC
fetches the corresponding release tag, verifies project and version, and
requires a fast-forward from the current commit. It refuses local edits,
divergence, a new origin, conflicting ignored files and incompatible
dependency changes before stopping the service. Update dependencies manually
when required.

The connector must be idle. After reserving it and verifying the stop, the
helper rechecks the checkout and runs `git pull --ff-only` against the pinned
local commit, even if a newer commit is now on the remote branch. It refreshes
only the editable package metadata with uv offline, restores the prior service
flags and checks health. A failure after the pull can leave the new commit on
disk. There is no automatic hard reset or automatic retry.

For an uncertain result, inspect `/update_status ID`, the local `diagnose`
output, `git status`, `git log -1`, `acpgw version --json` and the connector
service. Verify the actual state before [local resolution](remote-updates.md).
To withdraw permission, wait for any active operation to finish and run
`acpgw updater --policy /private/git-updater/updater.json disable`.
Normal connector startup never creates or re-enables Git policies.

### Explicit opt-out

```yaml
updates:
  enabled: false
```

An existing false value is kept. Normal bootstrap does not provision/start a
helper in this case, and new remote admissions are denied. Disabling updates does
not cancel or kill an already admitted installer/recovery. Advanced helper controls
remain available for diagnosis; they are not normal installation steps.

Linux uses a systemd **user** unit; unattended boot still depends on the host's
user manager/linger configuration, like the existing managed application service.
Windows uses the current user's Task Scheduler logon task without elevation or a
stored account password. The base Python installation must remain installed.

## Standard Linux Docker deployment

Run the bundle's ordinary preparation on the **Docker host**, with `uv`, Docker
Compose and a working systemd user manager available. Select the same Compose
overlays that will be used for the gateway:

```sh
python3 deploy/docker/prepare.py --compose-file compose.proxy.yaml
```

Paths above are relative to the bundle root. With a source checkout, preparation
uses `uv run --project ... --frozen`; a release bundle uses its exact stable package
version in an isolated `uv tool run` environment. Preparation now includes the
host companion; no hand-written JSON or `updater install/enable` is necessary.
`--no-updater` explicitly skips host preparation. A configured `updates.enabled:
false` also prevents host bootstrap. Missing prerequisites fail explicitly.

The standard layout mounts `runtime` at `/config` read-only and `state` at `/data`.
Only `state/update-spool` carries requests/results. Private host policy, helpers,
image override and backups live in `private-updater`, **outside both mounts**. The
gateway receives neither a Docker socket nor Docker-host command/path authority.
A custom data/mailbox mount is rejected by automatic bootstrap; keep an explicit
reviewed advanced policy for a nonstandard deployment.

Before the gateway is started, host autostart can be prepared but its heartbeat is
not yet ready. The bootstrap command distinguishes this pending state (exit 2)
from ready (exit 0) and failure (exit 1). Start the selected Compose gateway, then
inspect updater readiness. The systemd helper retries a failed initial startup.
Use the same overlays on subsequent deployment preparation; conflicting existing
policy is not silently retargeted.

In P4.19.5 builds, the dispatcher checks the host heartbeat when it starts.
The host command below reads a saved policy, the existing mailbox and the
gateway's live status. Run it from the deployment root with the matching CLI.
Keep the output private because it includes local paths and operation history.

```sh
acpgw updater --policy "$PWD/deploy/docker/private-updater/updater.json" diagnose
```

Check both `worker_ready` and `health`. The first requires a fresh heartbeat for
the selected updater. The second refers to the gateway. A running gateway can
continue to serve requests while its updater is offline. On earlier builds,
check the role, target, backend and publication time in `worker` directly.

### How a Docker replacement starts

This describes the P4.19.5 source build. Use a matching host helper and a
target image with the label `io.acp-gateway.startup-hold=1`. The worker refuses
an older target without this capability before stopping the gateway.

1. The host checks the effective Compose model and the live container. The
   standard layout requires the writable state and read-only configuration
   binds, permits a temporary filesystem at `/tmp` and uses the image's own
   command and entry point. The worker reserves an idle dispatcher, pins the
   image and verifies the effective configuration again. A failure to write
   either pin restores the previous settings and releases the reservation.
2. The worker records a private `state/update-spool/docker-startup.hold`,
   checks the running container ID and start time, and stops only that
   container. After confirming the stop and acquiring the database's daemon
   lock, it copies and checks SQLite. If the copy fails while the original
   is still selected and stopped, the worker can restart that same container.
3. The replacement can open the database and answer authenticated health and
   maintenance checks while held. Telegram, connector ingress, MCP and task
   admission stay closed. The host verifies the new container, image ID,
   version, operation ID and startup hold before releasing it. Success requires
   a further check with admission open.
4. Only a confirmed, still-held replacement can be stopped for automatic
   database rollback. The worker takes the lock again before restoring.
   Once admission may have opened, it never rolls back the database. A
   timeout or uncertain identity leaves an unknown result for local review.

`startup_hold: true` in host diagnostics means the marker is present.
`health: checking` means the gateway responds with admission closed. Neither
is a successful update. If the worker was interrupted, first establish that
no updater or Compose operation is still running. Check the selected image,
container start time, operation and private backup. Keep the marker in place
until you have decided which version can safely take traffic. Removing it
can immediately start the channels. Never restore an old snapshot if the new
container could have accepted work. Local resolution requires the expected
version, a successful health check, no marker and open admission.

### Artifact delivery

The host worker resolves only exact stable `major.minor.patch` versions in
`ghcr.io/lujker/acp-gateway`. It obtains public metadata over fixed HTTPS endpoints;
redirects, arbitrary registries/URLs/tags and malformed or oversized manifests are
rejected. The manifest body is verified against its SHA-256 digest, and an index
must contain a single matching Linux platform descriptor whose child manifest is
also verified. Legacy single-manifest publication is supported on Linux x86_64;
other architectures require a matching platform index.

Metadata is bounded to 64 KiB, indexes/layer lists to 128 entries, individual layers
to 512 MiB, and declared compressed image size to 2 GiB. Metadata timeouts are
10 seconds per request; the exact digest pull has a 300-second subprocess bound.
The worker pulls and replaces by the resolved immutable digest, never by a mutable
tag supplied through a management request. New published stable versions need no
per-release `allow-image`. Explicit advanced local image mappings remain supported.

The selected image remains in the private Compose override and the deployment's
`ACPGW_IMAGE` pointer. Other `.env` bytes/values are preserved; subsequent ordinary
Compose recreates read this pointer rather than reverting to the bundle default.
Existing volumes, networks, config/env mounts and enrollment are reused.

## Results, busy refusal and helper refresh

The existing P4.15 durable journal, claim-before-execute, idle reservation,
backup/health/recovery and unknown fences remain the execution mechanism. Busy
admission is a saved refusal, not a delayed update: finish the work and submit a
**new explicit command**. A second check at actual execution protects races.
Read-only status/reconnect never repeats an installer, and an unknown outcome
blocks another operation until its original result is reconciled or locally resolved.

Before confirmation, Telegram warns that restart can lose the active attachment
or dialogue continuation. Cold resume is not promised. Results remain in the
separate control/mailbox journals, outside rollback of `gateway.db`.

An updated package stages its own helper sources in a private adjacent directory,
without overwriting a running helper. After saving a successful operation, the
worker closes its journal/heartbeat, releases its lease, validates every staged
file digest, swaps the fixed helper files under the lease and re-execs the base
interpreter. uv refresh uses the newly installed entry point; Docker host refresh
obtains the exact same stable package through the locally selected uv executable.
Failure to refresh never replays the completed application update or invents a
successful helper refresh. Inspect local readiness if that warning is reported.

The automated source evidence uses fake service/Docker commands, real temporary
SQLite, and safe real subprocess helper export/worker tests. No release, production
service change, real image pull, native Windows upgrade or reboot acceptance is
claimed. Live acceptance still needs native Linux/Windows uv upgrades, Docker
engine replacement/recovery, Telegram round trips, and reboot/logon persistence.

## Primary interface references

Implementation follows the official Registry HTTP API v2 manifest endpoint and
Docker digest pull contract, public GHCR anonymous-image access, and uv isolated
tool execution. See the upstream references when changing transport semantics:

- PyPI release metadata: `https://docs.pypi.org/api/json/`
- Registry API: `https://docs.docker.com/reference/api/registry/latest/operations/GetImageManifest/`
- Registry content digest verification: `https://distribution.github.io/distribution/spec/api/`
- GHCR access: `https://docs.github.com/en/packages/working-with-a-github-packages-registry/working-with-the-container-registry`
- Immutable pull: `https://docs.docker.com/reference/cli/docker/image/pull/`
- uv tools: `https://docs.astral.sh/uv/concepts/tools/`
