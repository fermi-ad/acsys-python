"""Demo two read-only DPM requests. Install with `pip install -e '.[graphql]'`."""

import asyncio
import os
import sys


ENTRIES = ((7, "M:OUTTMP@I"), (42, "G:BEAU@I"))
READ_TIMEOUT = 8


async def acquire(dpm, replies):
    pending = dict(ENTRIES)
    await dpm.add_entries(ENTRIES)
    await dpm.start()
    async for item in dpm:
        if item.tag in pending:
            replies[item.tag] = item
            del pending[item.tag]
            if not pending:
                break


async def read_devices(con):
    from acsys.dpm import DPMContext

    replies = {}
    missing = "Subscription ended without a reply"
    result = 0
    try:
        async with DPMContext(con) as dpm:
            try:
                await asyncio.wait_for(acquire(dpm, replies), READ_TIMEOUT)
            except asyncio.TimeoutError:
                missing = f"No reply within {READ_TIMEOUT} seconds"
                result = 124
    except Exception as exc:
        missing = "Read failed before a reply arrived"
        print(f"GraphQL read failed: {exc}", file=sys.stderr)
        result = result or 1

    print(f"{'Device':<13} {'Tag':>3}  {'Value':<16} {'UTC timestamp':<32} Status")
    for tag, device in ENTRIES:
        item = replies.get(tag)
        if item is not None and item.is_reading:
            value, stamp, status = repr(item.data), item.stamp.isoformat(), "OK"
        else:
            value, stamp = "—", "—"
            status = missing if item is None else f"ACNET status {item.status}"
            result = result or 1
        print(f"{device:<13} {tag:>3}  {value:<16} {stamp:<32} {status}")
    return result


def main():
    endpoint = os.environ.setdefault("ACSYS_GRAPHQL_URL", "wss://ad-api.fnal.gov/acsys/s")
    if not endpoint.strip():
        print("ACSYS_GRAPHQL_URL is blank; no request sent.", file=sys.stderr)
        return 2
    import acsys

    # run_client expects a current event loop, even on Python 3.14+.
    loop = asyncio.new_event_loop()
    asyncio.set_event_loop(loop)
    try:
        return acsys.run_client(read_devices)
    except KeyboardInterrupt:
        return 130
    finally:
        asyncio.set_event_loop(None)
        loop.close()


if __name__ == "__main__":
    sys.exit(main())
