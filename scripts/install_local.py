"""Install the local package with build temporaries inside the workspace."""

import os
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def main() -> int:
    # Windows sandbox TEMP can contain braces that setuptools treats as variables.
    temporary = ROOT / ".artifacts" / "build-tmp"
    temporary.mkdir(parents=True, exist_ok=True)
    environment = os.environ | {"TEMP": str(temporary), "TMP": str(temporary)}
    return subprocess.run(
        [
            sys.executable,
            "-m",
            "pip",
            "--isolated",
            "install",
            "--no-index",
            "--no-build-isolation",
            "--no-deps",
            "--no-cache-dir",
            "-e",
            ".",
        ],
        cwd=ROOT,
        env=environment,
        check=False,
    ).returncode


if __name__ == "__main__":
    raise SystemExit(main())
