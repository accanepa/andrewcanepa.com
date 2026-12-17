"""Fetch, compile and test the Rust application. Requires Python 3.10+."""
import argparse
import subprocess
import sys

from tools import build, command


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--skip-tests", action="store_true",
                        help="Build only, without running the Rust tests.")
    args = parser.parse_args()
    if sys.version_info < (3, 10):
        print("Python 3.10 or newer is required.", file=sys.stderr)
        return 1
    try:
        command("--version")
        command("fetch", "--locked")
        print("Building the Rust application with locked dependencies...", flush=True)
        build()
        if not args.skip_tests:
            print("Running Rust application tests...", flush=True)
            command("test", "--release", "--locked")
    except (OSError, RuntimeError, subprocess.CalledProcessError) as error:
        print(f"Setup failed: {error}", file=sys.stderr)
        return 1
    print("Setup completed successfully. Start with: python run.py")
    return 0


if __name__ == "__main__":
    sys.exit(main())
