"""UI 改版视觉验证：用真实 Chrome(CDP) 截两档截图 + 导出所有 CSS 变量的计算值。

用途：token 层/换色前后，逐变量比对 + 逐像素比对，证明「改了但没走样」。
不启动服务、不改任何生产文件，只连一个已经打开的调试端口。

用法：
    py -3.12 tools/ui_capture.py --port 9222 --url http://127.0.0.1:8899/ \
        --out C:\\tmp\\ui --tag before
"""

from __future__ import annotations

import argparse
import asyncio
import base64
import json
import sys
import urllib.request
from pathlib import Path

try:
    import websockets
except ImportError:  # pragma: no cover - 依赖缺失时给明确提示
    print("需要 websockets：py -3.12 -m pip install websockets", file=sys.stderr)
    raise SystemExit(2)

VIEWPORTS = {"1440": (1440, 900), "390": (390, 844)}

VAR_DUMP_JS = """
(() => {
  const cs = getComputedStyle(document.documentElement);
  const out = {};
  // 只收集自定义属性：遍历样式表里出现过的 --xxx，
  // 再取 :root 上的计算值（会带上继承与最终覆盖结果）。
  const names = new Set();
  for (const sheet of document.styleSheets) {
    let rules;
    try { rules = sheet.cssRules; } catch (e) { continue; }
    const walk = (list) => {
      for (const rule of list) {
        if (rule.style) {
          for (const prop of rule.style) {
            if (prop.startsWith('--')) names.add(prop);
          }
        }
        if (rule.cssRules) walk(rule.cssRules);
      }
    };
    walk(rules);
  }
  for (const name of [...names].sort()) {
    out[name] = cs.getPropertyValue(name).trim();
  }
  return {
    theme: document.documentElement.dataset.theme || '(light)',
    count: Object.keys(out).length,
    vars: out,
  };
})()
"""


async def _cdp(port: int, url: str, out_dir: Path, tag: str, dark: str | None,
               only: str | None = None) -> int:
    targets = json.loads(
        urllib.request.urlopen(f"http://127.0.0.1:{port}/json/list", timeout=5).read()
    )
    page = next((t for t in targets if t.get("type") == "page"), None)
    if page is None:
        print("没有可用的页面 target", file=sys.stderr)
        return 1

    next_id = 1
    pending: dict[int, asyncio.Future] = {}

    async with websockets.connect(page["webSocketDebuggerUrl"], max_size=64 << 20) as ws:

        async def listen() -> None:
            async for raw in ws:
                msg = json.loads(raw)
                fut = pending.pop(msg.get("id"), None)
                if fut is not None and not fut.done():
                    if "error" in msg:
                        fut.set_exception(RuntimeError(msg["error"]))
                    else:
                        fut.set_result(msg.get("result", {}))

        listener = asyncio.create_task(listen())

        async def call(method: str, **params):
            nonlocal next_id
            cid = next_id
            next_id += 1
            fut = asyncio.get_running_loop().create_future()
            pending[cid] = fut
            await ws.send(json.dumps({"id": cid, "method": method, "params": params}))
            return await asyncio.wait_for(fut, timeout=30)

        async def evaluate(expr: str):
            res = await call("Runtime.evaluate", expression=expr, returnByValue=True, awaitPromise=True)
            return res.get("result", {}).get("value")

        await call("Page.enable")
        await call("Runtime.enable")
        await call("Network.enable")
        # 关缓存：连续导航同一 URL 时，避免拿到上一档的缓存/错误页
        await call("Network.setCacheDisabled", cacheDisabled=True)

        if dark is not None:
            await call("Emulation.setEmulatedMedia", features=[{"name": "prefers-color-scheme", "value": dark}])

        out_dir.mkdir(parents=True, exist_ok=True)
        summary = {}

        for name, (w, h) in VIEWPORTS.items():
            if only and name != only:
                continue
            # 每档导航前先跳到 about:blank，断开与目标服务的连接。
            # 服务端在某些 POST 提前返回时不读 body，残留请求体会拼坏下一次请求行（实测 501）。
            await call("Page.navigate", url="about:blank")
            await asyncio.sleep(0.6)
            await call(
                "Emulation.setDeviceMetricsOverride",
                width=w,
                height=h,
                deviceScaleFactor=1,
                mobile=(w < 700),
            )
            await call("Page.navigate", url=url)
            await asyncio.sleep(3.5)  # 等登录态判定与首屏渲染稳定

            probe = await evaluate(
                "(() => ({ t: document.title || '',"
                " b: (document.body ? document.body.innerText : '').slice(0, 80) }))()"
            )
            probe = probe or {}
            mark = f"{probe.get('t','')} {probe.get('b','')}"
            if "Unsupported method" in mark or "ERR_" in mark or not probe.get("t"):
                print(
                    f"[{name}] 页面无效，抓到的是错误页：{mark!r}. "
                    "请重启 Chrome 调试实例后重试。",
                    file=sys.stderr,
                )
                return 2

            # 登录遮罩在无会话时顶在最前，截图前先让它不遮住布局（只影响截图，不改磁盘）
            await evaluate(
                "(() => { const m = document.getElementById('login-modal');"
                " if (m) m.classList.add('hidden'); return true; })()"
            )
            await asyncio.sleep(0.4)

            dump = await evaluate(VAR_DUMP_JS)
            shot = await call("Page.captureScreenshot", format="png")
            png = out_dir / f"{tag}_{name}.png"
            png.write_bytes(base64.b64decode(shot["data"]))
            summary[name] = {
                "png": str(png),
                "bytes": png.stat().st_size,
                "theme": dump["theme"] if dump else "?",
                "var_count": dump["count"] if dump else 0,
            }
            if name == "1440" and dump:
                (out_dir / f"{tag}_vars.json").write_text(
                    json.dumps(dump, ensure_ascii=False, indent=2), encoding="utf-8"
                )

        listener.cancel()
        print(json.dumps(summary, ensure_ascii=False, indent=2))
    return 0


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--port", type=int, default=9222)
    ap.add_argument("--url", default="http://127.0.0.1:8898/")
    ap.add_argument("--out", default=str(Path("logs") / "ui_redesign"))
    ap.add_argument("--tag", default="shot")
    ap.add_argument("--scheme", choices=["dark", "light"], default=None)
    ap.add_argument(
        "--only", choices=["1440", "390"], default=None,
        help="只截这一档。服务端 keep-alive 未排空 POST 请求体，同进程连抓两档时第二档会 501",
    )
    args = ap.parse_args()
    return asyncio.run(_cdp(args.port, args.url, Path(args.out), args.tag, args.scheme, args.only))


if __name__ == "__main__":
    raise SystemExit(main())
