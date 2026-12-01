#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""提示词版本台账 / 快照 / 回滚的实跑用例。

守的是四条语义（WorkBuddy 那套规程的口径）：

1. 先快照后改：切换前必须留下 before 现场，回滚能把字节原样退回去
2. 台账只追加：回滚不删不改旧记录，只追加一条 rollback
3. 预览不写盘：dry-run 只返回差异
4. 防静默覆盖：现行文件在上次切换后被手工改过时，rollback 默认拒绝

全部在 tempfile 沙盒里跑，不碰生产 prompts/ 和 data/；setUpModule 里
改完路径当场断言落在临时目录下（单跑本文件也不会写生产）。
"""
from __future__ import annotations

import json
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

REPO_ROOT = Path(__file__).resolve().parent.parent
CONSOLE = REPO_ROOT / "workflow_console"
if str(CONSOLE) not in sys.path:
    sys.path.insert(0, str(CONSOLE))

import prompt_versions  # noqa: E402

SANDBOX = Path(tempfile.mkdtemp(prefix="wf_prompt_versions_test_"))
PROMPTS = SANDBOX / "prompts"
VERSIONS = SANDBOX / "prompt_versions"


def setUpModule() -> None:
    PROMPTS.mkdir(parents=True, exist_ok=True)
    live_rel = "00_流程文档/01_提示词/演示提示词_v1.2.txt"
    live = PROMPTS / live_rel
    live.parent.mkdir(parents=True, exist_ok=True)
    live.write_text("第一行\n旧规则 A\n旧规则 B\n", encoding="utf-8")
    manifest = {
        "note": "测试用清单",
        "prompts": [
            {
                "key": "PROMPT_DEMO",
                "file": live_rel,
                "bytes": live.stat().st_size,
                "sha256": "",
                "version": "1.2",
            },
            {
                "key": "PROMPT_OTHER",
                "file": "00_流程文档/01_提示词/另一份_v9.0.txt",
                "bytes": 0,
                "sha256": "",
            },
        ],
    }
    (PROMPTS / "manifest.json").write_text(
        json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    prompt_versions.PROMPTS_DIR = PROMPTS
    prompt_versions.MANIFEST = PROMPTS / "manifest.json"
    prompt_versions.VERSIONS_ROOT = VERSIONS

    # 当场断言：任何路径都不许落在生产目录
    for path in (prompt_versions.PROMPTS_DIR, prompt_versions.MANIFEST, prompt_versions.VERSIONS_ROOT):
        assert str(path).lower().startswith(str(SANDBOX).lower()), f"沙盒没生效：{path}"


tearDownModule = lambda: None  # noqa: E731


class PromptVersionsTest(unittest.TestCase):
    def setUp(self) -> None:
        reset_sandbox()

    def test_list_shows_current_version(self) -> None:
        items = {row["key"]: row for row in prompt_versions.list_prompts()}
        self.assertEqual(items["PROMPT_DEMO"]["version"], "1.2")
        self.assertTrue(items["PROMPT_DEMO"]["exists"])
        # 没有 version 字段时从文件名解析（另一份_v9.0）
        self.assertEqual(items["PROMPT_OTHER"]["version"], "9.0")

    def test_register_does_not_touch_live_file(self) -> None:
        before = q_live().read_bytes()
        new_file = SANDBOX / "v1.3.txt"
        new_file.write_text("第一行\n新规则 A\n旧规则 B\n", encoding="utf-8")
        result = prompt_versions.register("PROMPT_DEMO", "1.3", str(new_file), actor="测试", note="登记")
        self.assertTrue(result["ok"])
        self.assertEqual(q_live().read_bytes(), before, "登记阶段不许改现行文件")
        self.assertIn("1.3", prompt_versions.history("PROMPT_DEMO")["available"])

    def test_content_returns_live_text(self) -> None:
        result = prompt_versions.content("PROMPT_DEMO")
        self.assertTrue(result["ok"])
        self.assertEqual(result["version"], "1.2")
        self.assertIn("旧规则 A", result["text"])
        self.assertEqual(result["sha256"], prompt_versions._sha256(q_live().read_bytes())[:16])
        with self.assertRaises(KeyError):
            prompt_versions.content("PROMPT_NOPE")

    def test_preview_is_dry_run(self) -> None:
        self._register_v13()
        before = q_live().read_bytes()
        result = prompt_versions.preview("PROMPT_DEMO", "1.3")
        self.assertTrue(result["ok"])
        self.assertFalse(result["same"])
        self.assertEqual(result["added_lines"], 1)
        self.assertEqual(result["removed_lines"], 1)
        self.assertTrue(result["diff"])
        self.assertEqual(q_live().read_bytes(), before, "预览不许写盘")

    def test_apply_writes_snapshot_live_and_ledger(self) -> None:
        self._register_v13()
        old_bytes = q_live().read_bytes()
        result = prompt_versions.apply("PROMPT_DEMO", "1.3", actor="点点", note="启用")
        self.assertTrue(result["ok"])
        self.assertNotEqual(q_live().read_bytes(), old_bytes)
        self.assertIn("新规则 A", q_live().read_text(encoding="utf-8"))
        entry = prompt_versions._entry(prompt_versions.load_manifest(), "PROMPT_DEMO")
        self.assertEqual(entry["version"], "1.3")
        self.assertEqual(entry["sha256"], prompt_versions._sha256(q_live().read_bytes())[:16])
        snapshot = VERSIONS / result["snapshot"]
        self.assertTrue((snapshot / "before.txt").is_file())
        self.assertTrue((snapshot / "after.txt").is_file())
        self.assertEqual((snapshot / "before.txt").read_bytes(), old_bytes)
        records = prompt_versions.history("PROMPT_DEMO")["records"]
        self.assertEqual(records[-1]["type"], "apply")
        self.assertEqual(records[-1]["actor"], "点点")
        self.assertEqual((records[-1]["from"], records[-1]["to"]), ("1.2", "1.3"))

    def test_rollback_restores_exact_bytes_and_appends_only(self) -> None:
        self._register_v13()
        original = q_live().read_bytes()
        prompt_versions.apply("PROMPT_DEMO", "1.3", actor="点点")
        ledger_before = q_ledger().read_text(encoding="utf-8")

        result = prompt_versions.rollback("PROMPT_DEMO", actor="点点", note="退回")
        self.assertTrue(result["ok"])
        self.assertEqual(q_live().read_bytes(), original, "回滚必须字节级还原")
        entry = prompt_versions._entry(prompt_versions.load_manifest(), "PROMPT_DEMO")
        self.assertEqual(entry["version"], "1.2")

        ledger_after = q_ledger().read_text(encoding="utf-8")
        self.assertTrue(ledger_after.startswith(ledger_before), "台账只许追加，不许改写旧行")
        self.assertGreater(len(ledger_after), len(ledger_before))
        self.assertEqual(json.loads(ledger_after.splitlines()[-1])["type"], "rollback")

    def test_rollback_refuses_when_live_edited_after_apply(self) -> None:
        self._register_v13()
        prompt_versions.apply("PROMPT_DEMO", "1.3", actor="点点")
        q_live().write_text("手改的内容，没登记\n", encoding="utf-8")
        with self.assertRaises(RuntimeError):
            prompt_versions.rollback("PROMPT_DEMO")
        # force 才放行
        result = prompt_versions.rollback("PROMPT_DEMO", force=True)
        self.assertTrue(result["ok"])

    def test_apply_rejects_unknown_version_and_same_version(self) -> None:
        with self.assertRaises(KeyError):
            prompt_versions.apply("PROMPT_DEMO", "9.9")
        self._register_v13()
        prompt_versions.apply("PROMPT_DEMO", "1.3")
        with self.assertRaises(ValueError):
            prompt_versions.apply("PROMPT_DEMO", "1.3")

    def test_bad_keys_rejected(self) -> None:
        for bad in ("../etc", "PROMPT/DEMO", "", "A B"):
            with self.assertRaises(ValueError):
                prompt_versions.preview(bad, "1.0")
        with self.assertRaises(ValueError):
            prompt_versions.preview("PROMPT_DEMO", "../1.0")

    def test_verify_catches_tampered_version_file(self) -> None:
        self._register_v13()
        prompt_versions.apply("PROMPT_DEMO", "1.3")
        target = prompt_versions._version_file("PROMPT_DEMO", "1.3")
        target.write_text("被篡改\n", encoding="utf-8")
        result = prompt_versions.verify()
        self.assertFalse(result["ok"])
        self.assertTrue(any("1.3" in item for item in result["problems"]))

    # -- helpers ---------------------------------------------------------
    def _register_v13(self) -> None:
        new_file = SANDBOX / "v1.3.txt"
        new_file.write_text("第一行\n新规则 A\n旧规则 B\n", encoding="utf-8")
        prompt_versions.register("PROMPT_DEMO", "1.3", str(new_file), actor="测试")


class _FakeHandler:
    """只实现 prompt_versions 用到的四个方法，模拟 server.py 的 Handler。"""

    def __init__(self, actor: dict | None = None, body: dict | None = None):
        self.sent: list[tuple[int, dict]] = []
        self._actor = actor or {}
        self._body = body or {}

    def send_json(self, payload, status=200, headers=None):
        self.sent.append((status, payload))

    def read_json_body(self):
        return self._body

    def actor(self):
        return self._actor


class PromptVersionsHttpTest(unittest.TestCase):
    """HTTP 适配层：路由分发、未登录/只读角色拦截。"""

    def setUp(self) -> None:
        reset_sandbox()

    def test_get_content(self) -> None:
        handler = _FakeHandler()
        parsed = SimpleNamespace(path="/api/prompts/content", query="name=PROMPT_DEMO")
        self.assertTrue(prompt_versions.handle_get(handler, parsed))
        status, payload = handler.sent[-1]
        self.assertEqual(status, 200)
        self.assertIn("旧规则 A", payload["text"])

    def test_get_unknown_name_returns_400(self) -> None:
        handler = _FakeHandler()
        parsed = SimpleNamespace(path="/api/prompts/versions", query="name=PROMPT_NOPE")
        self.assertTrue(prompt_versions.handle_get(handler, parsed))
        status, payload = handler.sent[-1]
        self.assertEqual(status, 400)
        self.assertFalse(payload["ok"])

    def test_post_blocked_for_viewer(self) -> None:
        handler = _FakeHandler(actor={"role": "viewer", "username": "lucky"},
                               body={"name": "PROMPT_DEMO", "version": "1.3"})
        parsed = SimpleNamespace(path="/api/prompts/apply", query="")
        self.assertTrue(prompt_versions.handle_post(handler, parsed))
        status, payload = handler.sent[-1]
        self.assertEqual(status, 403)
        self.assertFalse(payload["ok"])
        self.assertFalse(q_ledger().exists(), "被拒的请求不许留下台账记录")

    def test_post_owner_dry_run_does_not_write(self) -> None:
        prompt_versions.register("PROMPT_DEMO", "1.3", str(q_live_new_v13()), actor="测试")
        before = q_live().read_bytes()
        handler = _FakeHandler(actor={"role": "owner", "username": "点点"},
                               body={"name": "PROMPT_DEMO", "version": "1.3", "dry_run": True})
        parsed = SimpleNamespace(path="/api/prompts/apply", query="")
        self.assertTrue(prompt_versions.handle_post(handler, parsed))
        status, payload = handler.sent[-1]
        self.assertEqual(status, 200)
        self.assertFalse(payload["same"])
        self.assertEqual(q_live().read_bytes(), before, "dry_run 不许写盘")


def q_live_new_v13() -> Path:
    path = SANDBOX / "v1.3_http.txt"
    path.write_text("第一行\n新规则 A\n旧规则 B\n", encoding="utf-8")
    return path


def reset_sandbox() -> None:
    """每个用例重置现行文件、清单版本与版本目录，互不影响。"""
    import shutil

    shutil.rmtree(VERSIONS, ignore_errors=True)
    live = q_live()
    live.write_text("第一行\n旧规则 A\n旧规则 B\n", encoding="utf-8")
    manifest = json.loads(q_prompt_manifest().read_text(encoding="utf-8"))
    for item in manifest["prompts"]:
        if item["key"] == "PROMPT_DEMO":
            item["version"] = "1.2"
            item["bytes"] = live.stat().st_size
            item["sha256"] = prompt_versions._sha256(live.read_bytes())[:16]
    q_prompt_manifest().write_text(
        json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8"
    )


def q_prompt_manifest() -> Path:
    return PROMPTS / "manifest.json"


def q_live() -> Path:
    return PROMPTS / "00_流程文档/01_提示词/演示提示词_v1.2.txt"


def q_ledger() -> Path:
    return VERSIONS / "ledger.jsonl"


if __name__ == "__main__":
    unittest.main()
