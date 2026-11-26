#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""工作流总控台的中心配置。"""

from __future__ import annotations

import json
import os
from pathlib import Path


BASE = Path(__file__).resolve().parent
REPO_ROOT = BASE.parent
CONFIG = json.loads((BASE / "config.json").read_text(encoding="utf-8"))


def path(key: str) -> Path:
    return Path(CONFIG["paths"][key])


# 仓库自身的路径（源码、日志、运行数据）默认跟着仓库走，不写死盘符。
# 这样把仓库 clone 到别的机器/别的目录，服务读写的是那份副本自己的文件，
# 而不是原开发机的生产目录 —— 多人并行开发时这是硬要求。
# 需要改位置时用环境变量覆盖，例如 WORKFLOW_LOG_DIR=D:\logs。
def repo_path(env: str, relative: str) -> Path:
    override = os.environ.get(env, "").strip()
    if override:
        return Path(override).expanduser().resolve()
    return (REPO_ROOT / relative).resolve()


SAFE_WRITE = repo_path("WORKFLOW_SAFE_WRITE", "shared/safe_write.py")
WORKFLOWS_FILE = repo_path("WORKFLOW_WORKFLOWS_FILE", "workflow_console/workflows.json")
PROJECTS_FILE = repo_path("WORKFLOW_PROJECTS_FILE", "workflow_console/projects.json")
THREADS_DIR = repo_path("WORKFLOW_THREADS_DIR", "workflow_console/data/threads")
LOG_PATH = repo_path("WORKFLOW_LOG_FILE", "logs/workflow_console.log")
ACTION_LOG = repo_path("WORKFLOW_ACTION_LOG", "logs/agent_actions.jsonl")

# 业务数据路径：这些指向工作台之外的真实业务目录，保持可配置但不改默认值。
WORKSPACE = path("workspace")
MANJU = path("manju")
JIANYING = path("jianying")
HIGHLIGHT = path("highlight")
DEEPSEEK = path("deepseek")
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
# 模型清单也在仓库内，跟仓库走。
# 注意：这里刻意不做「文件不存在就退回 config.json 绝对路径」的兜底 ——
# 那样会让副本悄悄读写生产机的 models.json，正是要避免的事。
# 副本里没有 models.json 时应当报错暴露问题，而不是偷偷用别人的。
MODELS_FILE = repo_path(
    "WORKFLOW_MODELS_FILE", "workflow_console/data/models.json"
)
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
