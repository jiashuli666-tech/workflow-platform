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

import accounts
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


def _ask_password(label: str) -> str:
    """读一个密码。

    有真实终端时用 getpass（不回显，避免旁人看到）；
    没有终端（管道 / CI / 自动化脚本）时退回 input，否则会直接挂住 ——
    getpass 在没有控制台的环境里读不到管道输入。
    """
    if sys.stdin is not None and sys.stdin.isatty():
        return getpass.getpass(label)
    print(f"{label}（非交互环境，输入会回显）")
    return input()


def _service_is_running(port: int) -> bool:
    """只探端口，不问 HTTP 鉴权 —— 这里只需要知道服务是否活着。"""
    import socket

    try:
        with socket.create_connection(("127.0.0.1", port), timeout=1):
            return True
    except OSError:
        return False


def command_reset_password(args: argparse.Namespace) -> None:
    """离线重置所有者密码。绕过所有鉴权，只给命令行用。

    为什么需要它：login() 要密码、change_password() 要登录态，
    team_cli 每个命令都先 login —— 忘了密码就永久锁死。
    这是开源产品不能接受的行为。
    """
    print()
    print("=" * 62)
    print("  离线重置所有者密码")
    print("=" * 62)
    print("  这一步 **不需要登录、不经过任何鉴权**。")
    print("  只有能在这台机器上打开命令行的人才做得到。")
    print("  凭据文件：%s" % accounts.ACCOUNTS_FILE)
    print("=" * 62)
    print()

    # 服务在跑时必须拒绝，不能「先做再提醒」。
    #
    # 实测过的后果：运行中的服务把会话缓存在内存里。我们删掉盘上的会话后，
    # 服务下一次保存（任何一次登录都会触发）会把旧会话写回磁盘 ——
    # 旧登录态复活，而且重启也救不回来（已经被写回盘了）。
    #
    # 所以只有「服务已停」时，重置才真正生效。
    if _service_is_running(config.PORT):
        raise SystemExit(
            "\n服务正在运行（端口 %s），无法安全重置。\n"
            "\n"
            "原因：运行中的服务在内存里缓存着登录会话，重置后它会把\n"
            "旧会话写回磁盘，等于没吊销 —— 旧的登录状态仍然有效。\n"
            "\n"
            "请先停止服务，再重新运行本命令：\n"
            "    py -3.12 tools\\release_flow.py verify  （会重启到最新代码）\n"
            "  或手动关闭工作台窗口后重试。\n"
            % config.PORT
        )

    confirm = input("确认继续？输入 yes 继续，其它任意键取消: ").strip().lower()
    if confirm != "yes":
        raise SystemExit("已取消，未做任何修改")

    new_password = _ask_password("新密码（至少 8 位）: ")
    confirm_password = _ask_password("再次输入新密码: ")
    if new_password != confirm_password:
        raise SystemExit("两次输入不一致，未做任何修改")
    if len(new_password) < 8:
        raise SystemExit("新密码至少 8 位，未做任何修改")

    result = accounts.offline_reset_owner_password(new_password)
    if not result.get("ok"):
        raise SystemExit(result.get("error") or "重置失败")

    print()
    print("密码已重置：账号 %s" % result.get("username"))
    print("  已清理旧会话：%d 个" % int(result.get("removed_sessions") or 0))
    print("  已解除该账号的登录锁定")
    print()

    print("服务当前是停止状态，没有旧会话被写回的风险。")
    print("下一步：启动服务，用新密码登录。")
    print()
    print("  py -3.12 tools\release_flow.py verify")
    print()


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

    reset_parser = subparsers.add_parser(
        "reset-password",
        help="离线重置所有者密码（忘记密码时用，不需要登录）",
    )
    reset_parser.set_defaults(func=command_reset_password)
    return parser


def main() -> int:
    global BASE_URL
    args = build_parser().parse_args()
    BASE_URL = str(args.url).rstrip("/")
    args.func(args)
    return 0


if __name__ == "__main__":
    sys.exit(main())
