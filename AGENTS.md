# Change the ACSys Python library

Use this guide when modifying this repository. For an application that imports `acsys`, use [the application guide](docs/applications/AGENTS.md) instead.

1. Identify the behavior the caller observes. Check [the compatibility table](docs/migration.md) before changing a public method. Record the old behavior, the new behavior and the reason when they differ.
2. Reproduce the case offline with a mock or loopback server in `tests/test_feature.py`. New Python test modules need no allowlist changes. Keep workstation-only checks in `tests/local/`, outside Git, default pytest discovery and source distributions. See [test conventions](README.md#adding-tests).
3. Edit the owning module. Keep application examples in `examples/`, not the installed `acsys/` package. Preserve unrelated work. Do not put internal repository links, credentials or individual workstation configuration in public fixtures or docs.
4. Run the focused tests, then the full offline suite with a deadline. From the checkout on Linux:

   ```bash
   python -m pip install -e '.[test,graphql,login]'
   timeout -k 5s 120s python -m pytest -vv -o faulthandler_timeout=30 tests
   git diff --check
   ```

5. Check the patch includes the new tests. If tests import an example, include that fixture in the isolated wheel job in `.github/workflows/python-package.yml`. Check that the installed wheel passes outside the checkout. Report interpreter, pass/fail/skip counts and any unverified checks separately.

## Preserve these decisions

- Keep ACNET as the default during the preview. `ACSYS_GRAPHQL_URL` opts into GraphQL. Never fall back after a failed GraphQL connection. Test routing in `tests/test_graphql.py`.
- Preserve caller tags, not server array indices. A timestamp or source mismatch can change the meaning of a reading. Reject unsupported archive sources rather than returning live data. See [history semantics](docs/history.md) and `tests/test_history.py`.
- Use `run_client_async` for an existing event loop. Python 3.14 cannot use the older nested loop patch reliably. Exercise both script and running-loop paths in `tests/test_graphql.py`.
- Keep `acsys doctor` offline and independent of credentials by default. Verify opt-in checks with `tests/test_login.py` and `tests/test_probe.py`. Local sign-in, connectivity and authorization are separate claims.
- Keep device-specific write demonstrations outside the wheel. Never run live writes, login or diagnostics as part of automated verification. Use mocks in `tests/test_settings.py`; an interrupted response is not proof a write failed.

When changing a decision, update its reason here, the corresponding test and the user-facing guide together. If behavior depends on an upstream service, distinguish observed results from assumptions in [the backend contract](docs/backend-contract.md).
