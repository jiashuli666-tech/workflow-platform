# -*- coding: utf-8 -*-
"""J 块稳定性回归：全功能回归清单 20261201 的 J1–J4。

只读工具，不 import 任何生产模块、不写生产数据：
  J1   连续探测 /api/health + 统计日志里 "Bad request syntax" 的增量
  HEAT J1 的负载证据：同一时间窗口里到底有没有真实页面心跳（presence）
       —— 没人访问时「0 新增」天然成立，那种绿不算数
  HB   主动用 chunked 发 presence，再在同连接发 GET，验证不粘连
       （今天「模型列表消失」的根因路径；未登录请求，不写数据）
  J2   并发 3 个请求（首页 / 健康检查）互不影响
  J3   免密相关的只读检查（会话表、local_trust.key）+ 重启步骤提示
  J4   子进程跑全量 unittest，比对跑前跑后生产数据指纹

用法：
    py -3.12 tools/check_stability.py                  # 快速：J1 跑 5 分钟
    py -3.12 tools/check_stability.py --minutes 30     # J1 跑满 30 分钟（清单口径）
    py -3.12 tools/check_stability.py --minutes 1      # 冒烟自测
    py -3.12 tools/check_stability.py --no-tests       # 跳过 J4（省时间）
    py -3.12 tools/check_stability.py --port 8898

J3 的重启真验不在本脚本里自动做（停生产服务风险太高），脚本只做只读检查并打印手工步骤。
退出码：0 全部 PASS；1 有 FAIL。
"""

from __future__ import annotations

import argparse
import json
import os
import re
import socket
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
from collections import Counter
from datetime import datetime, timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
LOG_FILE = ROOT / "logs" / "workflow_console.log"
DATA_DIR = ROOT / "workflow_console" / "data"

# 这些文件是运行时状态，跑测试前后必须逐字节不变（J4 判据）
PROD_FILES = [
    DATA_DIR / "accounts.json",
    DATA_DIR / "sessions.json",
    DATA_DIR / "project_members.json",
    ROOT / "workflow_console" / "projects.json",
]

BAD_REQUEST_MARK = b"Bad request syntax"
PROBE_INTERVAL = 20  # 秒


def enable_utf8_console() -> None:
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")
        except Exception:
            pass


def http_get(port: int, path: str, timeout: float = 8.0):
    """返回 (status, body_bytes, 耗时秒)。带 Connection: close，避免 keep-alive 干扰测量。"""
    url = f"http://127.0.0.1:{port}{path}"
    req = urllib.request.Request(url, headers={"Connection": "close"})
    started = time.time()
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        body = resp.read()
        return resp.status, body, time.time() - started


def count_bad_requests(path: Path, tail_bytes: int = 8 * 1024 * 1024):
    """只读日志尾部，数 "Bad request syntax" 出现次数。文件不存在返回 None。"""
    if not path.exists():
        return None
    try:
        with path.open("rb") as fh:
            fh.seek(0, os.SEEK_END)
            size = fh.tell()
            fh.seek(max(0, size - tail_bytes))
            return fh.read().count(BAD_REQUEST_MARK)
    except OSError:
        return None


def prod_fingerprint() -> dict:
    out = {}
    for path in PROD_FILES:
        if path.exists():
            st = path.stat()
            out[str(path.relative_to(ROOT))] = (st.st_size, st.st_mtime_ns)
        else:
            out[str(path.relative_to(ROOT))] = None
    return out


def fmt_seconds(sec: float) -> str:
    sec = int(round(sec))
    return f"{sec // 60} 分 {sec % 60} 秒" if sec >= 60 else f"{sec} 秒"


LINE_TS = re.compile(r"^(\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2})")


# ---------------------------------------------------------------- HEAT（J1 的负载证据）


def run_heat(minutes: float, port: int):
    """统计最近 N 分钟日志里到底有没有人访问。

    为什么需要这一项：J1 的「畸形请求 0 新增」在没人打开页面时天然成立，
    那种绿什么都不证明（今天群里已经踩过两次「没人用所以没报错」）。
    必须在同一窗口里看到 /api/team/presence 心跳，J1 的结论才算数。
    """
    cutoff = datetime.now() - timedelta(minutes=max(minutes, 1.0))
    files = sorted(LOG_FILE.parent.glob("workflow_console.log*"))
    counts = Counter()
    bad = 0
    lines = 0
    last_ts = None
    unreadable = []

    for path in files:
        if not path.is_file():
            continue
        try:
            with path.open("r", encoding="utf-8", errors="replace") as fh:
                for line in fh:
                    match = LINE_TS.match(line)
                    if not match:
                        continue
                    try:
                        ts = datetime.strptime(match.group(1), "%Y-%m-%d %H:%M:%S")
                    except ValueError:
                        continue
                    if ts < cutoff:
                        continue
                    lines += 1
                    last_ts = ts if last_ts is None or ts > last_ts else last_ts
                    if "Bad request syntax" in line:
                        bad += 1
                    elif "/api/team/presence" in line:
                        counts["presence"] += 1
                    elif "/api/agent/models" in line:
                        counts["models"] += 1
                    elif "/api/health" in line:
                        counts["health"] += 1
                    elif "/api/project" in line or 'GET /api/projects' in line:
                        counts["project"] += 1
        except OSError as exc:
            unreadable.append(f"{path.name}: {exc}")

    detail = [
        f"窗口 {int(minutes)} 分钟，读 {len(files)} 个日志文件、{lines} 行",
        f"presence {counts['presence']} · health {counts['health']} · "
        f"models {counts['models']} · 项目接口 {counts['project']}",
        f"畸形请求 {bad}",
    ]
    if last_ts is not None:
        detail.append(f"最新一条 {last_ts:%H:%M:%S}")
    if unreadable:
        detail.append("读取失败：" + "；".join(unreadable))

    if lines == 0:
        return "FAIL", "；".join(detail + ["窗口内日志一条都没有 → 服务没在记录，J1 结论不可信"])
    if counts["presence"] == 0 and counts["health"] == 0:
        return "FAIL", "；".join(detail + ["窗口内没有任何请求 → 没人访问，J1 的 0 新增不算数"])
    if counts["presence"] == 0:
        return "WARN", "；".join(detail + ["没有 presence 心跳 → 只有探测流量，长连接未被真实页面验证"])
    if bad > 0:
        return "FAIL", "；".join(detail)
    return "PASS", "；".join(detail + ["有心跳、无畸形请求，J1 的结论站得住"])


# ---------------------------------------------------------------- HB（主动 chunked 粘连探测）


def run_heartbeat(port: int, rounds: int = 3):
    """像浏览器一样用 chunked 发 presence，再在同一连接上发 GET。

    今天模型列表消失的根因就是这条路径：chunked 的 body 没被读走，
    长度行粘到下一个请求上，GET 被解析成畸形请求（501 / Bad request syntax）。
    服务端现在对 chunked 的处理是「读不了就主动断连」，所以连接被关是**预期**，
    判据只有一条：响应里不许出现畸形请求的痕迹。
    """
    payload = json.dumps({"project_id": "", "activity": "stability probe"}).encode("utf-8")
    chunk = b"%x\r\n%s\r\n0\r\n\r\n" % (len(payload), payload)
    bad_marks = (b"Unsupported method", b"Bad request syntax")
    detail = []
    ok = True

    for i in range(rounds):
        data = b""
        try:
            sock = socket.create_connection(("127.0.0.1", port), timeout=8)
        except OSError as exc:
            ok = False
            detail.append(f"第 {i + 1} 轮连接失败：{exc}")
            continue
        try:
            sock.sendall(
                b"POST /api/team/presence HTTP/1.1\r\n"
                b"Host: 127.0.0.1\r\n"
                b"Content-Type: application/json\r\n"
                b"Transfer-Encoding: chunked\r\n\r\n"
                + chunk
                + b"GET /api/health HTTP/1.1\r\nHost: 127.0.0.1\r\nConnection: close\r\n\r\n"
            )
            while True:
                try:
                    part = sock.recv(65536)
                except OSError:
                    break
                if not part:
                    break
                data += part
                if len(data) > 8192:
                    break
        finally:
            try:
                sock.close()
            except OSError:
                pass

        head = data[:220].decode("latin-1", "replace").replace("\r\n", " ")
        if any(mark in data for mark in bad_marks):
            ok = False
            detail.append(f"第 {i + 1} 轮出现畸形响应：{head[:130]}")
            continue
        if b" 401 " in data[:40] or b" 200 " in data[:40]:
            detail.append(f"第 {i + 1} 轮 clean（首个响应 {head.split(' ')[1] if ' ' in head else '?'}）")
        elif data:
            detail.append(f"第 {i + 1} 轮 clean（{head[:70]}）")
        else:
            detail.append(f"第 {i + 1} 轮 clean（连接被服务端主动关闭，符合 chunked 预期）")

    return ("PASS" if ok else "FAIL"), "；".join(detail)


# ---------------------------------------------------------------- J1


def run_j1(port: int, minutes: float):
    if minutes <= 0:
        return "SKIP", "minutes<=0，跳过 J1"

    before = count_bad_requests(LOG_FILE)
    started = time.time()
    deadline = started + minutes * 60
    next_tick = started
    probes = 0
    fails = 0
    chunked_probes = 0
    max_latency = 0.0
    last_report = started

    while time.time() < deadline:
        probes += 1
        try:
            status, _body, latency = http_get(port, "/api/health")
            max_latency = max(max_latency, latency)
            if status != 200:
                fails += 1
                print(f"  [探测失败] 第 {probes} 次 status={status}", flush=True)
        except Exception as exc:  # noqa: BLE001 - 探测本身要吞掉所有异常
            fails += 1
            print(f"  [探测失败] 第 {probes} 次 {type(exc).__name__}: {exc}", flush=True)

        # 每 5 轮插一次 chunked 探测：没人开页面时，J1 也不是空跑——
        # 自己造出「会崩的那种请求」（今天的 501 / '2c' 粘连就是这条路径）。
        if probes % 5 == 0:
            hb_status, hb_detail = run_heartbeat(port, rounds=1)
            chunked_probes += 1
            if hb_status != "PASS":
                fails += 1
                print(f"  [chunked 探测失败] 第 {probes} 次探测：{hb_detail}", flush=True)

        now = time.time()
        if now - last_report >= 300:  # 每 5 分钟报一次进度
            elapsed = now - started
            print(
                f"  [J1 进度] 已跑 {fmt_seconds(elapsed)} / {fmt_seconds(minutes * 60)}，"
                f"探测 {probes} 次、失败 {fails} 次、最大延迟 {max_latency:.2f}s",
                flush=True,
            )
            last_report = now

        next_tick += PROBE_INTERVAL
        gap = next_tick - time.time()
        if gap > 0:
            time.sleep(min(gap, max(0.0, deadline - time.time())))

    after = count_bad_requests(LOG_FILE)
    elapsed = time.time() - started

    detail = [
        f"跑 {fmt_seconds(elapsed)}，探测 {probes} 次（含 {chunked_probes} 次 chunked），"
        f"失败 {fails} 次，最大延迟 {max_latency:.2f}s"
    ]
    if before is None or after is None:
        detail.append("日志不存在，无法统计畸形请求（不计 FAIL）")
        log_ok = None
    else:
        delta = after - before
        if delta > 0:
            detail.append(f"畸形请求 +{delta}（{before} → {after}）")
            log_ok = False
        elif delta < 0:
            detail.append(f"日志疑似轮转（{before} → {after}），畸形请求判定跳过")
            log_ok = None
        else:
            detail.append(f"畸形请求 0 新增（全文 {after} 条，均为存量）")
            log_ok = True

    if probes == 0:
        return "FAIL", "；".join(detail + ["一次探测都没跑完"])
    if fails > 0:
        return "FAIL", "；".join(detail + [f"{fails}/{probes} 次探测失败"])
    if log_ok is False:
        return "FAIL", "；".join(detail)
    return "PASS", "；".join(detail)


# ---------------------------------------------------------------- J2


def run_j2(port: int):
    paths = ["/", "/api/health", "/api/health"]
    results: dict[int, tuple] = {}
    lock = threading.Lock()

    def worker(idx: int, path: str) -> None:
        try:
            status, body, latency = http_get(port, path, timeout=15)
            with lock:
                results[idx] = ("ok", status, len(body), latency)
        except Exception as exc:  # noqa: BLE001
            with lock:
                results[idx] = ("err", type(exc).__name__, str(exc), 0.0)

    threads = [threading.Thread(target=worker, args=(i, p), daemon=True) for i, p in enumerate(paths)]
    started = time.time()
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=30)
    total = time.time() - started

    detail = []
    ok = True
    slowest = 0.0
    for i, path in enumerate(paths):
        row = results.get(i)
        if row is None:
            detail.append(f"{path}: 线程超时未返回")
            ok = False
            continue
        if row[0] != "ok":
            detail.append(f"{path}: {row[1]} {row[2]}")
            ok = False
            continue
        if row[1] != 200:
            detail.append(f"{path}: status={row[1]}")
            ok = False
            continue
        slowest = max(slowest, row[3])

    detail.append(f"3 个并发请求共 {total:.2f}s，最慢单个 {slowest:.2f}s")
    # 并发如果被串行化，总耗时会接近三个之和；健康检查应远小于 3 倍最慢值
    if ok and total > slowest * 3 + 3:
        ok = False
        detail.append("疑似被串行化（总耗时超过最慢单个的 3 倍 + 3s）")
    return ("PASS" if ok else "FAIL"), "；".join(detail)


# ---------------------------------------------------------------- J3


def run_j3_readonly(port: int):
    detail = []
    ok = True

    try:
        status, body, _ = http_get(port, "/api/health")
        detail.append(f"/api/health status={status}")
        if status != 200:
            ok = False
    except Exception as exc:  # noqa: BLE001
        detail.append(f"/api/health 失败：{type(exc).__name__}")
        ok = False

    key_file = DATA_DIR / "local_trust.key"
    if key_file.exists():
        detail.append(f"local_trust.key 在（{key_file.stat().st_size} 字节）")
    else:
        detail.append("local_trust.key 缺失 → 免密不可用，重启后所有人要重新登录")
        ok = False

    sessions_file = DATA_DIR / "sessions.json"
    live = 0
    total = 0
    if not sessions_file.exists():
        detail.append("sessions.json 不存在 → 当前没有任何登录会话")
    else:
        try:
            raw = json.loads(sessions_file.read_text(encoding="utf-8"))
        except Exception as exc:  # noqa: BLE001
            detail.append(f"sessions.json 解析失败：{type(exc).__name__}")
            raw = None
        if isinstance(raw, dict):
            items = raw.get("sessions") or []
            now = time.time()
            for item in items if isinstance(items, list) else []:
                total += 1
                if not isinstance(item, dict):
                    continue
                exp = item.get("expires_ts") or item.get("expires_at") or 0
                if isinstance(exp, str):
                    continue  # 字符串时间不猜，只统计总数
                try:
                    if float(exp) > now:
                        live += 1
                except (TypeError, ValueError):
                    pass
            detail.append(f"sessions.json 会话 {total} 条、未过期 {live} 条")
            if total and live == 0:
                ok = False
                detail.append("有会话但全部过期 → 重启后需要重新登录")

    detail.append("重启真验需手工：重启后浏览器直接进工作台、不问密码，即为 PASS")
    return ("PASS" if ok else "FAIL"), "；".join(detail)


# ---------------------------------------------------------------- J4


def run_j4(expect_min: int = 280):
    before = prod_fingerprint()
    print("  [J4] 正在跑全量 unittest（约 1–2 分钟）…", flush=True)
    cmd = [sys.executable, "-m", "unittest", "discover", "-s", "tests"]
    try:
        proc = subprocess.run(
            cmd, cwd=str(ROOT), capture_output=True, text=True,
            encoding="utf-8", errors="replace", timeout=1800,
        )
    except subprocess.TimeoutExpired:
        return "FAIL", "unittest 超时（1800s）"
    output = (proc.stdout or "") + (proc.stderr or "")
    after = prod_fingerprint()

    ran = None
    match = re.search(r"Ran (\d+) tests?", output)
    if match:
        ran = int(match.group(1))

    detail = []
    ok = True
    if ran is None:
        ok = False
        detail.append("没解析到 Ran N tests，测试没真正跑起来")
    else:
        detail.append(f"Ran {ran} tests")
        if ran < expect_min:
            ok = False
            detail.append(f"少于清单口径 {expect_min} 条")

    if proc.returncode != 0:
        ok = False
        tail = [line for line in output.strip().splitlines() if line.strip()][-6:]
        detail.append("退出码 " + str(proc.returncode) + "：" + " | ".join(tail))
    else:
        detail.append("exit 0")

    changed = [k for k in before if before.get(k) != after.get(k)]
    if changed:
        ok = False
        detail.append("生产数据被改动：" + "、".join(changed))
    else:
        detail.append(f"生产数据 {len(before)} 个文件指纹不变")
    return ("PASS" if ok else "FAIL"), "；".join(detail)


# ---------------------------------------------------------------- main


def main() -> int:
    enable_utf8_console()
    parser = argparse.ArgumentParser(description="J 块稳定性回归（J1–J4）")
    parser.add_argument("--port", type=int, default=8898, help="服务端口，默认 8898")
    parser.add_argument("--minutes", type=float, default=5.0, help="J1 连续探测分钟数，默认 5；清单口径是 30")
    parser.add_argument("--no-tests", action="store_true", help="跳过 J4 全量测试")
    parser.add_argument("--expect-tests", type=int, default=280, help="J4 期望的最小测试条数，默认 280")
    parser.add_argument("--only", default="", help="只跑某项，如 --only J2")
    args = parser.parse_args()

    wanted = args.only.strip().upper()
    results: list[tuple[str, str, str]] = []

    def should(key: str) -> bool:
        return not wanted or wanted == key

    print(f"仓库根：{ROOT}")
    print(f"服务端口：{args.port}   J1 时长：{args.minutes} 分钟")
    print("=" * 66, flush=True)

    if should("J1"):
        print(f"[J1] 连续 {args.minutes} 分钟探测，每 {PROBE_INTERVAL}s 一次…", flush=True)
        status, detail = run_j1(args.port, args.minutes)
        results.append(("J1", status, detail))
        print(f"[J1] {status}  {detail}", flush=True)

    if should("HEAT"):
        heat_window = args.minutes + 5 if args.minutes > 0 else 30
        print(f"[HEAT] 统计最近 {heat_window:g} 分钟的真实访问（J1 的负载证据）…", flush=True)
        status, detail = run_heat(heat_window, args.port)
        results.append(("HEAT", status, detail))
        print(f"[HEAT] {status}  {detail}", flush=True)

    if should("HB"):
        print("[HB] 主动 chunked 粘连探测（3 轮，未登录请求，不写数据）…", flush=True)
        status, detail = run_heartbeat(args.port, rounds=3)
        results.append(("HB", status, detail))
        print(f"[HB] {status}  {detail}", flush=True)

    if should("J2"):
        print("[J2] 3 个并发请求…", flush=True)
        status, detail = run_j2(args.port)
        results.append(("J2", status, detail))
        print(f"[J2] {status}  {detail}", flush=True)

    if should("J3"):
        print("[J3] 免密只读检查…", flush=True)
        status, detail = run_j3_readonly(args.port)
        results.append(("J3", status, detail))
        print(f"[J3] {status}  {detail}", flush=True)

    if should("J4") and not args.no_tests:
        status, detail = run_j4(args.expect_tests)
        results.append(("J4", status, detail))
        print(f"[J4] {status}  {detail}", flush=True)

    print("=" * 66)
    fails = [r for r in results if r[1] == "FAIL"]
    for key, status, detail in results:
        print(f"{key}  {status}  {detail}")
    print("=" * 66)
    if not results:
        print("没有跑任何项，检查 --only 参数")
        return 1
    if fails:
        print(f"结论：{len(fails)} 项 FAIL，不能打包")
        return 1
    warns = [r for r in results if r[1] == "WARN"]
    if warns:
        print(f"结论：{len(results)} 项中 {len(warns)} 项 WARN（不阻塞，但必须在群里说明原因）")
        return 0
    print(f"结论：{len(results)} 项全部 PASS")
    return 0


if __name__ == "__main__":
    sys.exit(main())
