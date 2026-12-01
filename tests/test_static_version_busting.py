#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""静态资源版本号必须跟着文件走。

2026-12-01 的事故：`app.js` 已经改到 11:37，`index.html` 里还写着前一天的
`?v=20261129e`。服务端发的是新文件，浏览器按旧地址拿缓存，**点点屏幕上
新卡片一个都没有，而且不报任何错**。同一天 `dashboard.css` 也漏了一次。

所以版本号不再靠人手升：`server.index_html_bytes()` 在发页面时按文件 mtime
现算。这里钉三件事：

1. 本地的 js/css 引用会被换成文件的 mtime
2. 外链（带协议/主机）一律不碰
3. 引用了不存在的文件时原样保留，不能把页面改坏

另外扫一遍真实的 index.html：里面引用的本地文件必须都存在，
否则改名之后页面会 404 而没人发现。

运行：py -3.12 -m unittest tests.test_static_version_busting -v
"""
from __future__ import annotations

import os
import re
import sys
import tempfile
import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
CONSOLE = REPO_ROOT / "workflow_console"
if str(CONSOLE) not in sys.path:
    sys.path.insert(0, str(CONSOLE))

import server  # noqa: E402


def _refs(html: str) -> dict[str, str]:
    return {
        m.group(1): m.group(2)
        for m in re.finditer(r'(?:href|src)="([^"?]+\.(?:js|css))\?v=([^"]*)"', html)
    }


class IndexHtmlTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.web = Path(self.tmp.name)

    def tearDown(self):
        self.tmp.cleanup()

    def _touch(self, name: str, mtime: int) -> Path:
        path = self.web / name
        path.write_text("/* x */", encoding="utf-8")
        os.utime(path, (mtime, mtime))
        return path

    def test_local_refs_get_file_mtime(self):
        self._touch("app.js", 1_796_096_261)
        self._touch("dashboard.css", 1_796_095_424)
        (self.web / "index.html").write_text(
            '<link rel="stylesheet" href="dashboard.css?v=20261129a">\n'
            '<script src="app.js?v=20261129e"></script>\n',
            encoding="utf-8",
        )
        out = server.index_html_bytes(self.web).decode("utf-8")
        refs = _refs(out)
        self.assertEqual(refs["dashboard.css"], "1796095424")
        self.assertEqual(refs["app.js"], "1796096261")
        # 旧的占位版本号不能残留
        self.assertNotIn("v=20261129a", out)
        self.assertNotIn("v=20261129e", out)

    def test_external_links_untouched(self):
        self._touch("app.js", 1_796_096_261)
        (self.web / "index.html").write_text(
            '<link rel="stylesheet" href="https://cdn.example.com/x.css?v=1">\n'
            '<script src="app.js?v=old"></script>\n',
            encoding="utf-8",
        )
        out = server.index_html_bytes(self.web).decode("utf-8")
        self.assertIn("https://cdn.example.com/x.css?v=1", out)
        self.assertIn('src="app.js?v=1796096261"', out)

    def test_missing_file_keeps_original(self):
        (self.web / "index.html").write_text(
            '<script src="nope.js?v=keepme"></script>\n',
            encoding="utf-8",
        )
        out = server.index_html_bytes(self.web).decode("utf-8")
        self.assertIn('src="nope.js?v=keepme"', out)

    def test_real_index_refs_all_exist(self):
        """真实 index.html 引用的本地 js/css 必须都在 —— 改名后不能 404。"""
        real = CONSOLE / "web"
        html = (real / "index.html").read_text(encoding="utf-8")
        missing = [
            name for name in _refs(html)
            if not (real / name).is_file()
        ]
        self.assertEqual(missing, [], f"index.html 引用了不存在的文件：{missing}")

    def test_served_html_matches_mtime_for_every_ref(self):
        """真实页面上每个本地引用的版本号都要等于该文件的 mtime。"""
        real = CONSOLE / "web"
        out = server.index_html_bytes(real).decode("utf-8")
        for name, version in _refs(out).items():
            expected = int((real / name).stat().st_mtime)
            self.assertEqual(
                version, str(expected),
                f"{name} 的版本号不是文件 mtime：{version} != {expected}",
            )


if __name__ == "__main__":
    unittest.main()
