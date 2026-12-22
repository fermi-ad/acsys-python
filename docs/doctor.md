# Check your ACSys installation

Run these commands from the Python environment where you installed ACSys:

```bash
acsys --version
acsys doctor
```

`acsys --version` prints the version from the installed package metadata,
including for editable installs. It prints `acsys unknown` if that metadata
is unavailable, for example when running directly from an uninstalled checkout.

## Default: offline checks

`acsys doctor` reports:

- **Installed version and interpreter:** The installed ACSys version, Python
  version and executable, and active Python prefix (`sys.prefix`). Use Python
  3.9.21 or newer. Doctor recognizes virtual environments and Conda but does
  not guess whether a virtual environment was created by `uv`.
- **Environment mismatches:** Inherited `VIRTUAL_ENV` and `CONDA_PREFIX` are
  hints, not proof of which environment is running. A nested `venv` can, for
  example, legitimately inherit a different Conda prefix. Doctor also reports
  the `python` executable it finds on `PATH`. Two launchers pointing at the
  same base Python can still belong to different environments. Doctor cannot
  infer shell aliases or functions; in a POSIX shell, check with
  `command -V python` and `command -V acsys`.
- **Transport:** ACNET is the default. A non-empty `ACSYS_GRAPHQL_URL` selects
  GraphQL for `acsys.run_client()`. Doctor does not print or validate its value.
- **Optional dependencies:** Doctor looks for the top-level modules used by the
  `graphql`, `login`, and `settings` extras without importing them. Missing
  extras are normal on a base install. Install only what you need, using the
  suggested command with the same interpreter. From a source checkout, use
  `python -m pip install -e '.[graphql]'` for GraphQL, or substitute the extra
  you need. If you did not intend to use GraphQL, unset `ACSYS_GRAPHQL_URL`
  to return to ACNET.

A dependency shown as found may still fail to import or have an incompatible
version. Try `python -m pip check` with the reported interpreter to check
installed dependency requirements; it does not test imports. Doctor does not
verify ACNET connectivity, Kerberos configuration, or device-setting
permissions. Use `klist` to inspect local Kerberos tickets.

The default report makes no network requests, reads no sign-in configuration
or keyring, and prints no credentials or GraphQL endpoint URL. It does print
local paths, which may include your username. It exits with status `0` even if
it recommends fixes.

## Optional: local sign-in status

```bash
acsys doctor --auth
```

This adds the same check as [`acsys auth status`](login.md#local-credentials):
read local sign-in configuration and check the OS keyring for a stored sign-in
and its local expiry. It may print the configured issuer and public client ID,
but never the token. It does not open a browser, contact the server, or validate
the sign-in with the server. Without a network option, it uses the status
command's exit code: `0` for unexpired, `1` for absent or expired, and `2` for a
configuration or operation error.

## Optional: GraphQL network tests

Set `ACSYS_GRAPHQL_URL` explicitly to the WebSocket URL supplied by your
service owner. There is no default endpoint or ACNET fallback for these tests.
Replace `DRF` below with a device request approved for your deployment:

```bash
acsys doctor --network
acsys doctor --read DRF
```

`--network` probes the configured GraphQL service without requesting a device
reading. `--read DRF` implies `--network` and requires an explicit device request;
there is no default device. Doctor sends the DRF unchanged and waits for only
one reply, even for a periodic request. It succeeds if the first reply is a
reading, then closes the subscription. It fails if the first reply is a device
status or the check times out before a reply arrives. Prefer an immediate
request (`@I`) for this check.

Use `wss://` for remote endpoints. Doctor uses the same default system proxy
resolution as the GraphQL client, including `no_proxy` exclusions. It always
bypasses proxies for `localhost` and loopback IPs, the only endpoints allowed
with cleartext `ws://`. The checks do not follow redirects or retry a failed
connection.

Neither network test uses the local ACSys sign-in token or verifies that token
with the server. A successful read does not establish support for other DRFs
or permission to change device settings. When either network option is used,
the probe determines the exit status, even if `--auth` was also requested.
