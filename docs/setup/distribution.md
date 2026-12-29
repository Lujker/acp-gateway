# Install, update and remove ACP Gateway

Linux/WSL is the verified first target. Manual native runner checks also cover
Windows/macOS and Linux ARM; their results are recorded in the roadmap.
Native Windows connectors support a per-user Task Scheduler logon task.
Native Windows gateway and macOS service adapters remain separate milestones.
All modes keep configuration, enrollment keys, pins and SQLite outside the
installed program. Stop jobs and processes before replacing an installation.

## Simple PyPI installation

For a fresh installation on the dispatcher or PC, install
[uv](https://docs.astral.sh/uv/getting-started/installation/) first.

```bash
uv tool install --python 3.12 "acp-gateway==0.3.0"
uv tool update-shell
```

Open a new terminal and run `acpgw version --json`. On the server, choose
the server role in `acpgw setup`, configure the connector listener and
Telegram, explicitly register the owner and start the dispatcher. On each PC
run `acpgw connect`, [verify the pairing request](connector-pairing.md),
configure the local agent and select its startup mode.
[Ubuntu and Windows walkthrough](self-install-pypi.ru.md).

For an existing installation, back up data and check active work before
following the [upgrade instructions](update-0.3.0.ru.md). Update the
dispatcher first and the connectors one at a time. Keep the same configuration
and data paths. A direct reinstall can bypass the service lifecycle checks.

## Release bundle: no checkout required

A release bundle contains a wheel, source distribution, locked requirements,
installer, documentation and an independent Docker deployment directory.
The demo and included guides open locally. Links to files outside the bundle
open the corresponding source revision on GitHub and require internet access.
Download a reviewed `acpgw-VERSION-bundle.tar.gz` and `SHA256SUMS` from this
repository's GitHub Release, verify the archive's checksum, then extract it.
A release must actually be published before its download URL can be used.
Until then, the same bundle can be transferred from a local build over SSH/SCP.

```bash
# With the bundle and SHA256SUMS in the current directory; use the actual version:
grep '  acpgw-0\.3\.0-bundle\.tar\.gz$' SHA256SUMS | sha256sum -c - || exit 1
tar -xzf acpgw-0.3.0-bundle.tar.gz
cd acpgw-0.3.0
sh install.sh
uv tool update-shell
acpgw version
acpgw config check
```

On Windows, extract with `tar -xzf acpgw-0.3.0-bundle.tar.gz`, enter the
`acpgw-0.3.0` directory and run `powershell -NoProfile -File .\install.ps1`.
Use `-ConfigDir C:\path\to\config` for a custom configuration directory.
The installer does not change the machine's PowerShell execution policy.

Install [uv](https://docs.astral.sh/uv/getting-started/installation/) first.
The installer requests Python 3.12 through uv. It installs the adjacent wheel
with the release's locked dependencies, then runs `acpgw setup`. Existing config
and tokens are kept. Edit the generated config and env file before connecting
agents or enabling Telegram. The installed `acpgw` works from any directory;
the extracted bundle is not needed for day-to-day operation.

Direct installation of a reviewed wheel also works:

```bash
uv tool install --python 3.12 ./acp_gateway-0.3.0-py3-none-any.whl
acpgw setup
```

This direct command uses wheel dependency ranges. Use the bundle installer or
`--constraints requirements.lock.txt` for the release's tested dependency set.

See [PyPI](https://pypi.org/project/acp-gateway/0.3.0/) and the
[GitHub Release](https://github.com/Lujker/acp-gateway/releases/tag/v0.3.0)
for the published files. The corresponding Linux x86_64 image is
`ghcr.io/lujker/acp-gateway:0.3.0`.
[Image digest](../releases/0.3.0-publication.md) · [Backup and upgrade](update-0.3.0.ru.md#установка).

Use a dedicated virtual environment for pip. For routine registry updates
use a managed uv tool installation. Editable Git connectors have a
[separate opt-in path](updates-out-of-box.md#editable-git-connector-p419-development-builds)
in 0.3.0.

## Internal commands

```bash
acpgw version
acpgw version --json
acpgw update --check
acpgw update --dry-run
acpgw update --status
acpgw uninstall --dry-run
```

`version` shows package version, manager and source type without printing private
source URLs. These commands work even if configuration is missing or invalid.
`update --check` checks this project's stable, non-yanked PyPI releases; it does
not check the latest Git commit, release wheel or binary. A missing PyPI release
is reported explicitly. This check is advisory; installation constraints and
Python/platform requirements still determine what uv can install.

Since 0.2.0rc6, `acpgw update --stable --with-services`
selects a newer stable, non-yanked PyPI version and updates the selected managed
service through the existing stop/health/restart cycle. It resolves an exact
version before stopping anything, so a saved uv `==version` constraint cannot
prevent the upgrade. With no newer stable release it changes neither package
nor services, including when the installed RC is newer than the stable release.
This flag requires a registry installation; explicit `--version` still selects
an RC. Published rc5 does not include `--stable`.

Before updating, stop both services if installed and any foreground Gateway,
connector or dispatcher from this installation. First complete/cancel active
jobs; an update does not recover an interrupted tool action.

The dispatcher provides [admission reservation](maintenance.md)
through `maintenance prepare/resume/status`. Linux systemd installations can
use the opt-in managed cycle below. Plain `update` retains its stopped-process
precondition. Windows connectors also support a managed Task
Scheduler cycle; fresh installed-package Windows acceptance remains open.

<a id="linux-systemd-update-with-service-restoration-development"></a>

### Linux systemd update with service restoration

```bash
acpgw --config /absolute/path/config.yaml --env-file /absolute/path/.env \
  update --with-services --from /absolute/path/reviewed-checkout
# Select a connector service explicitly when needed:
acpgw --config /absolute/path/computer.yaml --env-file /absolute/path/computer.env \
  update --with-services --service-role connector --from /absolute/path/reviewed-checkout
# With a checkout launcher:
sh scripts/update.sh --config-dir /absolute/path/config-dir --with-services
```

The selected managed unit must use this installation and those exact config/env
paths. Without `--service-role`, saved connector setup selects connector; other
setups select gateway. The cycle handles one service. Other active processes or
services still block package replacement through the existing exclusive lease
and preflight; stop them explicitly or use separate tool installations.

An external stdlib coordinator snapshots enabled/running state, reserves admission
if running, disables autostart and stops the selected service. Only after confirmed
stop does it invoke the existing updater with recovery snapshot and health checks.
It restores the original enabled/running combination, including enabled-but-stopped
and disabled-but-running. A previously running service is checked after restart.
Owned unit contents are retained; changed definitions/processes refuse automatic
recovery. Interpreter paths remain the same uv tool paths; this does not migrate
services between installations. No setup/enrollment is repeated.

Busy/uncertain work refuses reservation before stop. An installer or package
health failure uses the existing program/database rollback, then attempts to
restore service state. A stop failure attempts to resume the original process.
It never forces a kill. A service restoration failure is reported as failure,
with private recovery files retained. A newly started process is not silently
rolled back again: that could discard new work. Inspect status/logs before retrying.

`update --status` reports the whole service cycle, including restoration; an inner
package success is not the final result. A coordinator lock serializes it with
other internal package mutations. External uv/systemctl operations bypass this
coordination. `--dry-run` changes nothing; it is a plan, not full live validation.
`update --rollback --with-services` explicitly restores the previous package and
database with the same service lifecycle; the database consequences below apply.
Linux uses a synchronous coordinator; Windows has the handoff below. It does not reboot
hosts, configure lingering, or prove remote Hermes/VPS connectivity.

<a id="windows-connector-update-with-task-restoration-development"></a>

### Windows connector update with task restoration

```powershell
acpgw --config C:\private\acpgw\config.yaml --env-file C:\private\acpgw\.env update --with-services --from C:\reviewed\acp-gateway
acpgw update --status
# From a checkout, wait for the verified result:
powershell -NoProfile -File .\scripts\update.ps1 --config-dir C:\private\acpgw --with-services
```

The task must belong to this Windows user and installation and use the exact
config/env/data paths. Windows supports role `connector`; gateway service updates
use Linux/systemd. The coordinator captures the stable task definition, control
ID, live instance and enabled/running state. It reserves an idle Hermes connector,
disables and gracefully stops the task, waits for the existing package helper's
actual update/health/rollback result, then restores the original state. All four
enabled/running combinations are handled. Definition/instance changes,
busy/uncertain work and unsupported profiles refuse automatic action.

Both helpers run outside the tool environment after the original CLI exits.
Direct Windows CLI exit 0 means queued; wait for `update --status` or use the
synchronous checkout script. Status covers task restoration. A private pending
marker and coordinator lock block unrelated internal maintenance; only its own
inner package helper can pass. Unexpected process/power loss can leave a pending
result; inspect the recovery plan and task status before repairing it.

Task XML is retained apart from enabled state; interpreter/installation migration
is not performed. A restarted task must publish its matching local activity
record; VPS/Hermes connectivity remains separate. Package failure invokes the
existing package/database rollback, then restores the task. Task restoration
failure retains private recovery files. There is no force kill or second silent
rollback after a new process has started. Fresh installed-package Windows
acceptance remains a separate P4.8.5 step.

```bash
acpgw service stop
acpgw service --role connector stop
# For a registry installation:
acpgw update
# To change a registry version constraint intentionally:
acpgw update --version 0.3.0
# For a downloaded/extracted release:
acpgw update --from /absolute/path/acp_gateway-0.3.0-py3-none-any.whl --constraints /absolute/path/requirements.lock.txt
```

Run only the stop commands for services you have installed. New versions hold
runtime leases that block internal maintenance while any foreground process
uses the same environment. Older versions cannot provide that lease: stop their
processes yourself. All participating commands must use the same platform data
root (HOME/XDG environment). Managed units from another installation are refused.

The updater copies a standard-library helper outside the tool environment and
runs it with the base Python interpreter. Before invoking uv it creates a private
snapshot of the environment, entry point and selected SQLite database (including
committed WAL data). It checks the new entry point, version, configuration and
SQL migrations before reporting success. Installation or health-check failure
restores the snapshot. Configuration, secrets and pins remain in place.
An abrupt power loss or external interference is not a transactional guarantee.
Services stay stopped; after success, start the services that were running:

```bash
acpgw version
acpgw config check
acpgw service start
acpgw service --role connector start
```

On native Windows an internal `update`, `update --rollback` or `uninstall`
starts a separate helper and returns after queuing it. The helper waits until
the original CLI exits, acquires the installation lock again, and then performs
the operation. This lets Windows release the running interpreter before uv
replaces its files. **Exit code 0 from the initial command means queued, not
verified success.** Wait for the helper's completion message or run
`acpgw update --status`: 0 means succeeded, 1 failed, 2 queued/running.
The initial command prints the durable JSON result file path; read it directly
if the entry point is temporarily being replaced or has been uninstalled.
Do not restart processes while the operation is queued/running.

For scripted Windows installation/updating, prefer `install.ps1`: it starts
the helper after the CLI has exited and waits for its verified exit code.
Linux/macOS internal maintenance commands wait until the operation finishes.

One recovery snapshot is retained under the platform data directory's
`updates/<installation-id>/`; a later successful operation replaces it. A failed
recovery keeps files for inspection. These files can include private source URLs
and database contents; treat them like other private application data.

To explicitly restore the previous program **and its matching database snapshot**:

```bash
acpgw update --rollback
```

Stop processes first and use the same `--config`/`--env-file` as during the update.
Rollback restores database contents from before that update: later sessions,
enrollments and other database changes are replaced. Back up the current database
while stopped before choosing this operation. The rollback retains a snapshot of
the state it replaced. Only the selected database is backed up; if several configs
share one installation, back up their other databases separately.

Release and checkout installers use this guarded updater when an `acpgw` entry
point already exists. Direct `uv tool install/upgrade/uninstall` bypass these
checks. An older version lacking these commands requires a one-time package-manager
replacement after stopping its processes and backing up its data.

Remove the stopped tool and its managed units:

```bash
acpgw uninstall
```

Both units are checked before any removal. Configuration, secrets, keys, pins
and SQLite remain. There is no implicit purge. For a non-uv installation, use
`service uninstall` for its managed units and the original package manager for
the program. Binary self-update, signed release verification and opt-in background
updates remain separate work; the current updater runs only on an explicit command.

## Git installation: separate acceptance path

Without a manual clone, uv can install a reviewed Git tag/commit (Git is required):

```bash
uv tool install --python 3.12 'git+https://github.com/Lujker/acp-gateway@REVIEWED_REF'
acpgw setup
# Stop its services/foreground processes before changing the ref:
acpgw update --from 'git+https://github.com/Lujker/acp-gateway@NEW_REVIEWED_REF'
```

Git refs above are placeholders. File/Git installations require explicit
`update --from`; they do not silently switch to PyPI. For a development checkout,
use the checkout scripts below. An editable `uv run acpgw` environment is not
mistaken for an installed uv tool.

### Checkout scripts (Linux/WSL and Windows)

The checkout is a package source; execution uses the isolated `uv tool`
installation. Install uv first. The scripts request managed Python 3.12 and
export dependencies from the checkout's frozen `uv.lock`. They never pull,
reset or clean Git and never switch updates to PyPI. Select/review the desired
checkout before updating. There is one installation per uv tool directory.
Fresh checkout installs and explicit-source internal updates refresh the ACP
Gateway package build so uv cannot reuse stale source merely because its package
version is unchanged. Dependencies remain constrained by the selected lock.

From a Linux checkout:

```bash
sh scripts/install.sh --config-dir "$HOME/.config/acp-gateway"
sh scripts/run.sh version
sh scripts/run.sh --config "$HOME/.config/acp-gateway/config.yaml" status
# Finish active jobs; stop installed services and foreground processes first.
sh scripts/update.sh --config-dir "$HOME/.config/acp-gateway"
```

From a native Windows checkout:

```powershell
powershell -NoProfile -File .\scripts\install.ps1 --config-dir C:\private\acpgw
powershell -NoProfile -File .\scripts\run.ps1 version
powershell -NoProfile -File .\scripts\run.ps1 --config C:\private\acpgw\config.yaml status
# Finish active jobs; stop installed services and foreground processes first.
powershell -NoProfile -File .\scripts\update.ps1 --config-dir C:\private\acpgw
```

If a downloaded/UNC script is blocked by execution policy, use the per-process
`-ExecutionPolicy Bypass` option with a reviewed script. The scripts do not
change persistent policy. Quote paths containing spaces in either shell.

Only a fresh installation opens `setup`; its extra arguments (for example
`--role connector`) are forwarded to the wizard. Repeating `install` on an
existing managed installation performs the same guarded update as `update`,
without setup. Extra setup arguments on an existing installation are rejected;
use `run setup --config-dir ...` to reconfigure explicitly. `update` accepts only
`--config-dir` and refuses a missing installation.

`run` forwards all arguments unchanged and defaults to `start` without arguments.
It locates the entry point through `uv tool dir --bin` and checks uv ownership,
so a different `acpgw` on PATH is not launched. It retains the caller's working
directory and normal config discovery; pass explicit `--config` and `--env-file`
when using custom paths. Invoke scripts by absolute path from outside the checkout.
Both update scripts wait for the updater's verified result, including the
external Windows helper, and propagate failures. Settings, keys and the selected
database follow the existing updater's preservation/rollback contract.
Checkout updates accept `--with-services` and optional `--service-role` for the
managed cycles above. Windows selects the connector task.

## VPS Docker installation without Git

Extract the bundle on the Linux VPS. With `uv`, Docker Compose and a working
systemd user manager, select the same overlay files for both host preparation
and operation. This example uses the standalone HTTPS overlay.

```bash
python3 deploy/docker/prepare.py --compose-file compose.nginx.yaml
cd deploy/docker
# Set the gateway configuration, credentials and TLS files before starting.
if [ -f ../../gateway-image.tar ]; then
  docker load -i ../../gateway-image.tar
else
  docker compose -f compose.yaml -f compose.nginx.yaml pull gateway
fi
docker compose -f compose.yaml -f compose.nginx.yaml config --quiet
```

See the [host updater guide](updates-out-of-box.md#standard-linux-docker-deployment)
for readiness and the explicit `--no-updater` option. Bundle Compose uses a
versioned image. A Git checkout also supports local builds. Only the connector
ingress belongs on the public proxy. The owner API and MCP stay inside the
gateway. Follow [VPS acceptance](vps-acceptance.md)
([на русском](vps-acceptance.ru.md)) for two computers and Telegram.

With the host helper ready, check `/updates_check` in the owner's private
Telegram chat or use the following read-only checks in the container.

```bash
docker compose exec gateway acpgw --config /config/gateway.yaml --env-file /config/gateway.env update --check
docker compose exec gateway acpgw --config /config/gateway.yaml --env-file /config/gateway.env update --status
```

The host handles image pulls and container replacement. An unknown result
requires local inspection before any additional attempt. Keep private backups
of the configuration and consistent SQLite snapshots.

## Prepare a stable release

[Инструкция на русском](release.ru.md)

From a prepared checkout, run any one of these commands. The first two only
inspect local state. The third builds a new local preview from a clean commit
and verifies the contents of all five artifacts. None publishes a release.

```bash
uv run --frozen python scripts/release.py --dry-run
uv run --frozen python scripts/release.py --check
uv run --frozen python scripts/release.py --build-only
```

The default is a dry run. Use `--check` to fail on local publication blockers.
Prepare a reviewed stable version in `pyproject.toml`, the matching `uv.lock`
and `docs/releases/X.Y.Z.md` before the release. The notes must start with
`# ACP Gateway X.Y.Z`. Merge through the normal review process. The script
never switches branches, commits or pushes changes to main.

**Only after explicit release approval**, from the clean `main` tip of the
canonical repository with GitHub CLI access and the PyPI publisher configured,
replace the placeholder with the exact approved tag.

```bash
uv run --frozen python scripts/release.py --publish vX.Y.Z
```

This checks the remote commit and version, builds and scans the artifacts,
creates an annotated tag and uploads a draft. It verifies
[GitHub asset digests](https://docs.github.com/en/rest/releases/assets?apiVersion=2026-03-10#get-a-release-asset),
runs the existing platform and image checks on that tag, checks the public
GHCR manifest and publishes the GitHub Release. It then verifies the Python
distributions, publishes them via the same workflow and compares the public
PyPI hashes. Both PyPI jobs receive the SHA-256 of the locally reviewed
`SHA256SUMS`. Each [workflow dispatch](https://docs.github.com/en/rest/actions/workflows?apiVersion=2026-03-10#create-a-workflow-dispatch-event)
is tracked by its returned run ID and the selected commit.

Each attempted step is recorded in `dist/release/vX.Y.Z/progress.json` before
a remote write. After interruption check the remote state, including draft
assets, tags, Actions and both registries. A failed command may already have
published some artifacts. The script stops on uncertain outcomes and refuses
to overwrite a previous attempt. On success, review `publication.md` in that
directory for the release record. Machine deployments are separate.

## Build and publish manually

For a standalone build, use an empty output directory. In this example
`VERSION` comes from the current checkout.

```bash
VERSION=$(uv run --frozen python -c 'from acp_gateway import __version__; print(__version__)')
uv run --frozen python scripts/build_release.py --output dist/manual
WHEEL="dist/manual/acp_gateway-${VERSION}-py3-none-any.whl"
uv run --frozen python scripts/smoke_installation.py "$WHEEL" --git-ref HEAD --bundle "dist/manual/acpgw-${VERSION}-bundle.tar.gz"
uv run --frozen python scripts/smoke_platform.py "$WHEEL"
```

To produce one bundle that can be transferred to a VPS before registry
publication, first build the selected local image, then add `--include-image`
to `build_release.py`. The archive will contain `gateway-image.tar` for
`docker load`; only the build's current platform is included.

The selected directory contains the wheel, sdist, deployment bundle,
`requirements.lock.txt` and `SHA256SUMS`.
`release.json` records version, source commit, dirty state and intended image.
The build does not publish anything and refuses a dirty checkout. Development
previews require `--allow-dirty` and are marked in `release.json`.
The smoke installs into temporary uv directories, tests a second fixture version,
failure and active-runtime refusal, and preserves data through removal. Its
optional Git path clones the selected local commit and runs the checkout installer.
The native platform smoke additionally exercises failed SQL health recovery,
explicit rollback and the Windows installer. The manually triggered
`Platform release checks` workflow runs the wheel lifecycle and frozen CLI on
native runners. No push/PR/tag/release trigger is configured.

### PyPI publisher configuration

The owner needs a [PyPI account](https://pypi.org/account/register/) with verified
email and two-factor authentication. Prefer
[Trusted Publishing](https://docs.pypi.org/trusted-publishers/creating-a-project-through-oidc/):
in [account Publishing settings](https://pypi.org/manage/account/publishing/), add
a pending GitHub publisher with these exact values:

| Field | Value |
| --- | --- |
| PyPI project name | `acp-gateway` |
| GitHub owner | `Lujker` |
| Repository | `acp-gateway` |
| Workflow filename | `linux-binary.yml` |
| Environment | `pypi` |

The GitHub environment `pypi` is configured in the repository. No PyPI password
or permanent token is needed. A pending publisher creates the project on its
first successful upload; it does not reserve the package name beforehand.

The manual `Platform release checks` workflow accepts `publish_pypi=true` and
`release_tag=vX.Y.Z` for the reviewed version. It downloads the exact wheel and sdist from the existing
public GitHub Release, verifies both against `SHA256SUMS`, and never rebuilds
them. `pypi_dry_run=true` is the default: files are checked without uploading.
After configuring the publisher, explicitly select `pypi_dry_run=false` to
publish. Only the publication job gets OIDC permission. This mode skips the
platform build matrix and Docker publication, which already ran for this release.
Select the reviewed release tag as the workflow ref. Supply `manifest_sha256`
from the local build to pin the release manifest.

After upload, verify the project's owner and repository URL and install into a
fresh uv tool environment. Published versions cannot be replaced.

The local build targets the current architecture. Other architectures need
their own build and smoke checks before release. Never reuse a published
version number or replace a tag. All publication jobs remain manual.

The manual `Platform release checks` workflow has an optional `publish_image`
input (off by default). When explicitly enabled, a separate job builds and
smoke-tests the image after the native matrix and Linux checks pass, then pushes
it using that job's short-lived GitHub token. Both preflight and the final
push step require a 404 for the exact manifest from the official registry.
An authentication error, a timeout or an existing tag for a different platform
stops publication. The release command verifies the Linux x86_64 image built
by the workflow regardless of the operator's architecture. GHCR packages can
initially be private: the owner must make the package public in GitHub package
settings before anonymous `docker compose pull` works. Check an unauthenticated
pull rather than inferring availability from a successful push.


### Managed update corrections (since 0.2.0)

After installing a version containing these changes, the normal managed command
remains a single command:

```console
acpgw update --version NEXT_VERSION --with-services
```

Replace NEXT_VERSION with the intended published version. On Windows, when no
config/env CLI options or ACPGW_CONFIG/ACPGW_ENV_FILE are supplied, the updater
reads the launch arguments from this installation's owned per-user connector
task. It checks interpreter, task principal and launch shape, then revalidates
the task and config before stopping it. Explicit CLI/environment selections win;
a task belonging to another installation is refused. Other CLI commands retain
their existing configuration selection rules.

Preflight runs before the background handoff. A refusal leaves the service and
package unchanged and records the current attempt with failed_phase=preflight
and package_status=not_started, rather than leaving an older result visible.
The immediate CLI error identifies the activity counts or invalid selection.
The helper preserves failed_phase and a controlled reason without persisting
raw config/subprocess output. A successful package step followed by a failed
service health check is reported as package_status=succeeded.
Linux and Windows service restoration retry readiness for a 60-second budget;
systemd active or a running Scheduler task alone is not sufficient health.

An uncertain Hermes attachment still refuses an ordinary update. After the owner
has checked that no agent turn is running, a single explicit recovery command is
available:

```console
acpgw update --version NEXT_VERSION --with-services --restart-uncertain
```

This acknowledges uncertainty for this connector maintenance cycle only. The live
connector atomically checks that pending RPCs, approvals, running sessions,
initialization and unsupported agents are all absent, then reserves admission.
It keeps uncertainty/quarantine latched until the process stops; resume does not
clear it, and no prior prompt/approval is replayed. Active or unverifiable work
still refuses replacement, even with the flag. The flag is not a general force
option and cannot be used for a gateway cycle or plain package update.

These options apply to the updater version that starts the cycle. An already
installed rc8 helper does not gain the new timeout, discovery or recovery flag
merely because its target package is newer; the first transition must use rc8's
explicit config/env path and idle requirements (or an owner-authorized stopped
installation update). Published rc8 artifacts remain unchanged.
