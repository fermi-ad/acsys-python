# Build a Python application with ACSys

Use these instructions in an application that imports `acsys`. Copy the relevant sections into your own project's `AGENTS.md`. Preserve the application's existing environment manager, endpoint policy and test conventions.

## Check the environment

1. Run `acsys --version` and `acsys doctor` in the application environment. Compare the reported executable with `python -c 'import sys; print(sys.executable)'`. Resolve any mismatch before installing dependencies. Older clients may not provide the CLI.
2. Confirm the intended transport. The preview defaults to ACNET. For GraphQL reads, install the `graphql` extra of a release that includes it and set `ACSYS_GRAPHQL_URL` to the deployment owner's subscription URL. Do not change transport silently.
3. Run local tests without contacting the control system. Only when explicitly requested, use `acsys doctor --network` to check the GraphQL handshake or `acsys doctor --read 'APPROVED_DRF'` with an approved request substituted. A handshake does not verify device access. `acsys doctor --auth` checks local sign-in, not authorization.

## Implement the read

Batch requests into one `DPMContext`. Use a distinct integer tag for each request. Match replies by tag, not arrival order. For a snapshot, pass immediate requests and stop after the first reply per tag. Bound the entire operation, not just the interval between replies.

```python
import asyncio
import acsys
from acsys.dpm import DPMContext


async def snapshot(con, *, requests):
    async def collect():
        pending = dict(requests)
        results = {}
        if not pending:
            return results
        async with DPMContext(con) as dpm:
            errors = await dpm.add_entries(list(pending.items()))
            if errors:
                raise RuntimeError(f"Registration failed: {errors}")
            await dpm.start()
            async for item in dpm:
                if item.tag not in pending:
                    continue
                if not item.is_reading:
                    raise RuntimeError(f"Tag {item.tag}: {item.status}")
                results[item.tag] = item
                del pending[item.tag]
                if not pending:
                    return results
            raise RuntimeError(f"Missing tags: {list(pending)}")

    return await asyncio.wait_for(collect(), timeout=10)
```

- In a script, call `acsys.run_client(snapshot, requests=by_tag)` where `by_tag` maps integer tags to approved DRF strings.
- In a notebook or coroutine, use `await acsys.run_client_async(snapshot, requests=by_tag)`. Do not nest `asyncio.run()` or patch the event loop.
- For continuous data, keep one subscription open. Bound queues and define cancellation. Do not poll in a loop or reconnect without a retry budget. Report gaps rather than promising replay.
- Keep timestamps and status information. Never substitute zero for missing data or invent units. A setting property and a measured reading are different quantities.
- Do not remove a source suffix to make a history request work. The preview's live adapter rejects historical sources. Treat unsupported operations as explicit errors.

## Verify before handing off

Test out-of-order replies, per-tag errors, missing replies, timeout and cleanup with synthetic data. Keep credentials out of prompts, output and fixtures. Do not run device writes or change login state as a test. Report which checks were offline and which, if any, used an approved live endpoint.
