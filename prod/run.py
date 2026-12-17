"""Build and launch the Rust web application, with optional development reload."""
from __future__ import annotations

import argparse
import signal
import subprocess
import sys
import time
from pathlib import Path

from tools import ENV, PROJECT, build


def snapshot() -> dict[Path, tuple[int, int]]:
    """Watch source, HTML, bundled fonts and Cargo configuration."""
    paths = [PROJECT / "Cargo.toml", PROJECT / "Cargo.lock"]
    for directory in ("src", "pages", "fonts", ".cargo"):
        paths.extend((PROJECT / directory).rglob("*"))
    result = {}
    for path in paths:
        try:
            if path.is_file():
                stat = path.stat()
                result[path] = (stat.st_mtime_ns, stat.st_size)
        except FileNotFoundError:
            pass
    return result


def stop(process: subprocess.Popen | None) -> None:
    if process is None or process.poll() is not None:
        return
    process.terminate()
    try:
        process.wait(timeout=5)
    except subprocess.TimeoutExpired:
        process.kill()
        process.wait()


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--host", default="127.0.0.1", help="Server address")
    parser.add_argument("--port", type=int, default=8000, help="Server port")
    parser.add_argument("--difficulty", choices=("motion", "balanced", "advanced"),
                        default=ENV.get("CAPTCHA_DIFFICULTY", "motion"))
    parser.add_argument("--no-reload", action="store_true",
                        help="Disable automatic rebuild and restart on source changes.")
    args = parser.parse_args()
    if sys.version_info < (3, 10):
        parser.error("Python 3.10 or newer is required.")
    if not 1 <= args.port <= 65535:
        parser.error("The port must be between 1 and 65535.")
    if args.difficulty not in ("motion", "balanced", "advanced"):
        parser.error("CAPTCHA_DIFFICULTY must be motion, balanced or advanced.")

    process = None
    try:
        previous = snapshot()
        executable = build()
        command = [str(executable), "--host", args.host, "--port", str(args.port),
                   "--difficulty", args.difficulty]
        print(f"Starting Rust on http://{args.host}:{args.port}", flush=True)
        print("Press Ctrl+C to stop the server.", flush=True)
        process = subprocess.Popen(command, cwd=PROJECT, env=ENV)
        if args.no_reload:
            return process.wait()
        while True:
            time.sleep(0.5)
            current = snapshot()
            if current != previous:
                previous = current
                stop(process)
                process = None
                print("Project files changed; rebuilding...", flush=True)
                try:
                    command[0] = str(build())
                    process = subprocess.Popen(command, cwd=PROJECT, env=ENV)
                except (OSError, RuntimeError, subprocess.CalledProcessError) as error:
                    print(f"Rebuild failed: {error}. Edit a file to retry.", file=sys.stderr)
            elif process is not None and process.poll() is not None:
                return process.returncode or 0
    except KeyboardInterrupt:
        print("\nServer stopped.")
        return 130
    except (OSError, RuntimeError, subprocess.CalledProcessError) as error:
        print(f"Unable to start the server: {error}", file=sys.stderr)
        return 1
    finally:
        stop(process)


def terminate(_signum, _frame):
    raise KeyboardInterrupt


if __name__ == "__main__":
    signal.signal(signal.SIGTERM, terminate)
    sys.exit(main())
