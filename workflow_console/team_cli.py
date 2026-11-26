#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""工作台云端协同管理 CLI。"""

from __future__ import annotations

import argparse
import getpass
import json
import os
import sys
import urllib.error
import urllib.request

import config


BASE_URL = os.environ.get(
    "WORKFLOW_URL",
    f"http://127.0.0.1:{config.PORT}",
).rstrip("/")


def request(path: str, payload: dict | None = None, token: str = "") -> dict:
    body = None if payload is None else json.dumps(payload).encode("utf-8")
    req = urllib.request.Request(
        BASE_URL + path,
        data=body,
        method="POST" if payload is not None else "GET",
    )
    req.add_header("Content-Type", "application/json")
    if token:
        req.add_header("X-Session-Token", token)
    try:
        with urllib.request.urlopen(req, timeout=20) as response:
            return json.loads(response.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        try:
            data = json.loads(exc.read().decode("utf-8"))
        except Exception:
            data = {"ok": False, "error": f"HTTP {exc.code}"}
        return data
    except urllib.error.URLError as exc:
        return {"ok": False, "error": f"无法连接工作台：{exc.reason}"}


def login() -> str:
    boot = request("/api/account/bootstrap", {"token": ""})
    if boot.get("ok") and boot.get("session", {}).get("token"):
        return str(boot["session"]["token"])
    if not boot.get("requires_login"):
        raise SystemExit(boot.get("error") or "账号服务不可用")
    print("需要所有者或管理员登录。")
    username = input("用户名 [owner]: ").strip() or "owner"
    password = getpass.getpass("密码: ")
    result = request(
        "/api/account/login",
        {"username": username, "password": password},
    )
    if not result.get("ok") or not result.get("session", {}).get("token"):
        raise SystemExit(result.get("error") or "登录失败")
    return str(result["session"]["token"])


def print_team(data: dict) -> None:
    if not data.get("ok"):
        raise SystemExit(data.get("error") or "读取团队失败")
    cloud = data.get("cloud") or {}
    print(
        f"{data.get('team_name')} · 在线 {data.get('online_count', 0)} / "
        f"{data.get('member_count', 0)}"
    )
    if cloud.get("lan_url") or cloud.get("base_url"):
        print(f"协作地址：{cloud.get('public_url') or cloud.get('lan_url') or cloud.get('base_url')}")
    print("")
    for item in data.get("members") or []:
        dot = "●" if item.get("online") else "○"
        project = f" · {item.get('project_id')}" if item.get("project_id") else ""
        activity = f" · {item.get('activity')}" if item.get("activity") else ""
        print(
            f"{dot} {item.get('display_name')} @{item.get('username')} "
            f"[{item.get('role_label')}]{project}{activity}"
        )
    invites = data.get("invites") or []
    if invites:
        print("\n可用邀请码：")
        for item in invites:
            print(
                f"  {item.get('code')} · {item.get('role_label')} · "
                f"剩余 {item.get('remaining_uses')} 次 · 到期 {item.get('expires_at')}"
            )


def command_list(args: argparse.Namespace) -> None:
    token = login()
    print_team(request("/api/team/summary", token=token))


def command_invite(args: argparse.Namespace) -> None:
    token = login()
    result = request(
        "/api/team/invite",
        {
            "role": args.role,
            "expires_hours": args.hours,
            "max_uses": args.uses,
        },
        token,
    )
    if not result.get("ok"):
        raise SystemExit(result.get("error") or "创建邀请码失败")
    invite = result["invite"]
    status = request("/api/cloud/status")
    base = (
        status.get("main_lan_url")
        or status.get("main_url")
        or status.get("public_url")
        or status.get("lan_url")
        or status.get("base_url")
        or BASE_URL
    )
    print(f"邀请码：{invite['code']}")
    print(f"角色：{invite['role_label']}")
    print(f"可用次数：{invite['remaining_uses']}")
    print(f"到期：{invite['expires_at']}")
    print(f"加入地址：{base.rstrip('/')}/join?code={invite['code']}")


def command_member(args: argparse.Namespace) -> None:
    token = login()
    password = args.password or getpass.getpass("成员初始密码（至少 8 位）: ")
    result = request(
        "/api/team/members",
        {
            "username": args.username,
            "display_name": args.name,
            "password": password,
            "role": args.role,
        },
        token,
    )
    if not result.get("ok"):
        raise SystemExit(result.get("error") or "创建成员失败")
    user = result["user"]
    print(
        f"已创建：{user.get('display_name')} @{user.get('username')} "
        f"[{user.get('role_label')}]"
    )


def command_role(args: argparse.Namespace) -> None:
    token = login()
    result = request(
        "/api/team/members/role",
        {"user_id": args.user_id, "role": args.role},
        token,
    )
    if not result.get("ok"):
        raise SystemExit(result.get("error") or "修改角色失败")
    user = result["user"]
    print(f"已修改：{user.get('display_name')} → {user.get('role_label')}")


def command_remove(args: argparse.Namespace) -> None:
    token = login()
    result = request(
        "/api/team/members/remove",
        {"user_id": args.user_id},
        token,
    )
    if not result.get("ok"):
        raise SystemExit(result.get("error") or "移除成员失败")
    print("成员已移除")


def command_password(args: argparse.Namespace) -> None:
    token = login()
    current = getpass.getpass("当前密码（首次设置直接回车）: ")
    new_password = getpass.getpass("新密码（至少 8 位）: ")
    confirm = getpass.getpass("再次输入新密码: ")
    if new_password != confirm:
        raise SystemExit("两次输入的新密码不一致")
    result = request(
        "/api/account/password",
        {
            "current_password": current,
            "new_password": new_password,
        },
        token,
    )
    if not result.get("ok"):
        raise SystemExit(result.get("error") or "设置密码失败")
    print("登录密码已设置")


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="工作台云端协同管理")
    parser.add_argument(
        "--url",
        default=BASE_URL,
        help="工作台地址，默认读取 WORKFLOW_URL 或本机配置",
    )
    subparsers = parser.add_subparsers(dest="command", required=True)

    list_parser = subparsers.add_parser("list", help="查看成员和邀请码")
    list_parser.set_defaults(func=command_list)

    invite_parser = subparsers.add_parser("invite", help="创建邀请码")
    invite_parser.add_argument(
        "--role",
        choices=["admin", "editor", "viewer"],
        default="editor",
    )
    invite_parser.add_argument("--hours", type=int, default=72)
    invite_parser.add_argument("--uses", type=int, default=1)
    invite_parser.set_defaults(func=command_invite)

    member_parser = subparsers.add_parser("member", help="直接创建成员")
    member_parser.add_argument("username")
    member_parser.add_argument("name")
    member_parser.add_argument(
        "--role",
        choices=["admin", "editor", "viewer"],
        default="editor",
    )
    member_parser.add_argument("--password", default="")
    member_parser.set_defaults(func=command_member)

    role_parser = subparsers.add_parser("role", help="修改成员角色")
    role_parser.add_argument("user_id")
    role_parser.add_argument(
        "role",
        choices=["admin", "editor", "viewer"],
    )
    role_parser.set_defaults(func=command_role)

    remove_parser = subparsers.add_parser("remove", help="移除成员")
    remove_parser.add_argument("user_id")
    remove_parser.set_defaults(func=command_remove)

    password_parser = subparsers.add_parser("password", help="设置当前账号密码")
    password_parser.set_defaults(func=command_password)
    return parser


def main() -> int:
    global BASE_URL
    args = build_parser().parse_args()
    BASE_URL = str(args.url).rstrip("/")
    args.func(args)
    return 0


if __name__ == "__main__":
    sys.exit(main())
