#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""提资产 / 分镜 的提示词路径：**仓库内那份优先**，开发机外部目录只作兜底。

为什么要有这个模块
------------------
这 6 份提示词原来只存在开发机的
`manju_workspace/00_流程文档/01_提示词/...` 下，安装包里一份都没有。
同事装上后点「提资产」/「分镜」会直接 FileNotFoundError——主链路里
唯一两个「靠模型出东西」的工序全废。这跟 2026-11-27 那 6 个流水线
脚本是同一个坑：开发机上有，别人机器上没有。

做法
----
`workflow_console/prompts/` 里随仓库（因而随安装包）带一份副本，
清单见 `prompts/manifest.json`（记录来源路径、字节数、sha256 前 16 位）。
解析顺序：

1. 仓库/安装目录内的 `prompts/<相对路径>` —— 存在就用它（各台机器一致）
2. 都没有才回落到 `config.MANJU/<相对路径>` —— 只服务开发机上
   「刚改了外部副本、还没同步进仓库」的临时情况

换提示词版本时：改 `prompts/` 里的文件 + 更新 `manifest.json`，
**不要只改开发机外部副本**，否则老板这台变聪明了、同事那台还是旧的。

用法
----
    import prompt_paths
    p = prompt_paths.resolve("PROMPT_3D_ASSET")        # 实际要读的那份
    p = prompt_paths.bundled("PROMPT_3D_ASSET")        # 安装目录内那份（发布校验用）
    prompt_paths.ALL_PROMPTS                           # 全部 key -> 路径
"""

from __future__ import annotations

import json
from pathlib import Path

import config


PROMPTS_DIR = Path(__file__).resolve().parent / "prompts"
MANIFEST = PROMPTS_DIR / "manifest.json"


def _load_manifest() -> dict[str, str]:
    """key -> 相对路径（相对 prompts/ 与 manju_workspace/ 都成立）"""
    try:
        data = json.loads(MANIFEST.read_text(encoding="utf-8"))
    except Exception:
        return {}
    out: dict[str, str] = {}
    for item in data.get("prompts") or []:
        key = str(item.get("key") or "").strip()
        rel = str(item.get("file") or "").strip()
        if key and rel:
            out[key] = rel
    return out


_MAP = _load_manifest()


def resolve(key: str) -> Path:
    """返回该提示词在本机上的可用路径（仓库内优先，外部兜底）。"""
    rel = _MAP.get(key)
    if not rel:
        return Path(config.MANJU) / key
    bundled_path = PROMPTS_DIR / rel
    if bundled_path.is_file():
        return bundled_path
    return Path(config.MANJU) / rel


def bundled(key: str) -> Path:
    """只要安装目录内那一份（发布校验用；外部兜底不算）。"""
    rel = _MAP.get(key, "")
    return PROMPTS_DIR / rel if rel else PROMPTS_DIR / key


ALL_PROMPTS = {key: resolve(key) for key in _MAP}
