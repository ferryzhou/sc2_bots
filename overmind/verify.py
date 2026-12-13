"""Gate 1 verification runner for OvermindBot (pure-Python, < 5s)."""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
TEST_DIR = Path(__file__).resolve().parent / "tests"


def main() -> int:
    cmd = [sys.executable, "-m", "pytest", "-q", str(TEST_DIR)]
    return subprocess.call(cmd, cwd=str(REPO_ROOT))


if __name__ == "__main__":
    raise SystemExit(main())
