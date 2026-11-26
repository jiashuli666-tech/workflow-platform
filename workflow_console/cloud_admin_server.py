#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""云端协同控制台：只管理成员、邀请和在线状态，不执行流水线。"""

from __future__ import annotations

import argparse
import json
import queue
import socket
import threading
import time
from datetime import datetime
from http.cookies import SimpleCookie
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, unquote, urlparse

import accounts
import config


BASE = Path(__file__).resolve().parent
ADMIN_PORT = int(__import__("os").environ.get("CLOUD_ADMIN_PORT", "8897"))
ADMIN_HOST = __import__("os").environ.get("CLOUD_ADMIN_HOST", "0.0.0.0")
MAIN_PORT = int(__import__("os").environ.get("WORKFLOW_PORT", config.PORT))


def now_iso() -> str:
    return datetime.now().astimezone().isoformat(timespec="seconds")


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


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, fmt: str, *args) -> None:
        print(f"{now_iso()} {self.address_string()} {fmt % args}")

    def send_json(
        self,
        payload: dict,
        status: int = 200,
        headers: dict | None = None,
    ) -> None:
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Length", str(len(body)))
        for key, value in (headers or {}).items():
            self.send_header(key, value)
        self.end_headers()
        self.wfile.write(body)

    def read_json_body(self) -> dict:
        length = int(self.headers.get("Content-Length", "0"))
        if not length:
            return {}
        return json.loads(self.rfile.read(length).decode("utf-8"))

    def token(self, parsed=None) -> str:
        value = str(self.headers.get("X-Session-Token", "") or "").strip()
        if not value:
            cookie = SimpleCookie()
            try:
                cookie.load(self.headers.get("Cookie", ""))
            except Exception:
                cookie = SimpleCookie()
            morsel = cookie.get("wb_session")
            value = str(morsel.value if morsel else "").strip()
        if not value and parsed is not None:
            value = str((parse_qs(parsed.query).get("token") or [""])[0]).strip()
        return value

    def session_cookie(self, token: str) -> str:
        return (
            f"wb_session={token}; Path=/; HttpOnly; SameSite=Lax; "
            f"Max-Age={accounts.SESSION_TTL_SECONDS}"
        )

    def clear_session_cookie(self) -> str:
        return "wb_session=; Path=/; HttpOnly; SameSite=Lax; Max-Age=0"

    def base_url(self) -> str:
        host = self.headers.get("X-Forwarded-Host") or self.headers.get("Host")
        if not host:
            host = f"{lan_ip() or '127.0.0.1'}:{ADMIN_PORT}"
        proto = self.headers.get("X-Forwarded-Proto") or "http"
        return f"{proto}://{host}".rstrip("/")

    def cloud_meta(self) -> dict:
        base = self.base_url()
        parsed = urlparse(base)
        hostname = parsed.hostname or lan_ip() or "127.0.0.1"
        lan = lan_ip()
        return {
            "admin_url": base,
            "main_url": f"http://{hostname}:{MAIN_PORT}/",
            "lan_url": f"http://{lan}:{ADMIN_PORT}" if lan else "",
            "main_lan_url": f"http://{lan}:{MAIN_PORT}/" if lan else "",
            "require_auth": True,
            "mode": "cloud-control",
            "now": now_iso(),
        }

    def require_session(self, parsed=None) -> dict:
        return accounts.me(self.token(parsed))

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

    def send_auth_error(self) -> None:
        self.send_json(
            {"ok": False, "error": "请先登录", "requires_login": True},
            401,
        )

    def do_GET(self) -> None:
        parsed = urlparse(self.path)
        if parsed.path in {"/", "/index.html", "/cloud"}:
            path = BASE / "web" / "cloud_admin.html"
            body = path.read_bytes()
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Cache-Control", "no-store")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            return
        if parsed.path == "/api/cloud/status":
            self.send_json({"ok": True, **self.cloud_meta()})
            return
        if parsed.path == "/api/team/events":
            self.stream_events(parsed)
            return
        if parsed.path == "/api/team/summary":
            session = self.require_session(parsed)
            if not session.get("ok"):
                self.send_auth_error()
                return
            data = accounts.list_team(self.token(parsed))
            data["cloud"] = self.cloud_meta()
            self.send_json(data)
            return
        if parsed.path == "/api/account/sessions":
            session = self.require_session(parsed)
            if not session.get("ok"):
                self.send_auth_error()
                return
            self.send_json(accounts.list_sessions(self.token(parsed)))
            return
        self.send_json({"ok": False, "error": "Not found"}, 404)

    def do_POST(self) -> None:
        parsed = urlparse(self.path)
        try:
            payload = self.read_json_body()
        except Exception:
            self.send_json({"ok": False, "error": "bad request"}, 400)
            return

        if parsed.path == "/api/account/bootstrap":
            token = str(payload.get("token") or self.token(parsed))
            source = accounts.resolve_client_source(
                self.client_address[0], self.headers
            )
            trust_local = accounts.source_is_trusted_loopback(
                source, accounts.owner_has_password()
            )
            result = accounts.bootstrap(
                token,
                allow_auto_login=trust_local,
                device=self.request_device(),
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
                headers["Set-Cookie"] = self.session_cookie(session_token)
            self.send_json(result, headers=headers)
            return

        if parsed.path == "/api/team/join":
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
            return

        if parsed.path == "/api/account/logout":
            result = accounts.logout(self.token(parsed))
            self.send_json(
                result,
                headers={"Set-Cookie": self.clear_session_cookie()},
            )
            return

        protected = {
            "/api/team/invite",
            "/api/team/members",
            "/api/team/members/role",
            "/api/team/members/remove",
            "/api/team/members/password",
            "/api/team/members/reveal-password",
            "/api/team/presence",
            "/api/account/sessions/revoke",
        }
        if parsed.path in protected:
            session = self.require_session(parsed)
            if not session.get("ok"):
                self.send_auth_error()
                return

        token = self.token(parsed)
        if parsed.path == "/api/team/invite":
            self.send_json(
                accounts.create_invite(
                    token,
                    payload.get("role", "editor"),
                    int(payload.get("expires_hours", 72) or 72),
                    int(payload.get("max_uses", 1) or 1),
                )
            )
            return
        if parsed.path == "/api/team/members":
            self.send_json(
                accounts.create_member(
                    token,
                    payload.get("username", ""),
                    payload.get("display_name", ""),
                    payload.get("password", ""),
                    payload.get("role", "editor"),
                )
            )
            return
        if parsed.path == "/api/team/members/role":
            self.send_json(
                accounts.update_member_role(
                    token,
                    payload.get("user_id", ""),
                    payload.get("role", "editor"),
                )
            )
            return
        if parsed.path == "/api/team/members/remove":
            self.send_json(
                accounts.remove_member(
                    token,
                    payload.get("user_id", ""),
                )
            )
            return
        if parsed.path == "/api/team/members/password":
            self.send_json(
                accounts.reset_member_password(
                    token,
                    payload.get("user_id", ""),
                    payload.get("new_password", ""),
                )
            )
            return
        if parsed.path == "/api/team/members/reveal-password":
            self.send_json(
                accounts.reveal_member_password(
                    token,
                    payload.get("user_id", ""),
                )
            )
            return
        if parsed.path == "/api/team/presence":
            self.send_json(
                accounts.touch_presence(
                    token,
                    payload.get("project_id", ""),
                    payload.get("activity", "云端控制台"),
                )
            )
            return
        if parsed.path == "/api/account/sessions/revoke":
            self.send_json(
                accounts.revoke_session(
                    token,
                    payload.get("session_id", ""),
                )
            )
            return
        self.send_json({"ok": False, "error": "Not found"}, 404)

    def stream_events(self, parsed) -> None:
        session = self.require_session(parsed)
        if not session.get("ok"):
            self.send_auth_error()
            return
        token = self.token(parsed)
        subscriber = accounts.subscribe_events()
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


def main() -> int:
    parser = argparse.ArgumentParser(description="工作台云端协同控制台")
    parser.add_argument("--host", default=ADMIN_HOST)
    parser.add_argument("--port", type=int, default=ADMIN_PORT)
    args = parser.parse_args()
    # 与主服务一致：绑定地址决定「回环来源算不算本机」
    accounts.set_bind_host(host=args.host)

    server = ThreadingHTTPServer((args.host, args.port), Handler)
    host = args.host
    if host in {"0.0.0.0", "::"}:
        host = lan_ip() or "127.0.0.1"
    print(f"云端协同控制台：http://{host}:{args.port}/")
    print(f"执行工作台：http://{host}:{MAIN_PORT}/")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
