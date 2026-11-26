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

# 安全默认：监听非回环地址（同局域网或公网可达）且没有显式设置开关时，强制要求登录。
# 本机 127.0.0.1 访问仍会自动登录所有者，日常使用无感；
# 局域网/远程访问必须走账号登录。显式设置 WORKFLOW_REQUIRE_AUTH=0 可关闭该保护。
_AUTH_ENV = os.environ.get("WORKFLOW_REQUIRE_AUTH")
REQUIRE_AUTH = ("" if _AUTH_ENV is None else _AUTH_ENV).strip().lower() in {
    "1",
    "true",
    "yes",
    "on",
}
AUTH_ENFORCED_BY_DEFAULT = False
if _AUTH_ENV is None and HOST not in {"127.0.0.1", "localhost", "::1"}:
    REQUIRE_AUTH = True
    AUTH_ENFORCED_BY_DEFAULT = True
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
