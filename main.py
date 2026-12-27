#!/usr/bin/env python3
"""Sandbox entrypoint for predicted-perps-week-01 (stdlib only, offline).

Copies PREDICTED.json from beside this file (the repo root, mounted at /bot
in the grader) to the output directory: $MAKEFUN_OUTPUT_DIR when set, else
/output. Byte-identical on every run; nothing else is written.
"""
import os
import sys


def main():
    here = os.path.dirname(os.path.abspath(__file__))
    src = os.path.join(here, "PREDICTED.json")
    out_dir = os.environ.get("MAKEFUN_OUTPUT_DIR") or "/output"
    os.makedirs(out_dir, exist_ok=True)
    dst = os.path.join(out_dir, "PREDICTED.json")
    with open(src, "rb") as fh:
        payload = fh.read()
    with open(dst, "wb") as fh:
        fh.write(payload)
    print(f"copied {len(payload)} bytes to {dst}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
