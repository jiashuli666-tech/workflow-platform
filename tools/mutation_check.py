#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""变异检测：把关键代码故意改坏，看护栏测试会不会红。

为什么需要
----------
2026-11-27 一天之内出了两次同一类事故：

  1. tests/test_offline_reset.py 的 `_write_store` 直写生产账号，测试全绿；
  2. tests/test_sandbox_gate.py 的 `assertNotIn(parent, app)` 逻辑恒假，测试全绿。

两次都是「断言写得像在测，其实测的是别的东西」。测试条数从 40 涨到 105，
但没人验过这些测试自己有没有效。

判断一个测试有没有效，唯一可靠的办法是：**把被测行为改坏，看它红不红**。
这就是本工具做的事——对几条关键护栏各注入一个变异，跑对应测试，期望失败。
没失败的那条，说明护栏是摆设。

用法：

    py -3.12 tools/mutation_check.py

安全措施：
  - 只在 git 工作区干净时运行（有未提交改动直接拒绝，保证能干净还原）
  - 每个变异跑完立刻写回原文件，finally 兜底
  - 跑完再检查一次工作区，有残留就报错退出

退出码：0 全部护栏都抓到了变异；1 有护栏没抓到；2 工作区不干净；3 还原失败
"""
from __future__ import annotations

import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent

# 每条 = 一处「把正确行为改坏」+ 应该因此变红的测试模块
MUTATIONS = [
    {
        "name": "port_open 不再把 0.0.0.0 转成回环",
        "file": "workflow_console/server.py",
        "old": '    if target in {"", "0.0.0.0", "::", "[::]"}:\n        target = "127.0.0.1"',
        "new": '    if False:\n        target = "127.0.0.1"',
        "test": "tests.test_server_hardening",
        "why": "本机端口探测会全部误报异常（就是老板早上看到的那两个红叉）",
    },
    {
        "name": "沙箱闸门失效，寒霜路径不再被隔离",
        "file": "workflow_console/config.py",
        "old": "if _SANDBOX_MODE:",
        "new": "if False and _SANDBOX_MODE:",
        "test": "tests.test_sandbox_gate",
        "why": "测试会直接连生产寒霜库，170MB 不可再生",
    },
    {
        "name": "非回环来源也被当成本机",
        "file": "workflow_console/accounts.py",
        "old": "    if not is_loopback_source(source):\n        return False",
        "new": "    if not is_loopback_source(source):\n        return True",
        "test": "tests.test_proxy_loopback",
        "why": "反向代理后面外网任何人都能拿到所有者会话",
    },
    {
        "name": "执行器白名单失效，任意工序都能跑",
        "file": "workflow_console/pipeline.py",
        "old": (
            "    if stage not in MANUAL_STAGE_LABELS:\n"
            '        return {"ok": False, "error": "该工序不是人工确认工序"}\n'
            "    if not executors.has(stage):"
        ),
        "new": (
            "    if False:\n"
            '        return {"ok": False, "error": "该工序不是人工确认工序"}\n'
            "    if not executors.has(stage):"
        ),
        "test": "tests.test_manual_executor",
        "why": "自动链路的工序能被手动接口触发，绕过状态机",
    },
    {
        "name": "沙箱写操作不再拒绝，apply 会假装成功",
        "file": "workflow_console/hanshuang_import.py",
        "old": "def _sandbox_write_refused(op: str) -> dict:",
        "new": 'def _sandbox_write_refused(op: str) -> dict:\n    return {"ok": True}',
        "test": "tests.test_sandbox_gate",
        "why": "沙箱里 apply 会返回成功，看起来跑通了、实际生产库一个字节没动",
    },
    {
        "name": "权限表跨进程写锁失效（filelock 被跳过）",
        "file": "workflow_console/project_org.py",
        "old": '        return FileLock(str(str(PROJECT_MEMBERS_FILE) + ".lock"), timeout=FILE_LOCK_TIMEOUT)',
        "new": "        return None",
        "test": "tests.test_project_org_lock",
        "why": "服务与命令行脚本同时改权限表会各自 read-modify-write，后写的整份覆盖，成员名单丢人",
    },
    {
        "name": "权限记录塌方熔断被跳过",
        "file": "workflow_console/project_org.py",
        "old": "    if guard_shrink is not None:",
        "new": "    if False and guard_shrink is not None:",
        "test": "tests.test_project_org_guard",
        "why": "整份权限表被测试夹具覆盖时没人拦，7 个项目关系静默清零（今天三次事故的形状）",
    },
    {
        "name": "账号写入口不接塌方熔断",
        "file": "workflow_console/accounts.py",
        "old": "    if guard_shrink is not None:\n        guard_shrink(",
        "new": "    if False:\n        guard_shrink(",
        "test": "tests.test_guard_wiring",
        "why": "3 个真实账号被夹具覆盖成 1 个时不会被拦（上午那次事故）",
    },
]


def apply_mutation(text: str, old: str, new: str) -> str | None:
    """把 old 换成 new，保留文件原本的换行风格。

    Windows 仓库里有些文件是 CRLF（pipeline.py 就是），直接拿带 \\n 的
    片段匹配会全部落空——第一版变异检测就是这么漏掉第 4 条的。
    """
    uses_crlf = "\r\n" in text
    flat = text.replace("\r\n", "\n") if uses_crlf else text
    if old not in flat:
        return None
    mutated = flat.replace(old, new, 1)
    if uses_crlf:
        mutated = mutated.replace("\n", "\r\n")
    return mutated


def git_status() -> str:
    # 只看已跟踪文件：未跟踪的临时文件（别人留的 _rel.txt 之类）不影响还原
    out = subprocess.run(
        ["git", "status", "--porcelain", "--untracked-files=no"],
        cwd=str(ROOT),
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=60,
    )
    return (out.stdout or "").strip()


def run_tests(target: str) -> tuple[int, str]:
    out = subprocess.run(
        [sys.executable, "-m", "unittest", target],
        cwd=str(ROOT),
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=900,
    )
    tail = (out.stderr or "")[-600:]
    return out.returncode, tail


def main() -> int:
    if sys.platform == "win32":
        try:
            import ctypes

            ctypes.windll.kernel32.SetConsoleOutputCP(65001)
        except Exception:
            pass
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass

    dirty = git_status()
    if dirty:
        print("工作区有未提交改动，拒绝运行：")
        print(dirty[:500])
        print("\n变异会覆盖源码，必须能干净还原。先提交或暂存再跑。")
        return 2

    print(f"工作区干净，开始注入 {len(MUTATIONS)} 个变异\n")
    caught = 0
    missed: list[str] = []

    for index, item in enumerate(MUTATIONS, 1):
        path = ROOT / item["file"]
        original = path.read_bytes()
        label = f"[{index}/{len(MUTATIONS)}] {item['name']}"
        try:
            text = original.decode("utf-8")
            mutated = apply_mutation(text, item["old"], item["new"])
            if mutated is None:
                print(f"{label}\n  [跳过] 代码片段找不到，可能已被改过：{item['file']}\n")
                missed.append(item["name"] + "（片段不匹配）")
                continue
            path.write_bytes(mutated.encode("utf-8"))
            code, tail = run_tests(item["test"])
            if code != 0:
                caught += 1
                print(f"{label}\n  [抓到] {item['test']} 变红，护栏有效\n")
            else:
                missed.append(item["name"])
                print(f"{label}\n  [漏掉] {item['test']} 仍然全绿 —— 这条护栏测不出问题")
                print(f"         改坏的是：{item['why']}\n")
        finally:
            path.write_bytes(original)

    print("=" * 60)
    print(f"抓到 {caught}/{len(MUTATIONS)}")

    if git_status():
        print("\n!! 有文件没还原干净，请立刻 git status 检查")
        return 3

    if missed:
        print("\n没有被测试抓到的变异（这些护栏需要加强）：")
        for name in missed:
            print(f"  - {name}")
        return 1

    print("\n全部抓到：这几个关键护栏不是摆设。")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
