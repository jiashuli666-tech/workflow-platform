#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""工作流总控台 · 本地只读服务。

只做三件事：
1. 提供工作流列表与运行状态。
2. 打开工作流对应的目录或说明文档。
3. 不写任何生产数据。
"""

from __future__ import annotations

import argparse
import csv
import io
import json
import logging
import os
import queue
import re
import socket
import subprocess
import sys
import threading
import time
import webbrowser
from datetime import datetime
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from http.cookies import SimpleCookie
from pathlib import Path
from urllib.parse import parse_qs, quote, unquote, urlparse

import actions
import accounts
import agent
import build_info
import capabilities
import client_package
import config
import data_export_api
import direct_invites
import documents
import device_scan
import device_registry
import hanshuang_import
import model_registry
import pipeline
import project_org
import projects
import prompt_versions
import subtitles_api
import voice_workbench
import video_qc
import wechat_share


BASE = Path(__file__).resolve().parent
WEB = BASE / "web"
WORKFLOWS_FILE = config.WORKFLOWS_FILE

EDGE = config.EDGE
DB = config.HANSHUANG_DB
API_VERSION = "v1"
SERVER_VERSION = "2026.11"

logger = logging.getLogger("workflow_console")
if not logger.handlers:
    logger.setLevel(logging.INFO)
    config.LOG_PATH.parent.mkdir(parents=True, exist_ok=True)
    # 按大小轮转：单文件封顶 8MB，保留 5 份，日志总量不超过 48MB。
    # 之前是无上限的 FileHandler，跑了 5 天就到 12.7MB / 7.2 万行，排查问题时翻不动。
    from logging.handlers import RotatingFileHandler

    file_handler = RotatingFileHandler(
        config.LOG_PATH,
        maxBytes=8 * 1024 * 1024,
        backupCount=5,
        encoding="utf-8",
    )
    file_handler.setFormatter(
        logging.Formatter("%(asctime)s %(levelname)s %(message)s")
    )
    logger.addHandler(file_handler)

config.ACTION_LOG.parent.mkdir(parents=True, exist_ok=True)
config.ACTION_LOG.touch(exist_ok=True)

def now_iso() -> str:
    return datetime.now().astimezone().isoformat(timespec="seconds")


_ASSET_REF_RE = re.compile(
    r'(?P<attr>href|src)="(?P<file>[^"?:]+\.(?:js|css))\?v=[^"]*"'
)


def index_html_bytes(web: Path | None = None) -> bytes:
    """把 index.html 里 `?v=` 换成被引用文件的实际时间戳再发出去。

    为什么要在服务端做：`app.js?v=20261201f` 这种版本号靠人手改，改一次忘一次。
    2026-12-01 就撞上了——`app.js` 已经改到 11:37，页面里还写着前一天的 `?v=`，
    服务端发的是新文件，浏览器却按旧地址拿缓存，**界面上新卡片一个都没有，
    而且不报任何错**。同一天 `dashboard.css` 也漏了一次（改到 11:23，
    `?v=` 还是 20261129a）。

    服务端直接按文件 mtime 生成版本号，就没有「忘了升」这回事；
    index.html 里原来那些 `?v=` 只当占位符，写什么都无所谓。

    只改写本目录里真实存在的 js/css，外链和接口路径一律不碰。
    """
    base = Path(web) if web is not None else WEB
    raw = (base / "index.html").read_text(encoding="utf-8")

    def stamp(match: "re.Match[str]") -> str:
        ref = match.group("file")
        path = base / ref
        try:
            version = int(path.stat().st_mtime)
        except OSError:
            return match.group(0)  # 文件不存在就原样不动，别把页面改坏
        return f'{match.group("attr")}="{ref}?v={version}"'

    return _ASSET_REF_RE.sub(stamp, raw).encode("utf-8")


def pipeline_run_id(payload: dict) -> str:
    """从请求体里取流水线 id，取不到就返回空串。

    `payload.get("id", "")` 只在**键不存在**时给默认值；前端传 `"id": null`
    时拿到的是 None，一路走到 `RUNS_ROOT / None` 就是 500 堆栈
    （2026-12-01 Grok 以新同事身份点出来的：`{"id":null,"stage":"highlight"}`
    返回 500 `unsupported operand type(s) for /: 'WindowsPath' and 'NoneType'`）。
    这类空值必须在入口归一化，不能靠每个调用方各写一遍 `or ""`。
    """
    value = payload.get("id") if isinstance(payload, dict) else None
    return str(value).strip() if value is not None else ""


def as_bool(value) -> bool:
    """把接口传来的各种"真值"统一成 bool。

    字符串 "false" 在 Python 里是真值，而 apply 会复制几 GB 草稿并写盘、
    不可逆，所以这个参数必须在入口归一化，不能直接往下传。
    """
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)):
        return value != 0
    return str(value).strip().lower() in {"1", "true", "yes", "on"}


def normalize_api_path(parsed):
    if parsed.path in {"/api/v1", "/api/v1/"}:
        return parsed._replace(path="/api")
    prefix = "/api/v1/"
    if parsed.path.startswith(prefix):
        return parsed._replace(path="/api/" + parsed.path[len(prefix) :])
    return parsed


def lan_ip() -> str:
    try:
        probe = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        try:
            probe.connect(("8.8.8.8", 80))
            return probe.getsockname()[0]
        finally:
            probe.close()
    except OSError:
        try:
            return socket.gethostbyname(socket.gethostname())
        except OSError:
            return ""


def load_workflows() -> list[dict]:
    data = json.loads(WORKFLOWS_FILE.read_text(encoding="utf-8"))
    if not isinstance(data, list):
        raise ValueError("workflows.json 必须是数组")
    return data


def tasklist_names() -> set[str]:
    try:
        result = subprocess.run(
            ["tasklist", "/FO", "CSV", "/NH"],
            capture_output=True,
            timeout=15,
        )
        for encoding in ("utf-8", "gbk", "mbcs"):
            try:
                text = result.stdout.decode(encoding)
            except (UnicodeDecodeError, LookupError):
                continue
            names = set()
            for row in csv.reader(text.splitlines()):
                if row:
                    names.add(row[0].strip().lower())
            if names:
                return names
        return set()
    except Exception:
        return set()


_RUN_PROJECT_CACHE: dict = {"at": 0.0, "map": {}}


def run_project_map() -> dict:
    """run_id → project_id。1 秒内复用，避免每次请求读十几个 run.json。

    run.json 里的 project_id 由迁移脚本（fa5e8fa）写入；没有的（测试脏数据）
    返回空串，调用方按「只有全局 owner/admin 可见」处理。
    """
    now = time.time()
    if now - float(_RUN_PROJECT_CACHE.get("at") or 0) < 1.0:
        return _RUN_PROJECT_CACHE["map"]
    mapping: dict = {}
    root = pipeline.RUNS_ROOT
    if root.exists():
        for path in root.glob("*/run.json"):
            try:
                data = json.loads(path.read_text(encoding="utf-8"))
            except Exception:
                continue
            rid = str(data.get("id") or path.parent.name)
            mapping[rid] = str(data.get("project_id") or "")
    _RUN_PROJECT_CACHE["at"] = now
    _RUN_PROJECT_CACHE["map"] = mapping
    return mapping


def port_open(port: int, host: str = config.HOST, timeout: float = 0.25) -> bool:
    # 0.0.0.0 / :: 是「监听所有网卡」的通配地址，不是能连接的目的地址。
    # 拿它当连接目标，Windows 直接报 WinError 10049，于是本机明明在跑的服务
    # 也被判成「异常」——环境自检里的 magpie / zen-relay 一直这么误报。
    target = str(host or "").strip()
    if target in {"", "0.0.0.0", "::", "[::]"}:
        target = "127.0.0.1"
    try:
        with socket.create_connection((target, port), timeout=timeout):
            return True
    except OSError:
        return False


def file_info(path: Path) -> dict | None:
    if not path.exists():
        return None
    stat = path.stat()
    return {
        "path": str(path),
        "bytes": stat.st_size,
        "mtime": datetime.fromtimestamp(stat.st_mtime).astimezone().isoformat(timespec="seconds"),
    }


def build_status() -> dict:
    names = tasklist_names()
    db_wal = DB.with_name(DB.name + "-wal")
    db_shm = DB.with_name(DB.name + "-shm")

    workflows = load_workflows()
    missing = 0
    for item in workflows:
        folder = item.get("folder")
        doc = item.get("doc")
        if folder and not Path(folder).exists():
            missing += 1
        elif doc and not Path(doc).exists():
            missing += 1

    return {
        "now": now_iso(),
        "processes": {
            "hanshuang": "寒霜ai.exe" in names,
            "jianying": "jianyingpro.exe" in names,
            "workbuddy": "workbuddy.exe" in names,
            "magpie": port_open(3425),
            "zen_relay": port_open(4480),
        },
        "hanshuang_db": {
            "file": file_info(DB),
            "wal": file_info(db_wal),
            "shm": file_info(db_shm),
            "live": db_wal.exists() or db_shm.exists(),
        },
        "counts": {
            "total": len(workflows),
            "missing": missing,
        },
    }


def build_config_summary() -> dict:
    workflow_list = load_workflows()
    cap_map = {
        item.get("id", ""): capabilities.for_workflow(item.get("id", ""))
        for item in workflow_list
    }
    ready = sum(
        1
        for caps in cap_map.values()
        if any(cap.get("kind") in {"read", "write", "model"} for cap in caps)
    )
    edit_only = sum(
        1
        for caps in cap_map.values()
        if caps and not any(cap.get("kind") in {"read", "write", "model"} for cap in caps)
    )
    paths = [
        {"key": key, "path": str(value), "exists": Path(value).exists()}
        for key, value in config.CONFIG["paths"].items()
    ]
    return {
        "server": {
            "host": config.HOST,
            "port": config.PORT,
        },
        "magpie": {
            "url": config.MAGPIE_URL,
            "default_model": config.DEFAULT_MODEL,
            "models": agent.load_models(),
            "timeout_seconds": config.MODEL_TIMEOUT,
            "max_tokens": config.MAX_TOKENS,
        },
        "paths": paths,
        "counts": {
            "workflows": len(workflow_list),
            "capabilities": sum(len(caps) for caps in cap_map.values()),
            "ready": ready,
            "edit_only": edit_only,
            "folder_only": len(workflow_list) - ready - edit_only,
        },
        "safety": config.CONFIG.get("safety", {}),
        "ui": config.CONFIG.get("ui", {}),
    }


def build_config_check() -> dict:
    checks = []

    def add(name: str, ok: bool, detail: str = "", optional: bool = False) -> None:
        checks.append(
            {
                "name": name,
                "ok": bool(ok),
                "detail": detail,
                # optional=True = 没配也不影响主流程，界面应显示灰色的「未配置」
                # 而不是红色异常。同事新装的机器上本来就没有 magpie、寒霜库、
                # 剪映草稿这些东西，全标红只会吓人。
                "optional": bool(optional),
            }
        )

    # ── 必需：缺了主流程直接跑不动 ──
    add("models.json", config.MODELS_FILE.exists(), str(config.MODELS_FILE))
    models = agent.load_models()
    add("可用模型", len(models) > 0, f"{len(models)} 个")
    add("safe_write", config.SAFE_WRITE.exists(), str(config.SAFE_WRITE))

    # ── 可选：只影响特定环节，新机器上没配是正常状态 ──
    # 沙箱模式下寒霜路径被物理隔离，自检必然显示不存在。这时要把话说明白：
    # 「未配置」和「被沙箱挡住」在排查时指向完全相反的方向。
    sandboxed = bool(getattr(config, "_SANDBOX_MODE", False))
    hanshuang_detail = "沙箱模式：已物理隔离，属预期" if sandboxed else str(config.HANSHUANG_DB)
    add("magpie 3425", port_open(3425), "本机模型网关，跑 AI 工序才需要", optional=True)
    add("zen-relay 4480", port_open(4480), "可选免费模型中继", optional=True)
    add("寒霜库", config.HANSHUANG_DB.exists(), hanshuang_detail, optional=True)
    db_wal = config.HANSHUANG_DB.with_name(config.HANSHUANG_DB.name + "-wal")
    db_shm = config.HANSHUANG_DB.with_name(config.HANSHUANG_DB.name + "-shm")
    add(
        "寒霜在线库标记",
        db_wal.exists() or db_shm.exists(),
        "沙箱模式：已物理隔离，属预期" if sandboxed else "发现 WAL/SHM 即视为在线",
        optional=True,
    )
    add("剪映草稿", config.JIANYING_DRAFTS.exists(), str(config.JIANYING_DRAFTS), optional=True)

    for key, value in config.CONFIG["paths"].items():
        if key.startswith("_") or not isinstance(value, str):
            continue
        # 业务数据路径：新机器上第一次打开时都还是空的，属于正常未配置
        add(f"路径 · {key}", Path(value).exists(), str(value), optional=True)

    required = [item for item in checks if not item["optional"]]
    optional = [item for item in checks if item["optional"]]

    return {
        # 总状态只看必需项：可选依赖缺失不该让整个工作台报「异常」
        "ok": all(item["ok"] for item in required),
        "required_total": len(required),
        "required_failed": sum(1 for item in required if not item["ok"]),
        "optional_total": len(optional),
        "optional_failed": sum(1 for item in optional if not item["ok"]),
        "now": now_iso(),
        "checks": checks,
    }


def api_meta() -> dict:
    return {
        "api_version": API_VERSION,
        "server_version": SERVER_VERSION,
        "min_client_version": "0.1.0",
        "auth": {
            "header": "X-Session-Token",
            "cookie": "wb_session",
            "device_headers": ["X-Device-Name", "X-Client-Type"],
            "refresh_endpoint": "/api/v1/account/refresh",
        },
        "features": {
            "team": True,
            "roles": ["owner", "admin", "editor", "viewer"],
            "sse": True,
            "device_sessions": True,
            "password_reveal": True,
            "execution_nodes": False,
            "file_api": True,
            "project_permissions": False,
        },
        "endpoints": {
            "meta": "/api/v1/meta",
            "client_config": "/api/v1/client/config",
            "bootstrap": "/api/v1/account/bootstrap",
            "login": "/api/v1/account/login",
            "refresh": "/api/v1/account/refresh",
            "logout": "/api/v1/account/logout",
            "sessions": "/api/v1/account/sessions",
            "revoke_session": "/api/v1/account/sessions/revoke",
            "team_summary": "/api/v1/team/summary",
            "team_events": "/api/v1/team/events",
            "runs": "/api/v1/pipeline/runs",
            "run_state": "/api/v1/pipeline/state",
        },
    }


class Handler(SimpleHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def __init__(self, *args, **kwargs):
        super().__init__(*args, directory=str(WEB), **kwargs)

    def end_headers(self) -> None:
        """给静态资源补 Cache-Control。

        SimpleHTTPRequestHandler 只发 Last-Modified、不发 Cache-Control，
        浏览器会按启发式规则自行缓存。结果就是：前端改了、服务也重启了，
        老板页面拿到的还是旧 app.js，功能"明明做了却看不到"。

        no-cache 不是不缓存，而是每次都拿 Last-Modified 回来校验一遍，
        文件没变走 304（省流量），变了立刻重新拉。
        """
        try:
            buffered = b"".join(getattr(self, "_headers_buffer", None) or [])
            if b"Cache-Control" not in buffered:
                path = urlparse(self.path).path.lower()
                if path.endswith((".js", ".css", ".html")) or path in {"", "/"}:
                    self.send_header("Cache-Control", "no-cache")
        except Exception:
            pass
        super().end_headers()

    def send_json(
        self,
        payload: dict,
        status: int = 200,
        headers: dict | None = None,
    ) -> None:
        # 统一收口：POST 在回响应之前必须把请求体排空。
        # 逐个分支补一行必然漏（今天已经漏了四处：401/403 拦截、两个二进制上传、device/register 403、
        # do_POST 末尾 404），而且以后新加的分支还会漏。放在这里一处覆盖全部。
        # discard_request_body 自带「_payload 已缓存就跳过」的保护，读过的分支不受影响。
        if getattr(self, "command", "") == "POST":
            self.discard_request_body()
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        try:
            self.send_response(status)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Cache-Control", "no-store")
            self.send_header("Content-Length", str(len(body)))
            for key, value in (headers or {}).items():
                # 同一个响应可能要挂两条 Set-Cookie（会话 + 本机信任），
                # dict 一个 key 只能存一个值，这里支持传列表。
                if isinstance(value, (list, tuple)):
                    for item in value:
                        self.send_header(key, item)
                else:
                    self.send_header(key, value)
            self.end_headers()
            self.wfile.write(body)
        except ConnectionError:
            # 浏览器关页面、刷新、切网络时写失败（WinError 10053/10054）是常态，
            # 不是服务端故障。之前会冒到上层记整段 traceback，把真错误淹掉。
            pass

    def session_token(self, parsed=None) -> str:
        token = str(self.headers.get("X-Session-Token", "") or "").strip()
        if not token:
            cookie = SimpleCookie()
            try:
                cookie.load(self.headers.get("Cookie", ""))
            except Exception:
                cookie = SimpleCookie()
            morsel = cookie.get("wb_session")
            token = str(morsel.value if morsel else "").strip()
        if (
            not token
            and parsed is not None
            and parsed.path == "/api/team/events"
        ):
            token = str((parse_qs(parsed.query).get("token") or [""])[0]).strip()
        return token

    def owner_has_password(self) -> bool:
        """所有者是否已经设过登录密码（只读，不做任何修改）。"""
        return accounts.owner_has_password()

    def require_session(self, parsed=None) -> dict:
        return accounts.me(self.session_token(parsed))

    def request_actor(self, parsed=None) -> dict | None:
        session = self.require_session(parsed)
        if session.get("ok") and session.get("user"):
            return session["user"]
        name = unquote(str(self.headers.get("X-Actor-Name", "") or "")).strip()
        if not name:
            return None
        return {
            "id": str(self.headers.get("X-Actor-Id", "") or "local"),
            "username": "",
            "display_name": name,
            "executor_name": name,
            "initials": name[:1],
            "avatar_color": "#72867a",
            "role": "local",
            "role_label": "本机",
        }

    def session_cookie(self, token: str) -> str:
        return (
            f"wb_session={token}; Path=/; HttpOnly; SameSite=Lax; "
            f"Max-Age={accounts.SESSION_TTL_SECONDS}"
        )

    def clear_session_cookie(self) -> str:
        return "wb_session=; Path=/; HttpOnly; SameSite=Lax; Max-Age=0"

    def cookie_value(self, name: str) -> str:
        """从请求头取一个 cookie 的值；没有就返回空串。"""
        cookie = SimpleCookie()
        try:
            cookie.load(self.headers.get("Cookie", ""))
        except Exception:
            return ""
        morsel = cookie.get(str(name or ""))
        return str(morsel.value if morsel else "").strip()

    def local_trust_user(self) -> str:
        """本机信任 cookie 验签，返回可用作自动登录的用户 id。

        只在「来源是纯回环」时认这个 cookie —— 判定统一走
        accounts.local_trust_allowed()，它内部用 resolve_client_source() 的
        结果，带 X-Forwarded-For 之类的请求一律是 proxy:*，不会被当成本机。
        外网即使伪造或窃取到 cookie，来源这一关也过不去。
        """
        value = self.cookie_value(accounts.LOCAL_TRUST_COOKIE)
        if not value:
            return ""
        source = accounts.resolve_client_source(self.client_address[0], self.headers)
        if not accounts.local_trust_allowed(source):
            return ""
        checked = accounts.verify_local_trust_cookie(value)
        if not checked.get("ok"):
            return ""
        return str(checked.get("user_id") or "")

    def request_base_url(self) -> str:
        if config.PUBLIC_URL:
            return config.PUBLIC_URL
        host = (
            self.headers.get("X-Forwarded-Host")
            or self.headers.get("Host")
            or f"{config.HOST}:{config.PORT}"
        )
        proto = (
            self.headers.get("X-Forwarded-Proto")
            or ("https" if self.headers.get("X-Forwarded-Ssl") == "on" else "http")
        )
        return f"{proto}://{host}".rstrip("/")

    def cloud_meta(self) -> dict:
        base = self.request_base_url()
        lan = f"http://{lan_ip()}:{config.PORT}" if lan_ip() else ""
        return {
            "base_url": base,
            "lan_url": lan,
            "public_url": config.PUBLIC_URL,
            "require_auth": config.REQUIRE_AUTH,
            "mode": "cloud" if config.REQUIRE_AUTH else "local",
        }

    def require_cloud_auth(self, parsed) -> bool:
        path = parsed.path
        if not path.startswith("/api/"):
            return True
        # 关掉强制鉴权（WORKFLOW_REQUIRE_AUTH=0）时，只放行**真正直连的本机回环**。
        # 经过 frp / nginx / cloudflared / Tailscale funnel 的请求，
        # resolve_client_source() 会返回 proxy:* —— 即使服务只听 127.0.0.1，
        # 这些请求也必须登录。否则「本机单人用」的配置一旦被隧道暴露，
        # 等于对全网开放读写（2026-12-01 回归时发现）。
        if not config.REQUIRE_AUTH:
            source = accounts.resolve_client_source(
                self.client_address[0], self.headers
            )
            if not str(source).startswith("proxy:"):
                return True
        if path in {
            "/api/health",
            "/api/cloud/status",
            "/api/meta",
            "/api/client/config",
            "/api/account/bootstrap",
            "/api/account/login",
            "/api/team/join",
            "/api/device/register",
            "/api/device/client_manifest",
            "/api/device/client_update",
            "/api/device/client_exe",
        }:
            return True
        session = self.require_session(parsed)
        if session.get("ok"):
            user = session.get("user") or {}
            # 项目级权限闸要用到当前用户：解析一次留在这里，后面的路由直接读，
            # 别每个接口都重新读 token + 磁盘。
            self._actor = {
                "user_id": str(user.get("id") or user.get("user_id") or ""),
                "role": str(user.get("role") or ""),
                "username": str(user.get("username") or ""),
            }
            role = self._actor["role"]
            write_allowed = path in {
                "/api/account/profile",
                "/api/account/password",
                "/api/account/refresh",
                "/api/account/sessions/revoke",
                "/api/account/logout",
                "/api/team/join",
                "/api/team/presence",
            }
            if (
                self.command == "POST"
                and role == "viewer"
                and not write_allowed
            ):
                self.send_json(
                    {
                        "ok": False,
                        "error": "当前账号为只读角色，不能执行或修改",
                    },
                    403,
                )
                return False
            return True
        self.send_json(
            {
                "ok": False,
                "error": "请先登录",
                "requires_login": True,
            },
            401,
        )
        return False

    def actor(self) -> dict:
        """当前登录用户。未开鉴权时返回空身份（等价放行）。"""
        return getattr(self, "_actor", None) or {}

    def check_any_access(self, ident: str, write: bool = False) -> bool:
        """请求里的 id 可能是 run_id，也可能是 project_id，两种都认，然后判权。

        只认 run 的话，/api/projects/open 这类按 project_id 打开目录的接口
        会整个漏过去（OpenCode 用工具核出来的）。

        这里是唯一的判定出口，直接调 project_org.require —— 中间再套一层
        转发会让 tools/check_project_gate.py 看不出闸挂在哪（它只跟一层调用）。
        """
        if not ident or not config.REQUIRE_AUTH:
            return True

        mapping = run_project_map()
        if ident in mapping:
            project_id = mapping[ident]
            if not project_id:
                # 迁移匹配不上的 run（测试脏数据）：只有全局 owner/admin 能碰
                if self.actor().get("role") in {"owner", "admin"}:
                    return True
                self.send_json({"ok": False, "error": "项目不存在"}, 404)
                return False
        elif projects.get_project(ident):
            project_id = ident
        else:
            return True  # 既不是 run 也不是项目，交给具体路由

        actor = self.actor()
        try:
            project_org.require(
                user_id=actor.get("user_id", ""),
                project_id=project_id,
                global_role=actor.get("role", ""),
                write=write,
            )
            return True
        except project_org.ProjectAccessError as exc:
            self.send_json(
                {"ok": False, "error": getattr(exc, "message", "无权限")},
                int(getattr(exc, "status", 404) or 404),
            )
            return False

    def gate_run_by_query(self, parsed) -> bool:
        """query 里的 id 是不是一个已知 run 或项目，是就判权。

        GET 全部走这里；POST 里两个上传接口（style/upload、asset_gen/import）
        的 run_id 也在 query 里，同一个闸能覆盖。
        """
        if not config.REQUIRE_AUTH:
            return True
        rid = (parse_qs(parsed.query).get("id") or [""])[0].strip()
        if not rid:
            return True
        return self.check_any_access(rid, write=(self.command == "POST"))

    def gate_run_by_body(self, parsed) -> bool:
        """POST 版闸：从 JSON body 取 id / run_id / project_id。

        只对 application/json 预读：三个上传接口（pipeline/upload、
        style/upload、asset_gen/import）是二进制流，预读会把它们的数据吃光。
        """
        if not config.REQUIRE_AUTH:
            return True
        ctype = str(self.headers.get("Content-Type", "") or "").lower()
        if "application/json" not in ctype:
            return True
        try:
            payload = self.read_json_body()
        except Exception:
            return True  # body 不是合法 JSON，交给具体分支去报错
        if not isinstance(payload, dict):
            return True
        rid = str(
            payload.get("id") or payload.get("run_id") or payload.get("project_id") or ""
        ).strip()
        if not rid:
            return True
        return self.check_any_access(rid, write=True)

    def project_member_rows(self, pid: str, presence: dict) -> list:
        """某个项目的成员行（含 owner、在线状态）。presence 由调用方一次取好传进来。

        owner 不在 project_org.project_members() 里（那个函数对外是"被邀请的人"）。
        但成员条上不能少了主人自己——否则刚建的项目一个人都不显示。
        """
        owner_id = project_org.project_owner(pid)
        rows = []
        if owner_id:
            rows.append({"user_id": owner_id, "role": "owner"})
        rows.extend(
            {"user_id": str(item.get("user_id") or ""), "role": item.get("role") or ""}
            for item in project_org.project_members(pid)
            if str(item.get("user_id") or "") != owner_id
        )
        members = []
        for row in rows:
            uid = row["user_id"]
            if not uid:
                continue
            live = presence.get(uid) or {}
            members.append(
                {
                    "user_id": uid,
                    "role": row["role"],
                    "display_name": live.get("display_name")
                    or live.get("username")
                    or uid,
                    "avatar_color": live.get("avatar_color") or "",
                    "online": bool(live.get("online")),
                    "activity": str(live.get("activity") or ""),
                    "is_owner": uid == owner_id,
                }
            )
        return members

    def presence_map(self, parsed) -> dict:
        """一次取全员的在线状态。项目多的时候别每个项目各查一遍 accounts。"""
        team = accounts.list_team(self.session_token(parsed))
        return {
            str(item.get("id") or item.get("user_id") or ""): item
            for item in (team.get("members") or [])
        }

    def request_device(self) -> dict:
        return {
            "device_name": unquote(
                str(self.headers.get("X-Device-Name", "") or "")
            ).strip()[:80]
            or "网页端",
            "client_type": unquote(
                str(self.headers.get("X-Client-Type", "") or "")
            ).strip()[:40]
            or "web",
            "user_agent": str(self.headers.get("User-Agent", "") or "")[:240],
            "ip": str(self.client_address[0]),
        }

    def stream_team_events(self, parsed) -> None:
        token = self.session_token(parsed)
        session = accounts.me(token)
        if not session.get("ok"):
            self.send_json(
                {
                    "ok": False,
                    "error": "请先登录",
                    "requires_login": True,
                },
                401,
            )
            return
        subscriber = accounts.subscribe_events(
            str((session.get("user") or {}).get("id") or "")
        )
        try:
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream; charset=utf-8")
            self.send_header("Cache-Control", "no-cache, no-transform")
            self.send_header("Connection", "keep-alive")
            self.send_header("X-Accel-Buffering", "no")
            self.end_headers()
            hello = accounts.list_team(token)
            hello["cloud"] = self.cloud_meta()
            self.wfile.write(
                (
                    "event: hello\n"
                    f"data: {json.dumps(hello, ensure_ascii=False)}\n\n"
                ).encode("utf-8")
            )
            self.wfile.flush()
            while True:
                try:
                    message = subscriber.get(timeout=20)
                except queue.Empty:
                    self.wfile.write(b": ping\n\n")
                    self.wfile.flush()
                    continue
                self.wfile.write(
                    (
                        f"event: {message.get('type', 'message')}\n"
                        f"data: {json.dumps(message, ensure_ascii=False)}\n\n"
                    ).encode("utf-8")
                )
                self.wfile.flush()
        except (BrokenPipeError, ConnectionResetError, TimeoutError, OSError):
            pass
        finally:
            accounts.unsubscribe_events(subscriber)

    def read_json_body(self) -> dict:
        """读 JSON body，同一个请求只读一次。

        do_POST 的统一闸需要先看 body 里的 id，而下游 90 处分支又各自调它。
        不缓存的话第二次读到的是空流——所以这里读到就存下来复用。
        """
        cached = getattr(self, "_payload", None)
        if cached is not None:
            return cached
        if getattr(self, "_body_drained", False):
            # body 已经在闸里试读过但解析失败：再读一次会挂住这个线程，
            # 并把下一个请求的字节当成 body 吃掉。回空对象让分支报「缺少参数」。
            self._payload = {}
            return self._payload
        length = int(self.headers.get("Content-Length", "0") or 0)
        if self.headers.get("Content-Length") is None:
            # 没有 Content-Length（典型是 chunked）：算不出该读多少，
            # 这里读到的是 0 字节，但 socket 里还有整段 body。
            # 打个标记让 discard_request_body 直接断开连接，别假装读过了。
            self._body_unreadable = True
            self._payload = {}
            return self._payload
        raw = self.rfile.read(length) if length > 0 else b""
        # 读过了就打标记：哪怕下面 json.loads 抛异常，也不能再读第二遍
        self._body_drained = True
        payload = json.loads(raw.decode("utf-8")) if raw else {}
        self._payload = payload
        return payload

    def discard_request_body(self) -> None:
        """回包之后把没读的请求体排空，别留给下一个请求。

        401 / 403 / 闸拒绝这些提前返回的路径不读 body，而连接是 keep-alive
        复用的：残留的 `{"token":""}` 会粘在下一个请求前面（GET 变成
        `{"token":""}GET /api/...`），对方拿到 400 或 501。
        浏览器没暴露是因为它每档请求自带的连接复用规则恰好错开，
        凡是同一连接连发的脚本探针都会撞上（Gemini 用截图工具实测复现）。

        已经有 _payload 说明 body 读过了，不用再读。分块传输没有 Content-Length，
        这里判断不了剩余长度——那种请求本来也不该复用连接，交给上层断连。

        `_body_drained` 是给二进制上传分支用的：它们直接 rfile.read 读走整段，
        不经过 read_json_body，若不认这个标记，上传成功后才出错的分支会在这里
        再读一遍 Content-Length —— 那一下会挂住线程，还会把下一个请求的字节吃掉。

        必须幂等：send_json 统一排空一次、do_POST 的提前返回再排空一次，同一个请求
        会进来两次。第二次若还去读，读的就是下一个请求的字节（实测把 401 后的
        GET 整条吞掉，连接直接断）。所以读完立刻打标记。
        """
        if getattr(self, "_body_unreadable", False):
            # 没有 Content-Length / 分块传输：剩余多少算不出来，读不了就断开
            self.close_connection = True
            return
        if getattr(self, "_payload", None) is not None:
            return
        if getattr(self, "_body_drained", False):
            return
        self._body_drained = True
        # 分块传输（Transfer-Encoding: chunked）没有 Content-Length，
        # 剩余多少字节算不出来 —— 读不了就只能断开，绝不能把 body 留在
        # socket 里。浏览器的 keepalive fetch、被取消的请求会走 chunked，
        # 这正是「修了四轮还漏一次」的那条：前面四轮补的都是「哪个分支忘了读」，
        # 没覆盖「读不了的时候该怎么办」。日志里同一条畸形请求出现 730 次。
        if "chunked" in str(self.headers.get("Transfer-Encoding", "") or "").lower():
            self.close_connection = True
            return
        raw_length = self.headers.get("Content-Length")
        if raw_length is None:
            # POST 既没有 Content-Length 也没有 chunked：长度未知，不猜，断开
            if str(getattr(self, "command", "")).upper() == "POST":
                self.close_connection = True
            return
        try:
            length = int(raw_length or 0)
        except ValueError:
            self.close_connection = True
            return
        if length <= 0:
            return
        if length > 1_000_000:
            # 超限的上传（25MB 垫图那类）不排空：读完只为丢掉没有意义，
            # 直接结束这条连接，让客户端下次新建。
            self.close_connection = True
            return
        try:
            self.rfile.read(length)
        except (OSError, ValueError):
            pass
        self._body_drained = True

    def handle_one_request(self) -> None:
        """每个请求进来先清掉「上一个请求」留下的实例状态。

        BaseHTTPRequestHandler 在 keep-alive 连接上**复用同一个 handler 实例**，
        `_payload` / `_body_drained` / `_actor` 都是挂在 self 上的，不重置就会串到
        下一个请求：第二个 POST 拿到第一个请求缓存的 body（自己的请求体反而没人读，
        残留下来粘坏下一个请求），`_actor` 还会把上一个请求的登录身份带过来。

        2026-11-28 线上实测就是这个形状：presence 心跳读了 body 之后，
        `POST /api/agent/models/check` 拿到的还是心跳的 payload（没有 id），
        它的 `{"id":"workbuddy/auto"}` 没人读，紧接着
        `GET /api/agent/models/manage` 变成 501，前端模型列表就空了。
        隔离实例上两条 POST + 一条 GET 稳定复现 501。
        """
        self._payload = None
        self._body_drained = False
        self._actor = None
        super().handle_one_request()

    def do_GET(self) -> None:
        parsed = normalize_api_path(urlparse(self.path))
        if not self.require_cloud_auth(parsed):
            return
        # 提示词版本管理：路由在模块里，这里只做分发。
        # 必须放在 require_cloud_auth 之后，否则未登录也能读版本历史。
        if prompt_versions.handle_get(self, parsed):
            return
        # 字幕检测 / 台账汇总：只读，读的是外部台账，和 run 状态无关。
        # 同样必须在 require_cloud_auth 之后——台账里带剧名和进度，不给未登录看。
        if subtitles_api.handle_get(self, parsed):
            return
        # 数据导出（成本台账）：只读，读的是 run state 和成片目录。
        # 同样在 require_cloud_auth 之后——台账里有剧名、集数和成本。
        if data_export_api.handle_get(self, parsed):
            return
        if not self.gate_run_by_query(parsed):
            return
        if parsed.path in {"/", "/index.html"}:
            # 静态引用的 ?v= 按文件 mtime 现算，见 index_html_bytes()
            body = index_html_bytes()
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Cache-Control", "no-store, max-age=0")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            return
        if parsed.path == "/api/health":
            # 带上这份进程实际跑的代码版本，用来区分「源码 / payload / 旧副本」
            self.send_json({"ok": True, "now": now_iso(), "build": build_info.summary()})
            return
        if parsed.path == "/api/cloud/status":
            self.send_json({"ok": True, **self.cloud_meta(), "now": now_iso()})
            return
        if parsed.path == "/api/meta":
            self.send_json({"ok": True, **api_meta(), "now": now_iso()})
            return
        if parsed.path == "/api/client/config":
            self.send_json(
                {
                    "ok": True,
                    "client": {
                        "min_version": api_meta()["min_client_version"],
                        "recommended_transport": "https",
                        "refresh_before_seconds": 86400,
                    },
                    "server": {
                        "api_version": API_VERSION,
                        "server_version": SERVER_VERSION,
                        **self.cloud_meta(),
                    },
                    "features": api_meta()["features"],
                    "now": now_iso(),
                }
            )
            return
        if parsed.path == "/api/status":
            self.send_json(build_status())
            return
        if parsed.path == "/api/account/me":
            self.send_json(
                accounts.me(self.session_token(parsed))
            )
            return
        if parsed.path == "/api/account/team":
            self.send_json(accounts.list_team(self.session_token(parsed)))
            return
        if parsed.path == "/api/account/sessions":
            self.send_json(accounts.list_sessions(self.session_token(parsed)))
            return
        if parsed.path == "/api/team/summary":
            data = accounts.list_team(self.session_token(parsed))
            if data.get("ok"):
                data["cloud"] = self.cloud_meta()
            self.send_json(data)
            return
        if parsed.path == "/api/team/events":
            self.stream_team_events(parsed)
            return
        if parsed.path == "/api/workflows":
            items = load_workflows()
            for item in items:
                item["folder_exists"] = bool(item.get("folder") and Path(item["folder"]).exists())
                item["doc_exists"] = bool(item.get("doc") and Path(item["doc"]).exists())
                item["capabilities"] = capabilities.for_workflow(item.get("id", ""))
                if any(
                    cap.get("kind") in {"read", "write", "model"}
                    for cap in item["capabilities"]
                ):
                    item["connection"] = "ready"
                elif item["capabilities"]:
                    item["connection"] = "edit"
                else:
                    item["connection"] = "folder"
            self.send_json({"items": items})
            return
        if parsed.path == "/api/agent/models":
            self.send_json({"items": agent.load_models()})
            return
        if parsed.path == "/api/agent/models/manage":
            self.send_json({"items": model_registry.public_records()})
            return
        if parsed.path == "/api/capabilities":
            self.send_json({"items": capabilities.list_capabilities()})
            return
        if parsed.path == "/api/config":
            self.send_json(build_config_summary())
            return
        if parsed.path == "/api/config/check":
            self.send_json(build_config_check())
            return
        if parsed.path == "/api/projects":
            # 只返回这个人能看见的项目。老项目（visibility=team）这里是全放行，
            # 所以升级当天同事的列表不会变；新建的私密项目只对 owner + 成员出现。
            actor = self.actor()
            user_id = actor.get("user_id", "")
            role = actor.get("role", "")
            all_items = projects.load_projects()
            visible = set(
                project_org.visible_projects(
                    user_id=user_id,
                    global_role=role,
                    project_ids=[str(item.get("id") or "") for item in all_items],
                )
            )
            items = []
            # 一次取全员 presence，下面每个项目复用——别一个项目查一遍 accounts
            presence = self.presence_map(parsed)
            for item in all_items:
                pid = str(item.get("id") or "")
                if pid not in visible:
                    continue
                summary = projects.project_summary(item)
                summary["my_role"] = project_org.role_in_project(
                    user_id=user_id, project_id=pid, global_role=role
                )
                summary["visibility"] = project_org.visibility_of(pid)
                # 成员明细直接带出去：前端不用再对每个项目各发一次
                # /api/project/members（7 个项目就是 7 个额外请求）
                summary["members"] = self.project_member_rows(pid, presence)
                items.append(summary)
            self.send_json({"items": items})
            return
        if parsed.path == "/api/project/members":
            pid = (parse_qs(parsed.query).get("pid") or [""])[0].strip()
            if not pid:
                self.send_json({"ok": False, "error": "缺少项目"}, 400)
                return
            if not self.check_any_access(pid):
                return
            owner_id = project_org.project_owner(pid)
            members = self.project_member_rows(pid, self.presence_map(parsed))
            # 头像墙要区分「已邀请待回复」，靠这份 pending。只给能管理这部剧的人看：
            # 成员名单已经公开给全部可读用户，但「谁正在被邀请」不是该公开的信息。
            actor = self.actor()
            can_manage = (
                not config.REQUIRE_AUTH
                or actor.get("role") in {"owner", "admin"}
                or actor.get("user_id") == owner_id
            )
            self.send_json(
                {
                    "ok": True,
                    "project_id": pid,
                    "owner": owner_id,
                    "visibility": project_org.visibility_of(pid),
                    "members": members,
                    "pending_invites": direct_invites.project_pending_invites(pid)
                    if can_manage
                    else [],
                }
            )
            return
        if parsed.path == "/api/projects/thread":
            query = parse_qs(parsed.query)
            project_id = (query.get("id") or [""])[0]
            if not projects.get_project(project_id):
                self.send_json({"ok": False, "error": "项目不存在"}, 404)
                return
            self.send_json({"ok": True, **projects.load_thread(project_id)})
            return
        if parsed.path == "/api/dashboard":
            # 仪表盘一次拿全：kpis / assets / storyboard / stages / activity。
            # query 用 id=<run_id>，跟其它接口一致，项目闸能直接按 run→project 判权。
            query = parse_qs(parsed.query)
            run_id = (query.get("id") or [""])[0].strip()
            if not run_id:
                self.send_json({"ok": False, "error": "缺少流水线 id"}, 400)
                return
            self.send_json(pipeline.dashboard(run_id))
            return
        if parsed.path == "/api/pipeline/state":
            query = parse_qs(parsed.query)
            run_id = (query.get("id") or [""])[0]
            self.send_json(pipeline.state(run_id))
            return
        if parsed.path == "/api/pipeline/runs":
            # 按项目权限过滤：之前这里一次吐出全部 9 个 run（含剧名、进度），
            # 等于把「能看哪些项目」的闸在列表这一层完全绕开。
            items = pipeline.list_runs()
            if config.REQUIRE_AUTH:
                actor = self.actor()
                role = actor.get("role", "")
                if role not in {"owner", "admin"}:
                    user_id = actor.get("user_id", "")
                    mapping = run_project_map()
                    kept = []
                    for item in items:
                        pid = mapping.get(str(item.get("id") or ""), "")
                        if pid and project_org.can_read(
                            user_id=user_id, project_id=pid, global_role=role
                        ):
                            kept.append(item)
                    items = kept
            self.send_json({"ok": True, "items": items})
            return
        if parsed.path == "/api/pipeline/progress":
            query = parse_qs(parsed.query)
            run_id = (query.get("id") or [""])[0]
            self.send_json(pipeline.read_progress(run_id))
            return
        if parsed.path == "/api/pipeline/internal_flow":
            query = parse_qs(parsed.query)
            run_id = (query.get("id") or [""])[0]
            self.send_json(pipeline.internal_flow_status(run_id))
            return
        if parsed.path == "/api/pipeline/previz_batch":
            query = parse_qs(parsed.query)
            run_id = (query.get("id") or [""])[0]
            self.send_json(pipeline.read_previz_batch(run_id))
            return
        if parsed.path == "/api/pipeline/storyboard_batch":
            query = parse_qs(parsed.query)
            run_id = (query.get("id") or [""])[0]
            self.send_json(pipeline.read_storyboard_batch(run_id))
            return
        if parsed.path == "/api/pipeline/storyboard_missing":
            query = parse_qs(parsed.query)
            run_id = (query.get("id") or [""])[0]
            self.send_json(
                {
                    "ok": True,
                    "report": pipeline.scan_storyboard_missing_assets(
                        run_id,
                        notify=False,
                    ),
                }
            )
            return
        if parsed.path == "/api/hanshuang/preflight":
            query = parse_qs(parsed.query)
            run_id = (query.get("id") or [""])[0]
            self.send_json(hanshuang_import.preflight(run_id))
            return
        if parsed.path == "/api/asset_gen/state":
            query = parse_qs(parsed.query)
            run_id = (query.get("id") or [""])[0]
            self.send_json(pipeline.asset_gen_state(run_id))
            return
        if parsed.path == "/api/asset_gen/entities":
            query = parse_qs(parsed.query)
            run_id = (query.get("id") or [""])[0]
            raw_types = (query.get("types") or [""])[0]
            types = [item for item in raw_types.split(",") if item] or None
            self.send_json(pipeline.asset_gen_entities(run_id, types))
            return
        if parsed.path == "/api/asset_gen/photoshop_sessions":
            query = parse_qs(parsed.query)
            run_id = (query.get("id") or [""])[0]
            self.send_json(pipeline.asset_gen_photoshop_sessions(run_id))
            return
        if parsed.path == "/api/asset_gen/archive_library":
            query = parse_qs(parsed.query)
            run_id = (query.get("id") or [""])[0]
            self.send_json(pipeline.asset_gen_archive_library(run_id))
            return
        if parsed.path == "/api/asset_gen/archive_image":
            query = parse_qs(parsed.query)
            run_id = (query.get("id") or [""])[0]
            archive_id = (query.get("archive_id") or [""])[0]
            relative = (query.get("path") or [""])[0]
            thumb = (query.get("thumb") or [""])[0] == "1"
            path = pipeline.asset_gen_archive_image_path(
                run_id,
                archive_id,
                relative,
            )
            if not path:
                self.send_json({"ok": False, "error": "归档图片不存在"}, 404)
                return
            body = path.read_bytes()
            content_type = "image/png"
            if thumb:
                try:
                    from PIL import Image

                    image = Image.open(path)
                    image.thumbnail((900, 900))
                    buffer = io.BytesIO()
                    image.convert("RGB").save(buffer, "JPEG", quality=82, optimize=True)
                    body = buffer.getvalue()
                    content_type = "image/jpeg"
                except Exception:
                    pass
            self.send_response(200)
            self.send_header("Content-Type", content_type)
            self.send_header("Cache-Control", "no-store")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            return
        if parsed.path == "/api/asset_gen/share_file":
            query = parse_qs(parsed.query)
            run_id = (query.get("id") or [""])[0]
            name = (query.get("name") or [""])[0]
            path = pipeline.asset_gen_share_file(run_id, name)
            if not path:
                self.send_json({"ok": False, "error": "分享包不存在"}, 404)
                return
            body = path.read_bytes()
            self.send_response(200)
            self.send_header("Content-Type", "application/zip")
            self.send_header(
                "Content-Disposition",
                f"attachment; filename*=UTF-8''{quote(path.name)}",
            )
            self.send_header("Cache-Control", "no-store")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            return
        if parsed.path == "/api/style":
            query = parse_qs(parsed.query)
            run_id = (query.get("id") or [""])[0]
            self.send_json(pipeline.style_state(run_id))
            return
        if parsed.path == "/api/style/file":
            query = parse_qs(parsed.query)
            run_id = (query.get("id") or [""])[0]
            name = (query.get("name") or [""])[0]
            path = pipeline.style_file_path(run_id, name)
            if not path:
                self.send_json({"ok": False, "error": "风格垫图不存在"}, 404)
                return
            body = path.read_bytes()
            content_type = {
                ".jpg": "image/jpeg",
                ".jpeg": "image/jpeg",
                ".webp": "image/webp",
                ".gif": "image/gif",
                ".bmp": "image/bmp",
            }.get(path.suffix.lower(), "image/png")
            self.send_response(200)
            self.send_header("Content-Type", content_type)
            self.send_header("Cache-Control", "no-store")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            return
        if parsed.path == "/api/style/prompts":
            self.send_json(pipeline.style_prompts())
            return
        if parsed.path == "/api/style/library/images":
            self.send_json(pipeline.style_library_images())
            return
        if parsed.path == "/api/style/library/file":
            query = parse_qs(parsed.query)
            name = (query.get("name") or [""])[0]
            path = pipeline.style_library_image_path(name)
            if not path:
                self.send_json({"ok": False, "error": "历史垫图不存在"}, 404)
                return
            body = path.read_bytes()
            content_type = {
                ".jpg": "image/jpeg",
                ".jpeg": "image/jpeg",
                ".webp": "image/webp",
                ".gif": "image/gif",
                ".bmp": "image/bmp",
            }.get(path.suffix.lower(), "image/png")
            self.send_response(200)
            self.send_header("Content-Type", content_type)
            self.send_header("Cache-Control", "no-store")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            return
        if parsed.path == "/api/pipeline/preview":
            query = parse_qs(parsed.query)
            run_id = (query.get("id") or [""])[0]
            filename = (query.get("file") or [""])[0]
            thumb = (query.get("thumb") or [""])[0] == "1"
            path = pipeline.previz_preview_path(run_id, filename)
            if not path:
                self.send_json({"ok": False, "error": "预览图不存在"}, 404)
                return
            body = path.read_bytes()
            if thumb:
                try:
                    from PIL import Image

                    image = Image.open(path)
                    image.thumbnail((900, 900))
                    buffer = io.BytesIO()
                    image.convert("RGB").save(buffer, "JPEG", quality=82, optimize=True)
                    body = buffer.getvalue()
                    content_type = "image/jpeg"
                except Exception:
                    content_type = "image/png"
            else:
                content_type = "image/png"
            self.send_response(200)
            self.send_header("Content-Type", content_type)
            self.send_header("Cache-Control", "no-store")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            return
        if parsed.path == "/api/pipeline/files":
            query = parse_qs(parsed.query)
            run_id = (query.get("id") or [""])[0]
            scope = (query.get("scope") or ["split"])[0]
            self.send_json(pipeline.list_viewer_files(run_id, scope))
            return
        if parsed.path == "/api/pipeline/file":
            query = parse_qs(parsed.query)
            run_id = (query.get("id") or [""])[0]
            scope = (query.get("scope") or ["split"])[0]
            relative = (query.get("path") or [""])[0]
            self.send_json(pipeline.read_viewer_file(run_id, scope, relative))
            return
        if parsed.path == "/api/pipeline/file_raw":
            query = parse_qs(parsed.query)
            run_id = (query.get("id") or [""])[0]
            scope = (query.get("scope") or ["split"])[0]
            relative = (query.get("path") or [""])[0]
            thumb = (query.get("thumb") or [""])[0] == "1"
            path = pipeline.viewer_file_path(run_id, scope, relative)
            if not path or path.suffix.lower() not in pipeline.IMAGE_SUFFIXES:
                self.send_json({"ok": False, "error": "图片不存在"}, 404)
                return
            body = path.read_bytes()
            content_type = "image/png"
            if thumb:
                try:
                    from PIL import Image

                    image = Image.open(path)
                    image.thumbnail((900, 900))
                    buffer = io.BytesIO()
                    image.convert("RGB").save(buffer, "JPEG", quality=82, optimize=True)
                    body = buffer.getvalue()
                    content_type = "image/jpeg"
                except Exception:
                    pass
            self.send_response(200)
            self.send_header("Content-Type", content_type)
            self.send_header("Cache-Control", "no-store")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            return
        if parsed.path == "/api/pipeline/blueprint":
            self.send_json(pipeline.blueprint())
            return
        if parsed.path == "/api/knowledge/stats":
            self.send_json(pipeline.knowledge_stats())
            return
        if parsed.path == "/api/device/scan":
            query = parse_qs(parsed.query)
            force = (query.get("refresh") or [""])[0] == "1"
            self.send_json(
                device_registry.scan_for_client(
                    str(self.client_address[0]),
                    force=force,
                )
            )
            return
        if parsed.path == "/api/device/agent_setup":
            lan = f"http://{lan_ip()}:{config.PORT}" if lan_ip() else ""
            self.send_json(
                device_registry.agent_setup(
                    lan or self.request_base_url()
                )
            )
            return
        if parsed.path == "/api/device/agent_bundle":
            archive = Path(__file__).resolve().parent.parent / "device_agent_bundle.zip"
            if not archive.is_file():
                self.send_json({"ok": False, "error": "设备代理包不存在"}, 404)
                return
            body = archive.read_bytes()
            self.send_response(200)
            self.send_header("Content-Type", "application/zip")
            self.send_header(
                "Content-Disposition",
                "attachment; filename=device_agent_bundle.zip",
            )
            self.send_header("Cache-Control", "no-store")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            return
        if parsed.path == "/api/device/client_manifest":
            token = str(self.headers.get("X-Device-Token", "") or "")
            if not device_registry.check_token(token):
                self.send_json({"ok": False, "error": "设备令牌无效"}, 403)
                return
            self.send_json(client_package.manifest())
            return
        if parsed.path == "/api/device/client_update":
            token = str(self.headers.get("X-Device-Token", "") or "")
            if not device_registry.check_token(token):
                self.send_json({"ok": False, "error": "设备令牌无效"}, 403)
                return
            body = client_package.code_zip()
            self.send_response(200)
            self.send_header("Content-Type", "application/zip")
            self.send_header("Cache-Control", "no-store")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            return
        if parsed.path == "/api/device/client_exe":
            token = str(self.headers.get("X-Device-Token", "") or "")
            if not device_registry.check_token(token):
                session = self.require_session(parsed)
                if not session.get("ok"):
                    self.send_json({"ok": False, "error": "设备令牌无效"}, 403)
                    return
            try:
                body = client_package.exe_bytes()
            except FileNotFoundError as exc:
                self.send_json({"ok": False, "error": str(exc)}, 404)
                return
            self.send_response(200)
            self.send_header("Content-Type", "application/octet-stream")
            self.send_header(
                "Content-Disposition",
                "attachment; filename=WorkFlowDeviceClient.exe",
            )
            self.send_header("Cache-Control", "no-store")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            return
        if parsed.path == "/api/device/client_package":
            lan = f"http://{lan_ip()}:{config.PORT}" if lan_ip() else ""
            body, filename = client_package.package(
                lan or self.request_base_url(),
                device_registry.agent_token(),
            )
            self.send_response(200)
            self.send_header("Content-Type", "application/zip")
            self.send_header(
                "Content-Disposition",
                f"attachment; filename={filename}",
            )
            self.send_header("Cache-Control", "no-store")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            return
        if parsed.path == "/api/pipeline/content":
            query = parse_qs(parsed.query)
            run_id = (query.get("id") or [""])[0]
            stage = (query.get("stage") or [""])[0]
            episode = (query.get("episode") or [None])[0]
            self.send_json(pipeline.read_stage_content(run_id, stage, episode))
            return
        if parsed.path in {"/join", "/join/"}:
            self.path = "/join.html" + (("?" + parsed.query) if parsed.query else "")
        super().do_GET()

    def do_POST(self) -> None:
        parsed = normalize_api_path(urlparse(self.path))
        pipeline.set_actor(self.request_actor(parsed))
        if not self.require_cloud_auth(parsed):
            self.discard_request_body()
            return
        # 提示词版本管理（写操作）：模块内部自己限 owner/admin。
        # 同样放在鉴权之后，未登录先被上面拦掉。
        if prompt_versions.handle_post(self, parsed):
            return
        # 项目级闸：query 里的 id 和 JSON body 里的 id 各查一次。
        # 66 个 POST 接口从 body 取 run_id，只挂在 do_GET 上等于没挂。
        if not self.gate_run_by_query(parsed):
            self.discard_request_body()
            return
        if not self.gate_run_by_body(parsed):
            self.discard_request_body()
            return
        if parsed.path == "/api/account/bootstrap":
            try:
                payload = self.read_json_body()
            except Exception:
                payload = {}
            token = str(
                payload.get("token")
                or self.session_token(parsed)
            )
            source = accounts.resolve_client_source(
                self.client_address[0], self.headers
            )
            # 能不能把这条来源当「本机」由 accounts 统一判断：
            # 绑对外地址且已设密码时不再信任（nginx 会把 Host 改写成 127.0.0.1），
            # 但全新机器（尚未设密码）必须放行，否则永远设不了密码。
            trust_local = accounts.source_is_trusted_loopback(
                source, self.owner_has_password()
            )
            result = accounts.bootstrap(
                token,
                allow_auto_login=(not config.REQUIRE_AUTH) or trust_local,
                device=self.request_device(),
                # 本机信任 cookie 验签通过就直接建会话：owner 设了密码也生效，
                # 这是「本机不再弹登录框」的正路。外网来源在这一步就被挡掉。
                trusted_user_id=self.local_trust_user(),
            )
            headers = {}
            session_token = str((result.get("session") or {}).get("token") or "")
            if session_token:
                headers["Set-Cookie"] = self.session_cookie(session_token)
            elif result.get("requires_login"):
                headers["Set-Cookie"] = self.clear_session_cookie()
            self.send_json(result, headers=headers)
            return

        if parsed.path == "/api/account/login":
            try:
                payload = self.read_json_body()
                result = accounts.login(
                    payload.get("username", ""),
                    payload.get("password", ""),
                    device=self.request_device(),
                    source=accounts.resolve_client_source(
                        self.client_address[0], self.headers
                    ),
                )
                headers = {}
                session_token = str((result.get("session") or {}).get("token") or "")
                if session_token:
                    cookies = [self.session_cookie(session_token)]
                    # 登录成功且来源是本机 → 顺手种一枚长期信任 cookie，
                    # 以后本机打开就不用再输密码（外网来源不种，也验不过）
                    if result.get("ok") and accounts.local_trust_allowed(
                        accounts.resolve_client_source(
                            self.client_address[0], self.headers
                        )
                    ):
                        user_id = str(
                            (result.get("user") or {}).get("id")
                            or (result.get("session") or {}).get("user_id")
                            or ""
                        )
                        trust_cookie = accounts.issue_local_trust_cookie(user_id)
                        if trust_cookie:
                            cookies.append(trust_cookie)
                    headers["Set-Cookie"] = cookies
                self.send_json(result, headers=headers)
            except Exception as exc:
                logger.exception("account login failed")
                self.send_json({"ok": False, "error": str(exc)}, 500)
            return

        if parsed.path == "/api/account/refresh":
            try:
                result = accounts.refresh_session(
                    self.session_token(parsed),
                    self.request_device(),
                )
                headers = {}
                session_token = str((result.get("session") or {}).get("token") or "")
                if session_token:
                    headers["Set-Cookie"] = self.session_cookie(session_token)
                self.send_json(result, headers=headers)
            except Exception as exc:
                logger.exception("account refresh failed")
                self.send_json({"ok": False, "error": str(exc)}, 500)
            return

        if parsed.path == "/api/account/sessions/revoke":
            try:
                payload = self.read_json_body()
                self.send_json(
                    accounts.revoke_session(
                        self.session_token(parsed),
                        payload.get("session_id", ""),
                    )
                )
            except Exception as exc:
                logger.exception("account session revoke failed")
                self.send_json({"ok": False, "error": str(exc)}, 500)
            return

        if parsed.path == "/api/account/logout":
            try:
                payload = self.read_json_body()
            except Exception:
                payload = {}
            token = str(
                payload.get("token")
                or self.session_token(parsed)
            )
            self.send_json(
                accounts.logout(token),
                # 退出要把两枚 cookie 都清掉：只清会话、留着本机信任的话，
                # 下次打开又会自动登录，等于「退出」没生效。
                headers={
                    "Set-Cookie": [
                        self.clear_session_cookie(),
                        accounts.clear_local_trust_cookie(),
                    ]
                },
            )
            return

        if parsed.path == "/api/account/profile":
            try:
                payload = self.read_json_body()
                self.send_json(
                    accounts.update_profile(
                        self.session_token(parsed),
                        payload,
                    )
                )
            except Exception as exc:
                logger.exception("account profile update failed")
                self.send_json({"ok": False, "error": str(exc)}, 500)
            return

        if parsed.path == "/api/account/password":
            try:
                payload = self.read_json_body()
                self.send_json(
                    accounts.change_password(
                        self.session_token(parsed),
                        payload.get("current_password", ""),
                        payload.get("new_password", ""),
                    )
                )
            except Exception as exc:
                logger.exception("account password update failed")
                self.send_json({"ok": False, "error": str(exc)}, 500)
            return

        if parsed.path == "/api/team/invite":
            try:
                payload = self.read_json_body()
                # project_ids: 单个 id 或数组；空 = 全工作台码（旧语义）。
                # 有值时 create_invite 会校验角色只能是 editor/viewer、
                # 项目必须存在，join 时自动把新人登记进这些项目。
                self.send_json(
                    accounts.create_invite(
                        self.session_token(parsed),
                        payload.get("role", "editor"),
                        int(payload.get("expires_hours", 72) or 72),
                        int(payload.get("max_uses", 1) or 1),
                        payload.get("project_ids"),
                    )
                )
            except Exception as exc:
                logger.exception("team invite failed")
                self.send_json({"ok": False, "error": str(exc)}, 500)
            return

        if parsed.path == "/api/team/join":
            try:
                payload = self.read_json_body()
                result = accounts.join_with_invite(
                    payload.get("code", ""),
                    payload.get("username", ""),
                    payload.get("display_name", ""),
                    payload.get("password", ""),
                    device=self.request_device(),
                )
                headers = {}
                session_token = str((result.get("session") or {}).get("token") or "")
                if session_token:
                    headers["Set-Cookie"] = self.session_cookie(session_token)
                self.send_json(result, headers=headers)
            except Exception as exc:
                logger.exception("team join failed")
                self.send_json({"ok": False, "error": str(exc)}, 500)
            return

        if parsed.path == "/api/team/members":
            try:
                payload = self.read_json_body()
                self.send_json(
                    accounts.create_member(
                        self.session_token(parsed),
                        payload.get("username", ""),
                        payload.get("display_name", ""),
                        payload.get("password", ""),
                        payload.get("role", "editor"),
                    )
                )
            except Exception as exc:
                logger.exception("team member create failed")
                self.send_json({"ok": False, "error": str(exc)}, 500)
            return

        if parsed.path == "/api/team/members/role":
            try:
                payload = self.read_json_body()
                self.send_json(
                    accounts.update_member_role(
                        self.session_token(parsed),
                        payload.get("user_id", ""),
                        payload.get("role", "editor"),
                    )
                )
            except Exception as exc:
                logger.exception("team member role failed")
                self.send_json({"ok": False, "error": str(exc)}, 500)
            return

        if parsed.path == "/api/team/members/remove":
            try:
                payload = self.read_json_body()
                self.send_json(
                    accounts.remove_member(
                        self.session_token(parsed),
                        payload.get("user_id", ""),
                    )
                )
            except Exception as exc:
                logger.exception("team member remove failed")
                self.send_json({"ok": False, "error": str(exc)}, 500)
            return

        if parsed.path == "/api/team/members/password":
            try:
                payload = self.read_json_body()
                self.send_json(
                    accounts.reset_member_password(
                        self.session_token(parsed),
                        payload.get("user_id", ""),
                        payload.get("new_password", ""),
                    )
                )
            except Exception as exc:
                logger.exception("team member password reset failed")
                self.send_json({"ok": False, "error": str(exc)}, 500)
            return

        if parsed.path == "/api/team/members/reveal-password":
            try:
                payload = self.read_json_body()
                self.send_json(
                    accounts.reveal_member_password(
                        self.session_token(parsed),
                        payload.get("user_id", ""),
                    )
                )
            except Exception as exc:
                logger.exception("team member password reveal failed")
                self.send_json({"ok": False, "error": str(exc)}, 500)
            return

        if parsed.path == "/api/team/presence":
            try:
                payload = self.read_json_body()
                self.send_json(
                    accounts.touch_presence(
                        self.session_token(parsed),
                        payload.get("project_id", ""),
                        payload.get("activity", ""),
                    )
                )
            except Exception as exc:
                logger.exception("team presence failed")
                self.send_json({"ok": False, "error": str(exc)}, 500)
            return

        if parsed.path == "/api/open":
            try:
                payload = self.read_json_body()
            except Exception:
                self.send_json({"ok": False, "error": "bad request"}, 400)
                return
            result = actions.open_workflow_target(
                payload.get("id", ""),
                payload.get("action", ""),
            )
            self.send_json(result, 200 if result.get("ok") else 404)
            return

        if parsed.path == "/api/agent/chat":
            try:
                payload = self.read_json_body()
                messages = payload.get("messages") or []
                model_id = payload.get("model") or agent.DEFAULT_MODEL
                if not isinstance(messages, list) or not messages:
                    raise ValueError("messages 为空")
                result = agent.chat(
                    messages=messages,
                    model_id=model_id,
                    status_provider=build_status,
                )
                self.send_json(result)
            except Exception as exc:
                logger.exception("agent chat failed")
                self.send_json({"ok": False, "error": str(exc)}, 500)
            return

        if parsed.path == "/api/agent/execute":
            try:
                payload = self.read_json_body()
                result = agent.execute_action(
                    payload.get("tool", ""),
                    payload.get("args") or {},
                )
                self.send_json(result, 200 if result.get("ok") else 400)
            except Exception as exc:
                logger.exception("agent execute failed")
                self.send_json({"ok": False, "error": str(exc)}, 500)
            return

        if parsed.path == "/api/agent/models/add":
            try:
                payload = self.read_json_body()
                self.send_json(model_registry.add_or_update(payload))
            except Exception as exc:
                logger.exception("model add failed")
                self.send_json({"ok": False, "error": str(exc)}, 500)
            return

        if parsed.path == "/api/agent/models/check":
            try:
                payload = self.read_json_body()
                model_id = str(payload.get("id") or "").strip()
                if model_id:
                    self.send_json(model_registry.check(model_id))
                else:
                    self.send_json({"ok": True, "items": model_registry.check_all()})
            except Exception as exc:
                logger.exception("model check failed")
                self.send_json({"ok": False, "error": str(exc)}, 500)
            return

        if parsed.path == "/api/capabilities/run":
            try:
                payload = self.read_json_body()
                result = capabilities.run(
                    payload.get("id", ""),
                    payload.get("args") or {},
                    apply=bool(payload.get("apply")),
                )
                self.send_json(result)
            except Exception as exc:
                logger.exception("capability run failed")
                self.send_json({"ok": False, "error": str(exc)}, 500)
            return

        if parsed.path == "/api/doc/read":
            try:
                payload = self.read_json_body()
                result = documents.read_doc(
                    payload.get("path", ""),
                    int(payload.get("max_chars") or 50000),
                )
                self.send_json(result)
            except Exception as exc:
                logger.exception("doc read failed")
                self.send_json({"ok": False, "error": str(exc)}, 500)
            return

        if parsed.path == "/api/doc/save":
            try:
                payload = self.read_json_body()
                result = documents.save_doc(
                    payload.get("path", ""),
                    payload.get("content", ""),
                )
                self.send_json(result)
            except Exception as exc:
                logger.exception("doc save failed")
                self.send_json({"ok": False, "error": str(exc)}, 500)
            return

        if parsed.path == "/api/open_output":
            try:
                payload = self.read_json_body()
                target = Path(payload.get("path", "")).resolve()
                root = (config.WORKSPACE / "_inbox" / "model_tasks").resolve()
                if not target.is_relative_to(root):
                    self.send_json({"ok": False, "error": "只允许打开模型输出目录"}, 403)
                    return
                result = actions.open_path(target)
                self.send_json(result, 200 if result.get("ok") else 404)
            except Exception as exc:
                logger.exception("open output failed")
                self.send_json({"ok": False, "error": str(exc)}, 500)
            return

        if parsed.path == "/api/projects/chat":
            try:
                payload = self.read_json_body()
                project_id = payload.get("project_id", "")
                project = projects.get_project(project_id)
                if not project:
                    self.send_json({"ok": False, "error": "项目不存在"}, 404)
                    return
                messages = payload.get("messages") or []
                if not isinstance(messages, list) or not messages:
                    raise ValueError("messages 为空")
                model_id = payload.get("model") or agent.DEFAULT_MODEL
                result = agent.chat(
                    messages=messages,
                    model_id=model_id,
                    status_provider=build_status,
                    project=project,
                )
                clean = []
                for message in messages[-40:]:
                    role = message.get("role")
                    if role not in {"user", "assistant"}:
                        continue
                    clean.append(
                        {
                            "role": role,
                            "content": message.get("content", ""),
                            "tool_calls": message.get("tool_calls"),
                            "pending_actions": message.get("pending_actions"),
                        }
                    )
                assistant_message = {
                    "role": "assistant",
                    "content": result.get("reply", ""),
                    "tool_calls": result.get("tool_calls", []),
                    "pending_actions": result.get("pending_actions", []),
                }
                thread = projects.save_thread(project_id, clean + [assistant_message])
                self.send_json({"ok": True, **result, "thread": thread})
            except Exception as exc:
                logger.exception("project chat failed")
                self.send_json({"ok": False, "error": str(exc)}, 500)
            return

        if parsed.path == "/api/projects/clear":
            try:
                payload = self.read_json_body()
                project_id = payload.get("project_id", "")
                if not projects.get_project(project_id):
                    self.send_json({"ok": False, "error": "项目不存在"}, 404)
                    return
                self.send_json({"ok": True, **projects.clear_thread(project_id)})
            except Exception as exc:
                logger.exception("project clear failed")
                self.send_json({"ok": False, "error": str(exc)}, 500)
            return

        if parsed.path == "/api/projects/save":
            try:
                payload = self.read_json_body()
                project_id = payload.get("project_id", "")
                if not projects.get_project(project_id):
                    self.send_json({"ok": False, "error": "项目不存在"}, 404)
                    return
                messages = payload.get("messages") or []
                self.send_json(
                    {"ok": True, **projects.save_thread(project_id, messages)}
                )
            except Exception as exc:
                logger.exception("project save failed")
                self.send_json({"ok": False, "error": str(exc)}, 500)
            return

        if parsed.path == "/api/projects/open":
            try:
                payload = self.read_json_body()
                project = projects.get_project(payload.get("project_id", ""))
                if not project:
                    self.send_json({"ok": False, "error": "项目不存在"}, 404)
                    return
                kind = payload.get("kind", "")
                path_key = {
                    "script": "script_dir",
                    "assets": "asset_dir",
                    "storyboard": "storyboard_dir",
                    "deliver": "deliver_dir",
                }.get(kind)
                if not path_key:
                    self.send_json({"ok": False, "error": "kind 不合法"}, 400)
                    return
                target = Path(project.get("paths", {}).get(path_key, ""))
                result = actions.open_path(target)
                self.send_json(result, 200 if result.get("ok") else 404)
            except Exception as exc:
                logger.exception("project open failed")
                self.send_json({"ok": False, "error": str(exc)}, 500)
            return

        if parsed.path == "/api/pipeline/upload":
            try:
                length = int(self.headers.get("Content-Length", "0"))
                if length <= 0:
                    raise ValueError("文件为空")
                data = self.rfile.read(length)
                self._body_drained = True
                filename = unquote(self.headers.get("X-Filename", "script.docx"))
                drama = unquote(self.headers.get("X-Drama", ""))
                style = (self.headers.get("X-Style") or "real").strip().lower()
                episode = (self.headers.get("X-Episode") or "01").strip()
                state = pipeline.create_run(drama, style, filename, data)
                state["selected_episode"] = episode
                # 顺带建项目卡：不补这一步，新同事拖入剧本后项目列表和首页仍是空的
                # （2026-12-01 回归 C1）。建卡失败不阻断上传——流水线本身已经落盘了，
                # 但要把失败原因带回响应，别让人以为卡也建好了。
                linked = {"ok": False, "error": "未建卡"}
                try:
                    run_paths = state.get("paths") or {}
                    linked = projects.ensure_for_run(
                        state.get("drama") or drama,
                        style,
                        owner_id=self.actor().get("user_id", ""),
                        paths={
                            key: run_paths[key]
                            for key in ("script_dir", "asset_dir", "storyboard_dir")
                            if run_paths.get(key)
                        },
                    )
                    if linked.get("ok"):
                        state["project_id"] = (linked.get("project") or {}).get("id", "")
                except Exception as exc:
                    logger.exception("project card for upload failed")
                    linked = {"ok": False, "error": str(exc)}
                pipeline._save(state)
                self.send_json({"ok": True, "state": state, "project": linked})
            except Exception as exc:
                logger.exception("pipeline upload failed")
                self.send_json({"ok": False, "error": str(exc)}, 400)
            return

        if parsed.path == "/api/pipeline/run":
            try:
                payload = self.read_json_body()
                result = pipeline.run_stage(
                    payload.get("id", ""),
                    payload.get("stage", ""),
                    apply=bool(payload.get("apply")),
                    episode=payload.get("episode"),
                    model=payload.get("model"),
                    preserve_assets=payload.get("preserve_assets") or "none",
                )
                self.send_json(result)
            except Exception as exc:
                logger.exception("pipeline run failed")
                self.send_json({"ok": False, "error": str(exc)}, 500)
            return

        if parsed.path == "/api/pipeline/note":
            try:
                payload = self.read_json_body()
                self.send_json(
                    pipeline.add_note(
                        payload.get("id", ""),
                        payload.get("text", ""),
                        payload.get("model"),
                    )
                )
            except Exception as exc:
                logger.exception("pipeline note failed")
                self.send_json({"ok": False, "error": str(exc)}, 500)
            return

        if parsed.path == "/api/pipeline/chat":
            try:
                payload = self.read_json_body()
                self.send_json(
                    pipeline.chat(
                        payload.get("id", ""),
                        payload.get("message", ""),
                        payload.get("model"),
                    )
                )
            except Exception as exc:
                logger.exception("pipeline chat failed")
                self.send_json({"ok": False, "error": str(exc)}, 500)
            return

        if parsed.path == "/api/pipeline/episode":
            try:
                payload = self.read_json_body()
                self.send_json(
                    pipeline.set_episode(
                        payload.get("id", ""),
                        payload.get("episode", ""),
                    )
                )
            except Exception as exc:
                logger.exception("pipeline episode failed")
                self.send_json({"ok": False, "error": str(exc)}, 500)
            return

        if parsed.path == "/api/pipeline/rollback":
            try:
                payload = self.read_json_body()
                self.send_json(
                    pipeline.rollback_stage(
                        payload.get("id", ""),
                        payload.get("stage", ""),
                        bool(payload.get("force")),
                    )
                )
            except Exception as exc:
                logger.exception("pipeline rollback failed")
                self.send_json({"ok": False, "error": str(exc)}, 500)
            return

        if parsed.path == "/api/pipeline/style":
            try:
                payload = self.read_json_body()
                self.send_json(
                    pipeline.change_style(
                        payload.get("id", ""),
                        payload.get("style", ""),
                        bool(payload.get("force")),
                    )
                )
            except Exception as exc:
                logger.exception("pipeline style change failed")
                self.send_json({"ok": False, "error": str(exc)}, 500)
            return

        if parsed.path == "/api/pipeline/manual":
            try:
                payload = self.read_json_body()
                run_id = pipeline_run_id(payload)
                if not run_id:
                    self.send_json({"ok": False, "error": "缺少流水线 id"}, 400)
                    return
                self.send_json(
                    pipeline.set_manual_stage(
                        run_id,
                        payload.get("stage", ""),
                        payload.get("status", "done"),
                        payload.get("note", ""),
                    )
                )
            except Exception as exc:
                logger.exception("pipeline manual failed")
                self.send_json({"ok": False, "error": str(exc)}, 500)
            return

        if parsed.path == "/api/project/visibility":
            try:
                payload = self.read_json_body()
                pid = str(payload.get("project_id") or "").strip()
                visibility = str(payload.get("visibility") or "").strip()
                if not pid:
                    raise ValueError("缺少项目")
                actor = self.actor()
                result = project_org.set_visibility(
                    project_id=pid,
                    visibility=visibility,
                    actor_id=actor.get("user_id", ""),
                    actor_role=actor.get("role", ""),
                )
                self.send_json({"ok": True, **(result or {})})
            except project_org.ProjectAccessError as exc:
                self.send_json(
                    {"ok": False, "error": getattr(exc, "message", "无权限")},
                    int(getattr(exc, "status", 404) or 404),
                )
            except ValueError as exc:
                self.send_json({"ok": False, "error": str(exc)}, 400)
            except Exception as exc:
                logger.exception("project visibility failed")
                self.send_json({"ok": False, "error": str(exc)}, 500)
            return

        if parsed.path == "/api/project/members/role":
            try:
                payload = self.read_json_body()
                pid = str(payload.get("project_id") or "").strip()
                uid = str(payload.get("user_id") or "").strip()
                role = str(payload.get("role") or "").strip()
                actor = self.actor()
                result = project_org.set_member_role(
                    project_id=pid,
                    user_id=uid,
                    role=role,
                    actor_id=actor.get("user_id", ""),
                    actor_role=actor.get("role", ""),
                )
                self.send_json({"ok": True, **(result or {})})
            except project_org.ProjectAccessError as exc:
                self.send_json(
                    {"ok": False, "error": getattr(exc, "message", "无权限")},
                    int(getattr(exc, "status", 404) or 404),
                )
            except ValueError as exc:
                self.send_json({"ok": False, "error": str(exc)}, 400)
            except Exception as exc:
                logger.exception("project set role failed")
                self.send_json({"ok": False, "error": str(exc)}, 500)
            return

        if parsed.path == "/api/project/members/remove":
            try:
                payload = self.read_json_body()
                pid = str(payload.get("project_id") or "").strip()
                uid = str(payload.get("user_id") or "").strip()
                actor = self.actor()
                result = project_org.remove_member(
                    project_id=pid,
                    user_id=uid,
                    actor_id=actor.get("user_id", ""),
                    actor_role=actor.get("role", ""),
                )
                self.send_json({"ok": True, **(result or {})})
            except project_org.ProjectAccessError as exc:
                self.send_json(
                    {"ok": False, "error": getattr(exc, "message", "无权限")},
                    int(getattr(exc, "status", 404) or 404),
                )
            except ValueError as exc:
                self.send_json({"ok": False, "error": str(exc)}, 400)
            except Exception as exc:
                logger.exception("project remove member failed")
                self.send_json({"ok": False, "error": str(exc)}, 500)
            return

        if parsed.path == "/api/project/members/invite":
            # 点名邀请：把某个人拉进这部剧，等他确认。
            # body 里带 project_id，do_POST 开头的项目闸已经按「写权限」判过一道；
            # 这里再交给 accounts 判「是不是这部剧的创建者」——和发码同一口径。
            # 两道都要，闸只判得出「能写这部剧」，判不出「能不能给别人授权」。
            try:
                payload = self.read_json_body()
                result = accounts.create_direct_invite(
                    self.session_token(parsed),
                    project_id=str(payload.get("project_id") or "").strip(),
                    user_id=str(payload.get("user_id") or "").strip(),
                    role=str(payload.get("role") or "editor").strip(),
                )
            except Exception as exc:
                logger.exception("project direct invite failed")
                self.send_json({"ok": False, "error": str(exc)}, 500)
                return
            status = int(result.pop("status", 200) or 200)
            self.send_json(result, status)
            return

        if parsed.path == "/api/project/invite/answer":
            # 被邀请人回复。body 里没有 project_id，项目闸在这里查不到东西，
            # 真正的校验在 answer_direct_invite：invite.target_user_id 必须
            # 等于当前登录用户，否则谁拿到 invite_id 都能替别人接受。
            try:
                payload = self.read_json_body()
                result = accounts.answer_direct_invite(
                    self.session_token(parsed),
                    invite_id=str(payload.get("invite_id") or "").strip(),
                    accept=as_bool(payload.get("accept")),
                )
            except Exception as exc:
                logger.exception("project invite answer failed")
                self.send_json({"ok": False, "error": str(exc)}, 500)
                return
            status = int(result.pop("status", 200) or 200)
            self.send_json(result, status)
            return

        if parsed.path == "/api/pipeline/manual/executor":
            # 跑某个手点工序的自动执行器（见 workflow_console/executors/）。
            # 执行成功也不会自动标记完成，要人看过报告后走 /api/pipeline/manual。
            try:
                payload = self.read_json_body()
                run_id = pipeline_run_id(payload)
                if not run_id:
                    # `"id": null` 以前会一路走到 RUNS_ROOT / None，抛 500 堆栈。
                    # 缺 id 是请求的问题，400 + 一句人话，别让前端去猜堆栈。
                    self.send_json({"ok": False, "error": "缺少流水线 id"}, 400)
                    return
                # 白名单：只有这些键会转给执行器，其余一律丢掉。
                # 注意 output 不在里面 —— 那是「往任意路径写文件」，
                # 不能由界面直接触发；要落盘请走执行器自己的默认位置。
                allowed = (
                    "srt", "action", "draft", "drafts", "plan", "grep",
                    "max_chars", "reset", "only", "apply", "in_place",
                    "target", "min", "max", "hard_max",
                    # 高光剪辑：集数范围与单条时长。少了这两个，
                    # 界面选的集会被静默丢掉、执行器按默认值剪完还报成功。
                    "episodes", "duration",
                )
                options = {key: payload[key] for key in allowed if key in payload}
                # 白名单外的键不再静默消失：今天已经踩过三次同一形状
                # （apply 被吞、高光参数被吞、还有一次在别处），
                # 一律回显 + 落日志，让「点了成功但没生效」第一次就看得见。
                ignored = sorted(
                    key
                    for key in payload
                    if key not in allowed and key not in {"id", "stage"}
                )
                if ignored:
                    logger.warning(
                        "执行器参数被忽略：%s（stage=%s）", ignored, payload.get("stage")
                    )
                # apply / in_place 会复制或改写剪映草稿，不可逆。
                # 字符串 "false" 在 Python 里是真值，必须在入口归一化，
                # 否则界面上关掉的开关也会触发写盘。
                for flag in ("apply", "in_place"):
                    if flag in options:
                        options[flag] = as_bool(options[flag])
                result = pipeline.run_manual_stage(
                    run_id,
                    payload.get("stage", ""),
                    **options,
                )
                if ignored:
                    result["ignored_keys"] = ignored
                self.send_json(result)
            except Exception as exc:
                logger.exception("pipeline manual executor failed")
                self.send_json({"ok": False, "error": str(exc)}, 500)
            return

        if parsed.path == "/api/pipeline/previz_batch/start":
            try:
                payload = self.read_json_body()
                episodes = payload.get("episodes") or None
                self.send_json(
                    pipeline.start_previz_batch(payload.get("id", ""), episodes)
                )
            except Exception as exc:
                logger.exception("previz batch start failed")
                self.send_json({"ok": False, "error": str(exc)}, 500)
            return

        if parsed.path == "/api/pipeline/previz_batch/confirm":
            try:
                payload = self.read_json_body()
                self.send_json(
                    pipeline.confirm_previz_batch(payload.get("id", ""))
                )
            except Exception as exc:
                logger.exception("previz batch confirm failed")
                self.send_json({"ok": False, "error": str(exc)}, 500)
            return

        if parsed.path == "/api/pipeline/previz_batch/rerun_missing":
            try:
                payload = self.read_json_body()
                self.send_json(
                    pipeline.rerun_missing_asset_previz(
                        payload.get("id", ""),
                        payload.get("episodes") or None,
                    )
                )
            except Exception as exc:
                logger.exception("missing asset previz rerun failed")
                self.send_json({"ok": False, "error": str(exc)}, 500)
            return

        if parsed.path == "/api/pipeline/storyboard_batch/start":
            try:
                payload = self.read_json_body()
                self.send_json(
                    pipeline.start_storyboard_batch(
                        payload.get("id", ""),
                        payload.get("episodes") or None,
                        payload.get("model"),
                        payload.get("concurrency"),
                    )
                )
            except Exception as exc:
                logger.exception("storyboard batch start failed")
                self.send_json({"ok": False, "error": str(exc)}, 500)
            return

        if parsed.path == "/api/pipeline/storyboard_batch/resume":
            try:
                payload = self.read_json_body()
                self.send_json(
                    pipeline.resume_storyboard_batch(
                        payload.get("id", ""),
                        payload.get("model"),
                        payload.get("concurrency"),
                    )
                )
            except Exception as exc:
                logger.exception("storyboard batch resume failed")
                self.send_json({"ok": False, "error": str(exc)}, 500)
            return

        if parsed.path == "/api/pipeline/storyboard_missing/apply":
            try:
                payload = self.read_json_body()
                items = payload.get("items")
                if not isinstance(items, list):
                    items = None
                self.send_json(
                    pipeline.asset_gen_add_missing(
                        payload.get("id", ""),
                        items,
                    )
                )
            except Exception as exc:
                logger.exception("storyboard missing apply failed")
                self.send_json({"ok": False, "error": str(exc)}, 500)
            return

        if parsed.path == "/api/pipeline/storyboard_missing/rerun":
            try:
                payload = self.read_json_body()
                self.send_json(
                    pipeline.rerun_missing_asset_storyboards(
                        payload.get("id", ""),
                        payload.get("episodes") or None,
                        payload.get("model"),
                        payload.get("concurrency"),
                    )
                )
            except Exception as exc:
                logger.exception("storyboard missing rerun failed")
                self.send_json({"ok": False, "error": str(exc)}, 500)
            return

        if parsed.path == "/api/pipeline/storyboard_batch/confirm":
            try:
                payload = self.read_json_body()
                self.send_json(
                    pipeline.confirm_storyboard_batch(
                        payload.get("id", ""),
                        payload.get("episodes") or None,
                    )
                )
            except Exception as exc:
                logger.exception("storyboard batch confirm failed")
                self.send_json({"ok": False, "error": str(exc)}, 500)
            return

        if parsed.path == "/api/pipeline/storyboard_repair":
            try:
                payload = self.read_json_body()
                self.send_json(
                    pipeline.repair_storyboard(
                        payload.get("id", ""),
                        payload.get("episode"),
                        payload.get("model"),
                    )
                )
            except Exception as exc:
                logger.exception("storyboard repair failed")
                self.send_json({"ok": False, "error": str(exc)}, 500)
            return

        if parsed.path == "/api/pipeline/storyboard_repair/confirm":
            try:
                payload = self.read_json_body()
                self.send_json(
                    pipeline.confirm_storyboard_repair(payload.get("id", ""))
                )
            except Exception as exc:
                logger.exception("storyboard repair confirm failed")
                self.send_json({"ok": False, "error": str(exc)}, 500)
            return

        if parsed.path == "/api/pipeline/storyboard_repair/recheck":
            try:
                payload = self.read_json_body()
                self.send_json(
                    pipeline.recheck_storyboard_repair(payload.get("id", ""))
                )
            except Exception as exc:
                logger.exception("storyboard repair recheck failed")
                self.send_json({"ok": False, "error": str(exc)}, 500)
            return

        if parsed.path == "/api/pipeline/storyboard_repair/discard":
            try:
                payload = self.read_json_body()
                self.send_json(
                    pipeline.discard_storyboard_repair(payload.get("id", ""))
                )
            except Exception as exc:
                logger.exception("storyboard repair discard failed")
                self.send_json({"ok": False, "error": str(exc)}, 500)
            return

        if parsed.path == "/api/hanshuang/import_storyboards":
            try:
                payload = self.read_json_body()
                self.send_json(
                    hanshuang_import.import_storyboards(
                        payload.get("id", ""),
                        apply=bool(payload.get("apply")),
                        grouping=payload.get("grouping") or "episode",
                        episodes=payload.get("episodes") or None,
                        custom_groups=payload.get("custom_groups") or None,
                        asset_region=payload.get("asset_region") or "all",
                        overwrite=bool(payload.get("overwrite")),
                        plan_token=payload.get("plan_token"),
                    )
                )
            except Exception as exc:
                logger.exception("hanshuang storyboard import failed")
                self.send_json({"ok": False, "error": str(exc)}, 500)
            return

        if parsed.path == "/api/hanshuang/backup":
            try:
                payload = self.read_json_body()
                self.send_json(
                    hanshuang_import.backup_with_event(payload.get("id", ""))
                )
            except Exception as exc:
                logger.exception("hanshuang backup failed")
                self.send_json({"ok": False, "error": str(exc)}, 500)
            return

        if parsed.path == "/api/hanshuang/fix_imported_status":
            try:
                payload = self.read_json_body()
                self.send_json(
                    hanshuang_import.fix_imported_status(
                        payload.get("id", ""),
                        apply=bool(payload.get("apply")),
                    )
                )
            except Exception as exc:
                logger.exception("hanshuang imported status fix failed")
                self.send_json({"ok": False, "error": str(exc)}, 500)
            return

        if parsed.path == "/api/hanshuang/import_assets":
            try:
                payload = self.read_json_body()
                self.send_json(
                    hanshuang_import.import_assets(
                        payload.get("id", ""),
                        region=payload.get("region") or "cn",
                        apply=bool(payload.get("apply")),
                        plan_token=payload.get("plan_token"),
                        limit=payload.get("limit"),
                        names=payload.get("names") or None,
                    )
                )
            except Exception as exc:
                logger.exception("hanshuang asset import failed")
                self.send_json({"ok": False, "error": str(exc)}, 500)
            return

        if parsed.path == "/api/hanshuang/dedupe_assets":
            try:
                payload = self.read_json_body()
                self.send_json(
                    hanshuang_import.dedupe_assets(
                        payload.get("id", ""),
                        region=payload.get("region") or "cn",
                        apply=bool(payload.get("apply")),
                    )
                )
            except Exception as exc:
                logger.exception("hanshuang asset dedupe failed")
                self.send_json({"ok": False, "error": str(exc)}, 500)
            return

        if parsed.path == "/api/voice/plan":
            try:
                payload = self.read_json_body()
                self.send_json(voice_workbench.plan_voice(payload.get("id", "")))
            except Exception as exc:
                logger.exception("voice plan failed")
                self.send_json({"ok": False, "error": str(exc)}, 500)
            return

        if parsed.path == "/api/voice/create_group":
            try:
                payload = self.read_json_body()
                self.send_json(
                    voice_workbench.create_group(
                        payload.get("id", ""),
                        payload.get("plan_token", ""),
                        apply=bool(payload.get("apply")),
                    )
                )
            except Exception as exc:
                logger.exception("voice group creation failed")
                self.send_json({"ok": False, "error": str(exc)}, 500)
            return

        if parsed.path == "/api/voice/status":
            try:
                payload = self.read_json_body()
                self.send_json(
                    voice_workbench.voice_status(payload.get("id", ""))
                )
            except Exception as exc:
                logger.exception("voice status failed")
                self.send_json({"ok": False, "error": str(exc)}, 500)
            return

        if parsed.path == "/api/voice/extract":
            try:
                payload = self.read_json_body()
                self.send_json(
                    voice_workbench.extract_voices(
                        payload.get("id", ""),
                        apply=bool(payload.get("apply")),
                        region=payload.get("region") or "cn",
                    )
                )
            except Exception as exc:
                logger.exception("voice extraction failed")
                self.send_json({"ok": False, "error": str(exc)}, 500)
            return

        if parsed.path == "/api/qc/scan":
            try:
                payload = self.read_json_body()
                limit = payload.get("limit")
                if limit in (None, "", "all"):
                    limit = None
                else:
                    limit = max(1, int(limit))
                self.send_json(
                    video_qc.scan(payload.get("id", ""), limit=limit)
                )
            except Exception as exc:
                logger.exception("output QC scan failed")
                self.send_json({"ok": False, "error": str(exc)}, 500)
            return

        if parsed.path == "/api/qc/report":
            try:
                payload = self.read_json_body()
                self.send_json(video_qc.report(payload.get("id", "")))
            except Exception as exc:
                logger.exception("output QC report failed")
                self.send_json({"ok": False, "error": str(exc)}, 500)
            return

        if parsed.path == "/api/qc/open":
            try:
                payload = self.read_json_body()
                data = video_qc.report(payload.get("id", ""))
                if not data.get("ok"):
                    self.send_json(data)
                    return
                report_path = Path(data["report"]["report_md"])
                self.send_json(actions.open_path(report_path.parent))
            except Exception as exc:
                logger.exception("output QC open failed")
                self.send_json({"ok": False, "error": str(exc)}, 500)
            return

        if parsed.path == "/api/asset_gen/sync":
            try:
                payload = self.read_json_body()
                self.send_json(pipeline.asset_gen_sync(payload.get("id", "")))
            except Exception as exc:
                logger.exception("asset gen sync failed")
                self.send_json({"ok": False, "error": str(exc)}, 500)
            return

        if parsed.path == "/api/asset_gen/share":
            try:
                payload = self.read_json_body()
                self.send_json(
                    pipeline.asset_gen_share(
                        payload.get("id", ""),
                        payload.get("keys") or [],
                    )
                )
            except Exception as exc:
                logger.exception("asset gen share failed")
                self.send_json({"ok": False, "error": str(exc)}, 500)
            return

        if parsed.path == "/api/asset_gen/hanshuang_bundle":
            try:
                payload = self.read_json_body()
                self.send_json(
                    pipeline.asset_gen_hanshuang_bundle(
                        payload.get("id", ""),
                        payload.get("keys") or None,
                        payload.get("region") or "cn",
                    )
                )
            except Exception as exc:
                logger.exception("asset hanshuang bundle failed")
                self.send_json({"ok": False, "error": str(exc)}, 500)
            return

        if parsed.path == "/api/asset_gen/hanshuang_bundle_import":
            try:
                payload = self.read_json_body()
                self.send_json(
                    pipeline.asset_gen_import_hanshuang_bundle(
                        payload.get("id", ""),
                        payload.get("keys") or None,
                        payload.get("region") or "cn",
                        create_project=bool(payload.get("create_project", True)),
                    )
                )
            except Exception as exc:
                logger.exception("asset hanshuang bundle import failed")
                self.send_json({"ok": False, "error": str(exc)}, 500)
            return

        if parsed.path == "/api/asset_gen/share_open":
            try:
                payload = self.read_json_body()
                directory = pipeline.asset_gen_share_dir(payload.get("id", ""))
                if not directory:
                    self.send_json({"ok": False, "error": "分享目录不存在"}, 404)
                    return
                result = actions.open_path(directory)
                self.send_json(result, 200 if result.get("ok") else 404)
            except Exception as exc:
                logger.exception("asset gen share open failed")
                self.send_json({"ok": False, "error": str(exc)}, 500)
            return

        if parsed.path == "/api/asset_gen/generate":
            try:
                payload = self.read_json_body()
                self.send_json(
                    pipeline.asset_gen_generate(
                        payload.get("id", ""),
                        payload.get("types") or None,
                        int(payload.get("limit") or 12),
                        int(payload.get("batch_num") or 1),
                        payload.get("items") or None,
                    )
                )
            except Exception as exc:
                logger.exception("asset gen generate failed")
                self.send_json({"ok": False, "error": str(exc)}, 500)
            return

        if parsed.path == "/api/asset_gen/poll":
            try:
                payload = self.read_json_body()
                self.send_json(pipeline.asset_gen_poll(payload.get("id", "")))
            except Exception as exc:
                logger.exception("asset gen poll failed")
                self.send_json({"ok": False, "error": str(exc)}, 500)
            return

        if parsed.path == "/api/asset_gen/approve_group":
            try:
                payload = self.read_json_body()
                self.send_json(
                    pipeline.asset_gen_approve_group(
                        payload.get("id", ""),
                        payload.get("group", ""),
                    )
                )
            except Exception as exc:
                logger.exception("asset gen group approval failed")
                self.send_json({"ok": False, "error": str(exc)}, 500)
            return

        if parsed.path == "/api/asset_gen/regenerate_group":
            try:
                payload = self.read_json_body()
                self.send_json(
                    pipeline.asset_gen_regenerate_group(
                        payload.get("id", ""),
                        payload.get("group", ""),
                        int(payload.get("batch_num") or 1),
                    )
                )
            except Exception as exc:
                logger.exception("asset gen group regeneration failed")
                self.send_json({"ok": False, "error": str(exc)}, 500)
            return

        if parsed.path == "/api/asset_gen/repair":
            try:
                payload = self.read_json_body()
                self.send_json(
                    pipeline.asset_gen_quick_modify(
                        payload.get("id", ""),
                        payload.get("path", ""),
                        payload.get("instruction", ""),
                    )
                )
            except Exception as exc:
                logger.exception("asset gen repair failed")
                self.send_json({"ok": False, "error": str(exc)}, 500)
            return

        if parsed.path == "/api/asset_gen/enhance":
            try:
                payload = self.read_json_body()
                self.send_json(
                    pipeline.asset_gen_enhance(
                        payload.get("id", ""),
                        payload.get("path", ""),
                    )
                )
            except Exception as exc:
                logger.exception("asset enhancement failed")
                self.send_json({"ok": False, "error": str(exc)}, 500)
            return

        if parsed.path == "/api/asset_gen/photoshop_open":
            try:
                payload = self.read_json_body()
                self.send_json(
                    pipeline.asset_gen_photoshop_open(
                        payload.get("id", ""),
                        payload.get("path", ""),
                    )
                )
            except Exception as exc:
                logger.exception("photoshop open failed")
                self.send_json({"ok": False, "error": str(exc)}, 500)
            return

        if parsed.path == "/api/asset_gen/photoshop_collect":
            try:
                payload = self.read_json_body()
                self.send_json(
                    pipeline.asset_gen_photoshop_collect(
                        payload.get("id", ""),
                        payload.get("token", ""),
                    )
                )
            except Exception as exc:
                logger.exception("photoshop collect failed")
                self.send_json({"ok": False, "error": str(exc)}, 500)
            return

        if parsed.path == "/api/asset_gen/photoshop_cancel":
            try:
                payload = self.read_json_body()
                self.send_json(
                    pipeline.asset_gen_photoshop_cancel(
                        payload.get("id", ""),
                        payload.get("token", ""),
                    )
                )
            except Exception as exc:
                logger.exception("photoshop cancel failed")
                self.send_json({"ok": False, "error": str(exc)}, 500)
            return

        if parsed.path == "/api/style/save":
            try:
                payload = self.read_json_body()
                self.send_json(
                    pipeline.style_save(
                        payload.get("id", ""),
                        payload.get("prompts") or {},
                        payload.get("images") or [],
                    )
                )
            except Exception as exc:
                logger.exception("style save failed")
                self.send_json({"ok": False, "error": str(exc)}, 500)
            return

        if parsed.path == "/api/style/prompts":
            try:
                payload = self.read_json_body()
                self.send_json(
                    pipeline.style_prompt_save(
                        payload.get("name", ""),
                        payload.get("prompt", ""),
                    )
                )
            except Exception as exc:
                logger.exception("style prompt save failed")
                self.send_json({"ok": False, "error": str(exc)}, 500)
            return

        if parsed.path == "/api/style/library/use":
            try:
                payload = self.read_json_body()
                self.send_json(
                    pipeline.style_library_use(
                        payload.get("run_id", ""),
                        payload.get("name", ""),
                    )
                )
            except Exception as exc:
                logger.exception("style library use failed")
                self.send_json({"ok": False, "error": str(exc)}, 500)
            return

        if parsed.path == "/api/style/upload":
            try:
                query = parse_qs(parsed.query)
                run_id = (query.get("id") or [""])[0]
                length = int(self.headers.get("Content-Length", "0"))
                if not run_id or length <= 0:
                    raise ValueError("缺少项目或图片")
                if length > 25 * 1024 * 1024:
                    raise ValueError("单张垫图不能超过 25MB")
                data = self.rfile.read(length)
                self._body_drained = True
                filename = unquote(self.headers.get("X-Filename", "style.png"))
                self.send_json(pipeline.style_upload(run_id, filename, data))
            except Exception as exc:
                logger.exception("style upload failed")
                self.send_json({"ok": False, "error": str(exc)}, 500)
            return

        if parsed.path == "/api/asset_gen/archive":
            try:
                payload = self.read_json_body()
                self.send_json(pipeline.asset_gen_archive(payload.get("id", "")))
            except Exception as exc:
                logger.exception("asset gen archive failed")
                self.send_json({"ok": False, "error": str(exc)}, 500)
            return

        if parsed.path == "/api/asset_gen/archive_restore":
            try:
                payload = self.read_json_body()
                self.send_json(
                    pipeline.asset_gen_restore_archive(
                        payload.get("id", ""),
                        payload.get("items") or [],
                        payload.get("mode") or "candidate",
                    )
                )
            except Exception as exc:
                logger.exception("asset archive restore failed")
                self.send_json({"ok": False, "error": str(exc)}, 500)
            return

        if parsed.path == "/api/asset_gen/confirm":
            try:
                payload = self.read_json_body()
                self.send_json(
                    pipeline.asset_gen_confirm(
                        payload.get("id", ""),
                        bool(payload.get("force")),
                    )
                )
            except Exception as exc:
                logger.exception("asset gen confirm failed")
                self.send_json({"ok": False, "error": str(exc)}, 500)
            return

        if parsed.path == "/api/asset_gen/sync_finals":
            try:
                payload = self.read_json_body()
                self.send_json(
                    pipeline.asset_gen_sync_finals(
                        payload.get("id", ""),
                        payload.get("items") or None,
                    )
                )
            except Exception as exc:
                logger.exception("asset gen sync finals failed")
                self.send_json({"ok": False, "error": str(exc)}, 500)
            return

        if parsed.path == "/api/asset_gen/pick":
            try:
                payload = self.read_json_body()
                self.send_json(
                    pipeline.asset_gen_pick(
                        payload.get("id", ""),
                        payload.get("path", ""),
                    )
                )
            except Exception as exc:
                logger.exception("asset gen pick failed")
                self.send_json({"ok": False, "error": str(exc)}, 500)
            return

        if parsed.path == "/api/asset_gen/pick_many":
            try:
                payload = self.read_json_body()
                self.send_json(
                    pipeline.asset_gen_pick_many(
                        payload.get("id", ""),
                        payload.get("paths") or [],
                    )
                )
            except Exception as exc:
                logger.exception("asset gen batch pick failed")
                self.send_json({"ok": False, "error": str(exc)}, 500)
            return

        if parsed.path == "/api/asset_gen/import":
            try:
                query = parse_qs(parsed.query)
                run_id = (query.get("id") or [""])[0]
                length = int(self.headers.get("Content-Length", "0"))
                if not run_id or length <= 0:
                    raise ValueError("缺少项目或文件")
                data = self.rfile.read(length)
                self._body_drained = True
                filename = unquote(self.headers.get("X-Filename", "asset.png"))
                self.send_json(pipeline.asset_gen_import(run_id, filename, data))
            except Exception as exc:
                logger.exception("asset gen import failed")
                self.send_json({"ok": False, "error": str(exc)}, 500)
            return

        if parsed.path == "/api/pipeline/confirm":
            try:
                payload = self.read_json_body()
                self.send_json(
                    pipeline.confirm_stage(
                        payload.get("id", ""),
                        payload.get("stage", ""),
                    )
                )
            except Exception as exc:
                logger.exception("pipeline confirm failed")
                self.send_json({"ok": False, "error": str(exc)}, 500)
            return

        if parsed.path == "/api/pipeline/save":
            try:
                payload = self.read_json_body()
                self.send_json(
                    pipeline.save_stage_content(
                        payload.get("id", ""),
                        payload.get("stage", ""),
                        payload.get("content", ""),
                        payload.get("episode"),
                    )
                )
            except Exception as exc:
                logger.exception("pipeline save failed")
                self.send_json({"ok": False, "error": str(exc)}, 500)
            return

        if parsed.path == "/api/pipeline/open":
            try:
                payload = self.read_json_body()
                result = pipeline.open_stage(
                    payload.get("id", ""),
                    payload.get("stage", ""),
                )
                self.send_json(result, 200 if result.get("ok") else 404)
            except Exception as exc:
                logger.exception("pipeline open failed")
                self.send_json({"ok": False, "error": str(exc)}, 500)
            return

        if parsed.path == "/api/pipeline/open_file":
            try:
                payload = self.read_json_body()
                result = pipeline.open_viewer_file(
                    payload.get("id", ""),
                    payload.get("scope", ""),
                    payload.get("path", ""),
                )
                self.send_json(result, 200 if result.get("ok") else 404)
            except Exception as exc:
                logger.exception("pipeline open_file failed")
                self.send_json({"ok": False, "error": str(exc)}, 500)
            return

        if parsed.path in {"/api/share/copy_image", "/api/share/wechat"}:
            try:
                payload = self.read_json_body()
                image_path = pipeline.viewer_file_path(
                    payload.get("id", ""),
                    payload.get("scope", ""),
                    payload.get("path", ""),
                )
                if not image_path:
                    self.send_json({"ok": False, "error": "图片不存在"}, 404)
                    return
                result = wechat_share.copy_image_for_wechat(image_path)
                self.send_json(result, 200 if result.get("ok") else 500)
            except Exception as exc:
                logger.exception("copy image for WeChat failed")
                self.send_json({"ok": False, "error": str(exc)}, 500)
            return

        if parsed.path == "/api/knowledge/open":
            result = actions.open_path(config.MANJU / "00_流程文档")
            self.send_json(result, 200 if result.get("ok") else 404)
            return

        if parsed.path == "/api/device/open":
            try:
                payload = self.read_json_body()
                result = device_scan.open_directory(payload.get("key", ""))
                self.send_json(result, 200 if result.get("ok") else 404)
            except Exception as exc:
                logger.exception("device open failed")
                self.send_json({"ok": False, "error": str(exc)}, 500)
            return

        if parsed.path == "/api/device/register":
            try:
                token = str(self.headers.get("X-Device-Token", "") or "")
                if not device_registry.check_token(token):
                    self.send_json({"ok": False, "error": "设备代理令牌无效"}, 403)
                    return
                payload = self.read_json_body()
                self.send_json(
                    device_registry.register(
                        payload,
                        str(self.client_address[0]),
                    )
                )
            except Exception as exc:
                logger.exception("device register failed")
                self.send_json({"ok": False, "error": str(exc)}, 500)
            return

        self.send_json({"ok": False, "error": "not found"}, 404)

    def log_message(self, fmt: str, *args) -> None:
        logger.info("[console] " + fmt % args)


def open_app(url: str) -> None:
    if EDGE.exists():
        subprocess.Popen(
            [str(EDGE), f"--app={url}"],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
    else:
        webbrowser.open(url)


def main() -> int:
    parser = argparse.ArgumentParser(description="工作流总控台")
    parser.add_argument("--port", type=int, default=config.PORT)
    parser.add_argument("--host", default=config.HOST)
    parser.add_argument("--no-browser", action="store_true")
    args = parser.parse_args()

    if not WORKFLOWS_FILE.exists():
        print(f"缺少数据文件：{WORKFLOWS_FILE}")
        return 1

    try:
        workflows = load_workflows()
    except Exception as exc:
        print(f"工作流数据读取失败：{exc}")
        return 1

    display_host = args.host
    if display_host in {"0.0.0.0", "::"}:
        display_host = lan_ip() or "127.0.0.1"
    if port_open(args.port, host=display_host):
        print(f"端口 {args.port} 已有服务在运行，直接打开：http://{display_host}:{args.port}/")
        if not args.no_browser:
            open_app(f"http://{display_host}:{args.port}/")
        return 0

    try:
        recovered = pipeline.recover_interrupted_runs()
        if recovered:
            logger.warning("recovered interrupted runs: %s", ", ".join(recovered))
            print(f"已恢复中断的任务：{len(recovered)} 个")
    except Exception:
        logger.exception("interrupted run recovery failed")

    # 绑定地址决定「回环来源算不算本机」，必须在监听前同步，
    # 否则 --host 覆盖配置时会按旧值误判。
    accounts.set_bind_host(host=args.host)
    if accounts.setup_window_is_risky():
        msg = "\n".join([
            "=" * 68,
            "【安全提示】所有者尚未设置登录密码，本机可免密进入。",
            "  服务监听在对外地址（%s），若前面挂了反向代理或内网穿透，" % args.host,
            "  外部访客也能直接进入工作台。",
            "  请立刻打开工作台 -> 账号面板 -> 设置密码。",
            "  设置完成后本提示会自动消失。",
            "=" * 68,
        ])
        print(msg)
        logger.warning(msg)

    # 局域网自动发现：同网客户端广播一次就能找到这台工作台，不用手填 IP。
    # 启动失败只降级（发现不可用），不影响 HTTP 服务。
    if bool(config.CONFIG.get("discovery", {}).get("enabled", True)):
        try:
            import discovery as discovery_module

            discovery_module.DiscoveryResponder(
                http_port=args.port,
                lan_ip=lan_ip() or "",
                name=socket.gethostname(),
                host="0.0.0.0" if args.host in {"0.0.0.0", "::"} else args.host,
                version=(build_info.one_line().split(" ")[0] if build_info.one_line() else ""),
                on_log=lambda message: logger.info("discovery: %s", message),
            ).start()
        except Exception:
            logger.exception("discovery 启动失败，已跳过")

    server = ThreadingHTTPServer((args.host, args.port), Handler)
    url = f"http://{display_host}:{args.port}/"
    print(f"工作流总控台：{url}")
    logger.info(
        "server start %s bind=%s:%s auth=%s workflows=%d",
        url,
        args.host,
        args.port,
        config.REQUIRE_AUTH,
        len(workflows),
    )
    print(f"工作流数量：{len(workflows)}")
    logger.info("build %s", build_info.one_line())
    print(f"代码版本：{build_info.one_line()}")
    if args.host in {"0.0.0.0", "::"}:
        print(f"局域网协同地址：{url}")
        print(
            "登录保护："
            + ("已开启" if config.REQUIRE_AUTH else "未开启（仅建议可信局域网）")
        )
    print("只读面板，不写生产数据。Ctrl+C 退出。")

    if not args.no_browser:
        threading.Timer(0.6, lambda: open_app(url)).start()

    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\n已停止。")
        logger.info("server stopped")
    finally:
        server.server_close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
