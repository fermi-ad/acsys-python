# ACSys Python 0.13.0rc1 — proposed preview

Compared with `v0.12.9`, this candidate adds an **opt-in GraphQL transport for read-only live DPM acquisition**. ACNET (`acnetd`) remains the default. These draft notes describe client behavior, not release approval or deployed service support.

## What's new

- Install the `graphql` extra in a separate environment and set `ACSYS_GRAPHQL_URL` to the full subscription WebSocket URL. Keep the `run_client` → `DPMContext` → register → `start()` → read flow. The adapter preserves caller tags on supported readings and per-device status replies. See the [quickstart](../README.md#opt-in-graphql-quickstart) and [migration guide](migration.md).
- Use `await acsys.run_client_async(main, **kwargs)` in notebooks and other running event loops. On Python 3.14 and later, `run_client()` is for synchronous scripts. The package minimum remains Python 3.9.21; see the [compatibility targets](python-support.md).
- [`acsys --version` and `acsys doctor`](doctor.md) report the installed version and local configuration without contacting either backend by default. The optional [`login` extra and sign-in CLI](login.md) are separate: they do not authenticate GraphQL reads or replace Kerberos for legacy settings.
- Legacy fixes make `get_entry(tag)` return the registered request or `None`, show the rejected value in invalid DRF errors, and give each reading its own default metadata dictionary. Legacy DPM reconnect restores acquisition without the previous lock conflict and reauthorizes settings with the last successful role. Reconnect does not replay writes.

## Known limits

- GraphQL registration is local, not server validation. Edits take effect at the next `start()`. Subscription failures surface without automatic retry or fallback to ACNET.
- GraphQL DPM does not support writes, archival reads, structured status and alarm blocks, node or model selection, or low-level ACNET APIs. Source-qualified DRFs containing `<` are rejected rather than returning live data in place of history.
- GraphQL readings have no legacy device metadata or timed-array offsets. Numeric `null` causes an error rather than recovering a non-finite value. Offline fixtures exercise scalar, waveform and text decoding; they do not establish live support for those types. See the [backend contract](backend-contract.md) and [candidate acceptance criteria](preview-acceptance.md) for what needs separate verification.

## Roll back

Exit the GraphQL context. Unset `ACSYS_GRAPHQL_URL` (or set it to an empty string), then rerun your application with its legacy ACNET configuration. If you kept a separate `v0.12.9` environment, you can switch back to it as well. See [rollback guidance](migration.md#roll-back).
