"""Locate the bundled smartctl or an installed system copy."""

import os
from pathlib import Path
import shutil
import subprocess
import sys

from .runtime_paths import get_tools_dir

SMARTCTL_NAME = "smartctl.exe" if os.name == "nt" else "smartctl"
SMARTCTL_LOCAL = get_tools_dir() / SMARTCTL_NAME
SMARTCTL_BUNDLED = Path(getattr(sys, "_MEIPASS", Path(__file__).resolve().parent.parent)) / "tools" / SMARTCTL_NAME
CREATE_NO_WINDOW = 0x08000000 if os.name == "nt" else 0


def ensure_smartctl() -> str | None:
    """Find a working executable without downloading or installing at runtime."""
    candidates = [SMARTCTL_BUNDLED, SMARTCTL_LOCAL]
    if system := shutil.which(SMARTCTL_NAME):
        candidates.append(Path(system))
    if os.name == "nt":
        candidates.extend(
            Path(root) / "smartmontools" / "bin" / SMARTCTL_NAME
            for key in ("ProgramFiles", "ProgramFiles(x86)") if (root := os.environ.get(key))
        )
    else:
        candidates.extend(
            Path(prefix) / SMARTCTL_NAME for prefix in (
                "/usr/sbin", "/usr/bin", "/sbin", "/opt/homebrew/bin", "/opt/homebrew/sbin",
                "/usr/local/bin", "/usr/local/sbin", "/opt/local/bin", "/opt/local/sbin",
            )
        )
    for path in dict.fromkeys(candidates):
        if path.is_file() and _is_executable(str(path)):
            return str(path)
    return None


def _is_executable(path: str) -> bool:
    try:
        process = subprocess.run([path, "--version"], capture_output=True, timeout=8,
                                 check=False, creationflags=CREATE_NO_WINDOW)
        return process.returncode == 0 and process.stdout.startswith(b"smartctl ")
    except (OSError, subprocess.TimeoutExpired):
        return False


def bundled_database(path: str | None) -> str | None:
    candidate = SMARTCTL_BUNDLED.with_name("drivedb.h")
    if path and Path(path) == SMARTCTL_BUNDLED and candidate.is_file():
        return str(candidate)
    return None
