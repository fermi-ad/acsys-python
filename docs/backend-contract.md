# Live GraphQL DPM parity requests

For future ACL domain operations, see the [migration handoff and source checklist](acl-migration.md).

For `extapi-acsys` maintainers: expose enough information through the live
`acceleratorData` subscription for Python to reproduce the legacy DPM replies
below. Preserve existing behavior for clients that do not opt in to the new
contract. Settings, archival reads, and registration parity are out of scope.

## Source evidence (local only)

Rust filenames below are under `../../rust/extapi-acsys/src/graphql/`.

- **Metadata:** `types.rs` defines `DataReply` as `refId` (the index in the
  requested DRF list) plus timestamped results. `acsys.rs` (`reading_to_reply`)
  copies the gRPC request index but attaches no metadata. `devdb.rs`
  (`device_info`, `to_info_result`) exposes descriptions and reading/setting
  primary and common units, not the full legacy `DeviceInfo_reply` contract.
  [`README.md`](../README.md) documents that Python currently returns `{}` in
  `ItemData.meta` on GraphQL reads.
- **Structured readings:** `types.rs` declares `StructData`, but
  `DataType::try_from` only translates scalar, numeric array, raw, text, and
  text array values. `acsys.rs` unwraps that conversion in `reading_to_reply`;
  the schema member alone does not make structured reads work. The same
  function translates per-device ACNET statuses separately as `StatusReply`.
- **Nonfinite values:** `types.rs` uses `f64` and `Vec<f64>` for numeric
  readings. The README records a local `async-graphql` serializer check in
  which NaN, positive infinity, and negative infinity all became JSON `null`.
  Python rejects such numeric nulls rather than guessing the original value.
- **Timed samples:** `acsys.rs` maps each gRPC reading to one `DataInfo`
  timestamp and result; `types.rs` has no per-element offsets for numeric
  arrays. A batch of `DataInfo` values is not a timed array. The README
  documents that Python returns `ItemData.micros = None` and that the live
  stream can drop samples at or below its per-index watermark or after a
  fatal device status.

## Requested contract and acceptance criteria

Use fixture-backed live subscriptions with a stub gRPC DPM and, if needed, a
stub DevDB. Assert on the serialized GraphQL response and on the decoded Python
reply; no live device access is needed for these checks.

| Request | Pass criteria |
| --- | --- |
| **Metadata:** deliver legacy-equivalent `name`, `di`, `desc`, `units`, and `format_hint`, correlated by subscription request index and available before or with the first reading. Define missing metadata explicitly; do not substitute another request's values. | Request two properties of one device with different fixture units, plus a duplicate DRF under a different Python tag. Deliver the first replies out of index order. Each tag gets all five expected fields, including property-specific units. A missing metadata fixture is distinguishable from valid empty strings and does not borrow another index's metadata. |
| **Structured readings:** translate basic-status, analog-alarm, and digital-alarm blocks as typed readings, distinct from packed ACNET status replies. | For each block, the legacy and GraphQL fixture decoders agree on every field and value, and the GraphQL reading retains its request index and sample timestamp. A packed ACNET status still decodes as `ItemStatus`; an unsupported value produces a documented error rather than a panic. |
| **Nonfinite values:** provide a lossless wire encoding for finite values, NaN, `+∞`, and `−∞`, distinct from missing data. | Round-trip each special value as a scalar and in a mixed array with finite values. Assert NaN with `isnan`, both infinity signs, and unchanged array length, order, and finite values. No special value becomes JSON `null`, and genuine null is not decoded as a nonfinite number. |
| **Timed samples:** preserve each array as one reading with its base timestamp and one integer microsecond offset per value. Provide a live parity mode that does not silently discard readings based on timestamps or an earlier device status. | Send two arrays for one index with the same base timestamp and different values and nonuniform offsets (e.g. `[0, 7, 250]`). Python yields two readings in source order with the original grouping, timestamps, values, and matching `ItemData.micros`. In the same parity mode, an older device-stamped reading after a fatal status still arrives as a separate reading; the status is not treated as a sample timestamp. |

## Deployment unknowns

No deployed endpoint was queried. The running revision and schema, anonymous
`graphql-transport-ws` access, and live gRPC DPM/DevDB availability are
unverified. It is also unknown whether deployed upstream services supply all
five metadata fields, the three structured blocks, or original timed-array
grouping and offsets, and how a deployed subscription handles nonfinite values
and timestamp filtering. Confirm those capabilities before claiming parity;
if the source service drops information, GraphQL cannot reconstruct it.
