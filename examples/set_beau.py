"""Preview a G:BEAU.SETTING request; --apply requires interactive confirmation."""

import argparse
import asyncio
import math
import sys


TARGET = "G:BEAU.SETTING"


def finite_float(text):
    try:
        value = float(text)
    except ValueError:
        raise argparse.ArgumentTypeError("expected a finite float") from None
    if not math.isfinite(value):
        raise argparse.ArgumentTypeError("expected a finite float")
    return value


def main():
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("value", type=finite_float, help="explicit finite float")
    parser.add_argument("--apply", action="store_true", help="prompt before sending the setting")
    args = parser.parse_args()

    request = f"{TARGET} = {args.value!r}"
    if not args.apply:
        print(f"Dry run: {request} (not sent)")
        return 0

    if not (sys.stdin.isatty() and sys.stdout.isatty()):
        parser.error("--apply requires an interactive terminal")
    try:
        confirmed = input(f"To send the setting, type exactly '{request}': ") == request
    except EOFError:
        confirmed = False
    except KeyboardInterrupt:
        print("\nCancelled; no setting sent.", file=sys.stderr)
        return 130
    if not confirmed:
        print("Cancelled; no setting sent.", file=sys.stderr)
        return 1

    try:
        if __package__:
            from ._settings_demo import set_beau
        else:
            from _settings_demo import set_beau

        status = asyncio.run(set_beau(args.value))
    except KeyboardInterrupt:
        print(
            "\nInterrupted; no device status returned. "
            "The setting may already have taken effect. Verify the current setting before retrying.",
            file=sys.stderr,
        )
        return 130
    except Exception as exc:
        print(
            f"No device status returned ({type(exc).__name__}). "
            "The setting may already have taken effect. Verify the current setting before retrying.",
            file=sys.stderr,
        )
        return 1

    kind = "success" if status.is_success else "warning" if status.is_warning else "fatal"
    print(f"{TARGET}: device status only: {status} ({kind}, raw={status.value})")
    print(f"Setting value not verified. Verify it with a separate {TARGET}@I readback.")
    return 0 if status.is_success else 1


if __name__ == "__main__":
    sys.exit(main())
