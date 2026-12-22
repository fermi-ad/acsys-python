# Offline EPICS request fixtures

[`tests/test_epics.py`](../tests/test_epics.py) uses four request strings as synthetic fixtures: `TEST:SINE` and `TEST:COUNTER` for scalar replies, `TEST:WAVE:F64` for a numeric array, and `TEST:STRING:UNICODE` for Unicode text. An in-memory WebSocket mock checks that the adapter sends the strings unchanged in `drfs`. It returns canned replies out of order so the test can verify that each `refId` selects the original request position and the adapter returns the caller's tag, including a negative tag. The test also checks that iteration ends on completion and that the WebSocket is closed.

The test opens no sockets and does not start or contact an IOC. Neither the request strings nor the canned replies establish that a deployed backend resolves those names or returns those result types.

With the `test` and `graphql` extras installed, run `python -m pytest -q tests/test_epics.py`.

## Data needed for a future approved live test

- An approved read-only GraphQL test endpoint, with its access requirements and a way for authorized testers to obtain any credentials separately.
- Approved test PVs and the exact request strings that the endpoint expects, including any required syntax beyond the PV name.
- Expected result types and representative values or ranges, including array shape or text encoding where relevant, plus timestamp units and semantics. If a status case is in scope, specify the expected status separately from a reading.
- An expected update cadence and a finite read limit and timeout, so the test can distinguish a quiet stream from a failure and exit without waiting indefinitely.
