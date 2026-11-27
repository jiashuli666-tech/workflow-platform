#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""跑一遍测试，确认测试没有写坏生产数据。

为什么需要这个
--------------
2026-11-27 上午真出过事故：`tests/test_offline_reset.py` 里的辅助函数
`_write_store()` 名字像是写 sandbox，实际调的是 `accounts._save_store()`，
写的是**全局生产路径**。于是每跑一次全量测试，老板的真实账号
（3 个账号 + 2 个邀请码）就被覆盖成测试夹具。

更糟的是**测试全绿**：断言读的是 sandbox 里 copytree 复制来的副本，
被改的是生产文件，谁也看不出来。等发现时，老板已经登录不进去了。

这类问题没法靠 review 发现——它只在「跑测试」这个动作里发生，而且不报错。
所以做成闸门：跑测试前后对比生产数据文件的指纹，变了就报警并还原。

用法：

    py -3.12 tools/check_test_isolation.py            # 跑测试 + 检查隔离
    py -3.12 tools/check_test_isolation.py --no-tests # 只做快照对比（调试用）

退出码：0 测试通过且生产数据未被动过；1 有问题（已自动还原）。
"""
from __future__ import annotations

import hashlib
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DATA = ROOT / "workflow_console" / "data"

# 这些是运行时真实数据，测试绝不允许改动
# 这些是运行时真实数据，测试绝不允许改动。
# projects.json / project_members.json 是 2026-11-27 下午补进来的：
# 那一天它们各被测试写脏一次——projects.json 被追加了两个测试项目，
# project_members.json 混进了 u_test 造的 3 条孤儿记录。都是「测试全绿、
# 生产被改」，只有跑完对比指纹才发现。
PROTECTED_GLOBS = (
    "accounts.json",
    "accounts.json.bak",
    "sessions.json",
    "flow_jobs.json",
    "projects.json",
    "projects.json.bak",
    "project_members.json",
    "project_members.json.bak",
)


def external_db_paths() -> list[Path]:
    """生产寒霜库（sqlite + wal + shm）。

    为什么单独盯着它：`workflow_console/data/` 之外的重数据，原来一道闸都没有。
    测试里只要误碰一次 config.HANSHUANG_DB，写的就是老板真实那 170MB 库——
    比账号事故重得多，而且没有任何备份机制会自动兜。
    路径从 config.json 的 paths.hanshuang_db 读（和 config.py 同一来源）。
    """
    cfg = ROOT / "workflow_console" / "config.json"
    try:
        import json

        data = json.loads(cfg.read_text(encoding="utf-8"))
        raw = str((data.get("paths") or {}).get("hanshuang_db") or "").strip()
    except Exception:
        return []
    if not raw:
        return []
    base = Path(raw)
    if base.is_dir():
        base = base / "hanshuangai.db"
    return [base, Path(str(base) + "-wal"), Path(str(base) + "-shm")]


def hanshuang_running() -> bool:
    """寒霜进程在跑的时候，库文件本来就会变——那种情况不能算测试的错。"""
    if sys.platform != "win32":
        return False
    try:
        out = subprocess.run(
            ["tasklist", "/FI", "IMAGENAME eq 寒霜AI.exe", "/NH"],
            capture_output=True, text=True, encoding="utf-8", errors="replace",
            timeout=20,
        )
        return "寒霜AI.exe" in (out.stdout or "")
    except Exception:
        return False


def external_writer_running() -> list[str]:
    """除寒霜 AI 本体外，还有没有别的进程正在往寒霜库写。

    2026-11-27 13:36 真踩过：magpie 的 `hanshuang-asset-import` skill 正在对
    生产库跑 `--apply --overwrite`（project 512 退婚），wal 一直在增长。
    隔离检查把它当成「测试写坏了生产数据」，直接把发版挡下来了——
    可测试一个字节都没碰。这跟 flow_jobs.json 那条是同一个道理：
    **有已知的外部写入者时，不能把文件变化归因给测试。**

    只认寒霜AI.exe 不够：真正落库的常常是导入脚本（import_asset.py 之类）。
    这里按命令行关键词找，找到就返回命令行摘要，供人核对是谁在写。
    """
    if sys.platform != "win32":
        return []
    script = (
        "$ErrorActionPreference='SilentlyContinue';"
        "Get-CimInstance Win32_Process | "
        "Where-Object { $_.CommandLine -and "
        "($_.CommandLine -match 'import_asset|hanshuang_import|hanshuang-asset|寒霜') } | "
        "ForEach-Object { \"$($_.ProcessId)`t$($_.CommandLine)\" }"
    )
    try:
        out = subprocess.run(
            ["powershell", "-NoProfile", "-NonInteractive", "-Command", script],
            capture_output=True, text=True, encoding="utf-8", errors="replace",
            timeout=40,
        )
        lines = []
        for line in (out.stdout or "").splitlines():
            line = line.strip()
            if not line or "\t" not in line:
                continue
            pid, _, cmd = line.partition("\t")
            # 排除「查询进程」本身：它们只是命令行里带了关键词，并不写库
            # （本脚本自己的 powershell 子进程、以及别人在跑的同类查询）
            if "check_test_isolation" in cmd or "Get-CimInstance" in cmd:
                continue
            lines.append(f"{pid}  {cmd[:180]}")
        return lines
    except Exception:
        return []


def service_listening(port: int = 8898) -> bool:
    """工作台服务在不在跑。跑着的时候 flow_jobs.json 谁都能改，不能算测试的账。"""
    import socket

    for host in ("127.0.0.1", "::1"):
        try:
            with socket.create_connection((host, port), timeout=0.5):
                return True
        except OSError:
            continue
    return False


def external_snapshot() -> dict[str, tuple[int, int]]:
    """只记 mtime + 大小：170MB 的库每次跑测试都全量哈希太慢，也读不准。"""
    out: dict[str, tuple[int, int]] = {}
    for p in external_db_paths():
        try:
            st = p.stat()
        except OSError:
            continue
        out[str(p)] = (st.st_mtime_ns, st.st_size)
    return out


def external_writer_active(rounds: int = 4, interval: float = 0.8) -> bool:
    """观察几秒：这些文件自己在变，就说明有别的东西在写（不是测试）。

    为什么用「观察」而不是「进程名白名单」：2026-11-27 13:40 发版踩过——
    `config.HANSHUANG_DB` 指向的库，实际是**字字动画**在写（projects /
    script_storyboards / project_seedance_assets 这些表都是它的），进程名是
    go.py / python.exe / electron，`寒霜AI.exe` 白名单认不出来。结果字字动画
    每生成一张图，2b 就判「测试写坏了生产库」，发版被自己人挡死。

    这个库同时被两个 App 用，谁在写没法靠名字判断，只能看「现在还在不在变」。
    """
    paths = external_db_paths()
    if not paths:
        return False

    def stat_map() -> dict[str, tuple[int, int]]:
        out: dict[str, tuple[int, int]] = {}
        for p in paths:
            try:
                st = p.stat()
            except OSError:
                continue
            out[str(p)] = (st.st_mtime_ns, st.st_size)
        return out

    prev = stat_map()
    for _ in range(rounds):
        time.sleep(interval)
        cur = stat_map()
        if cur != prev:
            return True
        prev = cur
    return False


def enable_utf8_console() -> None:
    try:
        if sys.platform == "win32":
            import ctypes

            ctypes.windll.kernel32.SetConsoleOutputCP(65001)
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass


def snapshot() -> dict[str, tuple[str, bytes]]:
    """记下受保护文件的指纹和内容（内容留着，出事能立刻还原）。"""
    out: dict[str, tuple[str, bytes]] = {}
    for name in PROTECTED_GLOBS:
        p = DATA / name
        if p.is_file():
            raw = p.read_bytes()
            out[name] = (hashlib.sha256(raw).hexdigest(), raw)
    return out


def main() -> int:
    enable_utf8_console()
    run_tests = "--no-tests" not in sys.argv

    if not DATA.is_dir():
        print(f"没有 {DATA}，跳过")
        return 0

    before = snapshot()
    print(f"保护 {len(before)} 个运行时数据文件：{', '.join(sorted(before)) or '(无)'}")

    ext_before = external_snapshot()
    ext_was_running = hanshuang_running()
    ext_writers = external_writer_running()
    if ext_before:
        state = "运行中（库文件本来就会变，只提醒）" if ext_was_running else "未运行"
        print(f"同时盯着寒霜生产库 {len(ext_before)} 个文件（寒霜{state}）")
    if ext_writers:
        print(f"检测到 {len(ext_writers)} 个外部进程正在写寒霜库：")
        for line in ext_writers[:3]:
            print(f"   {line}")

    test_ok = True
    if run_tests:
        print("\n跑全量测试…")
        proc = subprocess.run(
            [sys.executable, "-m", "unittest", "discover", "-s", "tests"],
            cwd=str(ROOT), capture_output=True, text=True,
            encoding="utf-8", errors="replace",
        )
        tail = (proc.stdout or "") + (proc.stderr or "")
        for line in tail.strip().splitlines()[-8:]:
            print(f"    {line}")
        test_ok = proc.returncode == 0

    after = snapshot()
    changed = [
        name for name in set(before) | set(after)
        if before.get(name, ("", b""))[0] != after.get(name, ("", b""))[0]
    ]

    # flow_jobs.json 是 FlowCoordinator 的任务日志，**运行中的服务也在写它**：
    # 任何人（包括同事）对 8898 发起的工序请求都会往里追加一条。
    # 2026-11-27 11:45 真踩过：我在跑发版 2b 的同时，别人在对线上服务跑端到端，
    # journal 里多了一条 run_id 叫「端到端测试剧」的记录——不是测试写的，
    # 但闸门把它当成「测试改了生产数据」，并且**自动还原**了。
    # 那个还原动作比不改更糟：服务内存里还有这条任务，它下一次 _persist 又写回来，
    # 两边的状态就此分叉。
    # 所以：服务在监听时，这个文件的变化一律只提醒、不还原、不判失败。
    unattributed: list[str] = []
    if service_listening():
        unattributed = [n for n in changed if n == "flow_jobs.json"]
        changed = [n for n in changed if n not in unattributed]

    ext_after = external_snapshot()
    ext_changed = [
        path for path in set(ext_before) | set(ext_after)
        if ext_before.get(path) != ext_after.get(path)
    ]
    if ext_changed:
        print("\n!! 跑测试期间寒霜生产库变了：")
        for path in ext_changed:
            print(f"   {path}")
        ext_after_writers = external_writer_running()
        if ext_was_running or hanshuang_running():
            print(
                "   寒霜当时在运行，无法归因到测试；请人工核对这几条是否只是寒霜自己的写入。"
            )
        elif ext_writers or ext_after_writers or external_writer_active():
            print(
                "   有外部进程在写寒霜库（上面列的那些），无法归因到测试——不判失败。\n"
                "   要严格核对，先等那些进程跑完，再单独跑一次隔离检查。"
            )
        else:
            print(
                "   寒霜没在运行，也没有外部写入者，所以是测试/脚本写进去的。\n"
                "   **故意不自动还原**：170MB 的 sqlite 库直接覆盖会连 -wal 一起搞坏，\n"
                "   请从 workflow_console/data/../_备份/寒霜 里挑最近一份手工恢复。"
            )
            return 1

    if unattributed:
        print("\n提醒：跑测试期间 8898 服务在运行，下面这些文件被改过，但无法归因：")
        for name in unattributed:
            print(f"   {name}")
        print(
            "   这个文件是运行中的服务自己在写的（任何人触发的工序都会追加一条），\n"
            "   所以不还原、不判失败。要严格核对请先停服务再跑。"
        )

    if not changed:
        print("\n隔离检查：生产数据没被动过 OK")
        return 0 if test_ok else 1

    print("\n!! 测试改动了生产数据，已自动还原：")
    restored = []
    for name in changed:
        print(f"   {name}")
        if name in before:
            (DATA / name).write_bytes(before[name][1])
            restored.append(name)
        else:
            # 测试新建出来的文件，删掉
            try:
                (DATA / name).unlink()
            except OSError:
                pass
    print(f"   已还原 {len(restored)} 个文件")
    print(
        "\n原因几乎总是：测试辅助函数用了全局 accounts._save_store() / _save_sessions()，\n"
        "而它们写的是生产路径。改成直接写 sandbox 里的绝对路径。"
    )
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
