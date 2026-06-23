#!/usr/bin/env python3
"""Compatibility wrapper for the unified workspace extractor."""

from __future__ import annotations

import sys

from tools import main as tools_main


def main() -> int:
    sys.argv[1:1] = ["extract"]
    return tools_main()


if __name__ == "__main__":
    raise SystemExit(main())
