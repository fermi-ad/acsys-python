# Migrate a legacy DPM reader to GraphQL

ACNET (`acnetd`) is the default. GraphQL in this checkout is opt-in, read-only,
and covers a subset of live DPM acquisition. The same Python calls do not imply
identical behavior or deployed service support.

| Public API or behavior | Legacy ACNET | GraphQL in this checkout |
| --- | --- | --- |
| `acsys.run_client(main, **kwargs)`, `acsys.dpm.DPMContext(con)` | The callback gets an ACNET `Connection`; entering the context opens a DPM list. | A nonempty `ACSYS_GRAPHQL_URL` selects GraphQL. Pass `con` to `DPMContext` without assuming it is a `Connection`. The subscription opens at `start()`. |
| `add_entry`, `add_entries`, `get_entry`, `remove_entry`, `clear_list` | Edits go to DPM. Registration can raise a status or return per-tag `(tag, Status)` failures from `add_entries`. Removing an unknown tag can raise `KeyError`. | Edits are local until the next `start()`. `add_entries` returns `[]` after local checks, not server validation; if a check fails, none of that batch is applied. Removing an unknown tag is a no-op. |
| `start()`, `stop()`, context exit | Starts or stops server-side acquisition; `stop()` keeps registrations. | `start()` requires entries and replaces an existing subscription. `stop()` keeps registrations; context exit also closes the stream. |
| Async iteration and `replies(tmo=...)` | Tagged reading and status replies; timeout is in seconds. The reply loop attempts to restore the list on DPM status failures other than an ACNET disconnect. | Use one consumer. A reply timeout does not stop the stream; subscription completion ends iteration. Terminal errors surface without automatic retry or fallback. |
| `ItemData` and `ItemStatus` | Tagged readings and device statuses; supports structured blocks, metadata, timed arrays, and nonfinite floats. | Retains caller tags for supported readings (`float`, `list[float]`, `str`, `list[str]`, `bytes`) and per-device statuses. `meta` is `{}` and `micros` is `None`. UTC timestamps can retain microseconds. Invalid numeric values, including JSON `null` for a number, fail rather than yielding a partial batch. Stream errors are not device statuses. |
| Structured blocks and source-qualified DRFs | Legacy DPM supports basic-status and alarm blocks and source-qualified requests, subject to server support. | Registration rejects recognized basic-status, analog-alarm, and digital-alarm blocks (implicit or explicit `ALL`) and any DRF containing `<`, including archival sources. Individual fields can pass the local check, but that does not guarantee server support. |
| `DPMContext(..., dpm_node=...)`, `start(model=...)` | Node and model selection are supported. | Non-`None` node/model arguments raise `NotImplementedError`. |
| `enable_settings`, `apply_settings` | Optional legacy ACNET settings require the `settings` extra (`gssapi`), valid Kerberos credentials, and separate device-setting authorization. Reads do not require the extra. | DPM writes are unsupported. Both methods raise `NotImplementedError`, even with the `settings` extra installed. |
| `Connection` methods, DPM discovery, scaling and sync APIs | ACNET APIs outside the shared DPM read flow. | Not provided by the GraphQL adapter. |

Sources: [`run_client`](../acsys/__init__.py), [legacy DPM and context dispatch](../acsys/dpm/__init__.py), [GraphQL adapter](../acsys/_graphql.py), and [offline GraphQL tests](../tests/test_graphql.py). See the [backend contract notes](backend-contract.md) for upstream sample filtering and unverified deployment behavior.

## Switch and verify

1. Check that your reader can work without any of the missing features above.
   Keep the legacy configuration so you can switch back. In a separate
   environment, install `.[graphql]` from the checkout root as shown in the
   [quickstart](../README.md#opt-in-graphql-quickstart). Run
   [`acsys --version` and `acsys doctor`](doctor.md) from that environment to
   check the installed version and local configuration. Neither command checks
   whether the endpoint is reachable or supports your requests.
2. In a script, keep the `run_client` → `DPMContext` → register → `start()` → read flow. In a notebook or another running event loop, use `await acsys.run_client_async(main, **kwargs)`. Python 3.14 no longer supports the old nested `run_client()` pattern here because the loop patch interferes with asyncio timeouts. See the [bounded snapshot example](applications/AGENTS.md).
   Use supported live DRFs and integer tags. Treat registration success as
   local only. Handle per-device statuses separately from timeouts,
   subscription errors, and completion; don't assume metadata or timed-array
   offsets are available.
3. Use the [offline tests](../README.md#running-tests-offline) to check the
   read flow without a live service. To opt in for your own client, set
   `ACSYS_GRAPHQL_URL` in that process to the full subscription WebSocket URL
   supplied by your deployment owner. The endpoint must negotiate
   `graphql-transport-ws` and expose `acceleratorData`.

## Roll back

Exit the GraphQL context, then unset `ACSYS_GRAPHQL_URL` (or set it to an empty
string) and rerun **your client** with its legacy configuration. If you kept a
separate legacy environment, use it again. There is no automatic fallback.

## Corrections to the legacy default

| Before | Now | Why |
| --- | --- | --- |
| `get_entry(tag)` discarded the lookup result. | Returns the registered DRF, or `None` if absent. | Callers can inspect registration. |
| An invalid DRF error displayed a literal `{drf}`. | The message includes the rejected value. | Identify the invalid batch entry. |
| `ItemData` instances shared default metadata. | Each omitted metadata argument gets its own dictionary. | A change to one reading cannot alter another. |
| Preferred status properties internally used deprecated names. | Snake-case checks avoid those warnings. | Deprecations should identify caller usage. |
| Reconnect could skip awaiting settings or deadlock on restart. Taking the lock separately for each step then let concurrent operations use a partially restored list. | Reopen, reauthorize, re-register and restart under one lock, without calling methods that would take it again. | Keep list changes and settings requests from interleaving with restoration. |

## Legacy settings on reconnect

Previously, legacy DPM tried to re-enable settings without the original role
and could leave `can_set` true if reopening or reauthorization failed. It now
clears that flag before reopening the list and, if settings were enabled,
reauthorizes with the role from the last successful `enable_settings` call.
Authorization is specific to the new list. Concurrent list changes and settings
requests wait for restoration to release the lock. Settings authorization is
published only after restoration completes, so a queued `apply_settings` call
is rejected if restoration raises or is cancelled. On interruption, in-flight
registration tasks are cancelled before the lock is released, without waiting
for replies. Cancellation does not establish whether DPM applied a request
already sent. A per-entry registration failure returned by DPM still does not
fail restoration: a tag can stop reporting even when the list restarts. Check
for missing tags with a deadline. After an interrupted reconnect, exit the
context instead of continuing to iterate on a partially restored list.
Reconnect does not replay writes; a lost settings reply does not tell you
whether the original write took effect.

## Optional login and experimental demos

The optional [`login` extra and local sign-in CLI](login.md) are separate from
transport selection. They do not send a bearer token with GraphQL reads or
replace Kerberos for legacy settings. The
[settings demo helper](../examples/_settings_demo.py) is source-only and is not
included in the wheel. It is separate from the GraphQL DPM adapter, which does
not support writes.

The experimental [live clock demo](../examples/live_clock.py) performs real
reads, not offline verification. It defaults to a GraphQL URL when the variable is unset and
refuses a blank value, so it does not exercise rollback. The experimental
[settings preview](../examples/settings_preview.py) reads live data to show a
hypothetical change; it does not write or demonstrate GraphQL DPM write support.
