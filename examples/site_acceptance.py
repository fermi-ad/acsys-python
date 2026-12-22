"""Manually check a read-only GraphQL batch using an installed ACSys wheel.

Install the wheel with its graphql extra in a clean environment, then copy
this source-only script outside the checkout and run it there. Supply your
own endpoint and device requests explicitly. Tags start at 1 in option order;
count is 1 for scalar and text readings and the sample count for waveforms.
No readings, request names, endpoint details, or server errors are printed.
Exit codes: 0 success, 1 failed batch, 2 refused or invalid input, 124 timeout.
"""

import argparse
import asyncio
import logging
import os
import re
import sys
from math import isfinite
from threading import Timer
from time import time
from urllib.parse import urlsplit


READ_TIMEOUT = 10
HARD_TIMEOUT = 20
MAX_ENTRIES = 8
_AUTHORITY = re.compile(r"(?:[a-zA-Z0-9._-]+|\[[a-fA-F0-9:.]+\])(?::[0-9]+)?")


class BatchError(Exception):
    """A local validation failure with fixed text safe to report."""


class SafeParser(argparse.ArgumentParser):
    def error(self, message):
        # argparse's errors can contain raw command-line inputs.
        self.reject("Invalid arguments. Use --help for the required options.")

    def reject(self, reason):
        # Call only with static, locally defined reasons.
        super().error(reason)


class AddRequest(argparse.Action):
    def __call__(self, parser, namespace, name, option_string=None):
        if not name.strip() or not name.isprintable():
            parser.reject("Device requests must be nonblank, printable names.")
        if len(namespace.requests) >= MAX_ENTRIES:
            parser.reject(f"Specify no more than {MAX_ENTRIES} device requests.")
        namespace.requests.append((option_string[2:], name))


def valid_endpoint(endpoint):
    if any(not "!" <= char <= "~" or char in "?#\\" for char in endpoint):
        return False
    try:
        url = urlsplit(endpoint)
        return (url.scheme == "wss" and _AUTHORITY.fullmatch(url.netloc) is not None
                and url.port != 0)
    except ValueError:
        return False


def parse_args(argv):
    parser = SafeParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--site-read", action="store_true", required=True,
                        help="Explicitly opt in to the site read")
    parser.add_argument("--endpoint", required=True,
                        help="Full wss subscription URL (no userinfo, query or fragment)")
    for kind in ("scalar", "text", "waveform"):
        parser.add_argument(f"--{kind}", dest="requests", action=AddRequest,
                            metavar="NAME", help=f"Expect a {kind} reading; repeat as needed")
    parser.set_defaults(requests=[])
    parser.add_argument("--max-age", type=float, metavar="SECONDS",
                        help="Fail if a timestamp is older than this nonnegative age")
    args = parser.parse_args(argv)
    if not args.requests:
        parser.reject("Specify at least one device request.")
    if not valid_endpoint(args.endpoint):
        parser.reject("Use a wss URL without userinfo, query, or fragment.")
    if args.max_age is not None and (not isfinite(args.max_age) or args.max_age < 0):
        parser.reject("Specify a finite nonnegative age.")
    return args


def reading_count(kind, value):
    if kind == "scalar" and type(value) is float and isfinite(value):
        return 1
    if kind == "text" and isinstance(value, str):
        return 1
    if (kind == "waveform" and isinstance(value, list) and value
            and all(type(sample) is float and isfinite(sample) for sample in value)):
        return len(value)
    return 0


async def read_batch(con, requests, max_age):
    from acsys.dpm import DPMContext

    expected = {tag: kind for tag, (kind, _) in enumerate(requests, 1)}
    summaries = {}
    async with DPMContext(con) as dpm:
        await dpm.add_entries((tag, name) for tag, (_, name) in enumerate(requests, 1))
        await dpm.start()
        async for item in dpm:
            tag = item.tag
            if type(tag) is not int or tag not in expected:
                raise BatchError("unexpected tag")
            if tag in summaries:
                continue  # Only the first reply for each requested tag counts.
            if not item.is_reading:
                raise BatchError(f"tag={tag} status reply")
            kind = expected[tag]
            count = reading_count(kind, item.data)
            if not count:
                raise BatchError(f"tag={tag} type mismatch")
            if max_age is not None and time() - item.stamp.timestamp() > max_age:
                raise BatchError(f"tag={tag} stale reading")
            summaries[tag] = (kind, count, item.stamp.isoformat())
            if len(summaries) == len(expected):
                break
        else:
            raise BatchError("subscription ended before every tag replied")
    return summaries


async def run_batch(requests, max_age):
    # Start the script's asyncio runner before importing ACSys, which patches
    # asyncio.run on older Python versions. Keep the deadline through shutdown.
    import acsys

    return await asyncio.wait_for(
        acsys.run_client_async(read_batch, requests=requests, max_age=max_age), READ_TIMEOUT
    )


def main(argv=None):
    if "CI" in os.environ or "GITHUB_ACTIONS" in os.environ:
        print("Site reads are not allowed in CI or GitHub Actions.", file=sys.stderr)
        return 2
    args = parse_args(argv)

    # Bound normal cancellation and context cleanup, with a separate hard
    # process deadline if cleanup or the DNS resolver doesn't finish.
    watchdog = Timer(HARD_TIMEOUT, os._exit, args=(124,))
    watchdog.daemon = True
    previous_endpoint = os.environ.get("ACSYS_GRAPHQL_URL")
    previous_log_level = logging.root.manager.disable
    watchdog.start()
    try:
        # The public client selects GraphQL through this environment variable.
        os.environ["ACSYS_GRAPHQL_URL"] = args.endpoint
        logging.disable(sys.maxsize)  # Transport debug logs can contain wire data.
        summaries = asyncio.run(run_batch(args.requests, args.max_age), debug=False)
    except asyncio.TimeoutError:
        print("Site read timed out.", file=sys.stderr)
        return 124
    except KeyboardInterrupt:
        return 130
    except BatchError as exc:
        print(f"Site read failed: {exc}.", file=sys.stderr)
        return 1
    except Exception:
        print("Site read failed before completion.", file=sys.stderr)
        return 1
    finally:
        watchdog.cancel()
        if previous_endpoint is None:
            os.environ.pop("ACSYS_GRAPHQL_URL", None)
        else:
            os.environ["ACSYS_GRAPHQL_URL"] = previous_endpoint
        logging.disable(previous_log_level)

    for tag, (kind, count, stamp) in sorted(summaries.items()):
        print(f"tag={tag} type={kind} count={count} timestamp={stamp}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
