#!/usr/bin/env python3
"""Sandbox entrypoint for the predicted-forex-week-01 make.fun entry.

The grading sandbox is network-isolated and scores only PREDICTED.json, so
this program does exactly one thing: copy the committed bind file to the
output directory, byte for byte. It runs twice and must be deterministic.
"""

import os
import shutil
import sys
from pathlib import Path


def find_source() -> Path:
    # In the sandbox the repo is mounted at /bot; locally the file sits
    # next to this script.
    candidates = [Path("/bot/PREDICTED.json"), Path(__file__).resolve().parent / "PREDICTED.json"]
    for candidate in candidates:
        if candidate.is_file():
            return candidate
    raise SystemExit("PREDICTED.json not found next to main.py or at /bot/PREDICTED.json")


def main() -> int:
    source = find_source()
    out_dir = Path(os.environ.get("MAKEFUN_OUTPUT_DIR", "").strip() or "/output")
    out_dir.mkdir(parents=True, exist_ok=True)
    dest = out_dir / "PREDICTED.json"
    shutil.copyfile(source, dest)
    print(f"copied {source} -> {dest} ({dest.stat().st_size} bytes)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
