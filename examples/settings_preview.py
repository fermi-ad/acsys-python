"""Preview a hypothetical setting without writing to the device.

Install with `pip install -e '.[graphql]'`, then run:
    python examples/settings_preview.py --preview 12.5
"""

import argparse
import asyncio
import math
import os
import sys


DEVICE = "G:BEAU@I"
TAG = 42
READ_TIMEOUT = 8
PUBLIC_GRAPHQL_URL = "wss://ad-api.fnal.gov/acsys/s"


def finite_float(text):
    try:
        value = float(text)
    except ValueError:
        raise argparse.ArgumentTypeError("expected a finite float") from None
    if not math.isfinite(value):
        raise argparse.ArgumentTypeError("expected a finite float")
    return value


async def snapshot(dpm):
    await dpm.add_entry(TAG, DEVICE)
    await dpm.start()
    return await dpm.__anext__()


async def preview_setting(con, *, proposed):
    from acsys.dpm import DPMContext

    async with DPMContext(con) as dpm:
        item = await asyncio.wait_for(snapshot(dpm), READ_TIMEOUT)
        if not item.is_reading:
            print(f"No reading for {DEVICE}: ACNET status {item.status}", file=sys.stderr)
            return 1

        print(f"Actual reading: {DEVICE} = {item.data!r} at {item.stamp.isoformat()}")
        print(f"Simulated proposed value: {proposed!r} (display only)")
        can_set = dpm.can_set
        print(f"Settings guard: dpm.can_set = {can_set}")
        if not can_set:
            print("Settings are disabled on this DPM connection.")
        print("This preview does not establish authorization. No setting was sent.")
        return 0


def main():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--preview", required=True, type=finite_float,
                        help="simulated proposed value (finite float, never sent)")
    args = parser.parse_args()

    # Pin the public endpoint for this process so run_client cannot select ACNET.
    os.environ["ACSYS_GRAPHQL_URL"] = PUBLIC_GRAPHQL_URL
    import acsys

    # run_client expects a current event loop, even on Python 3.14+.
    loop = asyncio.new_event_loop()
    asyncio.set_event_loop(loop)
    try:
        return acsys.run_client(preview_setting, proposed=args.preview)
    except asyncio.TimeoutError:
        print(f"Timed out reading {DEVICE} after {READ_TIMEOUT} seconds.", file=sys.stderr)
        return 124
    except StopAsyncIteration:
        print(f"Subscription ended without a reply for {DEVICE}.", file=sys.stderr)
        return 1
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
