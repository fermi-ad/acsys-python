"""Read one DPM reply via GraphQL, without settings access or retries.

From the checkout, install with: python -m pip install -e '.[graphql]'
Then opt in with your full WebSocket subscription URL:
    ACSYS_GRAPHQL_URL=wss://ad-api.fnal.gov/acsys/s python examples/graphql_once.py

The read has 10 seconds; the process exits with code 124 if it reaches
20 seconds, even if cancellation or connection cleanup stalls.
"""

import asyncio
import os
import sys
from threading import Timer


DRF = "M:OUTTMP@I"
READ_TIMEOUT = 10
HARD_TIMEOUT = 20


async def first_reply(dpm):
    await dpm.add_entry(7, DRF)
    await dpm.start()
    return await dpm.__anext__()


async def read_once(con):
    from acsys.dpm import DPMContext

    async with DPMContext(con) as dpm:
        return await asyncio.wait_for(first_reply(dpm), READ_TIMEOUT)


def main():
    if not os.environ.get("ACSYS_GRAPHQL_URL", "").strip():
        print("Set ACSYS_GRAPHQL_URL to the full GraphQL WebSocket URL; no request sent.",
              file=sys.stderr)
        return 2

    # Normal exit uses DPMContext cleanup. The watchdog is the last resort
    # because asyncio cancellation can wait for the transport to close.
    watchdog = Timer(HARD_TIMEOUT, os._exit, args=(124,))
    watchdog.daemon = True
    watchdog.start()
    try:
        import acsys

        item = acsys.run_client(read_once)
        if item.is_reading:
            print(f"Data: {DRF} tag={item.tag} timestamp={item.stamp} value={item.data!r}")
            return 0
        print(f"Status: {DRF} tag={item.tag} status={item.status}", file=sys.stderr)
        return 1
    except asyncio.TimeoutError:
        print(f"Timed out reading {DRF} after {READ_TIMEOUT} seconds.", file=sys.stderr)
        return 124
    except StopAsyncIteration:
        print(f"Subscription ended without a reply for {DRF}.", file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        return 130
    except Exception as exc:
        print(f"GraphQL read failed: {exc}", file=sys.stderr)
        return 1
    finally:
        watchdog.cancel()


if __name__ == "__main__":
    sys.exit(main())
