from __future__ import annotations

import argparse
import os
import shutil
import subprocess
import sys
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
PACKAGES_DIR = ROOT / "packages"
DIST_DIR = ROOT / "dist"
_ZIP_MINIMUM_EPOCH = 315532800  # 1980-01-01 UTC


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Build every automas-hsr distribution.")
    parser.add_argument(
        "--dist-dir",
        type=Path,
        default=DIST_DIR,
        help="Artifact root directory (default: repository dist directory).",
    )
    return parser.parse_args()


def build_environment() -> dict[str, str]:
    """Return a deterministic PEP 517 build environment.

    CI/release callers may provide ``SOURCE_DATE_EPOCH`` explicitly.  Local
    builds otherwise use the checked-out commit timestamp; an exported source
    tree without Git falls back to the ZIP format's earliest portable epoch.
    """

    environment = os.environ.copy()
    raw_epoch = environment.get("SOURCE_DATE_EPOCH", "").strip()
    if not raw_epoch:
        try:
            completed = subprocess.run(
                ["git", "show", "-s", "--format=%ct", "HEAD"],
                cwd=ROOT,
                check=True,
                capture_output=True,
                text=True,
            )
            raw_epoch = completed.stdout.strip()
        except (OSError, subprocess.CalledProcessError):
            raw_epoch = str(_ZIP_MINIMUM_EPOCH)
    try:
        epoch = int(raw_epoch)
    except ValueError as exc:
        raise ValueError("SOURCE_DATE_EPOCH must be an integer") from exc
    if epoch < _ZIP_MINIMUM_EPOCH:
        epoch = _ZIP_MINIMUM_EPOCH
    environment["SOURCE_DATE_EPOCH"] = str(epoch)
    environment.setdefault("PYTHONHASHSEED", "0")
    return environment


def main() -> None:
    args = parse_args()
    dist_dir = args.dist_dir.resolve()
    environment = build_environment()
    packages = sorted(
        path for path in PACKAGES_DIR.iterdir() if (path / "pyproject.toml").is_file()
    )
    for package in packages:
        output_dir = dist_dir / package.name
        if output_dir.exists():
            shutil.rmtree(output_dir)
        output_dir.mkdir(parents=True, exist_ok=True)
        subprocess.run(
            [sys.executable, "-m", "build", str(package), "--outdir", str(output_dir)],
            check=True,
            env=environment,
        )


if __name__ == "__main__":
    main()
