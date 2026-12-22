# Historical reads: DPM sources versus GraphQL time bounds

**Current Python behavior:** The opt-in GraphQL DPM adapter is live-only. It
sends `acceleratorData(drfs: $drfs)` without time bounds. Registration rejects
any DRF containing `<` before changing the list or opening a connection. The
Rust live resolver strips everything from the first `<`, so passing such a DRF
through could silently return live data instead of history. A source string
passed positionally to Python's `dpm.start(...)` is a `model` argument, not a
source argument. GraphQL rejects it; the current legacy Python method sends it
as `StartList_request.model`. The wiki's `.start(source)` syntax should not be
assumed to work in this Python checkout.

## Semantics and gaps

The [Data sources wiki](https://github.com/fermi-ad/acsys-python/wiki/Data-sources)
describes a DPM extension to DRF, not part of the DRF specification. Append
`<-SOURCE` to a request, for example
`G:AMANDA@P,30000,TRUE<-LOGGERDURATION:3600000:MCR`. Where supported,
`dpm.start('LOGGERDURATION:3600000:MCR')` sets a list default that a per-request
suffix overrides. The logger node is optional in all three forms.

| DPM source | Wiki semantics | Rust GraphQL subscription comparison |
| --- | --- | --- |
| `LOGGER:T1:T2:NODE` | Array data at a given rate between two UTC epoch times in milliseconds; returned sample timestamps in microseconds. | Explicit bounds are the closest comparison, but GraphQL takes epoch **seconds** and applies one interval to the whole subscription. Its ACNET fallback constructs a node-less `LOGGER` request; source selection and reply parity are not implied. |
| `LOGGERSINGLE:T1:WINDOW:NODE` | One point within a window around `T1`; `T1` is UTC epoch milliseconds and the window is in milliseconds. | A time range is not a single-point selection policy. The wiki does not specify tie-breaking or no-match behavior. No equivalent is established. |
| `LOGGERDURATION:DURATION:NODE` | Array data at a given rate from `now - DURATION` to `now`; duration in milliseconds, returned sample timestamps in microseconds. | No duration argument or list source default. Client-computed bounds do not establish equivalent `now`, node, or sampling behavior. Omitting `endTime` can include live data. |

In the sibling `extapi-acsys` checkout, see `src/graphql/acsys.rs`:

- The `accelerator_data` **subscription** uses `startTime` at or before server
  `now` to enable archives and clamps the archive end to `now`. It starts live
  acquisition if `endTime` is omitted or at/after `now`. For an archive-only
  request, both bounds must be explicit and the end strictly in the past
  relative to the server. This describes the resolver branches, not a guarantee
  that the deployed service supports the same behavior.
- For each DRF, `epics_archived_data` tries EPICS archive retrieval first using
  RFC 3339 UTC bounds. An error opening that path falls back to `archived_data`,
  which multiplies the seconds by 1,000 and casts to integer milliseconds for
  DPM `LOGGER`. Empty or malformed EPICS data after the stream opens is not the
  same as an opening error. The fallback strips the source suffix; for a DRF
  containing `[` it uses `device_name`, which strips event/source text but does
  not itself remove the bracketed subscript. Do not assume array range or event
  parity.
- Archive streams are associated with original request indices. A GraphQL
  batch contains individually timestamped results; it is not a legacy timed
  array with per-element `ItemData.micros`. Stream termination and timestamp
  filtering can also differ. The wiki warns that a DPM reconnect can replay
  archive data; GraphQL's archive/live merge is not a reconnect or replay
  contract.

## Opt-in, read-only history check

From the source checkout, install the GraphQL extra and pass the full
WebSocket subscription URL for an endpoint you are authorized to use:

```sh
python -m pip install -e '.[graphql]'
python examples/history_check.py --endpoint 'wss://YOUR-APPROVED-HOST/acsys/s'
```

The source-only example sends one `acceleratorData` subscription for
`M:OUTTMP@p,30000`. It computes one fixed two-minute window ending five
minutes before the local clock, rounded down to whole UTC epoch seconds,
and sends both `startTime` and `endTime` as GraphQL variables. The time margin
assumes the endpoint's clock is reasonably synchronized. The example requires
`--endpoint` and does not use a default endpoint, redirects, retries, or a
live fallback. For remote `wss://` endpoints, the check uses the GraphQL
client's default system proxy resolution, including `no_proxy` exclusions.
It always bypasses proxies for `localhost` and loopback IPs, the only endpoints
allowed with cleartext `ws://`.

Only finite scalar samples with strictly increasing timestamps inside the
inclusive interval are accepted, up to 16 samples. A GraphQL `complete`
message is required to report success: an empty completion is reported
separately from a completion with readings (both exit 0). A status reply,
out-of-range or repeated timestamp, exceeded sample limit, GraphQL error, or
premature transport close is a failure (exit 1); a timeout exits 124 (10-second
operation deadline, 15-second process backstop). No partial readings are
printed on failure.

Run the offline contract tests with `timeout -k 5s 120s python -m pytest tests/test_history.py`
(with the `test` and `graphql` extras). They use a synthetic loopback
WebSocket server and mock proxy resolution and dialing, not a deployed API.
They verify the example's client-side contract, not actual archive
availability, server-side routing or sampling, legacy source parity, or
historical support in the Python DPM adapter.

## Verification plan for broader archive support

The tests in `tests/test_graphql.py` check **rejection**, not retrieval: source
suffixes fail atomically at registration; positional start sources fail with
an otherwise valid list. Neither case can open the GraphQL or legacy
connection or yield readings.

Before implementing or claiming broader archival support:

1. **Define the contract.** Start with a separately named, bounded archive-only
   operation rather than translating legacy strings. Agree on units, rounding,
   inclusive/exclusive endpoints, time validation, source selection, supported
   DRFs, and error/completion behavior. Leave list defaults, node targeting,
   single-point and relative-window semantics unsupported until verified.
2. **Exercise the real resolver against local fixtures.** Freeze server time
   and stub EPICS HTTP and DPM gRPC. Verify explicit past bounds, exact outbound
   units and DRFs, and zero live acquisition calls. Test the `endTime == now`
   boundary, future/missing/reversed bounds, fractional milliseconds, array
   ranges/events, EPICS success/empty/malformed responses, and fallback on an
   opening error. Distinguish empty results from failures; neither should
   trigger live acquisition.
3. **Verify the Python result end to end.** Use loopback WebSockets and known,
   synthetic archive samples before, at, within and after the bounds. Check
   values, UTC precision, tag correlation for duplicate DRFs and interleaved
   indices, array shape and per-element timestamps where promised, statuses,
   completion, cancellation, and behavior on repeated timestamps or partial
   failure. Compare with legacy fixtures before claiming parity; never invent
   missing timing or grouping.
4. **Gate any later deployment check on separate authorization.** First verify
   the deployed schema and read permissions with the service owner. Then, only
   if authorized, use an approved non-production fixture/device with known
   historical values, a fixed past interval, and evidence that no live path
   was invoked. No deployed endpoint or real credentials are needed for the
   offline checks in this repository.
