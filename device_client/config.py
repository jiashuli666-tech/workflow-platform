#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""工作流总控台的中心配置。"""

from __future__ import annotations

import json
import os
from pathlib import Path


BASE = Path(__file__).resolve().parent
CONFIG = json.loads((BASE / "config.json").read_text(encoding="utf-8"))


def path(key: str) -> Path:
    return Path(CONFIG["paths"][key])


WORKSPACE = path("workspace")
MANJU = path("manju")
JIANYING = path("jianying")
HIGHLIGHT = path("highlight")
DEEPSEEK = path("deepseek")
SAFE_WRITE = path("safe_write")
WORKFLOWS_FILE = path("workflows")
PROJECTS_FILE = path("projects")
THREADS_DIR = path("threads")
LOG_PATH = path("log")
ACTION_LOG = path("action_log")
HANSHUANG_DB = path("hanshuang_db")
HANSHUANG_APP = path("hanshuang_app")
JIANYING_DRAFTS = path("jianying_drafts")

HOST = os.environ.get("WORKFLOW_HOST", CONFIG["server"]["host"])
PORT = int(os.environ.get("WORKFLOW_PORT", CONFIG["server"]["port"]))
REQUIRE_AUTH = os.environ.get("WORKFLOW_REQUIRE_AUTH", "0").strip().lower() in {
    "1",
    "true",
    "yes",
    "on",
}
PUBLIC_URL = os.environ.get("WORKFLOW_PUBLIC_URL", "").strip().rstrip("/")
EDGE = Path(CONFIG["server"]["edge_path"])

MAGPIE_URL = CONFIG["magpie"]["url"]
MODELS_FILE = Path(CONFIG["magpie"]["models_file"])
DEFAULT_MODEL = CONFIG["magpie"]["default_model"]
MODEL_TASK_DEFAULT_MODEL = CONFIG["magpie"].get(
    "model_task_default_model", DEFAULT_MODEL
)
MODEL_TIMEOUT = int(CONFIG["magpie"]["timeout_seconds"])
MODEL_TASK_TIMEOUT = int(CONFIG["magpie"].get("model_task_timeout_seconds", 900))
MAX_TOKENS = int(CONFIG["magpie"]["max_tokens"])
TEMPERATURE = float(CONFIG["magpie"]["temperature"])

SAMPLES = CONFIG["samples"]
UI_TITLE = CONFIG["ui"]["title"]
REFRESH_MS = int(CONFIG["ui"]["refresh_ms"])
