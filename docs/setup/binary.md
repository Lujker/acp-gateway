# Standalone executable

Local builds are the default and do not use GitHub Actions or its quotas.
The optional `Platform release checks` workflow runs only when you explicitly choose
**Actions → Platform release checks → Run workflow**. Pushes, pull requests, tags and
release creation do not start a build.

Build on the target OS and architecture with Python 3.12 and uv:

```bash
uv sync --frozen --group build
uv run --frozen --group build python scripts/build_binary.py
uv run --frozen python scripts/smoke_frozen_shell.py dist/acpgw-linux-x86_64/acpgw
uv run --frozen python scripts/smoke_frozen_mesh.py dist/acpgw-linux-x86_64/acpgw
uv run --frozen python scripts/smoke_binary.py dist/acpgw-linux-x86_64/acpgw
# With a working Linux Docker engine, repeat the full smoke without host Python:
uv run --frozen python scripts/smoke_binary.py dist/acpgw-linux-x86_64/acpgw --container-image ubuntu:22.04
```

On Intel macOS the lock selects the source distribution of `cryptography`.
Use Xcode command line tools, Rust and Homebrew `openssl@3`. Follow the
[static build instructions](https://cryptography.io/en/latest/installation/#building-cryptography-on-macos)
so the extension can coexist with Python's own OpenSSL inside the executable.
The first command below [bypasses previously cached builds](https://docs.astral.sh/uv/concepts/cache/#cache-directory)
for this invocation. Run the following from the project checkout.

```bash
OPENSSL_STATIC=1 uv sync --frozen --group build --no-cache --reinstall-package cryptography
uv build --wheel --out-dir dist/native
uv run --frozen --group build python scripts/build_binary.py
uv run --frozen python scripts/smoke_platform.py --wheel-dir dist/native --built-binary
```

The last step exercises the packaged mesh commands with temporary identities and
checks the installed wheel and rollback in an isolated tool directory.

For a local Windows x86_64 build, run the first two commands in PowerShell,
then run both checks below.

```powershell
uv run --frozen python scripts/smoke_frozen_shell.py dist/acpgw-windows-x86_64/acpgw.exe
uv run --frozen python scripts/smoke_frozen_mesh.py dist/acpgw-windows-x86_64/acpgw.exe
```

The shell check uses a temporary working directory and fixed
commands. It validates the binary version, filtered environment, Unicode, stderr,
exit codes, cancellation and cleanup. It needs no running gateway or account.
The source-side client starts the packaged workers directly. The longer
`smoke_binary.py` scenario above targets Linux.

On Linux and Windows, `smoke_frozen_mesh.py` prepares two temporary computer
profiles and a local registry with the source checkout. It runs the packaged
CLI with an empty tool search path. It checks both pins, group membership,
role approval and link confirmation, including recovery of a lost ticket.
A duplicate delivery, reuse after withdrawal and a route check with a withdrawn
link must each fail for the expected reason. The check starts no service,
contacts no dispatcher and uses no radio. It verifies local configuration only.
Allow several minutes for the executable to unpack on each invocation.

The output is a single `acpgw` executable with an embedded Python runtime,
application dependencies and SQL migrations. Packaging checks every migration
and the four helper files, and rejects installer records such as local checkout
URLs. `acpgw version --json` reports `binary` and `file`. The archive excludes the
checkout's config, credentials, pins or database. `dist/` also contains a
versioned `.tar.gz`, SHA-256 checksum and build metadata (Python, architecture,
libc and lockfile hash). Rebuilds use the locked dependency versions; byte-for-byte
reproducibility is not promised. The recipe uses [PyInstaller one-file mode](https://pyinstaller.org/en/stable/spec-files.html).

Download or copy the archive and checksum for your architecture into the
same directory. Verify and install:

```bash
archive=acpgw-0.2.8-linux-x86_64.tar.gz  # use your build's actual version
sha256sum -c "$archive.sha256"
mkdir -p unpacked
tar -xzf "$archive" -C unpacked
mkdir -p ~/.local/bin
install -m 755 unpacked/acpgw ~/.local/bin/acpgw
acpgw --help
acpgw setup
```

Add `~/.local/bin` to PATH if needed. No Python or uv is required on the
runtime host. Configure an agent, then use `config check`, `serve`, or
`service install` / `enable` as described in
[service setup](https://github.com/Lujker/acp-gateway/blob/main/docs/setup/service.md).

Stop the service before replacing its executable, then run `service install`
and `service enable` afterward. Use `service uninstall` before removing the
binary; your config, secrets, pins and database remain in the platform dirs.

A binary is specific to its OS/architecture and the build host's native-library
baseline. Build on the oldest supported Linux distribution: PyInstaller does
not bundle glibc. The CI recipe targets Ubuntu 22.04 x86_64 (glibc 2.35), but
compatibility with other distros must be checked independently. Local builds
record their own libc version in the build metadata. One-file execution
extracts libraries into a temporary directory; its filesystem must allow
loading executable code. See [PyInstaller's platform notes](https://pyinstaller.org/en/stable/usage.html).

The automated smoke uses an empty working directory, a PATH containing no
Python, private temporary config/data, and the recorded ACP mock. It checks
help/version, all command families, setup preservation, migrations, API/SSE,
MCP tools, agent prompts, human approvals, cancellation, persistence and
frozen service installation. Windows reboot and native service behavior require
separate testing.

The container smoke mounts only the executable and private temporary test
files, uses the current user's uid/gid and Linux host networking for the mock
agent, and forwards only temporary HOME/XDG/PATH settings to the container.
The checkout and the harness' Python environment are not mounted. CI runs
this full scenario in the official Ubuntu image, which contains no Python,
when the optional workflow is started manually.

## Publish a release manually

Build and smoke-test locally with the commands above. In GitHub's Releases
page, create a release for the intended commit/tag and attach these three
files from `dist/` before publishing:

- `acpgw-<version>-linux-<architecture>.tar.gz`
- `acpgw-<version>-linux-<architecture>.tar.gz.sha256`
- `acpgw-<version>-linux-<architecture>.tar.gz.build.json`

The archive version comes from the package; ensure it matches the release
tag. This route needs no Actions run. Releases and uploads are manual;
the workflow does not attach these archives to GitHub Releases. Its optional
image and PyPI publication inputs are independent of binary distribution. If you choose to run the
manual workflow instead, download its artifact ZIP, extract it, and attach
the same three files to your release. CI artifacts are temporary downloads;
release assets are the distribution route for a published version.

## Native platforms

The build recipe supports Linux, macOS and Windows on x86_64 or ARM64 when its
dependencies support that target. It builds on the current host; it does not
cross-compile. Windows output is `acpgw.exe`; other hosts produce `acpgw`.
Archive names use `linux`, `macos` or `windows`, followed by the architecture.
The manual workflow checks Linux x86_64/ARM64, macOS Intel/ARM64 and Windows
x86_64. Windows ARM64 is not covered by that matrix.

Use `scripts/smoke_platform.py --wheel-dir dist/native --built-binary` after
`uv build --wheel --out-dir dist/native` and the binary build. The native check
exercises the installed wheel's daemon, runtime locks, updating, failed migration
recovery, rollback and uninstall; the frozen binary check covers version, setup
and configuration validation. It does not claim the full Linux ACP smoke,
native service integration, OS reboot, Gatekeeper signing or Windows signing.
Native service adapters are tracked separately in P3.2/P4.6. For routine install
and update commands, see the [distribution guide](https://github.com/Lujker/acp-gateway/blob/main/docs/setup/distribution.md).
