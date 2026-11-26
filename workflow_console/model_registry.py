#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Local model registry with safe public metadata and availability checks."""

from __future__ import annotations

import json
import os
import re
import shutil
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

import config


MODELS_FILE = config.MODELS_FILE
DEFAULT_URL = config.MAGPIE_URL
_STATUS_CACHE: dict[str, dict] = {}


def _load() -> list[dict]:
    try:
        data = json.loads(MODELS_FILE.read_text(encoding="utf-8"))
    except Exception:
        return []
    return [item for item in data if isinstance(item, dict)]


def _save(data: list[dict]) -> None:
    MODELS_FILE.parent.mkdir(parents=True, exist_ok=True)
    if MODELS_FILE.exists():
        backup_root = config.WORKSPACE / "_备份" / "models"
        backup_root.mkdir(parents=True, exist_ok=True)
        shutil.copy2(
            MODELS_FILE,
            backup_root / f"models_{time.strftime('%Y%m%d_%H%M%S')}.json",
        )
    temp = MODELS_FILE.with_name(
        f".{MODELS_FILE.name}.{os.getpid()}.{time.time_ns()}.tmp"
    )
    try:
        temp.write_text(
            json.dumps(data, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
        os.replace(temp, MODELS_FILE)
    finally:
        temp.unlink(missing_ok=True)


def public_records() -> list[dict]:
    items = []
    for item in _load():
        model_id = str(item.get("id") or "")
        if not model_id:
            continue
        status = _STATUS_CACHE.get(model_id) or {}
        items.append(
            {
                "id": model_id,
                "name": item.get("name") or model_id,
                "vendor": item.get("vendor") or "",
                "url": item.get("url") or "",
                "supportsToolCall": item.get("supportsToolCall") is not False,
                "has_key": bool(item.get("apiKey")),
                "status": status.get("status") or "unknown",
                "status_text": status.get("text") or "未检测",
                "checked_at": status.get("checked_at"),
            }
        )
    return items


def resolve(model_id: str) -> dict:
    item = next(
        (row for row in _load() if str(row.get("id") or "") == model_id),
        None,
    )
    if not item:
        return {
            "id": model_id,
            "url": DEFAULT_URL,
            "api_key": "magpie",
            "vendor": "magpie",
        }
    return {
        "id": model_id,
        "url": item.get("url") or DEFAULT_URL,
        "api_key": item.get("apiKey") or "magpie",
        "vendor": item.get("vendor") or "",
    }


def add_or_update(payload: dict) -> dict:
    model_id = str(payload.get("id") or "").strip()
    name = str(payload.get("name") or "").strip()
    url = str(payload.get("url") or "").strip()
    api_key = str(payload.get("api_key") or "").strip()
    if not re.fullmatch(r"[A-Za-z0-9._/-]{1,120}", model_id):
        return {"ok": False, "error": "模型 ID 只能包含字母、数字、点、斜杠、下划线和短横线"}
    if not name:
        return {"ok": False, "error": "模型名称不能为空"}
    parsed = urllib.parse.urlparse(url)
    if parsed.scheme not in {"http", "https"} or not parsed.netloc:
        return {"ok": False, "error": "接口地址必须是有效的 http/https URL"}
    items = _load()
    existing = next(
        (item for item in items if str(item.get("id") or "") == model_id),
        None,
    )
    if existing and not api_key:
        api_key = str(existing.get("apiKey") or "")
    if not api_key:
        return {"ok": False, "error": "API Key 不能为空（本地无鉴权接口可填 local）"}
    record = existing or {"id": model_id}
    record.update(
        {
            "name": name,
            "vendor": str(payload.get("vendor") or "custom").strip() or "custom",
            "url": url,
            "apiKey": api_key,
            "supportsToolCall": bool(payload.get("supports_tool_call", True)),
            "updated_at": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
        }
    )
    if not existing:
        record["created_at"] = record["updated_at"]
        items.append(record)
    _save(items)
    _STATUS_CACHE.pop(model_id, None)
    return {"ok": True, "model": next(
        item for item in public_records() if item["id"] == model_id
    )}


def _models_url(url: str) -> str:
    parsed = urllib.parse.urlparse(url)
    path = parsed.path.rstrip("/")
    if path.endswith("/chat/completions"):
        path = path[: -len("/chat/completions")] + "/models"
    elif path.endswith("/v1"):
        path += "/models"
    elif not path.endswith("/models"):
        path += "/models"
    return urllib.parse.urlunparse(
        (parsed.scheme, parsed.netloc, path, "", "", "")
    )


def check(model_id: str) -> dict:
    record = next(
        (row for row in _load() if str(row.get("id") or "") == model_id),
        None,
    )
    if not record:
        return {"ok": False, "error": "模型不存在"}
    url = _models_url(str(record.get("url") or DEFAULT_URL))
    headers = {"Accept": "application/json"}
    if record.get("apiKey"):
        headers["Authorization"] = "Bearer " + str(record["apiKey"])
    request = urllib.request.Request(url, headers=headers, method="GET")
    checked_at = time.strftime("%Y-%m-%dT%H:%M:%S%z")
    try:
        with urllib.request.urlopen(request, timeout=5) as response:
            raw = response.read(1024 * 1024)
            status_code = response.status
        ids = set()
        try:
            payload = json.loads(raw.decode("utf-8", errors="replace"))
            rows = payload.get("data") or payload.get("models") or []
            if isinstance(rows, list):
                for row in rows:
                    if isinstance(row, dict):
                        value = row.get("id") or row.get("name")
                    else:
                        value = row
                    if value:
                        ids.add(str(value))
        except Exception:
            payload = {}
        if model_id in ids:
            status = {"status": "online", "text": "在线"}
        else:
            status = {
                "status": "reachable",
                "text": f"网关可达 · HTTP {status_code}",
            }
    except urllib.error.HTTPError as exc:
        text = "鉴权失败" if exc.code in {401, 403} else f"HTTP {exc.code}"
        status = {
            "status": "auth" if exc.code in {401, 403} else "offline",
            "text": text,
        }
    except Exception as exc:
        status = {"status": "offline", "text": f"连接失败：{exc}"}
    status["checked_at"] = checked_at
    _STATUS_CACHE[model_id] = status
    return {"ok": True, "model_id": model_id, **status}


def check_all() -> list[dict]:
    results = []
    for item in _load():
        model_id = str(item.get("id") or "")
        if model_id:
            results.append(check(model_id))
    return results
