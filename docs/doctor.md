# Check your ACSys installation

Run these commands from the Python environment where you installed ACSys:

```bash
acsys --version
acsys doctor
```

`acsys --version` prints the version from the installed package metadata,
including for editable installs. It prints `acsys unknown` if that metadata
is unavailable, for example when running directly from an uninstalled checkout.

`acsys doctor` reports:

- **Python and environment:** The interpreter's version and whether it is in a
  virtual environment (including `venv` and `uv venv`), a Conda environment,
  or a system or other environment. Use Python 3.9.21 or newer.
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
version. Doctor does not check endpoint reachability, server support, native
keyring availability, or Kerberos configuration. It exits with status `0`
when it prints the report, even if it recommends fixes.

Neither command reads sign-in configuration, opens a browser, makes network
requests, or accesses the keyring. They do not print endpoint URLs,
environment variable values, interpreter paths, or credentials.
