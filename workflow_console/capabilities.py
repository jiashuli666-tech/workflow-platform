#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""工作流能力注册表：拆集、拆集质检、分镜质检。"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
import zipfile
from pathlib import Path
from xml.etree import ElementTree as ET

import config
import documents
import actions
import model_registry
import prompt_paths


BASE = config.BASE
WORKSPACE = config.WORKSPACE
MANJU = config.MANJU
TOOLS = MANJU / "00_流程文档" / "02_规范与手册" / "tools"
REPO_TOOLS = config.BASE / "tools" / "pipeline"
SPLIT_SCRIPT = TOOLS / "split_script.py"
CHECK_SPLIT = TOOLS / "check_split.py"
CHECK_STORYBOARD = TOOLS / "check_storyboard.py"
CHECK_STORYBOARD_V64 = TOOLS / "check_storyboard_real_v64.py"
BACKUP_ROOT = WORKSPACE / "_备份" / "console_split"
MODEL_TASKS_DIR = WORKSPACE / "_inbox" / "model_tasks"


MAGPIE_URL = config.MAGPIE_URL
MODELS_FILE = config.MODELS_FILE
DEFAULT_MODEL = config.DEFAULT_MODEL
MODEL_TASK_DEFAULT_MODEL = config.MODEL_TASK_DEFAULT_MODEL

# 出分镜是最吃理解力的一步：要读懂整集剧本、保持角色一致性、
# 还要严格按提示词的分镜格式输出。用快模型能跑通，但细节（景别、
# 机位、资产映射）容易漏，返工成本比省下的时间高。
# 这里单独给分镜用推理更强的模型，其余工序仍用快模型。
# 换环境时可用 WORKFLOW_STORYBOARD_MODEL 覆盖；模型不可用会自动回退。
MODEL_STORYBOARD_DEFAULT = (
    os.environ.get("WORKFLOW_STORYBOARD_MODEL", "").strip()
    or "gpt5-6-sol/gpt-5.6-sol"
)
MODEL_TIMEOUT = max(config.MODEL_TASK_TIMEOUT, 600)

SCRIPT_SAMPLE = config.SAMPLES["script"]
SPLIT_SAMPLE = config.SAMPLES["split_dir"]
STORYBOARD_SAMPLE = config.SAMPLES["storyboard"]
EPISODE_SAMPLE = config.SAMPLES["episode"]
ASSET_SAMPLE = config.SAMPLES["asset_json"]
DRAMA_SAMPLE = config.SAMPLES["drama"]

# 提资产 / 分镜用的 6 份提示词。
# 原来这里是直接拼 MANJU / "00_流程文档" / "01_提示词" / ...，也就是只认
# 开发机的外部目录——安装包里一份都不带，同事点「提资产」直接 FileNotFoundError。
# 现在统一走 prompt_paths：仓库内 prompts/ 那份优先（随安装包走），
# 外部目录只作开发机兜底。换版本 = 换 prompts/ 下的文件 + 更新 manifest.json。
PROMPT_3D_ASSET = prompt_paths.resolve("PROMPT_3D_ASSET")
PROMPT_REAL_ASSET = prompt_paths.resolve("PROMPT_REAL_ASSET")
PROMPT_3D_STORYBOARD = prompt_paths.resolve("PROMPT_3D_STORYBOARD")
PROMPT_REAL_STORYBOARD = prompt_paths.resolve("PROMPT_REAL_STORYBOARD")
PROMPT_3D_STORYBOARD_REPAIR = prompt_paths.resolve("PROMPT_3D_STORYBOARD_REPAIR")
PROMPT_REAL_STORYBOARD_REPAIR = prompt_paths.resolve("PROMPT_REAL_STORYBOARD_REPAIR")

CAPABILITIES = [
    {
        "id": "split_script",
        "workflow_id": "script_split",
        "name": "剧本拆集",
        "desc": "按“第N集”拆分整本剧本；dry-run 只写临时目录，apply 才写正式目录。",
        "kind": "write",
        "params": [
            {
                "name": "script_path",
                "label": "剧本路径",
                "type": "path",
                "required": True,
                "default": SCRIPT_SAMPLE,
            },
            {
                "name": "drama",
                "label": "剧名",
                "type": "text",
                "required": True,
                "default": DRAMA_SAMPLE,
            },
            {
                "name": "out_dir",
                "label": "输出目录",
                "type": "path",
                "required": True,
                "default": SPLIT_SAMPLE,
            },
            {
                "name": "overwrite",
                "label": "覆盖已有分集（先自动备份）",
                "type": "bool",
                "default": False,
            },
        ],
    },
    {
        "id": "check_split",
        "workflow_id": "script_split",
        "name": "拆集质检",
        "desc": "验证分集文件命名、集号连续、逐字无损。",
        "kind": "read",
        "params": [
            {
                "name": "script_path",
                "label": "剧本路径",
                "type": "path",
                "required": True,
                "default": SCRIPT_SAMPLE,
            },
            {
                "name": "txt_dir",
                "label": "分集TXT目录",
                "type": "path",
                "required": True,
                "default": SPLIT_SAMPLE,
            },
            {
                "name": "drama",
                "label": "剧名",
                "type": "text",
                "required": True,
                "default": DRAMA_SAMPLE,
            },
        ],
    },
    {
        "id": "check_storyboard",
        "workflow_id": "storyboard_qa",
        "name": "分镜质检",
        "desc": "检查段数、镜数、台词、资产、音色、字段和禁词；只读。",
        "kind": "read",
        "params": [
            {
                "name": "storyboard_path",
                "label": "分镜TXT",
                "type": "path",
                "required": True,
                "default": STORYBOARD_SAMPLE,
            },
            {
                "name": "script_path",
                "label": "对应分集剧本",
                "type": "path",
                "required": True,
                "default": EPISODE_SAMPLE,
            },
            {
                "name": "checker",
                "label": "检查器",
                "type": "select",
                "options": [
                    {"value": "v64", "label": "仿真人 v6.4"},
                    {"value": "v1", "label": "仿真人 v1（旧）"},
                ],
                "default": "v64",
            },
            {
                "name": "assets_path",
                "label": "资产白名单（可选）",
                "type": "path",
                "required": False,
                "default": "",
            },
        ],
    },
    {
        "id": "asset_extract_3d",
        "workflow_id": "asset_extract",
        "name": "提资产 · 3D漫",
        "desc": "magpie 读整本剧本，按 V16.3 输出资产 JSON 到 staging；不直接写正式资产库。",
        "kind": "model",
        "prompt": str(PROMPT_3D_ASSET),
        "inputs": ["source_path"],
        "params": [
            {
                "name": "source_path",
                "label": "剧本路径",
                "type": "path",
                "required": True,
                "default": SCRIPT_SAMPLE,
            },
            {
                "name": "model",
                "label": "模型",
                "type": "model",
                "default": MODEL_TASK_DEFAULT_MODEL,
            },
            {
                "name": "output_name",
                "label": "输出文件名",
                "type": "text",
                "default": "资产清单_3D.json",
            },
            {
                "name": "max_tokens",
                "label": "最大输出 token",
                "type": "number",
                "default": 20000,
            },
        ],
    },
    {
        "id": "asset_extract_real",
        "workflow_id": "asset_extract",
        "name": "提资产 · 仿真人",
        "desc": "magpie 读整本剧本，按 V16.5-R 输出资产 JSON 到 staging；不直接写正式资产库。",
        "kind": "model",
        "prompt": str(PROMPT_REAL_ASSET),
        "inputs": ["source_path"],
        "params": [
            {
                "name": "source_path",
                "label": "剧本路径",
                "type": "path",
                "required": True,
                "default": SCRIPT_SAMPLE,
            },
            {
                "name": "model",
                "label": "模型",
                "type": "model",
                "default": MODEL_TASK_DEFAULT_MODEL,
            },
            {
                "name": "output_name",
                "label": "输出文件名",
                "type": "text",
                "default": "资产清单_仿真人.json",
            },
            {
                "name": "max_tokens",
                "label": "最大输出 token",
                "type": "number",
                "default": 20000,
            },
        ],
    },
    {
        "id": "storyboard_3d",
        "workflow_id": "storyboard",
        "name": "出分镜 · 3D漫",
        "desc": "magpie 读分集剧本 + 资产清单，按 v2.12 输出分镜 TXT 到 staging。",
        "kind": "model",
        "prompt": str(PROMPT_3D_STORYBOARD),
        "inputs": ["source_path", "asset_path"],
        "params": [
            {
                "name": "source_path",
                "label": "分集剧本",
                "type": "path",
                "required": True,
                "default": EPISODE_SAMPLE,
            },
            {
                "name": "asset_path",
                "label": "资产清单 JSON",
                "type": "path",
                "required": True,
                "default": ASSET_SAMPLE,
            },
            {
                "name": "model",
                "label": "模型",
                "type": "model",
                "default": MODEL_STORYBOARD_DEFAULT,
            },
            {
                "name": "output_name",
                "label": "输出文件名",
                "type": "text",
                "default": "分镜_3D.txt",
            },
            {
                "name": "max_tokens",
                "label": "最大输出 token",
                "type": "number",
                "default": 24000,
            },
        ],
    },
    {
        "id": "storyboard_real",
        "workflow_id": "storyboard",
        "name": "出分镜 · 仿真人",
        "desc": "magpie 读分集剧本 + 资产清单，按 v6.4 输出分镜 TXT 到 staging。",
        "kind": "model",
        "prompt": str(PROMPT_REAL_STORYBOARD),
        "inputs": ["source_path", "asset_path"],
        "params": [
            {
                "name": "source_path",
                "label": "分集剧本",
                "type": "path",
                "required": True,
                "default": EPISODE_SAMPLE,
            },
            {
                "name": "asset_path",
                "label": "资产清单 JSON",
                "type": "path",
                "required": True,
                "default": ASSET_SAMPLE,
            },
            {
                "name": "model",
                "label": "模型",
                "type": "model",
                "default": MODEL_STORYBOARD_DEFAULT,
            },
            {
                "name": "output_name",
                "label": "输出文件名",
                "type": "text",
                "default": "分镜_仿真人.txt",
            },
            {
                "name": "max_tokens",
                "label": "最大输出 token",
                "type": "number",
                "default": 24000,
            },
        ],
    },
    {
        "id": "repair_storyboard_3d",
        "workflow_id": "storyboard_qa",
        "name": "分镜定向修复 · 3D漫",
        "desc": "按质检问题只修复指定分镜段，输出修正后的完整分镜段。",
        "kind": "model",
        "prompt": str(PROMPT_3D_STORYBOARD_REPAIR),
        "inputs": ["source_path"],
        "params": [
            {
                "name": "source_path",
                "label": "待修复分镜段与剧本",
                "type": "path",
                "required": True,
                "default": EPISODE_SAMPLE,
            },
            {
                "name": "model",
                "label": "模型",
                "type": "model",
                "default": MODEL_TASK_DEFAULT_MODEL,
            },
            {
                "name": "output_name",
                "label": "输出文件名",
                "type": "text",
                "default": "分镜_修复.txt",
            },
            {
                "name": "max_tokens",
                "label": "最大输出 token",
                "type": "number",
                "default": 16000,
            },
        ],
    },
    {
        "id": "repair_storyboard_real",
        "workflow_id": "storyboard_qa",
        "name": "分镜定向修复 · 仿真人",
        "desc": "按质检问题只修复指定仿真人分镜段，输出修正后的完整分镜段。",
        "kind": "model",
        "prompt": str(PROMPT_REAL_STORYBOARD_REPAIR),
        "inputs": ["source_path"],
        "params": [
            {
                "name": "source_path",
                "label": "待修复分镜段与剧本",
                "type": "path",
                "required": True,
                "default": EPISODE_SAMPLE,
            },
            {
                "name": "model",
                "label": "模型",
                "type": "model",
                "default": MODEL_TASK_DEFAULT_MODEL,
            },
            {
                "name": "output_name",
                "label": "输出文件名",
                "type": "text",
                "default": "分镜_修复.txt",
            },
            {
                "name": "max_tokens",
                "label": "最大输出 token",
                "type": "number",
                "default": 16000,
            },
        ],
    },
    {
        "id": "edit_doc",
        "workflow_id": "control",
        "name": "编辑登记文档",
        "desc": "读取并编辑治理/工作流说明文档；保存走 safe_write，自动备份。",
        "kind": "edit",
        "params": [
            {
                "name": "path",
                "label": "文档路径",
                "type": "doc",
                "required": True,
                "default": "00_治理/剧目台账.md",
            }
        ],
    },
]

CAPABILITY_MAP = {item["id"]: item for item in CAPABILITIES}


def list_capabilities() -> list[dict]:
    return CAPABILITIES


def for_workflow(workflow_id: str) -> list[dict]:
    items = [
        item
        for item in CAPABILITIES
        if item["workflow_id"] == workflow_id and item["id"] != "edit_doc"
    ]
    workflow = actions.find_workflow(workflow_id)
    if workflow and workflow.get("doc"):
        items.append(
            {
                "id": f"edit_doc__{workflow_id}",
                "workflow_id": workflow_id,
                "name": "编辑说明文档",
                "desc": "读取、编辑并保存该工序的说明文档；保存自动备份。",
                "kind": "edit",
                "params": [
                    {
                        "name": "path",
                        "label": "文档路径",
                        "type": "doc",
                        "required": True,
                        "default": workflow["doc"],
                    }
                ],
            }
        )
    return items


def get(capability_id: str) -> dict | None:
    return CAPABILITY_MAP.get(capability_id)


def _with_defaults(capability: dict, args: dict) -> dict:
    merged = dict(args or {})
    for param in capability.get("params", []):
        name = param.get("name")
        if name and name not in merged and param.get("default") is not None:
            merged[name] = param["default"]
    return merged


def _resolve(raw: str) -> Path:
    path = Path(raw)
    if not path.is_absolute():
        path = WORKSPACE / path
    return path.resolve()


def _under(path: Path, roots: list[Path]) -> bool:
    for root in roots:
        try:
            path.relative_to(root.resolve())
            return True
        except ValueError:
            continue
    return False


def _require_path(raw: str, label: str, roots: list[Path], must_exist: bool = True) -> tuple[Path | None, str | None]:
    if not isinstance(raw, str):
        return None, f"{label}必须是字符串"
    if not raw:
        return None, f"{label}不能为空"
    path = _resolve(raw)
    if not _under(path, roots):
        return None, f"{label}不在允许目录内"
    if must_exist and not path.exists():
        return None, f"{label}不存在"
    return path, None


def _run(cmd: list[str], cwd: Path | None = None, timeout: int = 180) -> dict:
    env = os.environ.copy()
    env["PYTHONIOENCODING"] = "utf-8"
    env["PYTHONUTF8"] = "1"
    result = subprocess.run(
        cmd,
        cwd=str(cwd or TOOLS),
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        env=env,
        timeout=timeout,
    )
    return {
        "returncode": result.returncode,
        "stdout": result.stdout,
        "stderr": result.stderr,
    }


def _files_in(path: Path) -> list[dict]:
    if not path.exists():
        return []
    return [
        {"name": item.name, "bytes": item.stat().st_size}
        for item in sorted(path.glob("*.txt"))
    ]


def _backup_existing(out_dir: Path) -> Path | None:
    existing = list(out_dir.glob("*.txt")) if out_dir.exists() else []
    if not existing:
        return None
    stamp = time.strftime("%Y%m%d_%H%M%S")
    target = BACKUP_ROOT / stamp
    target.mkdir(parents=True, exist_ok=True)
    for item in existing:
        shutil.copy2(item, target / item.name)
    return target


def _model_key(model_id: str) -> str:
    try:
        data = json.loads(MODELS_FILE.read_text(encoding="utf-8"))
        item = next((m for m in data if m.get("id") == model_id), None)
        if item and item.get("apiKey"):
            return item["apiKey"]
    except Exception:
        pass
    return "magpie-workbuddy"


def _read_text_any(path: Path) -> str:
    if path.suffix.lower() == ".docx":
        namespace = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"
        with zipfile.ZipFile(path) as archive:
            root = ET.fromstring(archive.read("word/document.xml"))
        paragraphs = []
        for paragraph in root.iter(namespace + "p"):
            paragraphs.append(
                "".join((node.text or "") for node in paragraph.iter(namespace + "t"))
            )
        return "\n".join(paragraphs)

    raw = path.read_bytes()
    for encoding in ("utf-8-sig", "utf-8", "gbk"):
        try:
            return raw.decode(encoding)
        except UnicodeDecodeError:
            continue
    return raw.decode("utf-8", errors="replace")


def _compact_assets(path: Path) -> str:
    try:
        data = json.loads(_read_text_any(path))
    except Exception:
        return _read_text_any(path)[:120000]

    if not isinstance(data, dict):
        return json.dumps(data, ensure_ascii=False)[:120000]

    lines = []
    for category in ("人物设定", "场景设定", "道具设定"):
        for item in data.get(category, []):
            name = (
                item.get("角色名称")
                or item.get("场景名称")
                or item.get("道具名称")
                or ""
            )
            mapping = item.get("角色映射") or ""
            description = (
                item.get("外观描述")
                or item.get("场景描述")
                or item.get("道具描述")
                or ""
            )
            lines.append(f"- [{category}] {name}{mapping}：{description}")
    text = "\n".join(lines)
    return text[:120000]


def _safe_output_name(raw: str) -> str:
    name = (raw or "model_output.txt").strip()
    for char in '<>:"/\\|?*':
        name = name.replace(char, "_")
    if not Path(name).suffix:
        name += ".txt"
    return name


def _write_progress_file(
    path: str | None,
    stage: str,
    step: str,
    percent: int,
    message: str,
) -> None:
    if not path:
        return
    try:
        target = Path(path)
        target.parent.mkdir(parents=True, exist_ok=True)
        payload = {
            "stage": stage,
            "step": step,
            "percent": max(0, min(100, int(percent))),
            "message": message,
            "updated_at": time.strftime("%Y-%m-%dT%H:%M:%S"),
        }
        temp = target.with_suffix(".tmp")
        temp.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
        os.replace(temp, target)
    except Exception:
        pass


def _model_task_validator(capability: dict):
    """按工序返回校验器标识；没有对应质检脚本的能力返回 None（直接通过）。

    2026-11-27：这个函数和 `_model_task_validate` 被引用但从未定义，
    导致「提资产」「出分镜」两个核心工序直接报 NameError——
    流水线跑到第三步就断，而且错误信息是 Python 内部名字，用户看不懂。
    """
    cid = str(capability.get("id") or "")
    if cid.startswith("storyboard_") or cid.startswith("repair_storyboard_"):
        return "storyboard"
    if cid.startswith("asset_extract_"):
        return "assets"
    return None


# 与 tools/pipeline/check_storyboard.py 的硬指标保持一致。
# 模型输出不合格时，把这些具体问题拼回提示词让它自己改，
# 比让它错着落盘、等人眼捞便宜得多。
_SB_FIELDS = (
    "画面质感与风格：",
    "光影设定：",
    "场景：",
    "角色站位及装备态：",
    "镜头内容：",
)
# 「无字幕」按真实成品口径核对：正片每段是【画面零文字】，
# 文档里所有写法（画面零文字/保持无字幕/无字幕条）都算合格。
_SB_NOSUBTITLE_MARKS = ("画面零文字", "保持无字幕", "无字幕条", "无字幕")
_SB_BANNED = (
    "脚踝", "慢慢地", "缓缓地", "渐渐地", "即将", "正要", "一群人", "所有人",
    "众人", "他们", "面无表情", "眼神泛光", "目光发亮", "眼睛放光",
    "眼中闪着光", "眼底有光芒", "黑压压",
)
_SB_CLOTH = ("穿着", "身着", "身穿", "外穿", "上衣", "裤腿", "棉袄", "衬衫", "外套")


def _validate_storyboard_text(text: str) -> list[str]:
    """分镜文本的格式校验。返回问题清单（中文，可直接拼回提示词）。"""
    parts = re.split(r"(?:^|\n)分镜(\d+)\n", text)
    if len(parts) < 3:
        return [
            "没有解析到「分镜N」段落标题。必须按 `分镜1`、`分镜2`… 分段，"
            "编号独占一行，段内再写镜头与字段。"
        ]

    problems: list[str] = []
    for i in range(1, len(parts) - 1, 2):
        no, body = parts[i], parts[i + 1]
        shots = len(re.findall(r"镜头\d+，", body))
        dialogue = [x for x in re.findall(r"\{([^}]*)\}", body) if x.strip()]
        chars = sum(len(x) for x in dialogue)
        head = body.split("\n")[1] if len(body.split("\n")) > 1 else ""
        assets = head.count("@")
        missing = [f for f in _SB_FIELDS if f not in body]
        if not any(mark in body for mark in _SB_NOSUBTITLE_MARKS):
            missing.append("无字幕标记")
        plain = re.sub(r"\{[^}]*\}", "", body)

        issues: list[str] = []
        if not 3 <= shots <= 7:
            issues.append(f"镜头{shots}个（要求 3–7）")
        if len(dialogue) > 4:
            issues.append(f"台词{len(dialogue)}句（上限 4）")
        if chars > 80:
            issues.append(f"台词{chars}字（上限 80）")
        if assets > 9:
            issues.append(f"资产{assets}个（上限 9）")
        if missing:
            issues.append("缺字段：" + "、".join(m.strip("：") for m in missing))
        hit = [w for w in _SB_BANNED if w in plain]
        if hit:
            issues.append("用了禁词：" + "、".join(hit[:3]))
        cloth = [w for w in _SB_CLOTH if w in plain]
        if cloth:
            issues.append("写了服饰细节：" + "、".join(cloth[:2]))

        if issues:
            problems.append(f"分镜{no}：" + "；".join(issues))

    if len(problems) > 8:
        problems = problems[:8] + [f"…共 {len(problems)} 段有问题，先修上面这些"]
    return problems


def _validate_assets_text(text: str) -> list[str]:
    """资产清单的格式校验：必须有三大类，且不能是空壳。"""
    problems: list[str] = []
    if not text.strip():
        return ["输出为空"]
    for label in ("人物", "场景", "道具"):
        if label not in text:
            problems.append(f"缺少「{label}」这一类")
    if "{" not in text and "|" not in text:
        problems.append("没有看到结构化的清单（JSON 或表格），只像一段说明文字")
    if len(text.strip()) < 80:
        problems.append("内容过短，看起来不是完整的资产清单")
    return problems


def _model_task_validate(capability: dict, validator, content: str) -> list[str]:
    """校验模型输出，返回具体问题；空列表表示通过。"""
    text = str(content or "")
    if validator == "storyboard":
        return _validate_storyboard_text(text)
    if validator == "assets":
        return _validate_assets_text(text)
    return []


def _model_task(capability: dict, args: dict) -> dict:
    progress_path = args.get("progress_path")
    progress_stage = args.get("progress_stage") or "model"

    def mark(step: str, percent: int, message: str) -> None:
        _write_progress_file(progress_path, progress_stage, step, percent, message)

    mark("input", 8, "读取剧本与提示词")
    # 提示词允许目录：随仓库/安装包走的 prompts/ + 开发机 manju 外部副本。
    # 只认 MANJU 的话，同事机器上 prompt_paths 解析到安装目录内就会
    # 被「不在允许目录内」拦死——团队版主链路里两个模型工序全废。
    prompt_path, error = _require_path(
        capability.get("prompt", ""),
        "提示词",
        [BASE / "prompts", MANJU / "00_流程文档"],
    )
    if error:
        return {"ok": False, "error": error}

    input_paths = capability.get("inputs", [])
    source_path, error = _require_path(
        args.get("source_path", ""),
        "输入文件",
        [MANJU / "01_剧本库", MANJU / "03_分镜脚本", WORKSPACE / "_inbox"],
    )
    if error:
        return {"ok": False, "error": error}

    input_blocks = [("剧本/分集", _read_text_any(source_path))]
    world_profile = str(args.get("world_profile") or "").strip()
    if world_profile:
        input_blocks.insert(0, ("年代题材锁定（最高优先级）", world_profile))
    if "asset_path" in input_paths:
        asset_path, error = _require_path(
            args.get("asset_path", ""),
            "资产清单",
            [MANJU / "02_资产库"],
        )
        if error:
            return {"ok": False, "error": error}
        input_blocks.append(("资产清单", _compact_assets(asset_path)))
    previz_context = str(args.get("previz_context") or "").strip()
    if previz_context:
        input_blocks.append(("本集预演数据与可绑定预演资产名", previz_context))
    storyboard_reference = str(args.get("storyboard_reference") or "").strip()
    if storyboard_reference:
        input_blocks.append(("已学习分镜格式参考", storyboard_reference))

    prompt_text = _read_text_any(prompt_path)
    mark("prompt", 22, "组装提示词与输入上下文")
    model_id = args.get("model") or MODEL_TASK_DEFAULT_MODEL
    try:
        max_tokens = int(args.get("max_tokens") or 20000)
    except (TypeError, ValueError):
        max_tokens = 20000
    max_tokens = max(2000, min(max_tokens, 64000))

    sections = [
        "【任务】",
        capability.get("desc", ""),
        "严格按提示词执行，只输出最终产物，不要解释，不要输出思考过程。",
        "",
    ]
    if world_profile:
        sections.extend(
            [
                "【本剧年代题材锁定 · 优先于提示词中的自动判断】",
                world_profile,
                "",
            ]
        )
    sections.extend(
        [
        "【提示词】",
        prompt_text,
        ]
    )
    for label, text in input_blocks:
        sections.extend(["", f"【输入：{label}】", text])

    # ---------- 生成 → 格式校验 → 带反馈重试 ----------
    # 这是 workbuddy 单机流水线（comic_pipeline.py 的 gen_checked）的核心机制：
    # 模型输出先过对应质检脚本，不合格把具体问题拼回提示词再生成。
    # 工作台此前只生成一次，格式错了就错着进 staging，全靠人眼捞。
    validator = _model_task_validator(capability)
    user_sections = list(sections)
    content = ""
    feedback_lines: list[str] = []
    MAX_ATTEMPTS = 3

    for attempt in range(1, MAX_ATTEMPTS + 1):
        if feedback_lines:
            user_sections = list(sections) + [
                "",
                "【上一次输出未通过格式质检，问题如下】",
                *feedback_lines,
                "",
                "请重新生成完整产物：只修正上述问题，"
                "已经正确的对白、台词、资产映射、内容和固定尾段必须原样保留；"
                "每个分镜头必须保留对应的资产映射，不得省略。",
            ]

        body = {
            "model": model_id,
            "messages": [
                {
                    "role": "system",
                    "content": (
                        "你是漫剧生产流水线的执行模型。"
                        "严格按用户提供的提示词与输入输出最终产物；不要解释过程，不要改路径。"
                    ),
                },
                {"role": "user", "content": "\n".join(user_sections)},
            ],
            "temperature": 0.2,
            "max_tokens": max_tokens,
            "stream": False,
        }
        request = urllib.request.Request(
            model_registry.resolve(model_id)["url"],
            data=json.dumps(body, ensure_ascii=False).encode("utf-8"),
            headers={
                "Content-Type": "application/json",
                "Authorization": "Bearer " + model_registry.resolve(model_id)["api_key"],
            },
        )
        mark(
            "model",
            42 if attempt == 1 else min(42 + attempt * 8, 68),
            f"调用 {model_id}（第 {attempt}/{MAX_ATTEMPTS} 次）",
        )
        try:
            with urllib.request.urlopen(request, timeout=MODEL_TIMEOUT) as response:
                data = json.loads(response.read().decode("utf-8"))
        except urllib.error.HTTPError as exc:
            detail = exc.read().decode("utf-8", errors="replace")[:1200]
            # 强模型不可用（套餐不支持、下线、限流）时自动回退到通用默认模型。
            # 分镜默认用推理更强的模型，但那个模型是「可选增强」——
            # 不能因为它不可用就让整条流水线卡死。
            if (
                exc.code in (401, 403, 404, 429)
                and model_id != MODEL_TASK_DEFAULT_MODEL
                and attempt < MAX_ATTEMPTS
            ):
                mark("model", 46, f"{model_id} 不可用，回退到 {MODEL_TASK_DEFAULT_MODEL}")
                model_id = MODEL_TASK_DEFAULT_MODEL
                feedback_lines = []
                continue
            mark("error", 100, f"magpie HTTP {exc.code}")
            return {"ok": False, "error": f"magpie HTTP {exc.code}", "stdout": detail}
        except Exception as exc:
            mark("error", 100, f"模型调用失败：{exc}")
            return {"ok": False, "error": f"模型调用失败：{exc}"}

        mark("parse", 72, "接收模型输出，解析内容")
        choices = data.get("choices") or []
        content = (choices[0].get("message") or {}).get("content") if choices else ""
        if content:
            content = re.sub(r'(?m)^[ \t]*【提示[：:].*?】[ \t]*\r?\n?', '', content)
        if not content:
            if attempt < MAX_ATTEMPTS:
                feedback_lines = ["模型返回空内容，请输出完整产物而不是只有解释。"]
                continue
            mark("error", 100, "模型返回空内容")
            return {"ok": False, "error": "模型返回空内容", "stdout": json.dumps(data, ensure_ascii=False)[:1200]}

        # 格式校验：没有校验器的能力（如文档类）直接通过
        if validator is None:
            feedback_lines = []
            break
        mark("validate", 80, f"格式质检（第 {attempt} 轮）")
        feedback_lines = _model_task_validate(capability, validator, content)
        if not feedback_lines:
            feedback_lines = []
            break
        if attempt < MAX_ATTEMPTS:
            mark(
                "validate",
                80,
                f"质检不通过（{len(feedback_lines)} 处），正在带着问题重新生成",
            )

    if feedback_lines:
        # 三轮都不合格：照旧写 staging（不阻塞流程），但把问题带出来让人看
        mark("stage", 88, "三轮未全过，仍写入 staging 供人工确认")
    request = urllib.request.Request(
        model_registry.resolve(model_id)["url"],
        data=json.dumps(body, ensure_ascii=False).encode("utf-8"),
        headers={
            "Content-Type": "application/json",
            "Authorization": "Bearer " + model_registry.resolve(model_id)["api_key"],
        },
    )
    mark("model", 42, f"调用 {model_id}")
    try:
        with urllib.request.urlopen(request, timeout=MODEL_TIMEOUT) as response:
            data = json.loads(response.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        detail = exc.read().decode("utf-8", errors="replace")[:1200]
        mark("error", 100, f"magpie HTTP {exc.code}")
        return {"ok": False, "error": f"magpie HTTP {exc.code}", "stdout": detail}
    except Exception as exc:
        mark("error", 100, f"模型调用失败：{exc}")
        return {"ok": False, "error": f"模型调用失败：{exc}"}

    mark("parse", 72, "接收模型输出，解析内容")
    choices = data.get("choices") or []
    content = (choices[0].get("message") or {}).get("content") if choices else ""
    if content:
        content = re.sub(r'(?m)^[ \t]*【提示[：:].*?】[ \t]*\r?\n?', '', content)
    if not content:
        mark("error", 100, "模型返回空内容")
        return {"ok": False, "error": "模型返回空内容", "stdout": json.dumps(data, ensure_ascii=False)[:1200]}

    mark("stage", 88, "写入 staging 预览")
    MODEL_TASKS_DIR.mkdir(parents=True, exist_ok=True)
    stamp = time.strftime("%Y%m%d_%H%M%S")
    output = MODEL_TASKS_DIR / f"{stamp}_{_safe_output_name(args.get('output_name', ''))}"
    output.write_text(content, encoding="utf-8")
    mark("done", 100, "已生成 staging 预览")
    return {
        "ok": True,
        "apply": False,
        "model": model_id,
        "output_path": str(output),
        "chars": len(content),
        "preview": content[:4000],
        "stdout": f"已生成：{output}\n字符数：{len(content)}",
    }


def _split_script(args: dict, apply: bool) -> dict:
    script_path, error = _require_path(
        args.get("script_path", ""),
        "剧本路径",
        [MANJU / "01_剧本库"],
    )
    if error:
        return {"ok": False, "error": error}

    drama = (args.get("drama") or "").strip()
    if not drama:
        return {"ok": False, "error": "剧名不能为空"}

    out_raw = args.get("out_dir", "")
    out_dir, error = _require_path(
        out_raw,
        "输出目录",
        [MANJU / "01_剧本库"],
        must_exist=False,
    )
    if error:
        return {"ok": False, "error": error}

    if not apply:
        with tempfile.TemporaryDirectory(prefix="wf_split_") as temp:
            temp_path = Path(temp)
            run = _run(
                [
                    sys.executable,
                    str(SPLIT_SCRIPT),
                    str(script_path),
                    drama,
                    str(temp_path),
                ]
            )
            return {
                "ok": run["returncode"] == 0,
                "apply": False,
                "stdout": run["stdout"],
                "stderr": run["stderr"],
                "files": _files_in(temp_path),
                "target": str(out_dir),
            }

    existing = list(out_dir.glob("*.txt")) if out_dir.exists() else []
    if existing and not args.get("overwrite"):
        return {
            "ok": False,
            "error": "输出目录已有 TXT；要先勾选“覆盖已有分集”才会写入",
            "files": _files_in(out_dir),
        }

    backup = _backup_existing(out_dir) if existing else None
    out_dir.mkdir(parents=True, exist_ok=True)
    run = _run(
        [
            sys.executable,
            str(SPLIT_SCRIPT),
            str(script_path),
            drama,
            str(out_dir),
        ]
    )
    return {
        "ok": run["returncode"] == 0,
        "apply": True,
        "stdout": run["stdout"],
        "stderr": run["stderr"],
        "files": _files_in(out_dir),
        "target": str(out_dir),
        "backup": str(backup) if backup else None,
    }


def _check_split(args: dict) -> dict:
    script_path, error = _require_path(
        args.get("script_path", ""),
        "剧本路径",
        [MANJU / "01_剧本库"],
    )
    if error:
        return {"ok": False, "error": error}
    txt_dir, error = _require_path(
        args.get("txt_dir", ""),
        "分集TXT目录",
        [MANJU / "01_剧本库"],
    )
    if error:
        return {"ok": False, "error": error}
    drama = (args.get("drama") or "").strip()
    if not drama:
        return {"ok": False, "error": "剧名不能为空"}

    run = _run(
        [
            sys.executable,
            str(CHECK_SPLIT),
            str(script_path),
            str(txt_dir),
            drama,
        ]
    )
    return {
        "ok": run["returncode"] == 0,
        "stdout": run["stdout"],
        "stderr": run["stderr"],
    }


def _check_storyboard(args: dict) -> dict:
    storyboard, error = _require_path(
        args.get("storyboard_path", ""),
        "分镜TXT",
        [MANJU / "03_分镜脚本"],
    )
    if error:
        return {"ok": False, "error": error}
    script, error = _require_path(
        args.get("script_path", ""),
        "分集剧本",
        [MANJU / "01_剧本库"],
    )
    if error:
        return {"ok": False, "error": error}

    checker = args.get("checker") or "v64"
    if checker == "v1":
        run = _run(
            [
                sys.executable,
                str(CHECK_STORYBOARD),
                str(storyboard),
                str(script),
            ]
        )
        ok = run["returncode"] == 0 and "问题: 无" in run["stdout"]
    else:
        cmd = [
            sys.executable,
            str(CHECK_STORYBOARD_V64),
            str(storyboard),
            str(script),
        ]
        assets_raw = args.get("assets_path") or ""
        if assets_raw:
            assets, error = _require_path(
                assets_raw,
                "资产白名单",
                [MANJU / "02_资产库", MANJU / "00_流程文档"],
            )
            if error:
                return {"ok": False, "error": error}
            cmd.extend(["--assets", str(assets)])
        run = _run(cmd)
        ok = run["returncode"] == 0

    return {
        "ok": ok,
        "stdout": run["stdout"],
        "stderr": run["stderr"],
    }


def run(capability_id: str, args: dict, apply: bool = False) -> dict:
    capability = get(capability_id)
    if not capability:
        return {"ok": False, "error": "能力不存在"}
    if not isinstance(args, dict):
        return {"ok": False, "error": "args 必须是对象"}
    args = _with_defaults(capability, args)
    if capability["kind"] == "model":
        return _model_task(capability, args)
    if capability["kind"] == "edit":
        return {"ok": False, "error": "编辑能力请走文档读写接口"}
    if capability_id == "split_script":
        return _split_script(args, apply)
    if capability_id == "check_split":
        return _check_split(args)
    if capability_id == "check_storyboard":
        return _check_storyboard(args)
    return {"ok": False, "error": "能力未实现"}


