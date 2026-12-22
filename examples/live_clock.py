"""Live DPM demo: two snapshots and six one-second clock readings.

Install with `pip install -e '.[graphql]'`, then run `python examples/live_clock.py`.
"""

import asyncio
import os
import sys


CLOCK_TAG = 100
DEVICES = {7: "M:OUTTMP@I", 42: "G:BEAU@I", CLOCK_TAG: "G:SCTIME@p,15H"}
READ_TIMEOUT = 12


async def acquire(con):
    from acsys.dpm import DPMContext

    pending = dict.fromkeys(DEVICES, 1)
    pending[CLOCK_TAG] = 10
    print(f"{'UTC':<24}  {'Device':<15}  {'Tag':>3}  Value", flush=True)
    async with DPMContext(con) as dpm:
        await dpm.add_entries(DEVICES.items())
        await dpm.start()
        async for item in dpm:
            tag = item.tag
            if tag not in pending:
                continue
            device = DEVICES[tag]
            if item.is_status:
                raise RuntimeError(f"{device} (tag {tag}): ACNET status {item.status}")
            if not item.is_reading:
                continue

            stamp = item.stamp.isoformat(timespec="milliseconds").replace("+00:00", "Z")
            print(f"{stamp:<24}  {device:<15}  {tag:>3}  {item.data!r}", flush=True)
            pending[tag] -= 1
            if pending[tag] == 0:
                del pending[tag]
            if not pending:
                return 0

        missing = ", ".join(
            f"{DEVICES[tag]} ({count} left)" for tag, count in pending.items()
        )
        raise RuntimeError(f"Subscription ended early: {missing}")


async def read_devices(con):
    return await asyncio.wait_for(acquire(con), READ_TIMEOUT)


def main():
    endpoint = os.environ.setdefault(
        "ACSYS_GRAPHQL_URL", "wss://ad-api.fnal.gov/acsys/s"
    )
    if not endpoint.strip():
        print("ACSYS_GRAPHQL_URL is blank; no request sent.", file=sys.stderr)
        return 2

    # run_client expects a current event loop, even on Python 3.14+.
    loop = asyncio.new_event_loop()
    asyncio.set_event_loop(loop)
    try:
        import acsys

        return acsys.run_client(read_devices)
    except asyncio.TimeoutError:
        print(f"Acquisition timed out after {READ_TIMEOUT} seconds.", file=sys.stderr)
        return 124
    except KeyboardInterrupt:
        return 130
    except Exception as exc:
        print(f"GraphQL read failed: {exc}", file=sys.stderr)
        return 1
    finally:
        asyncio.set_event_loop(None)
        loop.close()


if __name__ == "__main__":
    sys.exit(main())
