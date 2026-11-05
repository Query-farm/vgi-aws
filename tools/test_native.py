# /// script
# requires-python = ">=3.13"
# dependencies = ["haybarn==2.0.0rc11", "pytest==9.2.0"]
# ///
"""Run the VGI v3 native client separately from the worker's filter engine.

    uv run --locked tools/test_native.py --install-extension

The SDK requires Haybarn 1.5 inside the worker for filter evaluation. Its v3 native
client is published for Haybarn 2.0, so this script has its own locked environment.
"""

import argparse
import os
from pathlib import Path

import haybarn
import pytest

ROOT = Path(__file__).resolve().parents[1]


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--install-extension", action="store_true", help="refresh the signed v3 extension")
    args = parser.parse_args()
    worker_python = Path(os.environ.get("VGI_TEST_WORKER_PYTHON", ROOT / ".venv/bin/python"))
    if not worker_python.is_file():
        parser.error("worker environment missing; run uv sync --locked --all-extras first")
    if args.install_extension:
        config = {}
        if directory := os.environ.get("VGI_TEST_EXTENSION_DIRECTORY"):
            config["extension_directory"] = directory
        with haybarn.connect(config=config) as db:
            db.execute("FORCE INSTALL vgi FROM community")
    # These SQL tests need no project fixtures. Keeping conftest out also avoids
    # importing the worker SDK into the native client's separate environment.
    return pytest.main(["--noconftest", "-q", "-m", "native", str(ROOT / "tests/test_duckdb.py")])


if __name__ == "__main__":
    raise SystemExit(main())
