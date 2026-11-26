# -*- coding: utf-8 -*-
"""Launch the active client version without overwriting it."""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path


ROOT = Path(__file__).resolve().parent


def main() -> None:
    config_path = ROOT / "client_config.json"
    current = {}
    try:
        current = json.loads((ROOT / "current.json").read_text(encoding="utf-8"))
    except Exception:
        current = {}
    relative = str(current.get("path") or "client_main.py")
    main_path = ROOT / relative
    if not main_path.is_file():
        main_path = ROOT / "client_main.py"
    os.execv(
        sys.executable,
        [sys.executable, str(main_path), "--config", str(config_path)],
    )


if __name__ == "__main__":
    main()
