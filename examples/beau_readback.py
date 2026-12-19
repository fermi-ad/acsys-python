"""Read two BEAU properties via DPM. Install with `pip install -e '.[graphql]'`."""

import asyncio
import os
import sys


ENTRIES = ((1, "G:BEAU.READING@I"), (2, "G:BEAU.SETTING@I"))
READ_TIMEOUT = 8


async def acquire(dpm, pending):
    result = 0
    await dpm.add_entries(ENTRIES)
    await dpm.start()
    async for item in dpm:
        if item.tag not in pending:
            continue
        device = pending.pop(item.tag)
        if item.is_reading:
            print(f"{device}: {item.data!r}  UTC timestamp: {item.stamp.isoformat()}")
        else:
            print(f"{device}: ACNET status {item.status}", file=sys.stderr)
            result = 1
        if not pending:
            break
    return result


async def read_devices(con):
    from acsys.dpm import DPMContext

    pending = dict(ENTRIES)
    try:
        async with DPMContext(con) as dpm:
            result = await asyncio.wait_for(acquire(dpm, pending), READ_TIMEOUT)
        missing = "Subscription ended without a reply"
    except asyncio.TimeoutError:
        missing, result = f"No reply within {READ_TIMEOUT} seconds", 124
    except Exception as exc:
        print(f"DPM read failed: {exc}", file=sys.stderr)
        missing, result = "No reply before the read failed", 1

    for device in pending.values():
        print(f"{device}: {missing}", file=sys.stderr)
    return result or int(bool(pending))


def main():
    endpoint = os.environ.setdefault("ACSYS_GRAPHQL_URL", "wss://ad-api.fnal.gov/acsys/s")
    if not endpoint.strip():
        print("ACSYS_GRAPHQL_URL is blank; no request sent.", file=sys.stderr)
        return 2
    import acsys

    # run_client expects a current event loop, including on Python 3.14+.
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
