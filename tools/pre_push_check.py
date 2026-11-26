#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""pre-push 体检：推代码前只查两件最便宜、最确定的事。

只做两件事，别的都不做：
  [1] 语法：所有 .py 能不能编译
  [2] 缺模块：import 了自己人但文件不存在（装完必崩的那类错误）

故意不查的：
  · payload 漂移 —— payload 在 .gitignore 里，开发期前端一改就漂移，
    装上去等于天天拦人。归零是发版时才做的事，交给 release_flow.py verify。
  · 单元测试 —— 太慢，且每个人的本地环境不同，容易误拦。

设计原则：宁可漏拦，不可误拦。
  脚本自己出任何意外（读不到文件、Python 版本怪、超时）一律放行，
  因为「全队推不上去」的代价远大于「偶尔漏一个语法错误」。

手动跑：
    py -3.12 tools/pre_push_check.py

逃生口（hook 拦了但你知道没问题）：
    git push --no-verify
"""
from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SRC = ROOT / "workflow_console"


def enable_utf8_console() -> None:
    try:
        if sys.platform == "win32":
            import ctypes

            ctypes.windll.kernel32.SetConsoleOutputCP(65001)
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass


def main() -> int:
    enable_utf8_console()
    try:
        sys.path.insert(0, str(ROOT / "tools"))
        import release_check
    except Exception:
        return 0  # 体检脚本自己导不进来，放行

    try:
        syntax = release_check.compile_all(SRC)
    except Exception:
        syntax = []
    if syntax:
        print("推送被拦下：有语法错误", file=sys.stderr)
        for item in syntax[:10]:
            print(f"  {item}", file=sys.stderr)
        return 1

    try:
        missing = release_check.local_module_problems(SRC)
    except Exception:
        missing = []
    if missing:
        print("推送被拦下：import 了不存在的本地模块（装完会起不来）", file=sys.stderr)
        for item in missing[:10]:
            print(f"  {item}", file=sys.stderr)
        return 1

    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except SystemExit:
        raise
    except Exception:
        # 任何意外都放行，绝不因为体检脚本自身故障卡住全队
        raise SystemExit(0)
