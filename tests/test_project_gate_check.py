#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""check_project_gate.py 自身的测试。

为什么需要
----------
2026-11-27 一天内同一个病犯了三次：断言写得像在测，实际测的是别的东西
（`_write_store` 写生产、沙箱断言恒假、CRLF 让变异检测假通过）。

所以这个检查工具也必须先证明「它抓得住漏网」，否则它报 OK 只是因为它没在看。
这里用构造的 server.py 片段，逐条断言：
  1. 带 run_id 且不在前缀表 → 报漏网
  2. 带 run_id 且在前缀表 → 不报
  3. 按 project_id 但不在前缀表 → 单独高亮（最隐蔽那类）
  4. 全局域（账号/团队/模型）带 id → 不报
  5. 不带任何 id 的路由 → 不报
  6. 真 server.py：路由数 145、需过闸 87（数字变了就说明代码改了，得重新核对）

运行：
    py -3.12 -m unittest tests.test_project_gate_check -v
"""
from __future__ import annotations

import sys
import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO_ROOT / "tools"))

import check_project_gate as G  # noqa: E402

SAMPLE_NO_PREFIX = '''
class H:
    def do_GET(self):
        if parsed.path == "/api/pipeline/state":
            query = parse_qs(parsed.query)
            run_id = (query.get("id") or [""])[0]
            self.send_json(pipeline.state(run_id))
            return
        if parsed.path == "/api/projects/open":
            payload = self.read_json_body()
            project = projects.get_project(payload.get("project_id", ""))
            self.send_json(result)
            return
        if parsed.path == "/api/team/summary":
            payload = self.read_json_body()
            user_id = payload.get("id", "")
            self.send_json(accounts.list_team(token))
            return
        if parsed.path == "/api/health":
            self.send_json({"ok": True})
            return
'''

SAMPLE_WITH_PREFIX = '''
PROJECT_SCOPED_PREFIXES = (
    "/api/pipeline/",
    "/api/asset_gen/",
)
class H:
    def do_GET(self):
        if parsed.path == "/api/pipeline/state":
            query = parse_qs(parsed.query)
            run_id = (query.get("id") or [""])[0]
            self.send_json(pipeline.state(run_id))
            return
        if parsed.path == "/api/projects/open":
            payload = self.read_json_body()
            project = projects.get_project(payload.get("project_id", ""))
            self.send_json(result)
            return
'''


class ExtractionTest(unittest.TestCase):
    def test_finds_routes_and_id_kinds(self) -> None:
        routes = {r["path"]: r["id"] for r in G.extract_routes(SAMPLE_NO_PREFIX)}
        self.assertEqual(routes["/api/pipeline/state"], G.ID_RUN)
        self.assertEqual(routes["/api/projects/open"], G.ID_PROJECT)
        self.assertEqual(routes["/api/team/summary"], G.ID_RUN, "payload.get('id') 归为 run_id 一类")
        self.assertEqual(routes["/api/health"], G.ID_NONE)

    def test_reads_prefix_table(self) -> None:
        prefixes, note = G.extract_prefixes(SAMPLE_WITH_PREFIX)
        self.assertEqual(prefixes, ("/api/pipeline/", "/api/asset_gen/"))
        self.assertIn("2", note)

    def test_missing_prefix_table_is_reported(self) -> None:
        prefixes, note = G.extract_prefixes(SAMPLE_NO_PREFIX)
        self.assertEqual(prefixes, ())
        self.assertIn("没有", note)

    def test_global_domain_detected(self) -> None:
        self.assertTrue(G.is_global("/api/team/summary"))
        self.assertTrue(G.is_global("/api/account/profile"))
        self.assertFalse(G.is_global("/api/pipeline/state"))
        self.assertFalse(G.is_global("/api/projects/open"))


class CoverageJudgementTest(unittest.TestCase):
    """核心：漏网必须被抓到，覆盖到的不能误报。"""

    def test_uncovered_run_id_route_is_a_leak(self) -> None:
        routes = G.extract_routes(SAMPLE_WITH_PREFIX)
        prefixes, _ = G.extract_prefixes(SAMPLE_WITH_PREFIX)
        needs = [r for r in routes if r["id"] in (G.ID_RUN, G.ID_PROJECT) and not G.is_global(r["path"])]
        leaks = [r["path"] for r in needs if not G.covered(r["path"], prefixes)]
        self.assertIn("/api/pipeline/state", [r["path"] for r in needs])
        self.assertNotIn("/api/pipeline/state", leaks, "在前缀表里不该算漏网")
        self.assertIn("/api/projects/open", leaks, "按 project_id 又不在前缀表，必须报漏")

    def test_global_route_excluded_from_gate(self) -> None:
        routes = G.extract_routes(SAMPLE_NO_PREFIX)
        needs = [r["path"] for r in routes
                 if r["id"] in (G.ID_RUN, G.ID_PROJECT) and not G.is_global(r["path"])]
        self.assertNotIn("/api/team/summary", needs, "全局域不该进待办清单")
        self.assertIn("/api/pipeline/state", needs)


class GateCoverageTest(unittest.TestCase):
    """闸挂载检查：这是 2026-11-27 真漏过的地方，必须能抓出来。"""

    GOOD = '''
class H:
    def project_gate(self, pid: str, write: bool = False) -> bool:
        try:
            project_org.require(uid, pid, role, write=write)
            return True
        except project_org.ProjectAccessError as exc:
            self.send_json({"error": exc.message}, exc.status)
            return False

    def gate_by_id(self, parsed) -> bool:
        payload = self.read_json_body()
        rid = payload.get("id") or (parse_qs(parsed.query).get("id") or [""])[0]
        pid = run_project_map().get(rid, "")
        if not pid:
            return True
        return self.project_gate(pid, write=True)

    def do_GET(self):
        if not self.gate_by_id(parsed):
            return
        self.send_json({})

    def do_POST(self):
        if not self.gate_by_id(parsed):
            return
        self.send_json({})
'''

    GET_ONLY = '''
class H:
    def gate_by_id(self, parsed) -> bool:
        rid = (parse_qs(parsed.query).get("id") or [""])[0]
        pid = run_project_map().get(rid, "")
        if not pid:
            return True
        try:
            project_org.require(uid, pid, role)
            return True
        except project_org.ProjectAccessError as exc:
            return False

    def do_GET(self):
        if not self.gate_by_id(parsed):
            return

    def do_POST(self):
        self.send_json({})
'''

    UNUSED = '''
class H:
    def project_gate(self, pid: str, write: bool = False) -> bool:
        project_org.require(uid, pid, role, write=write)
        return True

    def do_GET(self):
        self.send_json({})

    def do_POST(self):
        self.send_json({})
'''

    def test_good_gate_passes(self) -> None:
        info = G.gate_coverage(self.GOOD)
        self.assertTrue(info["get"], "do_GET 挂了闸")
        self.assertTrue(info["post"], "do_POST 也挂了闸")
        self.assertTrue(info["reads_body"], "闸读了 POST body")
        self.assertEqual(info["unused"], [])

    def test_get_only_gate_detected(self) -> None:
        """只挂 GET 不挂 POST —— 这就是真漏洞的形态。"""
        info = G.gate_coverage(self.GET_ONLY)
        self.assertTrue(info["get"])
        self.assertFalse(info["post"], "应该认出 do_POST 没挂")
        self.assertFalse(info["reads_body"], "应该认出闸不读 body")

    def test_unused_gate_detected(self) -> None:
        """定义了闸但一处没调用——看起来有闸，实际没人用。"""
        info = G.gate_coverage(self.UNUSED)
        self.assertIn("project_gate", info["unused"])
        self.assertFalse(info["get"] or info["post"])

    def test_real_server_post_gate_state(self) -> None:
        """真 server.py：POST 必须挂闸。

        2026-11-27 16:10 实测过漏洞：GET 被拦 404，POST 用 body 的 run_id 却
        返回 200 + 完整数据（POST /api/voice/status 拿到了 private 项目的 state）。
        当时这条断言写成 assertFalse，用来锁住「缺陷还在」这个事实——修好后
        它会红，提醒把断言反过来。

        现在闸补上了（check_any_access 直接调 project_org.require，do_GET 和
        do_POST 都挂），断言翻成 assertTrue：以后谁把 POST 的闸拆了，立刻红。
        """
        source = G.SERVER.read_text(encoding="utf-8")
        info = G.gate_coverage(source)
        self.assertGreater(info["body_route_count"], 50, "从 body 取 id 的接口应该很多")
        self.assertTrue(info["post"], "do_POST 没挂项目闸——66 个接口可绕过权限")
        self.assertTrue(info["reads_body"], "POST 闸必须读 body 才能拿到自带 run_id 的接口")


class RealServerTest(unittest.TestCase):
    """对着真 server.py 数一遍。数字变了说明接口改了，工具或文档要跟着更新。"""

    @classmethod
    def setUpClass(cls) -> None:
        cls.source = G.SERVER.read_text(encoding="utf-8")
        cls.routes = G.extract_routes(cls.source)

    def test_route_count_matches_known(self) -> None:
        uniq = {r["path"] for r in self.routes}
        # 145 -> 149：2026-11-27 16:40 加了 4 个项目级路由
        #   GET  /api/project/members
        #   POST /api/project/visibility
        #   POST /api/project/members/role
        #   POST /api/project/members/remove
        # 这个数字变了就说明接口增删了，要回来确认新接口有没有过闸。
        # 149 -> 151：定点邀请两条（members/invite 带 project_id 过闸、
        # invite/answer 带 invite_id 由 accounts 自己校验归属）。
        self.assertEqual(len(self.routes), 152, "路由总数变了，重新核对文档里的数字")
        self.assertEqual(len(uniq), 150, "去重后路由数变了")

    def test_gate_worklist_size(self) -> None:
        # 86 而不是 87：第一版固定看 14 行，把 `/api/projects`、`/api/pipeline/runs`
        # 这两个列表接口误算成带 id 的（看到下个路由的 payload.get("id")），
        # 同时漏掉了 `/api/pipeline/manual/executor`（它自己就有 payload.get("id")，
        # 但紧接着是 previz_batch/start，14 行窗口没覆盖到）。
        # 改成「截到下一个路由为止」后：误报 2 个去掉、漏网 1 个抓到，净 86。
        # 86 -> 89：上面那 4 个项目级路由里，3 个带 project_id 需要过闸
        # （members 是 GET + query 的 pid，不走 id，所以没算进来）。
        needs = {r["path"] for r in self.routes
                 if r["id"] in (G.ID_RUN, G.ID_PROJECT) and not G.is_global(r["path"])}
        # 89 -> 90：新增 POST /api/project/members/invite（body 带 project_id）。
        # invite/answer 带的是 invite_id，工具不把它算进 needs——那道闸在
        # accounts.answer_direct_invite 里按 target_user_id 判归属。
        self.assertEqual(len(needs), 91, "需要过闸的接口数变了")

    def test_executor_route_is_gated(self) -> None:
        """/api/pipeline/manual/executor 是执行器入口，必须带 run_id 过闸。

        不过闸的后果：拿到别人的 run_id 就能对别人的项目跑执行器，
        而 delivery_pack / release 会扫描全部项目并输出名字、集数、成片大小。
        第一版检查工具就因为固定窗口漏了它。
        """
        by_path = {r["path"]: r for r in self.routes}
        self.assertEqual(by_path["/api/pipeline/manual/executor"]["id"], G.ID_RUN)

    def test_list_routes_are_declared(self) -> None:
        """列表接口必须登记在 LIST_ROUTES 里，否则工具不知道要查过滤。"""
        paths = {r["path"] for r in self.routes}
        for path in G.LIST_ROUTES:
            with self.subTest(path=path):
                self.assertIn(path, paths, "登记的列表接口在 server.py 里找不到，清单过时了")

    def test_style_domain_is_not_globally_exempt(self) -> None:
        """风格域里有按 run_id 的接口，不能整体豁免——这是定稿里的错。

        /api/style?id= 和 /api/style/file?id= 传的就是 run_id，
        pipeline.style_file_path(run_id, name) 按 run_id 找垫图目录。
        """
        style_run = {r["path"] for r in self.routes
                     if r["path"].startswith("/api/style") and r["id"] == G.ID_RUN}
        self.assertIn("/api/style/file", style_run)
        self.assertIn("/api/style", style_run)
        self.assertGreaterEqual(len(style_run), 5, "按 run_id 的风格接口至少有 5 个")

    def test_projects_open_carries_project_id(self) -> None:
        """/api/projects/open 按 project_id 打开目录，必须过闸。"""
        by_path = {r["path"]: r for r in self.routes}
        self.assertEqual(by_path["/api/projects/open"]["id"], G.ID_PROJECT)


if __name__ == "__main__":
    unittest.main(verbosity=2)
