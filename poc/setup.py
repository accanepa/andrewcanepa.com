"""Create the local Python environment and install project requirements."""

import os
import shlex
import subprocess
import sys
import venv
from pathlib import Path


def main() -> int:
    # Resolve paths relative to this script, regardless of the working directory.
    project_dir = Path(__file__).resolve().parent
    requirements = project_dir / "requirements.txt"

    # Locate the Git repository root, including Git worktrees. If the project
    # was downloaded without .git metadata, assume setup.py is inside poc/.
    repo_root = next(
        (directory for directory in (project_dir, *project_dir.parents)
         if (directory / ".git").exists()),
        project_dir.parent,
    )
    # Match the root interpreter selected by VS Code.
    environment = repo_root / ".venv"

    if sys.version_info < (3, 10):
        print("Error: Python 3.10 or newer is required.", file=sys.stderr)
        return 1

    if not requirements.is_file():
        print(f"Error: Requirements file not found: {requirements}", file=sys.stderr)
        return 1

    if os.name == "nt":
        env_python = environment / "Scripts" / "python.exe"
        # Quote the absolute interpreter path for PowerShell.
        escaped_python = str(env_python).replace("'", "''")
        launch_command = f"& '{escaped_python}' -m uvicorn main:app --reload"
    else:
        env_python = environment / "bin" / "python"
        launch_command = f"{shlex.quote(str(env_python))} -m uvicorn main:app --reload"

    try:
        # Never overwrite an existing file at the environment path.
        if environment.is_file():
            raise RuntimeError(
                f"{environment} is a file, not a virtual environment directory. "
                "Use a different environment name or move that file manually."
            )

        print(f"Virtual environment: {environment}", flush=True)
        print(f"Target Python interpreter: {env_python}", flush=True)
        # Create the virtual environment only if it does not already exist.
        if not env_python.is_file():
            if environment.exists():
                raise RuntimeError(
                    f"An incomplete environment exists at {environment}. "
                    "Inspect or remove it before running setup again."
                )
            print("Creating virtual environment...", flush=True)
            venv.EnvBuilder(with_pip=True).create(environment)
        else:
            print("Using existing virtual environment.", flush=True)

        # Confirm that an existing environment also meets the Python requirement.
        subprocess.run(
            [str(env_python), "-c",
             "import sys; sys.exit(0 if sys.version_info >= (3, 10) else 1)"],
            check=True,
            cwd=project_dir,
        )

        # Repair a virtual environment that was created without pip.
        pip_status = subprocess.run(
            [str(env_python), "-m", "pip", "--version"],
            cwd=project_dir,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        if pip_status.returncode != 0:
            print("Installing pip in the virtual environment...", flush=True)
            subprocess.run(
                [str(env_python), "-m", "ensurepip", "--upgrade"],
                check=True,
                cwd=project_dir,
            )

        # Install packages with the exact interpreter used to run the application.
        print("Installing project dependencies...", flush=True)
        subprocess.run(
            [str(env_python), "-m", "pip", "install", "-r", str(requirements)],
            check=True,
            cwd=project_dir,
        )

        # Check the installed packages for dependency conflicts.
        print("Checking installed dependencies...", flush=True)
        subprocess.run(
            [str(env_python), "-m", "pip", "check"],
            check=True,
            cwd=project_dir,
        )

        # Import the dependencies with the same interpreter. A successful pip
        # command alone is not enough if the application cannot import them.
        print("Verifying application imports...", flush=True)
        subprocess.run(
            [
                str(env_python), "-c",
                "import fastapi, uvicorn, PIL, python_multipart; "
                "print('FastAPI ' + fastapi.__version__ + ' imported successfully.')",
            ],
            check=True,
            cwd=project_dir,
        )

    except subprocess.CalledProcessError as error:
        print(f"Setup failed with exit code {error.returncode}.", file=sys.stderr)
        return 1
    except (OSError, RuntimeError) as error:
        print(f"Setup failed: {error}", file=sys.stderr)
        return 1

    print("\nSetup completed successfully.")
    print(f"To start the application, run from {project_dir}:")
    print(launch_command)
    return 0


if __name__ == "__main__":
    sys.exit(main())
