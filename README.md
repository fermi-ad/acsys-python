# ACSys Python DPM Client

`acsys` is the interface to Fermilab data acquisition and control.

- **Try GraphQL:** the [quickstart](#opt-in-graphql-quickstart) installs the read-only DPM adapter from this source checkout.
- **Use legacy ACNET:** [install the published package](#installing-the-published-package) and see the [wiki examples](https://github.com/fermi-controls/acsys-python/wiki/Example-DAQ-scripts). ACNET (`acnetd`) is still the default transport.
- **Switch an existing client:** see the [legacy-to-GraphQL migration guide](docs/migration.md) for API compatibility, feature gaps, and rollback.

- **Use a coding assistant:** [application instructions](docs/applications/AGENTS.md) are copyable into a client project. [Contributor instructions](AGENTS.md) apply to this repository.
- **Evaluate a candidate:** [release criteria and site-only validation](docs/preview-acceptance.md). See the [proposed history API](docs/history-api-proposal.md) for post-preview design.
- **Check preview coverage:** [application survey](docs/application-survey.md), [historical data](docs/history.md), and [EPICS fixtures](docs/epics.md).

- **Choose Python:** see the [Python support plan](docs/python-support.md) for tested versions, enterprise Linux exceptions and migration guidance.

## Opt-in GraphQL quickstart

From the directory containing this checkout's `pyproject.toml`, install
`.[graphql]` into a separate environment so you run the code documented here
without replacing an existing installation. For the uv or venv examples,
check that `python3 --version` reports Python 3.9.21 or newer. If it does not,
substitute the path to a supported Python interpreter for `python3` below.
Choose one install method:

```bash
# uv
uv venv --python "$(command -v python3)" .venv
uv pip install --python .venv/bin/python -e '.[graphql]'
```

```bash
# venv + pip
python3 -m venv .venv
.venv/bin/python -m pip install -e '.[graphql]'
```

**Miniforge (new environment):** With Miniforge installed, create and activate
an environment using only the `conda-forge` Conda channel:

```bash
conda create --override-channels -c conda-forge -n acsys-dev python=3.12 pip
conda activate acsys-dev
python -m pip install -e '.[graphql]'
```

**Existing Conda environment:** Replace `my-env` with your environment's name.
Use an environment other than `base` with a supported Python version. If pip
is missing, install it with `conda install --override-channels -c conda-forge pip`
after activating the environment.

```bash
conda activate my-env
python -m pip install -e '.[graphql]'
```

The channel flags apply to Conda, not pip. The pip command installs this
checkout in editable mode and resolves Python dependencies separately.

Run the experimental [live clock demo](examples/live_clock.py) from the same
directory. It makes a real, read-only connection to Fermilab; it is not an
offline smoke test.
If your deployment owner provides a different endpoint, substitute its full
WebSocket subscription URL.

```bash
ACSYS_GRAPHQL_URL=wss://ad-api.fnal.gov/acsys/s .venv/bin/python examples/live_clock.py
```

If you used Conda, replace `.venv/bin/python` with `python` while the
Conda environment is active.

Expect a table of UTC timestamps, device requests, tags, and values. Clock
readings and snapshots can interleave. On success, the script prints one
reading each for `M:OUTTMP@I` and `G:BEAU@I` and ten clock readings for
`G:SCTIME@p,15H`, then exits. It reports an error if a device returns an ACNET
status, the stream ends early, or acquisition hits the 12-second timeout.

`ACSYS_GRAPHQL_URL` opts `acsys.run_client()` into GraphQL; unset it or set it
to an empty string to use ACNET in your own client. The demo is an exception:
it defaults to the URL above when the variable is unset and refuses to run if
it is blank. The inline assignment applies only to that command. There is no
automatic fallback to ACNET if GraphQL fails.

### Troubleshooting

Use [`acsys --version` and `acsys doctor`](docs/doctor.md) from the environment
where you installed this checkout. If your venv is not activated, use
`.venv/bin/acsys` instead of `acsys`. These commands report the installed
version and local configuration without contacting either backend.

- **Wrong Python or missing imports:** check `python --version`, `python -c "import sys; print(sys.executable)"`, and `python -m pip --version` using the interpreter you intend to run (use `.venv/bin/python` for an unactivated venv). Install `.[graphql]` with that interpreter's pip. If the Python version is too old, choose a supported interpreter and recreate the virtual environment, or activate a compatible Conda environment.
- **Works in the terminal but not in Jupyter:** install `ipykernel` in the environment where you installed `acsys`: `conda install --override-channels -c conda-forge ipykernel` in the active non-`base` Conda environment, or `.venv/bin/python -m pip install ipykernel` for a venv. Using that environment's Python, run `python -m ipykernel install --user --name acsys-dev --display-name "Python (acsys-dev)"` (choose a unique name). Select that kernel in Jupyter and check `sys.executable` in the notebook; the kernel's Python, not the Jupyter server's, must be the one with `acsys` installed.
- **Connection or handshake error:** check network access, TLS, and proxy configuration. Use the full `wss://` subscription URL (`/acsys/s`, not `/acsys`). The endpoint must negotiate `graphql-transport-ws` and expose `acceleratorData`.
- **Timeout, early completion, or ACNET status:** the WebSocket alone does not guarantee readings. The endpoint needs a working gRPC connection to upstream DPM. For a device status, use the printed device request and tag to identify the failed read.
- **Authorization error:** ask the deployment owner which endpoint permits this client. The adapter sends no bearer token; the separate [local login CLI](docs/login.md) does not authenticate GraphQL reads.

See [GraphQL limitations and differences from legacy DPM](#graphql-limitations-and-differences-from-legacy-dpm) before switching an existing script. For a no-live-service check, see [Running tests offline](#running-tests-offline).

## Installing the published package

`acsys` is available via a Fermi hosted pip repository.

```bash
python3 -m pip install acsys --extra-index-url https://www-bd.fnal.gov/pip3
```

The command above will get you up and going quickly. See usage examples in the [wiki](https://github.com/fermi-controls/acsys-python/wiki).

For **legacy ACNET DPM settings**, install the optional `settings` extra for
`gssapi`. Reads do not require it. From the Fermilab index:

```bash
python3 -m pip install "acsys[settings]" --extra-index-url https://www-bd.fnal.gov/pip3
```

For an editable install from the checkout root, use
`python -m pip install -e '.[settings]'` with the intended environment's
interpreter. Legacy settings also require valid Kerberos credentials and
separate device-setting authorization from the Controls Department. Installing
the extra does not grant access or enable GraphQL DPM writes.

## GraphQL limitations and differences from legacy DPM

The adapter supports read-only live DPM acquisition through `extapi-acsys`.
See the [backend parity notes](docs/backend-contract.md) for upstream gaps and
unverified deployment behavior.

**Registration and stream lifecycle.** `add_entry`, `add_entries`,
`remove_entry`, and `clear_list` edit a local list. `add_entries` returns `[]`
when its local checks pass. `add_entry` and `add_entries` raise
`NotImplementedError` for recognized basic-status, analog-alarm, and
digital-alarm block DRFs (implicit or explicit `ALL`). If any entry fails a
local check, none of that call's entries are applied. Raw reads and individual
fields pass the block check. This check is not a general DRF validator;
upstream DRF errors can only surface once acquisition is requested. Legacy DPM
checks entries with the server during registration: `add_entry` can raise a
status and `add_entries` can return `(tag, Status)` failures. GraphQL removal
of an unknown tag is a no-op; legacy removal can raise `KeyError`. Edits affect
the next `start()`, not the active stream.
`start()` requires at least one entry and replaces any prior stream. `stop()`
ends the stream without clearing registrations; leaving the context also closes
it. Use one reply consumer per context. `replies(tmo=...)` uses seconds; a reply
timeout does not stop the stream. A GraphQL `complete` ends iteration normally.
Subscription and connection errors are surfaced without retry or ACNET fallback;
the legacy DPM reply loop attempts to restore the list on DPM failures other
than an ACNET disconnect.

**Values, statuses, and timestamps.** Supported `ItemData.data` types are
`float`, `list[float]`, `str`, `list[str]`, and `bytes`. Readings and per-device
`ItemStatus` replies retain the caller's tags. Packed per-device ACNET statuses
are distinct from a subscription-wide error. GraphQL timestamps are UTC and
can retain sub-millisecond precision (rounded to microseconds); legacy wire
timestamps are whole milliseconds. Legacy DPM can deliver non-finite floats.
The available evidence is local to the `async-graphql` serializer: NaN,
positive infinity, and negative infinity all serialize to the same JSON
`null`. The deployed endpoint's behavior has not been verified. If the client receives `null` for a numeric
scalar or numeric array element, it raises `ValueError` saying the original
non-finite value cannot be recovered, yields nothing from that batch, and
closes the subscription. Parity would require a wire representation that
preserves those values and a client decoder for it.

**Metadata and timed arrays.** Legacy DPM populates `ItemData.meta` from
`DeviceInfo_reply`, with keys `name`, `di`, `desc`, `units`, and `format_hint`.
GraphQL `DataReply` carries a request index and timestamped results, not that
metadata. The adapter does not look it up separately, so `item.meta` is always
`{}` and `item.meta['units']` raises `KeyError`. Metadata parity would require
an upstream source for those fields and a reliable way to correlate them with
each registered DRF. The separate DevDB `deviceInfo` query exposes description
and property-specific units, but not the full legacy metadata contract. GraphQL
`item.micros` is always `None`; reproducing legacy timed-array replies would
require upstream data that preserves the array grouping and per-point offsets.

**Upstream filtering and unsupported reads.** The inspected Rust live stream
keeps a timestamp watermark per request index. It discards readings at or
before that watermark and drops the rest of a batch after a fatal device
status. A fatal status can advance the watermark to server wall-clock time,
so subsequent device-stamped samples can also be dropped before reaching Python.
Legacy Python DPM has no equivalent filter. Structured basic-status and alarm
blocks are distinct from per-device ACNET statuses. The inspected Rust live
path does not translate those blocks; supporting them would require upstream
translation as well as client mapping.

The GraphQL DPM adapter does not support writes: `enable_settings()` and
`apply_settings()` raise `NotImplementedError`. The
[source-tree settings demo helper](examples/_settings_demo.py) is not included
in the wheel or part of the DPM adapter. See the
[migration guide](docs/migration.md#optional-login-and-experimental-demos)
for the distinction between login and the demos.

DPM node/model selection, archival reads, structured replies, and low-level
ACNET APIs are also outside this adapter. The client rejects
any DRF containing `<` at registration, including historical source suffixes
such as `<-LOGGER:1700000000000:1700000001000`. The live GraphQL server would
strip the first `<` and everything after it, so sending such a DRF could
silently return live data instead of historical data. Unset `ACSYS_GRAPHQL_URL`
(or set it to an empty string) to use ACNET again.

## Building and Distributing

All dependencies are managed via pyproject.toml.

Start by creating and activating a virtual environment.

```bash
python3 -m venv venv
source ./venv/bin/activate
```

To build the project, ensure you have your development dependencies installed.

```bash
pip install -e ".[dev]"
```

This command installs your project in an editable mode along with all its development dependencies, like `build` and `wheel`.

The package version is derived from Git tags at build time.

```bash
make
```

will create a source distribution at `./dist`.

This should only be used for development.

```bash
make all
```

The above will generate "built distributions" as well as the source distributions from `make`.

## Releasing a New Version

**Stop before tagging or deploying the GraphQL preview.** Complete the [candidate acceptance gates](docs/preview-acceptance.md) and obtain explicit release and distribution approval first. Passing CI or opening a draft PR does not authorize publication. Build from a clean checkout and verify the exact artifacts intended for distribution.

### Set the new version

Ensure all your changes are committed to Git. Create a new Git tag for the version you are releasing. The tag name should follow the semver format `vX.Y.Z`.

```bash
git tag vVID
```

### Deploy the distributions

Run the `deploy` make target to build the package and push it to the pip server. This process will automatically use the new version from your Git tag.

```bash
make deploy
```

### Push the tags

Finally, push the new tag to the remote repository. This makes the new version official in your project's history.

```bash
git push --tags
```

## Development

To get started with development, simply follow the "Building and Distributing" section. The `pip install -e ".[dev]"` command will set up your virtual environment so that any changes you make to the source code will be immediately reflected in your `venv`.

### Adding tests

Create `tests/test_feature.py`, run `python -m pytest tests/test_feature.py`, and commit it with the change. Python tests are discovered and packaged automatically. No edits to `.gitignore` or `MANIFEST.in` are needed for new test modules. CI compares the tests in the source distribution with `git ls-files tests` and runs them against both installation formats. Include any new non-Python fixtures in the source distribution too.

Keep workstation-only checks under `tests/local/`. Git, default pytest discovery and source distributions exclude that directory. Run a local test explicitly with `python -m pytest tests/local/test_example.py`. Git exclusions alone do not prevent packaging, so build release artifacts from a clean checkout.

### Running tests offline

The GraphQL tests use a loopback WebSocket server and mock the legacy ACNET
connection. They do not require a live GraphQL endpoint, ACNET access, or the
`settings` extra. Install the `test`, `graphql` and `login` extras to match CI and avoid skipping optional dependency tests.

From the checkout root, use an installed Python 3.9.21 or newer and a local
wheelhouse prepared in advance. Set `WHEELHOUSE` to its absolute path. It must
contain compatible wheels for the runtime and test dependencies, their
transitive dependencies, and the build requirements in `pyproject.toml`.
To reproduce an environment, reuse the same Python version and wheelhouse with
one compatible version of each dependency. The commands below do not query a
package index or download Python.

With **uv** (already installed):

```bash
uv venv --offline --no-python-downloads --python "$(command -v python3)" .venv
uv pip install --offline --no-index --find-links "$WHEELHOUSE" \
  --python .venv/bin/python -e '.[test,graphql,login]'
```

Or with **venv and pip**:

```bash
python3 -m venv .venv
.venv/bin/python -m pip --disable-pip-version-check install --no-index \
  --find-links "$WHEELHOUSE" -e '.[test,graphql,login]'
```

Run the suite the same way in either environment:

```bash
NO_PROXY=localhost,127.0.0.1,::1 no_proxy=localhost,127.0.0.1,::1 \
  .venv/bin/python -m pytest -q
```

Websockets 15 uses system or environment proxy settings by default. The
loopback bypass above keeps local test connections off any configured proxy;
it applies only to the test command and does not change proxy behavior for
live GraphQL connections.
