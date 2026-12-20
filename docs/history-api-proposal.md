# Proposal: bounded Python history reads

**Status:** Post-RC design only. No new public API in this RC; live DPM behavior,
backend selection, and rejection of source-qualified DRFs stay unchanged. The
[source-only history check](../examples/history_check.py) demonstrates a bounded
scalar subscription, not a supported library API or proof of archive coverage.
See [history semantics](history.md) and the [migration table](migration.md).

## Proposed contract

Give Python callers who need past readings a separate async, read-only operation
that returns one typed outcome per caller tag after completion. It does not
change `DPMContext.start()` or introduce a live stream.

- **Request:** A nonempty sequence of `(tag, drf)` entries with unique integer
  tags. The same DRF can occur under multiple tags. One absolute interval applies
  to the entire request. Require aware `datetime` bounds, normalize to UTC, and
  reject subsecond bounds rather than rounding them. Require `start < end`, with
  both bounds explicit and the end strictly in the past. Reject invalid inputs
  before connecting. The initial value type is finite numeric scalar; reject
  source suffixes and do not promise array, structured-data, or event/sampling
  parity. Enforce finite entry, span, per-request sample, message-size and
  elapsed-time limits; exact defaults are a release decision.
- **Archive only:** Interpret the interval as inclusive at both ends. A local
  clock check is only input validation: the current GraphQL resolver can start
  live acquisition if `endTime >= server now`. Require a verified server-side
  archive-only guarantee before shipping; a local lookback margin or client-side
  timestamp filter is not sufficient. Fail if archival capability is unavailable;
  never switch to live reads or retry by switching Python backends.
- **Results:** Return an input-ordered mapping keyed by caller tag, not GraphQL
  `refId`. Proposed outcomes are `Samples` (nonempty immutable sequence of
  `Sample(timestamp: datetime, value: float)`), `Empty`, and `DeviceStatus`
  (one or more decoded status codes for that tag). Timestamps are aware UTC;
  preserve supported subsecond precision and never substitute arrival time.
  Require timestamps to be in bounds and strictly increasing per tag; do not
  silently sort, deduplicate, or clip. A device status invalidates samples for
  that tag without discarding successful siblings. `Empty` means no samples or
  statuses arrived for the tag before clean completion, not that archive coverage
  was established.
- **Completion and failures:** Publish results only on clean completion. Global
  or unattributable statuses, unknown indices, malformed replies, protocol or
  transport errors, deadline expiry and limit violations fail the whole operation
  without returning partial results. Cancellation propagates and closes the
  subscription. No automatic reconnect or replay.

## Translation is a separate decision

Start with explicit Python bounds and typed outcomes, not a translation of DPM
sources. GraphQL sends epoch seconds; legacy `LOGGER` uses millisecond bounds
and may return timed arrays with microsecond sample timestamps. Neither matching
units nor an explicit interval establishes equivalent provenance, sampling, or
array timing. Do not translate `LOGGER`, `LOGGERSINGLE`, or `LOGGERDURATION`, or
support node selection or list source defaults in the first operation. Revisit
translation only after testing the native contract and the relevant legacy
semantics independently.

## Acceptance tests and open questions

1. **Offline Python tests:** Freeze the client clock; check UTC conversion,
   rejection before dialing, and exact outbound bounds. Use synthetic loopback
   replies for inclusive endpoints, precision, interleaved indices, duplicate
   DRFs with distinct tags, a successful sibling alongside a device status,
   and empty completion. Cover repeated/out-of-order or out-of-range times,
   unknown indices, global status, malformed/non-scalar replies, premature
   close, limits, timeout, and cancellation. Assert no partial return or retry.
2. **Offline resolver tests:** Freeze server time and stub EPICS and DPM. Check
   outbound units, DRFs and fallback conditions; prove zero live calls even
   with clock skew or `end == server now`. Distinguish no samples from backend
   failures and verify the completion and tag-attribution behavior. Keep live
   DPM compatibility and source-rejection tests passing.
3. **Before public release:** Resolve the server archive-only mechanism,
   per-tag status/completion guarantees, supported DRF subset and wire timestamp
   precision/decoding, safe limits, and backend provenance (including EPICS to
   DPM archive fallback). Deployed schema, permissions and archive coverage are
   unverified; any deployment check requires separate authorization. Finalize
   Python names and types only after these semantics are established.
