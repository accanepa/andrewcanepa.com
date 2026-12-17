"""Launch the FastAPI application using the repository's virtual environment."""

import argparse
import os
import subprocess
import sys
from pathlib import Path


def main() -> int:
    parser = argparse.ArgumentParser(description="Run the FastAPI CAPTCHA application.")
    parser.add_argument("--host", default="127.0.0.1", help="Server address")
    parser.add_argument("--port", type=int, default=8000, help="Server port")
    parser.add_argument("--no-reload", action="store_true", help="Disable automatic reloading")
    args = parser.parse_args()

    if not 1 <= args.port <= 65535:
        parser.error("The port must be between 1 and 65535.")

    # Resolve the application directory and repository root.
    project_dir = Path(__file__).resolve().parent
    repo_root = next(
        (directory for directory in (project_dir, *project_dir.parents)
         if (directory / ".git").exists()),
        project_dir.parent,
    )

    # Use the interpreter created by setup.py, regardless of shell activation.
    environment = repo_root / ".venv"
    if os.name == "nt":
        env_python = environment / "Scripts" / "python.exe"
    else:
        env_python = environment / "bin" / "python"

    if not env_python.is_file():
        print(f"Virtual environment not found: {environment}", file=sys.stderr)
        print("Run setup.py before starting the application.", file=sys.stderr)
        return 1

    if not (project_dir / "main.py").is_file():
        print(f"Application not found: {project_dir / 'main.py'}", file=sys.stderr)
        return 1

    # Confirm the required modules are installed in the selected interpreter.
    try:
        subprocess.run(
            [str(env_python), "-c", "import fastapi, uvicorn, PIL, python_multipart"],
            cwd=project_dir,
            check=True,
        )
    except (subprocess.CalledProcessError, OSError):
        print("Application dependencies are missing or unavailable.", file=sys.stderr)
        print("Run setup.py to install or repair the environment.", file=sys.stderr)
        return 1

    command = [
        str(env_python), "-m", "uvicorn", "main:app",
        "--host", args.host, "--port", str(args.port),
    ]
    if not args.no_reload:
        command.extend(["--reload", "--reload-dir", str(project_dir)])

    print(f"Python interpreter: {env_python}", flush=True)
    print(f"Starting FastAPI at http://{args.host}:{args.port}", flush=True)
    print("Press Ctrl+C to stop the server.", flush=True)

    try:
        return subprocess.run(command, cwd=project_dir).returncode
    except KeyboardInterrupt:
        print("\nServer stopped.")
        return 130
    except OSError as error:
        print(f"Unable to start the server: {error}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
