# -*- coding: utf-8 -*-
"""执行器自检。

    cd workflow_console
    python -m executors                 # 列出已接入的工序
    python -m executors subtitle --srt "D:/x/a.srt"
    python -m executors bgm --action config
    python -m executors bgm --action verify --draft "某剧第1集"
"""
from __future__ import annotations

import argparse
import json
import sys

from . import run, stages


def main() -> int:
    # Windows 控制台默认 GBK，直接 print 中文 JSON 会崩
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass

    ap = argparse.ArgumentParser(prog="executors", description="工序执行器自检")
    ap.add_argument("stage", nargs="?", help="工序 id；不给则列出全部")
    ap.add_argument("--run-id", default="__selftest__")
    ap.add_argument("--srt", default="")
    ap.add_argument("--action", default="")
    ap.add_argument("--draft", default="")
    ap.add_argument("--plan", default="")
    ap.add_argument("--drafts", default="")
    args = ap.parse_args()

    if not args.stage:
        print("已接入的工序执行器：")
        for item in stages():
            print(f"  {item['stage']:12s} {item['label']}")
        return 0

    options = {}
    for key in ("srt", "action", "draft", "plan", "drafts"):
        value = getattr(args, key)
        if value:
            options[key] = value

    # 自检时给一个空 state，执行器要能自己处理「没有流水线状态」
    result = run(args.stage, args.run_id, {"paths": {}}, **options)
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0 if result.get("ok") else 1


if __name__ == "__main__":
    sys.exit(main())
