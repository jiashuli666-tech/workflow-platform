#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""一条命令走完发版流程，把「靠人记步骤」变成「机器卡关」。

背景：这份工作台的安装包 payload 是手工复制进源码目录的，而且它在 .gitignore 里，
所以 git 永远不会提醒你「源码改了、安装包里还是旧的」。已经因此出过两次事故：
装完起不来、装的是前天的代码。规矩写在文档里没人看，所以做成脚本。

七个步骤，任何一步不过就停，不会带着问题上线：

    1. sync    源码 -> 安装包 payload（清垃圾、补缺失）
    2. check   语法 / 缺失模块 / 源码与 payload 漂移 / 垃圾文件，必须 0 阻塞
    2b. 测试   跑全量测试，并确认测试没写坏生产数据
    3. restart 重启 8898，让服务跑上新代码
    4. smoke   冒烟测试：服务活着、前端与源码一致、跑的是当前提交、鉴权拦截生效
    5. build   打包 EXE + 安装器 + 刷新更新清单
    6. fresh   模拟一台空机器：安装包里自带的脚本真的能跑（发给团队前必过）
    7. gui     真的启动打好的两个 exe，确认界面渲染出来了

用法：

    py -3.12 tools/release_flow.py verify     # 1~4，只验证不打包（日常用这个）
    py -3.12 tools/release_flow.py release    # 1~7，完整出包
    py -3.12 tools/release_flow.py check      # 只跑第 2 步

    --no-restart   跳过重启（服务不想被打断时用，但 smoke 会提示版本不一致）
    --no-fresh     跳过空机器验证（不建议：发给团队前必须过）
    --no-gui       打包后不启动 exe 验证界面（会短暂弹出窗口）
    --base URL     smoke 用的服务地址

注意：restart 会短暂中断正在使用工作台的人。脚本会在停之前检查有没有在跑的流水线任务，
有的话直接退出，不硬停。
"""
from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
TOOLS = ROOT / "tools"
CONSOLE = ROOT / "workflow_console"
DEFAULT_BASE = "http://127.0.0.1:8898"

sys.path.insert(0, str(TOOLS))


def enable_utf8_console() -> None:
    try:
        if sys.platform == "win32":
            import ctypes

            ctypes.windll.kernel32.SetConsoleOutputCP(65001)
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass


def step(title: str) -> None:
    print(f"\n{'=' * 60}\n>>> {title}\n{'=' * 60}")


def ok(msg: str = "") -> None:
    print(f"    通过{'：' + msg if msg else ''}")


def bad(msg: str) -> None:
    print(f"    失败：{msg}")


def http_json(url: str, timeout: float = 10.0) -> dict:
    try:
        with urllib.request.urlopen(url, timeout=timeout) as resp:
            return json.loads(resp.read().decode("utf-8"))
    except Exception:
        return {}


def busy_runs(base: str) -> list[str]:
    """有没有正在跑的流水线任务。读不到就当没有（不阻塞发版）。"""
    try:
        import urllib.request as u

        with u.urlopen(base + "/api/health", timeout=3) as resp:
            resp.read()
    except Exception:
        return []  # 服务没起，谈不上有任务
    # /api/pipeline/runs 需要登录，匿名读不到；退而看日志里最近有没有任务开始
    log = ROOT / "logs" / "workflow_console.log"
    if not log.exists():
        return []
    try:
        tail = log.read_text(encoding="utf-8", errors="replace").splitlines()[-400:]
    except Exception:
        return []
    running = []
    for line in tail:
        low = line.lower()
        if "run start" in low or "开始执行" in line:
            running.append(line.strip()[:120])
    return running[-3:]


def step_sync() -> bool:
    step("1 同步源码到安装包 payload")
    import release_check

    rc = release_check.cmd_sync()
    if rc != 0:
        bad("同步后 payload 自检不通过，见上面的缺失模块")
        return False
    ok()
    return True


def step_check(allow_dirty: bool = False) -> bool:
    step("2 发布体检（必须 0 阻塞）")
    import release_check

    rc = release_check.cmd_check(allow_dirty=allow_dirty)
    if rc != 0:
        bad("有阻塞项，修完再发版")
        return False
    ok("0 阻塞项")
    return True


def source_fingerprint() -> dict[str, tuple[int, int]]:
    """工作区源码文件的 (mtime_ns, size) 指纹。

    为什么需要：2026-11-27 发版时 2b 随机红了 3 次（跑 5 次红 3 次），
    单跑又是绿的。根因不是测试坏，是**别人同时在改文件**——守卫扫到写了一半的
    文件，或者 payload 同步时源码已经变了。这种红会让人以为测试有问题，
    更糟的是有人会「重跑一下绿了就算过」，把真问题重跑没了。
    """
    out: dict[str, tuple[int, int]] = {}
    roots = (ROOT / "workflow_console", ROOT / "tests", ROOT / "tools")
    for base in roots:
        if not base.is_dir():
            continue
        for path in base.rglob("*.py"):
            if "__pycache__" in path.parts:
                continue
            try:
                st = path.stat()
            except OSError:
                continue
            out[str(path.relative_to(ROOT))] = (st.st_mtime_ns, st.st_size)
    return out


def step_test_isolation() -> bool:
    """跑一遍测试，确认测试没写坏生产数据。

    2026-11-27 真出过事故：测试辅助函数调了全局 _save_store()，每跑一次测试
    就把老板的真实账号覆盖成夹具，而测试全绿（断言读的是 sandbox 副本）。
    这个检查跑测试前后对比生产数据指纹，变了就报警并自动还原。

    另外对比源码指纹：测试期间如果有别人的改动落地，这次结果就不可信——
    绿了可能是运气，红了可能是扫到半截文件。两种情况都要说清楚，不能让人猜。
    """
    step("2b 测试隔离检查（跑一遍测试，确认没写坏生产数据）")
    before = source_fingerprint()
    rc = subprocess.run(
        [sys.executable, str(TOOLS / "check_test_isolation.py")],
        cwd=str(ROOT),
    ).returncode
    after = source_fingerprint()

    touched = sorted(
        name for name in set(before) | set(after)
        if before.get(name) != after.get(name)
    )
    if touched:
        print(f"    注意：2b 期间有 {len(touched)} 个源码文件发生变化：")
        for name in touched[:6]:
            print(f"      {name}")
        if len(touched) > 6:
            print(f"      … 还有 {len(touched) - 6} 个")

    if rc != 0:
        if touched:
            bad(
                "测试没过，而且这期间有人改了源码——结果不可信。"
                "等对方提交、工作区安静后重跑，别直接判定测试坏了"
            )
        else:
            bad("测试有问题，或测试改动了生产数据（已自动还原）。修完再发版")
        return False

    if touched:
        print(
            "    提醒：这次是绿的，但期间有并发改动。要严格确认请等安静后重跑一次。"
        )
    ok()
    return True


def step_restart(base: str) -> bool:
    step("3 重启 8898 服务")
    running = busy_runs(base)
    if running:
        bad("检测到可能有任务在跑，为安全起见不重启。最近日志：")
        for line in running:
            print(f"      {line}")
        print("    确认没任务后重跑，或加 --no-restart 跳过重启")
        return False

    pid = listening_pid()
    if pid:
        print(f"    停止旧进程 {pid}")
        try:
            subprocess.run(
                ["taskkill", "/PID", str(pid), "/F"],
                capture_output=True,
                timeout=20,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
        except Exception as exc:
            bad(f"停不掉旧进程：{exc}")
            return False
        for _ in range(20):
            time.sleep(0.25)
            if not listening_pid():
                break

    print("    启动新进程")
    rc = subprocess.run(
        [sys.executable, str(CONSOLE / "start_background.py")],
        cwd=str(CONSOLE),
        capture_output=True,
        timeout=90,
    ).returncode
    if rc != 0:
        bad("start_background.py 启动失败")
        return False
    if not http_json(base + "/api/health").get("ok"):
        bad("服务起来了但健康检查不通")
        return False
    ok(f"已重启，{base}")
    return True


def listening_pid() -> int | None:
    """8898 的监听进程号。找不到返回 None。"""
    try:
        out = subprocess.run(
            [
                "powershell", "-NoProfile", "-Command",
                "(Get-NetTCPConnection -LocalPort 8898 -State Listen -ErrorAction SilentlyContinue "
                "| Select-Object -First 1).OwningProcess",
            ],
            capture_output=True,
            text=True,
            timeout=25,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        ).stdout.strip()
        return int(out) if out.isdigit() else None
    except Exception:
        return None


def step_smoke(base: str) -> bool:
    step("4 冒烟测试")
    rc = subprocess.run(
        [sys.executable, str(TOOLS / "smoke_test.py"), "--base", base],
        cwd=str(ROOT),
    ).returncode
    if rc != 0:
        bad("冒烟测试没过，不要打包")
        return False
    ok()
    return True


def step_fresh_install() -> bool:
    """打完包后，模拟一台全新机器，确认装上去真能用。

    老板要把工作台发给团队成员，每人装自己电脑上。这台机器上有的外部目录
    （manju_workspace 等）别人没有，所以「在开发机上能跑」不等于「装上去能跑」。
    2026-11-27 踩过：拆集/质检脚本指向 MANJU 外部副本，别人装上第一步就断。
    """
    step("6 空机器验证（模拟同事装在自己电脑上）")
    rc = subprocess.run(
        [sys.executable, str(TOOLS / "check_fresh_install.py")],
        cwd=str(ROOT),
    ).returncode
    if rc != 0:
        bad("这个包在全新机器上跑不起来，别发给团队")
        return False
    ok()
    return True


def step_real_install() -> bool:
    """6b 用安装包里那份嵌入式 Python 验一次真实安装布局。

    v1.0.5 发给同事后才发现「所有人都装不上」：安装器引用未定义变量、
    装进去的 Python 缺 Pillow。当时上面第 6 步是绿的 —— 因为它用的是
    开发机上完整的 Python，不是包里那份嵌入版。

    这一步只用包里解压出来的 python.exe 启动，缺库、._pth 路径不对都会立刻红。
    """
    step("6b 真实安装布局（用包里那份嵌入式 Python 启动）")
    rc = subprocess.run(
        [sys.executable, str(TOOLS / "check_real_install.py")],
        cwd=str(ROOT),
    ).returncode
    if rc != 0:
        bad("包里那份 Python 起不来 —— 同事装上就是双击没反应")
        return False
    ok()
    return True


def step_build() -> bool:
    step("5 打包 EXE + 安装器")
    import release_check

    rc = release_check.cmd_build()
    if rc != 0:
        bad(f"打包失败，退出码 {rc}")
        return False
    ok()
    return True


def step_gui() -> bool:
    """打完包真的启动一次，确认界面能打开。

    这一步是今晚最缺的：语法、测试、接口全绿，但 exe 双击可能根本打不开。
    只有真的启动它、看到窗口里有内容，才算数。会短暂弹出窗口，验完自动关。
    两个 exe 都要验——设备客户端是给别人电脑用的，坏了在老板这台看不出来。
    """
    step("7 启动打好的 exe 验证界面（会弹出窗口，每个约 15 秒后自动关闭）")
    print("    即将弹出两个程序窗口，这是验证步骤，不是出错。")
    print("    请别手动关它们——关掉了会被判成「界面打不开」，脚本会自动关闭。")
    print("    不想弹窗：加 --no-gui（但这样就等于放弃了这层保护）。")
    targets = (
        ("workbench_desktop_build/WorkFlowWorkbench.exe", "WorkFlow 工作台"),
        ("device_client_build/WorkFlowDeviceClient.exe", "设备客户端"),
    )
    for exe, title in targets:
        print(f"\n>>> {Path(exe).name}")
        res = subprocess.run(
            [sys.executable, str(TOOLS / "verify_exe.py"),
             "--exe", exe, "--title", title, "--wait", "40"],
            cwd=str(ROOT),
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
        )
        # 把子进程输出打回日志：发版记录里要留下「窗口多大、内容丰富度多少」的证据
        for line in (res.stdout or "").splitlines():
            print(f"    {line}")
        if res.returncode != 0:
            for line in (res.stderr or "").splitlines():
                print(f"    {line}")
            bad(f"{Path(exe).name} 打不开或界面没渲染，不要发布")
            return False
    ok()
    return True


LOCK = ROOT / ".release_flow.lock"


def _pid_alive(pid: int) -> bool:
    try:
        out = subprocess.run(
            ["tasklist", "/FI", f"PID eq {pid}", "/NH"],
            capture_output=True, text=True, timeout=10,
        ).stdout
        return str(pid) in (out or "")
    except Exception:
        return False


class FlowLock:
    """同一时间只允许一个人跑发版流程。

    九个 agent 共用一个目录，两个人同时 release 会同时写同一批 exe，
    打包中途被对方覆盖，最后得到「清单哈希和 exe 对不上」的怪包。
    这个已经真实发生过一次（读清单的几秒内 exe 时间戳就变了）。

    用 .release_flow.lock 占位，内容写 PID。占位进程已经死了就自动接管，
    不会因为上次崩溃把所有人永久锁在门外。
    """

    def __init__(self, what: str = "发版流程") -> None:
        self.what = what
        self.held = False

    def __enter__(self) -> "FlowLock":
        for _ in range(2):
            try:
                fd = os.open(str(LOCK), os.O_CREAT | os.O_EXCL | os.O_WRONLY)
                os.write(fd, f"{os.getpid()} {int(time.time())}".encode())
                os.close(fd)
                self.held = True
                return self
            except FileExistsError:
                raw = ""
                try:
                    raw = LOCK.read_text().strip()
                except Exception:
                    pass
                parts = raw.split()
                try:
                    old = int(parts[0]) if parts else 0
                except ValueError:
                    old = 0
                if old and _pid_alive(old):
                    waited = ""
                    if len(parts) > 1:
                        try:
                            secs = int(time.time()) - int(parts[1])
                            waited = f"，已跑了 {secs // 60} 分 {secs % 60} 秒"
                        except ValueError:
                            pass
                    raise SystemExit(
                        f"另一个人正在跑{self.what}（PID {old}{waited}），等它跑完再来。\n"
                        f"确认是卡死的残留，就删掉 {LOCK}"
                    )
                try:
                    LOCK.unlink()
                except OSError:
                    pass
        raise SystemExit(f"拿不到锁：{LOCK}")

    def __exit__(self, *exc) -> None:
        if self.held:
            try:
                LOCK.unlink()
            except OSError:
                pass


def main() -> int:
    enable_utf8_console()
    ap = argparse.ArgumentParser(description="WorkFlow 发版流程")
    ap.add_argument("cmd", choices=["check", "verify", "release"])
    ap.add_argument("--base", default=DEFAULT_BASE)
    ap.add_argument("--no-restart", action="store_true", help="跳过重启服务")
    ap.add_argument("--no-gui", action="store_true", help="打包后不启动 exe 验证界面")
    ap.add_argument("--no-fresh", action="store_true", help="跳过空机器验证（不建议：发给团队前必须过）")
    ap.add_argument("--allow-dirty", action="store_true", help="工作区有未提交改动也放行（包里的内容不对应任何提交，慎用）")
    ap.add_argument("--no-tests", action="store_true", help="跳过测试隔离检查（不建议）")
    args = ap.parse_args()

    started = time.time()
    print(f"发版流程：{args.cmd}    仓库 {ROOT.name}")

    if args.cmd == "check":
        return 0 if step_check(allow_dirty=args.allow_dirty) else 1

    with FlowLock("发版流程"):
        return _run(args, started)


def _run(args, started: float) -> int:
    if not step_sync():
        return 1
    if not step_check(allow_dirty=args.allow_dirty):
        return 1
    if not args.no_tests and not step_test_isolation():
        return 1
    if args.no_restart:
        print("\n    已跳过重启（--no-restart），smoke 可能报版本不一致")
    elif not step_restart(args.base):
        return 1
    if not step_smoke(args.base):
        return 1
    if args.cmd == "release":
        if not step_build():
            return 1
        if not args.no_fresh and not step_fresh_install():
            return 1
        if not args.no_fresh and not step_real_install():
            return 1
        if args.no_gui:
            print("\n    已跳过界面验证（--no-gui）")
        elif not step_gui():
            return 1

    print(f"\n{'=' * 60}")
    print(f"全部通过，耗时 {time.time() - started:.0f}s")
    if args.cmd == "verify":
        print("这是验证模式，没有打包。要出包用 release。")
        try:
            import release_check

            stale = release_check.check_artifacts()
            if any("落后" in line for line in stale):
                print("\n注意：源码已验证，但安装包里的 exe 是旧的：")
                for line in stale:
                    print(f"  {line}")
                print("  要更新安装包，跑：py -3.12 tools/release_flow.py release")
        except Exception:
            pass
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
