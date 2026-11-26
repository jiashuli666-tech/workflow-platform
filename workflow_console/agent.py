#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""受控 Agent：只允许读状态、读登记文档、提议打开目录/文档。"""

from __future__ import annotations

import json
import os
import urllib.error
import urllib.request
from datetime import datetime
from pathlib import Path
from typing import Callable

import actions
import capabilities
import config
import documents
import model_registry
import projects


BASE = config.BASE
WORKSPACE = config.WORKSPACE
MANJU = config.MANJU
JIANYING = config.JIANYING
HIGHLIGHT = config.HIGHLIGHT
MODELS_FILE = config.MODELS_FILE
MAGPIE_URL = config.MAGPIE_URL
ACTION_LOG = config.ACTION_LOG

DEFAULT_MODEL = config.DEFAULT_MODEL

READ_TOOLS = {
    "get_status",
    "list_workflows",
    "read_doc",
    "list_capabilities",
    "list_project_files",
    "read_project_file",
}
ACTION_TOOLS = {"open_folder", "open_doc", "run_capability", "save_doc"}

TOOLS = [
    {
        "type": "function",
        "function": {
            "name": "get_status",
            "description": "读取工作流总控台的当前运行状态：寒霜AI、剪映、WorkBuddy、magpie、zen-relay、寒霜库。",
            "parameters": {"type": "object", "properties": {}, "required": []},
        },
    },
    {
        "type": "function",
        "function": {
            "name": "list_workflows",
            "description": "列出已登记的工作流。可按类别或关键词筛选。",
            "parameters": {
                "type": "object",
                "properties": {
                    "category": {
                        "type": "string",
                        "enum": ["主线", "后期", "治理", "接入", "研发", "支撑"],
                    },
                    "query": {"type": "string"},
                },
                "required": [],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "read_doc",
            "description": "读取已登记的说明文档。可传 workflow_id 读取该工作流的说明，或传 path 读取治理文档。只读，不改文件。",
            "parameters": {
                "type": "object",
                "properties": {
                    "workflow_id": {"type": "string"},
                    "path": {"type": "string"},
                    "max_chars": {
                        "type": "integer",
                        "minimum": 500,
                        "maximum": 20000,
                    },
                },
                "required": [],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "open_folder",
            "description": "提议打开某个工作流的目录。需要用户在界面点击确认后才会执行。",
            "parameters": {
                "type": "object",
                "properties": {"workflow_id": {"type": "string"}},
                "required": ["workflow_id"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "open_doc",
            "description": "提议打开某个工作流的说明文档。需要用户在界面点击确认后才会执行。",
            "parameters": {
                "type": "object",
                "properties": {"workflow_id": {"type": "string"}},
                "required": ["workflow_id"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "list_capabilities",
            "description": "列出已注册的可执行工序能力，包括入参和是否只读。",
            "parameters": {"type": "object", "properties": {}, "required": []},
        },
    },
    {
        "type": "function",
        "function": {
            "name": "list_project_files",
            "description": "列出当前项目目录下的文件。kind 可选 script/assets/storyboard/deliver。",
            "parameters": {
                "type": "object",
                "properties": {
                    "project_id": {"type": "string"},
                    "kind": {
                        "type": "string",
                        "enum": ["script", "assets", "storyboard", "deliver"],
                    },
                    "limit": {"type": "integer"},
                },
                "required": ["kind"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "read_project_file",
            "description": "读取当前项目目录下的单个文本文件。只读，不能跨项目。",
            "parameters": {
                "type": "object",
                "properties": {
                    "project_id": {"type": "string"},
                    "kind": {
                        "type": "string",
                        "enum": ["script", "assets", "storyboard", "deliver"],
                    },
                    "name": {"type": "string"},
                    "max_chars": {"type": "integer"},
                },
                "required": ["kind", "name"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "run_capability",
            "description": "运行一个已注册的工序能力。只读能力自动执行；会写文件的能力只在 apply=false 时试运行，apply=true 必须等用户确认。",
            "parameters": {
                "type": "object",
                "properties": {
                    "capability_id": {
                        "type": "string",
                        "enum": [
                            "split_script",
                            "check_split",
                            "check_storyboard",
                            "asset_extract_3d",
                            "asset_extract_real",
                            "storyboard_3d",
                            "storyboard_real",
                        ],
                    },
                    "args": {"type": "object", "additionalProperties": True},
                    "apply": {"type": "boolean"},
                },
                "required": ["capability_id", "args"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "save_doc",
            "description": "保存登记文档。必须等用户确认后才会执行；保存前自动备份。",
            "parameters": {
                "type": "object",
                "properties": {
                    "path": {"type": "string"},
                    "content": {"type": "string"},
                },
                "required": ["path", "content"],
            },
        },
    },
]


def load_models() -> list[dict]:
    try:
        data = json.loads(MODELS_FILE.read_text(encoding="utf-8"))
    except Exception:
        return [{"id": DEFAULT_MODEL, "name": "自动路由"}]

    models = []
    for item in data:
        model_id = item.get("id")
        if not model_id or not item.get("apiKey"):
            continue
        if item.get("supportsToolCall") is False:
            continue
        models.append({"id": model_id, "name": item.get("name") or model_id})

    if not any(item["id"] == DEFAULT_MODEL for item in models):
        models.append({"id": DEFAULT_MODEL, "name": "自动路由"})
    models.sort(key=lambda item: 0 if item["id"] == DEFAULT_MODEL else 1)
    return models or [{"id": DEFAULT_MODEL, "name": "自动路由"}]


def _api_key(model_id: str) -> str:
    try:
        data = json.loads(MODELS_FILE.read_text(encoding="utf-8"))
        item = next((m for m in data if m.get("id") == model_id), None)
        if item and item.get("apiKey"):
            return item["apiKey"]
    except Exception:
        pass
    return "magpie"


def _workflow_summary() -> str:
    lines = []
    for item in actions.load_workflows():
        lines.append(
            f"- {item['id']} | {item['name']} | {item['category']} | {item['status']} | {item['desc']}"
        )
    return "\n".join(lines)


def _doc_list() -> str:
    return "\n".join(f"- {path}" for path in documents.GOVERNANCE_DOCS)


def _capability_summary() -> str:
    lines = []
    for item in capabilities.list_capabilities():
        params = "、".join(
            f"{param['name']}={param.get('default')}"
            if param.get("default") not in (None, "")
            else param["name"]
            for param in item.get("params", [])
        )
        lines.append(
            f"- {item['id']} | {item['name']} | {item['kind']} | 参数: {params}"
        )
    return "\n".join(lines)


def build_system_prompt(project: dict | None = None) -> str:
    project_block = ""
    if project:
        project_block = (
            "\n\n当前项目：\n"
            + projects.project_context(project)
            + "\n\n本项目对话规则："
            "优先使用 read_project_file / list_project_files 读取本项目文件；"
            "不要跨项目；执行能力时使用本项目路径；写操作和模型生成仍需用户确认。"
        )
    return f"""你是「工作流总控台」的 Agent 执行助理，服务于一套漫剧生产工作流。

你的职责：
1. 读取工作流清单、运行状态和已登记文档。
2. 帮用户判断当前卡点、下一步做什么、该打开哪个工作流。
3. 需要执行工序时，调用 run_capability；只读能力会自动执行，写文件能力会等待用户确认。
4. 需要改登记文档时，调用 read_doc 读取、save_doc 提议保存；保存必须等用户确认。

硬规则：
- 只能调用提供的工具，不能执行任意 shell、Python、批处理。
- 写入只能走 save_doc 或已注册的写能力，且必须等待用户确认；不得声称“已保存”。
- 不能碰寒霜库、剪映草稿、WorkBuddy 会话/凭据、magpie 配置、激活文件、设备指纹。
- 读操作由系统自动执行；打开、写文件、apply 动作必须等用户确认。
- 不要臆造文件路径；读文档时优先用 workflow_id，或使用下方治理文档的完整 path。
- 当前剧目状态以 `00_治理/剧目台账.md` 为准；`下部剧开工清单.md` 只是开工步骤，不代表当前进度。
- 用户说“用默认样例”时，直接调用 run_capability 并使用能力默认参数，不要先否定默认样例。
- 回答用中文，先结论后步骤，尽量短。

工作流清单：
{_workflow_summary()}

可读治理文档：
{_doc_list()}

可执行工序：
{_capability_summary()}

{project_block}
"""


def _call_magpie(
    model_id: str,
    messages: list[dict],
    tool_choice: str = "auto",
) -> dict:
    endpoint = model_registry.resolve(model_id)
    body = {
        "model": model_id,
        "messages": messages,
        "tools": TOOLS,
        "tool_choice": tool_choice,
        "temperature": config.TEMPERATURE,
        "max_tokens": config.MAX_TOKENS,
        "stream": False,
    }
    request = urllib.request.Request(
        endpoint["url"],
        data=json.dumps(body, ensure_ascii=False).encode("utf-8"),
        headers={
            "Content-Type": "application/json",
            "Authorization": "Bearer " + endpoint["api_key"],
        },
    )
    try:
        with urllib.request.urlopen(request, timeout=config.MODEL_TIMEOUT) as response:
            data = json.loads(response.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        detail = exc.read().decode("utf-8", errors="replace")[:1000]
        raise RuntimeError(f"magpie HTTP {exc.code}: {detail}") from exc
    except Exception as exc:
        raise RuntimeError(f"magpie 连接失败：{exc}") from exc

    if not data.get("choices"):
        raise RuntimeError("magpie 返回没有 choices")
    return data


def _status(status_provider: Callable[[], dict] | None) -> dict:
    if status_provider:
        return status_provider()
    return {"error": "status provider not available"}


def _list_workflows(args: dict) -> dict:
    category = args.get("category")
    query = (args.get("query") or "").strip().lower()
    items = []
    for item in actions.load_workflows():
        if category and item.get("category") != category:
            continue
        text = " ".join(
            str(item.get(key, ""))
            for key in ("name", "desc", "io", "tool", "status", "category")
        ).lower()
        if query and query not in text:
            continue
        items.append(
            {
                "id": item.get("id"),
                "no": item.get("no"),
                "name": item.get("name"),
                "category": item.get("category"),
                "status": item.get("status"),
                "risk": item.get("risk"),
                "desc": item.get("desc"),
                "io": item.get("io"),
                "tool": item.get("tool"),
            }
        )
    return {"ok": True, "count": len(items), "items": items}


def _read_doc(args: dict) -> dict:
    workflow_id = args.get("workflow_id")
    raw_path = args.get("path")
    try:
        max_chars = int(args.get("max_chars") or 8000)
    except (TypeError, ValueError):
        max_chars = 8000
    max_chars = max(500, min(max_chars, 20000))

    if workflow_id:
        item = actions.find_workflow(workflow_id)
        if not item:
            return {"ok": False, "error": "workflow not found"}
        if not item.get("doc"):
            return {"ok": False, "error": "该工作流没有说明文档"}
        raw_path = item["doc"]
    if not raw_path:
        return {"ok": False, "error": "需要 workflow_id 或 path"}
    return documents.read_doc(raw_path, max_chars)


def _execute_read_tool(
    name: str,
    args: dict,
    status_provider: Callable[[], dict] | None,
    project: dict | None = None,
) -> dict:
    project_id = args.get("project_id") or (project or {}).get("id")
    if name == "list_project_files":
        return projects.list_project_files(
            project_id or "",
            args.get("kind", ""),
            int(args.get("limit") or 50),
        )
    if name == "read_project_file":
        return projects.read_project_file(
            project_id or "",
            args.get("kind", ""),
            args.get("name", ""),
            int(args.get("max_chars") or 20000),
        )
    if name == "get_status":
        return {"ok": True, "status": _status(status_provider)}
    if name == "list_workflows":
        return _list_workflows(args)
    if name == "read_doc":
        return _read_doc(args)
    if name == "list_capabilities":
        return {"ok": True, "items": capabilities.list_capabilities()}
    return {"ok": False, "error": f"unknown read tool: {name}"}


def _pending_label(name: str, args: dict) -> str:
    if name == "run_capability":
        capability = capabilities.get(args.get("capability_id", ""))
        label = capability["name"] if capability else args.get("capability_id", "未知能力")
        if capability and capability.get("kind") == "model":
            verb = "生成"
        else:
            verb = "执行" if args.get("apply") else "试运行"
        return f"{verb} · {label}"
    if name == "save_doc":
        return f"保存文档 · {Path(args.get('path', '')).name or '未知文档'}"
    item = actions.find_workflow(args.get("workflow_id", ""))
    target = item["name"] if item else args.get("workflow_id", "未知工作流")
    action = "打开目录" if name == "open_folder" else "打开说明"
    return f"{action} · {target}"


def _redact_args(args: dict) -> dict:
    return {
        key: ("<redacted>" if key in {"content", "text"} else value)
        for key, value in (args or {}).items()
    }


def chat(
    messages: list[dict],
    model_id: str = DEFAULT_MODEL,
    status_provider: Callable[[], dict] | None = None,
    project: dict | None = None,
) -> dict:
    if model_id not in {item["id"] for item in load_models()}:
        model_id = DEFAULT_MODEL

    clean = []
    for message in messages[-12:]:
        role = message.get("role")
        content = message.get("content")
        if role in {"user", "assistant"} and isinstance(content, str) and content.strip():
            clean.append({"role": role, "content": content})
    if not clean:
        raise ValueError("messages 为空")

    convo = [{"role": "system", "content": build_system_prompt(project)}] + clean
    tool_trace: list[dict] = []
    pending: list[dict] = []

    for _ in range(3):
        data = _call_magpie(model_id, convo, tool_choice="auto")
        message = data["choices"][0]["message"]
        content = message.get("content") or ""
        calls = message.get("tool_calls") or []

        assistant_message = {"role": "assistant", "content": content}
        if calls:
            assistant_message["tool_calls"] = calls
        convo.append(assistant_message)

        if not calls:
            return {
                "ok": True,
                "model": model_id,
                "reply": content,
                "tool_calls": tool_trace,
                "pending_actions": pending,
            }

        for call in calls:
            function = call.get("function") or {}
            name = function.get("name")
            try:
                args = json.loads(function.get("arguments") or "{}")
            except Exception:
                args = {}

            if name == "run_capability":
                capability_id = args.get("capability_id", "")
                capability = capabilities.get(capability_id)
                apply = bool(args.get("apply"))
                cap_args = args.get("args") or {}
                if not capability:
                    result = {"ok": False, "error": "能力不存在"}
                elif capability.get("kind") == "model":
                    result = None
                elif capability.get("kind") == "read" or not apply:
                    result = capabilities.run(capability_id, cap_args, apply=apply)
                else:
                    result = None

                if result is not None:
                    preview = json.dumps(result, ensure_ascii=False)
                    tool_trace.append(
                        {
                            "name": name,
                            "args": _redact_args(args),
                            "ok": result.get("ok", True),
                            "preview": preview[:600],
                        }
                    )
                    convo.append(
                        {
                            "role": "tool",
                            "tool_call_id": call.get("id"),
                            "content": preview[:12000],
                        }
                    )
                else:
                    pending.append(
                        {
                            "tool": name,
                            "args": args,
                            "label": _pending_label(name, args),
                            "risk": "confirm",
                        }
                    )
                    tool_trace.append(
                        {
                            "name": name,
                            "args": _redact_args(args),
                            "ok": True,
                            "preview": "等待用户确认",
                        }
                    )
                    convo.append(
                        {
                            "role": "tool",
                            "tool_call_id": call.get("id"),
                            "content": json.dumps(
                                {"status": "pending_user_confirmation"},
                                ensure_ascii=False,
                            ),
                        }
                    )
                continue

            if name == "save_doc":
                pending.append(
                    {
                        "tool": name,
                        "args": args,
                        "label": _pending_label(name, args),
                        "risk": "confirm",
                    }
                )
                tool_trace.append(
                    {
                        "name": name,
                        "args": _redact_args(args),
                        "ok": True,
                        "preview": "等待用户确认",
                    }
                )
                convo.append(
                    {
                        "role": "tool",
                        "tool_call_id": call.get("id"),
                        "content": json.dumps(
                            {"status": "pending_user_confirmation"},
                            ensure_ascii=False,
                        ),
                    }
                )
                continue

            if name in READ_TOOLS:
                result = _execute_read_tool(name, args, status_provider, project)
                preview = json.dumps(result, ensure_ascii=False)
                tool_trace.append(
                    {
                        "name": name,
                        "args": _redact_args(args),
                        "ok": result.get("ok", True),
                        "preview": preview[:600],
                    }
                )
                convo.append(
                    {
                        "role": "tool",
                        "tool_call_id": call.get("id"),
                        "content": preview[:12000],
                    }
                )
            elif name in ACTION_TOOLS:
                pending.append(
                    {
                        "tool": name,
                        "args": args,
                        "label": _pending_label(name, args),
                        "risk": "confirm",
                    }
                )
                tool_trace.append(
                    {
                        "name": name,
                        "args": _redact_args(args),
                        "ok": True,
                        "preview": "等待用户确认",
                    }
                )
                convo.append(
                    {
                        "role": "tool",
                        "tool_call_id": call.get("id"),
                        "content": json.dumps(
                            {"status": "pending_user_confirmation"},
                            ensure_ascii=False,
                        ),
                    }
                )
            else:
                convo.append(
                    {
                        "role": "tool",
                        "tool_call_id": call.get("id"),
                        "content": json.dumps(
                            {"error": f"unknown tool: {name}"},
                            ensure_ascii=False,
                        ),
                    }
                )

        if pending:
            break

    data = _call_magpie(model_id, convo, tool_choice="none")
    message = data["choices"][0]["message"]
    reply = message.get("content") or ""
    if not reply:
        reply = "已准备动作，等待你确认。" if pending else "没有返回内容。"
    return {
        "ok": True,
        "model": model_id,
        "reply": reply,
        "tool_calls": tool_trace,
        "pending_actions": pending,
    }


def execute_action(tool: str, args: dict) -> dict:
    if tool not in ACTION_TOOLS:
        return {"ok": False, "error": "不允许的动作"}

    if tool == "run_capability":
        capability_id = args.get("capability_id", "")
        capability = capabilities.get(capability_id)
        if not capability:
            return {"ok": False, "error": "能力不存在"}
        result = capabilities.run(
            capability_id,
            args.get("args") or {},
            apply=bool(args.get("apply")),
        )
    elif tool == "save_doc":
        result = documents.save_doc(
            args.get("path", ""),
            args.get("content", ""),
        )
    else:
        workflow_id = args.get("workflow_id")
        if not workflow_id:
            return {"ok": False, "error": "缺少 workflow_id"}
        action = "folder" if tool == "open_folder" else "doc"
        result = actions.open_workflow_target(workflow_id, action)

    ACTION_LOG.parent.mkdir(parents=True, exist_ok=True)
    record = {
        "ts": datetime.now().astimezone().isoformat(timespec="seconds"),
        "tool": tool,
        "args": _redact_args(args),
        "result": result,
    }
    with ACTION_LOG.open("a", encoding="utf-8") as handle:
        handle.write(json.dumps(record, ensure_ascii=False) + "\n")
    return result
