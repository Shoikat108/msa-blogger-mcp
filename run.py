#!/usr/bin/env python3
"""Direct zero-install launcher: `python3 run.py` (works on Android/Termux/AntiGem/Desktop)."""

import sys
from pathlib import Path

SRC_DIR = str((Path(__file__).resolve().parent / "src"))
if SRC_DIR not in sys.path:
    sys.path.insert(0, SRC_DIR)

from msa_blogger_mcp.server import main

if __name__ == "__main__":
    main()
