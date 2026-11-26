#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""把工作流动作限制在已登记的目标上。"""

from __future__ import annotations

import json
import os
import subprocess
from pathlib import Path

import config

WORKFLOWS_FILE = config.WORKFLOWS_FILE

NEVER_EXECUTE_EXTS = {".py", ".ps1", ".bat", ".cmd"}


def load_workflows() -> list[dict]:
    return json.loads(WORKFLOWS_FILE.read_text(encoding="utf-8"))


def find_workflow(workflow_id: str) -> dict | None:
    return next((item for item in load_workflows() if item.get("id") == workflow_id), None)


def open_path(path: Path) -> dict:
    if not path.exists():
        return {"ok": False, "error": "path missing", "path": str(path)}

    try:
        if path.is_dir():
            os.startfile(str(path))
        elif path.suffix.lower() in NEVER_EXECUTE_EXTS:
            subprocess.Popen(["notepad.exe", str(path)])
        else:
            os.startfile(str(path))
        return {"ok": True, "path": str(path)}
    except Exception as exc:
        return {"ok": False, "error": str(exc), "path": str(path)}


def open_workflow_target(workflow_id: str, action: str) -> dict:
    item = find_workflow(workflow_id)
    if not item:
        return {"ok": False, "error": "workflow not found"}

    if action == "folder":
        target = item.get("folder")
    elif action == "doc":
        target = item.get("doc")
    else:
        return {"ok": False, "error": "bad action"}

    if not target:
        return {"ok": False, "error": "no target"}

    return open_path(Path(target))
