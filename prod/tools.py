"""Shared, standard library only helpers for the Rust project scripts."""
from __future__ import annotations

import json
import os
import shutil
import subprocess
from pathlib import Path

PROJECT = Path(__file__).resolve().parent
CARGO_HOME = Path(os.environ.get("CARGO_HOME", Path.home() / ".cargo"))
ENV = os.environ.copy()
ENV["PATH"] = str(CARGO_HOME / "bin") + os.pathsep + ENV.get("PATH", "")


def cargo() -> str:
    executable = shutil.which("cargo", path=ENV["PATH"])
    if not executable:
        raise RuntimeError(
            "Cargo not found. Install the stable Rust toolchain from "
            "https://rustup.rs/ and rerun setup.py. On Windows, also install "
            "the Visual Studio C++ build tools if prompted."
        )
    return executable


def command(*args: str, capture: bool = False) -> subprocess.CompletedProcess:
    return subprocess.run(
        [cargo(), *args],
        cwd=PROJECT,
        env=ENV,
        check=True,
        text=True,
        capture_output=capture,
    )


def build() -> Path:
    """Compile the locked release binary and resolve Cargo's target location."""
    command("build", "--release", "--locked")
    metadata = json.loads(command(
        "metadata", "--no-deps", "--format-version", "1", "--locked", capture=True
    ).stdout)
    target = Path(metadata["target_directory"])
    package = "prod.exe" if os.name == "nt" else "prod"
    # If CARGO_BUILD_TARGET is set, Cargo places binaries in a target triple folder.
    if ENV.get("CARGO_BUILD_TARGET"):
        target /= ENV["CARGO_BUILD_TARGET"]
    executable = target / "release" / package
    # Cargo configurations defining build.target may also relocate the binary.
    if not executable.is_file():
        raise RuntimeError(
            f"Native release binary not found at {executable}. "
            "Use a native Rust toolchain and remove custom cross compilation settings."
        )
    return executable
