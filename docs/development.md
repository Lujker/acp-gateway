# Development

[Documentation](README.md) · [Architecture](architecture.md) · [Roadmap](../road-map.md)

Use a source checkout for development. For deployment, use the
[uv/PyPI installation guide](setup/self-install-pypi.ru.md).
Check the source version in [pyproject.toml](../pyproject.toml) and the
[published release status](project-status.md) separately.
Development does not rebuild or publish an installed version.

## Checkout and environment

Install [uv](https://docs.astral.sh/uv/getting-started/installation/) and Git:

```sh
git clone https://github.com/Lujker/acp-gateway.git
cd acp-gateway
# Select the reviewed tag, branch or commit you intend to work on.
uv sync --frozen
git config core.hooksPath .githooks
```

Create a working branch before changing code. A checkout follows the selected
Git revision; it is not an automatic upgrade of an installed `uv tool`.
Linux/WSL uses its own `.venv`. Native Windows verification needs a separate
Windows Python environment; do not reuse the Linux virtual environment.

## Checks

```sh
uv run --frozen pytest
uv run --frozen ruff check
uv run --frozen ruff format --check
```

The pre-commit hook scans staged files for secrets and runs Ruff.
Integration tests use recorded ACP fixtures and fake agents/Bot API; passing
them does not imply live provider, Telegram or reboot acceptance.
Recorded Goose traffic is in `tests/fixtures/acp/`. Sanitize new recordings
with `scripts/sanitize_fixture.py` before committing.

## Reproduce the contact window experiment

Run the deterministic study from the project root on the dynamic mesh branch.
It needs the development environment above. It uses no credentials, network
interfaces, agent sessions or remote traffic.

```sh
uv run --frozen --offline python scripts/study_contacts.py
uv run --frozen --offline pytest -q tests/unit/test_contact_windows.py tests/unit/test_mesh_selection.py
```

A round starts with a direct attempt. Its cost includes any allowed fallbacks.
A hit means that a round started during the contact. It can still fail before
registration. Try the three half-open windows [17, 24), [20, 27) and [20, 50)
with fast failures and with two seconds of work per round. The sweep varies
the start from 20 through 139 seconds and samples 16 fixed jitter positions
per start. The 95th percentile includes late attempts.

| Model with immediate failures | Missed 7 s windows out of 1,920 | 95th percentile | Rounds in 5 minutes without events |
| --- | ---: | ---: | ---: |
| Original timer up to 30 s | 1,472 | 28 s | 14 |
| Timer capped at 5 s | 0 | 4 s | 62 |
| Timer plus a prompt local notification | 0 | 3.64 s | 14 |

A five-second notification delay raises the last row to 736 misses. With
no notification the original timer applies. In the notification model a
change can advance one attempt at most every 15 seconds. The group model
places 256 clients evenly across a 0.25–3.75 second interval to illustrate
load. This is a deterministic comparison. A live group can cluster more.

The route cases use the original `quality` policy. A third route without
two comparable samples keeps the whole configured order.
A change of network with the same observations leaves the old preference in
place. The experiment also prints the order after clearing observations.
A failed trust check is never evidence that a different path is faster.

## Reproduce the fallback ordering experiment

```sh
uv run --frozen --offline python scripts/study_routes.py
uv run --frozen --offline pytest -q tests/unit/test_route_study.py
```

This offline comparison starts **after direct WSS failed**. The letters
stand for three permitted paths. A and C share the last link to the
dispatcher. A measured 700 ms twice and B measured 110 ms twice. C has
no measurements. A successful C takes 40 ms in this model. A failed
path takes one second. The 500 ms budget is an experiment parameter.

```mermaid
flowchart LR
    PC --> A --> X["Shared exit"] --> D["Dispatcher"]
    PC --> B --> Y["Other exit"] --> D
    PC --> C --> X
```

The study takes all six initial orders and all 256 subsets of failed
links, including loss of both exits. Exactly 486 of 1,536 combinations
have a usable path. We count every combination equally and include
unreachable cases. The counts do not estimate actual failure rates.

| Strategy | Within 500 ms | Within 500 ms if A and B exchange speeds | Times C moved |
|---|---:|---:|---:|
| Existing `quality` with incomplete evidence | 128 | 128 | 0 |
| Move measured paths ahead of C | 192 | 0 | 1,024 |
| Keep C in place and compare A with B | 192 | 64 | 0 |

Discarding old measurements at a network change gives 128 in the reversed
case. The separate evidence sweep tests 9³ combinations of observations and
four cost patterns. It counts crossings of proposed cost boundaries. The
existing `quality` function does not receive those prices. Both alternatives
keep cost boundaries and freeze the order on a trust failure. The last trial
uses synthetic one-second samples to compare 120 decisions under rapid
fluctuations. It does not change any probe interval or active connection.

## Explicit checkout configuration

Installed defaults use platform configuration directories. To opt into local
checkout files on Linux/WSL:

```sh
cp config.example.yaml config.yaml
cp .env.example .env
chmod 600 .env
export ACPGW_CONFIG="$PWD/config.yaml"
export ACPGW_ENV_FILE="$PWD/.env"
uv run acpgw config check
```

Edit profiles and secret references before starting anything. Tokens belong
in the private env file, not YAML, shell history or Git. `acpgw paths` shows
resolved directories. The daemon and CLI must use the same selected config.

Direct Goose/TLS setup and the opt-in live `scripts/spike_acp.py` scenarios are
covered by [Work Goose](setup/work-goose.md) and the [gateway guide](setup/gateway.md).
Live prompt/permission/cancel scenarios contact the configured agent and may
execute commands; they are not part of an ordinary documentation check.

## Build

```sh
uv build
# Optional standalone executable, built on the target platform:
uv run --frozen --group build python scripts/build_binary.py
```

Artifacts go to `dist/`; configuration, secrets, pins and SQLite data remain
outside them. See [distribution](setup/distribution.md),
[binary compatibility](setup/binary.md) and [delivery evidence](items/p48-delivery-plan.ru.md).
Build/release workflows are manually dispatched. Building locally does not
publish a GitHub or PyPI release.

## Repository layout

| Path | Contents |
| --- | --- |
| `src/acp_gateway/` | Agents, core, storage, connectors, channels, API and CLI |
| `tests/` | Unit/integration checks, fakes and sanitized traffic fixtures |
| `scripts/` | Build, fixture and verification utilities |
| `docs/setup/` | Installation and operating guides |
| `docs/items/` | Item designs, findings and implementation evidence |
| `docs/archive/` | Historical snapshots |
| `road-map.md`, `road-notes.md` | Russian plan/queue and decision journal |

Record substantial work in the relevant item journal and update roadmap
status by evidence. Keep published-version evidence distinct from source
checks and live acceptance. Do not put test transcripts into the root README.

## Check the personal WebView offline

The optional browser test needs Playwright for Node and an installed Chromium.
Set `PYTHON` to this project's virtual environment interpreter and, if needed,
`CHROMIUM` to the browser executable. The fixture uses an in-memory store,
a simulated agent and ASGI over standard input and output. It intercepts the
synthetic HTTPS origin. It never opens a dispatcher listener.

```sh
PYTHON=.venv/bin/python node tests/browser/webview.cjs 1360 820 390 320
ACPGW_BURST=1 PYTHON=.venv/bin/python node tests/browser/webview.cjs 1360
```

The second command sends 48 invalidations to each of two tabs over one minute,
then submits a synthetic task using the remaining request budget. Browser
screenshots are optional. If desired, set `ACPGW_SCREENSHOTS` to a private
directory outside the source tree. No pairing links or comparison codes
belong in published examples.

For the route examples use widths `1216 412` with the default Russian
fixture names. Set `ACPGW_FIXTURE_NAMES=en` to give the sample computers
English display names. This changes only the test data. The real UI
preserves the owner's display names across language changes. The test
captures the map alone before and after the language switch, plus a view
of an offline laptop waiting for recovery.
