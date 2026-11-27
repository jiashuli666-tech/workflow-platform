#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Local account and session management for the workflow console."""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import os
import queue
import re
import secrets
import threading
import time
import uuid
from datetime import datetime, timedelta
from pathlib import Path

import config

try:
    from guard import guard_shrink  # 落盘前的塌方熔断（CodeBuddy 的独立模块）
except Exception:  # 精简打包环境没有 guard.py 时降级，账号模块不能因它 import 失败
    guard_shrink = None
import project_org
import projects as projects_module


ACCOUNTS_FILE = config.BASE / "data" / "accounts.json"
SESSIONS_FILE = config.BASE / "data" / "sessions.json"
SESSION_TTL_SECONDS = 30 * 24 * 60 * 60
# 本机信任 cookie：只在本机浏览器上保存，用来免去每天输密码。
# 与 session 不同，它的有效期是一年，且必须由服务端私钥签名 —— 外网客户端
# 伪造不出来；服务端还必须先确认来源是纯回环（见 local_trust_allowed）。
LOCAL_TRUST_COOKIE = "wb_local_trust"
LOCAL_TRUST_KEY_FILE = config.BASE / "data" / "local_trust.key"
LOCAL_TRUST_TTL_SECONDS = 365 * 24 * 60 * 60
PRESENCE_TTL_SECONDS = 45
PBKDF2_ITERATIONS = 260_000
ACTIVITY_LIMIT = 120

# 登录防爆破：按「账号 + 来源」记录失败，窗口内失败到达阈值就短暂锁定。
# 记在内存不落盘：重启即清零是可接受的代价，也避免每次失败都写 accounts.json。
LOGIN_MAX_FAILURES = 10
LOGIN_FAILURE_WINDOW_SECONDS = 5 * 60
LOGIN_LOCK_SECONDS = 5 * 60
# 本机回环豁免，避免把老板在自己机器上锁死。
# 具体能不能信任，由 source_is_trusted_loopback() 综合判断：
#   1. 请求有没有经过代理（转发头）
#   2. 服务监听的是回环地址还是对外地址（启动参数，外部改不了）
#   3. 所有者是否已经设过密码（未设密码时必须放行，否则永远设不了）
LOOPBACK_SOURCES = frozenset({"127.0.0.1", "::1", "localhost"})
# 命中锁定后最多记这么多条，防止来源伪造地址把内存撑大。
LOGIN_FAILURE_KEYS_LIMIT = 2000

# 反向代理转发头。nginx / frp / Tailscale funnel / cloudflared 都会加，
# 加了之后 client_address 恒为 127.0.0.1，不能再据此认定本机直连。
#
# X-Forwarded-Host 也在这里：它和 X-Forwarded-For 一样由代理添加、
# 客户端可伪造，只能当作「经过了代理」的阳性证据，
# 绝不能当作 Host 的替代品去判断「这是不是本机」。
PROXY_HEADERS = (
    "X-Forwarded-For",
    "X-Real-IP",
    "Forwarded",
    "X-Forwarded-Host",
)
_PROXY_SOURCE_PREFIX = "proxy:"
_UNTRUSTED_LOOPBACK_PREFIX = "loopback-untrusted:"
# 显式开关：WORKFLOW_TRUST_LOOPBACK=0 时，连真正的本机回环也不自动登录，
# 一律走账号密码与失败计数（挂代理、或多人共用一台机器时用）。
_TRUST_LOOPBACK_ENV = os.environ.get("WORKFLOW_TRUST_LOOPBACK")
TRUST_LOOPBACK = ("" if _TRUST_LOOPBACK_ENV is None else _TRUST_LOOPBACK_ENV).strip().lower() not in {
    "0",
    "false",
    "no",
    "off",
}

# 服务监听的是不是纯回环地址。这是**启动参数**，外部请求改不了，
# 比任何 HTTP 头都可靠。绑 0.0.0.0 意味着「我打算让别人访问」，
# 此时从 127.0.0.1 进来的请求不再天然等于「本机使用者」。
#
# 注意：server.py 支持 --host 覆盖配置，所以启动时要用 set_bind_host()
# 同步真实绑定地址，否则会按配置文件的值误判。
_LOOPBACK_BIND_HOSTS = frozenset({"127.0.0.1", "localhost", "::1", "[::1]", ""})
_BIND_HOST = str(getattr(config, "HOST", "") or "").strip().lower()
BIND_IS_LOOPBACK = _BIND_HOST in _LOOPBACK_BIND_HOSTS


def set_bind_host(host: str) -> None:
    """记录服务实际绑定的地址（应在创建监听之前调用一次）。"""
    global _BIND_HOST, BIND_IS_LOOPBACK
    _BIND_HOST = str(host or "").strip().lower()
    BIND_IS_LOOPBACK = _BIND_HOST in _LOOPBACK_BIND_HOSTS


def forwarded_source(headers) -> str:
    """返回代理声明的原始来源；没走代理返回空串。"""
    if headers is None:
        return ""
    for key in PROXY_HEADERS:
        try:
            value = str(headers.get(key, "") or "").strip()
        except Exception:
            value = ""
        if value:
            # X-Forwarded-For 是逗号链，第一个才是真实客户端。
            return value.split(",")[0].strip()
    return ""


# 真本机直连时，浏览器发的 Host 只会是这几个主机名之一。
LOOPBACK_HOSTS = frozenset({"localhost", "127.0.0.1", "::1", "[::1]"})


def host_of(headers) -> str:
    """取 Host 头里的主机名（去掉端口、转小写）。取不到返回空串。

    只认真正的 Host。X-Forwarded-Host 可被客户端伪造，绝不拿它当
    「这是本机」的证据 —— 它只在 forwarded_source() 里充当「经过代理」的信号。
    """
    if headers is None:
        return ""
    try:
        raw = str(headers.get("Host", "") or "").strip()
    except Exception:
        raw = ""
    if not raw:
        return ""
    host = raw.split(",")[0].strip()
    # IPv6 是 [::1]:8898 这种写法，先摘括号
    if host.startswith("["):
        return host.split("]")[0] + "]"
    return host.split(":")[0].strip().lower()


def resolve_client_source(client_address: str, headers=None) -> str:
    """把连接来源解析成可用于鉴权判断的标识。

    回环地址只有在「确实是从本机浏览器来的」时才算回环，判据两道：

    1. 请求带 X-Forwarded-For / X-Real-IP / Forwarded → 一定经过代理，
       来源记为 "proxy:<原始来源>"，永远不算回环。
    2. 即使代理什么头都不转发（frp 默认如此），只要 Host 不是回环主机名，
       就说明是从隧道/域名进来的，同样不算回环。Host 缺失时从严处理。

    TRUST_LOOPBACK=0 时，真本机回环也降级成普通来源，走正常登录。
    """
    addr = str(client_address or "").strip()
    forwarded = forwarded_source(headers)
    if forwarded:
        return f"{_PROXY_SOURCE_PREFIX}{forwarded}"

    if addr.lower() in LOOPBACK_SOURCES:
        host = host_of(headers)
        if host not in LOOPBACK_HOSTS:
            # frp / funnel / cloudflared 把外网请求从 127.0.0.1 递进来，
            # 且可能不带任何转发头，只能靠 Host 认出来。
            return f"{_PROXY_SOURCE_PREFIX}{host or 'unknown-host'}"
        if not TRUST_LOOPBACK:
            return f"{_UNTRUSTED_LOOPBACK_PREFIX}{addr}"
        return addr

    return addr


def is_loopback_source(source: str) -> bool:
    return str(source or "").strip().lower() in LOOPBACK_SOURCES


def source_is_trusted_loopback(source: str, owner_has_password: bool) -> bool:
    """这条来源能不能被当作「本机使用者」。

    逐步收紧，任何一步不满足就返回 False：

    1. 来源必须是回环（转发头已由 resolve_client_source 处理掉）。
    2. 用户显式关掉信任（WORKFLOW_TRUST_LOOPBACK=0）—— 最高优先级，尊重配置。
    3. 服务只绑回环地址 —— 这台机器本来就只有自己能用，可信。
    4. 服务绑对外地址：
       - 所有者**尚未设密码** -> 放行。这是全新机器唯一的初始化路径
         （设置密码需要登录态，登录态只能从 bootstrap 拿到），
         拒绝就会死锁。时间窗有限，设完密码即进入下一条。
       - 已设密码 -> 不信任。堵住 nginx 默认把 Host 改写成 127.0.0.1
         时，外网请求被当成本机（自动登录 + 登录锁定豁免同时失效）。
    """
    if not is_loopback_source(source):
        return False
    if not TRUST_LOOPBACK:
        return False
    if BIND_IS_LOOPBACK:
        return True
    # 绑对外地址：只允许在「尚未设密码」的初始化窗口内信任本机
    return not owner_has_password

_LOCK = threading.RLock()
_SESSIONS: dict[str, dict] = {}
_PRESENCE: dict[str, dict] = {}
_ACTIVITY: list[dict] = []
# 订阅者队列 -> 用户 id（"" 表示匿名订阅，只收广播）
_SUBSCRIBERS: dict[queue.Queue, str] = {}
_LOGIN_FAILURES: dict[str, dict] = {}

ROLE_LABELS = {
    "owner": "所有者",
    "admin": "管理员",
    "editor": "编辑",
    "viewer": "只读",
}


def _now() -> str:
    return datetime.now().astimezone().isoformat(timespec="seconds")


def _load_store() -> dict:
    if not ACCOUNTS_FILE.is_file():
        return {"version": 1, "owner_id": "", "users": [], "invites": []}
    try:
        store = json.loads(ACCOUNTS_FILE.read_text(encoding="utf-8"))
    except Exception:
        return {"version": 1, "owner_id": "", "users": [], "invites": []}
    store.setdefault("version", 1)
    store.setdefault("owner_id", "")
    store.setdefault("users", [])
    store.setdefault("invites", [])
    try:
        if _migrate_phones(store):
            _save_store(store)
    except Exception:
        # 迁移失败不能挡住读取，下次读到再试
        pass
    return store


def _accounts_on_disk() -> int:
    """盘上现有用户数。文件不存在按 0（首次安装，不算塌方）。"""
    try:
        payload = json.loads(ACCOUNTS_FILE.read_text(encoding="utf-8"))
    except Exception:
        return 0
    return len(payload.get("users") or [])


def _save_store(store: dict) -> None:
    # 落盘前的塌方熔断：用户数骤减（整份被夹具覆盖的形状）直接拒绝。
    # 今天三次账号丢失全是这个形状；正常删成员（3→2）不会触发。
    if guard_shrink is not None:
        guard_shrink(
            "accounts.json",
            _accounts_on_disk(),
            len(store.get("users") or []),
        )
    ACCOUNTS_FILE.parent.mkdir(parents=True, exist_ok=True)
    if ACCOUNTS_FILE.is_file():
        backup = ACCOUNTS_FILE.with_suffix(".json.bak")
        try:
            backup.write_bytes(ACCOUNTS_FILE.read_bytes())
        except OSError:
            pass
    payload = json.dumps(store, ensure_ascii=False, indent=2)
    last_error = None
    for attempt in range(6):
        temp = ACCOUNTS_FILE.with_name(
            f".{ACCOUNTS_FILE.name}.{os.getpid()}.{threading.get_ident()}."
            f"{uuid.uuid4().hex[:8]}.tmp"
        )
        try:
            temp.write_text(payload, encoding="utf-8")
            os.replace(temp, ACCOUNTS_FILE)
            return
        except OSError as exc:
            last_error = exc
            try:
                temp.unlink(missing_ok=True)
            except OSError:
                pass
            time.sleep(0.05 * (attempt + 1))
    if last_error:
        raise last_error


def _load_sessions_from_disk() -> dict[str, dict]:
    if not SESSIONS_FILE.is_file():
        return {}
    try:
        payload = json.loads(SESSIONS_FILE.read_text(encoding="utf-8"))
    except Exception:
        return {}
    sessions = payload.get("sessions") if isinstance(payload, dict) else {}
    if not isinstance(sessions, dict):
        return {}
    now = time.time()
    return {
        str(token): session
        for token, session in sessions.items()
        if isinstance(session, dict)
        and float(session.get("expires_ts") or 0) > now
    }


def _save_sessions() -> None:
    SESSIONS_FILE.parent.mkdir(parents=True, exist_ok=True)
    payload = json.dumps(
        {"version": 1, "sessions": _SESSIONS},
        ensure_ascii=False,
        indent=2,
    )
    temp = SESSIONS_FILE.with_name(
        f".{SESSIONS_FILE.name}.{os.getpid()}.{threading.get_ident()}."
        f"{uuid.uuid4().hex[:8]}.tmp"
    )
    try:
        temp.write_text(payload, encoding="utf-8")
        os.replace(temp, SESSIONS_FILE)
    finally:
        try:
            temp.unlink(missing_ok=True)
        except OSError:
            pass


def _prune_sessions() -> None:
    now = time.time()
    expired = [
        token
        for token, session in _SESSIONS.items()
        if float(session.get("expires_ts") or 0) <= now
    ]
    for token in expired:
        _SESSIONS.pop(token, None)
    if expired:
        _save_sessions()


def _is_online(user_id: str) -> bool:
    presence = _PRESENCE.get(user_id)
    return bool(
        presence
        and time.time() - float(presence.get("last_seen_ts") or 0)
        <= PRESENCE_TTL_SECONDS
    )


def _presence_item(user: dict) -> dict:
    presence = _PRESENCE.get(str(user.get("id") or ""), {})
    online = _is_online(str(user.get("id") or ""))
    return {
        "user_id": user.get("id", ""),
        "username": user.get("username", ""),
        "display_name": user.get("display_name") or user.get("username") or "成员",
        "initials": _initials(user.get("display_name") or user.get("username") or "成员"),
        "avatar_color": user.get("avatar_color", "#72867a"),
        "role": user.get("role", "member"),
        "role_label": ROLE_LABELS.get(
            str(user.get("role") or ""),
            user.get("role_label", "成员"),
        ),
        "has_password": bool(user.get("password_hash")),
        "password_viewable": bool(user.get("password_sealed")),
        "online": online,
        "last_seen_at": presence.get("last_seen_at", ""),
        "project_id": presence.get("project_id", "") if online else "",
        "activity": presence.get("activity", "") if online else "",
    }


def _publish(event_type: str, payload: dict, target: str = "") -> None:
    """推送事件。

    target 为空：广播给所有订阅者（原有语义，老调用方一个都不用改）。
    target 非空：只推给该 user_id 的订阅者。对方不在线就没人收到——
    所以需要「下次登录补弹」的消息（比如定向邀请）必须同时落盘，
    光靠这条通道会丢。
    """
    message = {"type": event_type, "data": payload, "at": _now()}
    target = str(target or "")
    with _LOCK:
        subscribers = list(_SUBSCRIBERS.items())
    for subscriber, user_id in subscribers:
        if target and user_id != target:
            continue
        try:
            subscriber.put_nowait(message)
        except queue.Full:
            pass


def _record_activity(
    actor: dict,
    action: str,
    text: str,
    project_id: str = "",
) -> dict:
    item = {
        "id": "act_" + uuid.uuid4().hex[:12],
        "at": _now(),
        "action": action,
        "text": text,
        "project_id": project_id,
        "user_id": actor.get("id", ""),
        "user_name": actor.get("executor_name")
        or actor.get("display_name")
        or actor.get("username")
        or "成员",
        "initials": _initials(
            actor.get("display_name") or actor.get("username") or "成员"
        ),
        "avatar_color": actor.get("avatar_color", "#72867a"),
    }
    _ACTIVITY.append(item)
    if len(_ACTIVITY) > ACTIVITY_LIMIT:
        del _ACTIVITY[:-ACTIVITY_LIMIT]
    _publish("activity", item)
    return item


def subscribe_events(user_id: str = "") -> queue.Queue:
    """订阅事件流。带上 user_id 才能收到定向推送（只发给你的邀请等）。"""
    subscriber: queue.Queue = queue.Queue(maxsize=80)
    with _LOCK:
        _SUBSCRIBERS[subscriber] = str(user_id or "")
    return subscriber


def unsubscribe_events(subscriber: queue.Queue) -> None:
    with _LOCK:
        _SUBSCRIBERS.pop(subscriber, None)


def _team_snapshot(store: dict) -> dict:
    owner = _owner(store)
    members = [
        _presence_item(user) for user in store.get("users") or []
    ]
    members.sort(key=lambda item: (not item["online"], item["display_name"]))
    online_count = sum(1 for item in members if item["online"])
    return {
        "team_name": (owner or {}).get("team_name") or "独立工作台",
        "owner_id": (owner or {}).get("id", ""),
        "member_count": len(members),
        "online_count": online_count,
        "members": members,
    }


_SESSIONS = _load_sessions_from_disk()


def _hash_password(password: str, salt: str, iterations: int) -> str:
    digest = hashlib.pbkdf2_hmac(
        "sha256",
        password.encode("utf-8"),
        bytes.fromhex(salt),
        int(iterations),
    )
    return digest.hex()


def _dpapi_protect(text: str) -> str:
    if os.name != "nt" or not text:
        return ""
    try:
        import ctypes
        from ctypes import wintypes

        class DataBlob(ctypes.Structure):
            _fields_ = [
                ("cbData", wintypes.DWORD),
                ("pbData", ctypes.POINTER(ctypes.c_char)),
            ]

        def make_blob(data: bytes):
            buffer = ctypes.create_string_buffer(data)
            return (
                DataBlob(
                    len(data),
                    ctypes.cast(buffer, ctypes.POINTER(ctypes.c_char)),
                ),
                buffer,
            )

        crypt32 = ctypes.windll.crypt32
        kernel32 = ctypes.windll.kernel32
        crypt32.CryptProtectData.argtypes = [
            ctypes.POINTER(DataBlob),
            wintypes.LPCWSTR,
            ctypes.c_void_p,
            ctypes.c_void_p,
            ctypes.c_void_p,
            wintypes.DWORD,
            ctypes.POINTER(DataBlob),
        ]
        crypt32.CryptProtectData.restype = wintypes.BOOL
        input_blob, keep_alive = make_blob(text.encode("utf-8"))
        output_blob = DataBlob()
        if not crypt32.CryptProtectData(
            ctypes.byref(input_blob),
            "workbench-password",
            None,
            None,
            None,
            0x1,
            ctypes.byref(output_blob),
        ):
            return ""
        try:
            encrypted = ctypes.string_at(
                output_blob.pbData,
                output_blob.cbData,
            )
        finally:
            kernel32.LocalFree(output_blob.pbData)
        return "dpapi:v1:" + base64.b64encode(encrypted).decode("ascii")
    except Exception:
        return ""


def _dpapi_unprotect(value: str) -> str:
    if os.name != "nt" or not value.startswith("dpapi:v1:"):
        return ""
    try:
        import ctypes
        from ctypes import wintypes

        class DataBlob(ctypes.Structure):
            _fields_ = [
                ("cbData", wintypes.DWORD),
                ("pbData", ctypes.POINTER(ctypes.c_char)),
            ]

        def make_blob(data: bytes):
            buffer = ctypes.create_string_buffer(data)
            return (
                DataBlob(
                    len(data),
                    ctypes.cast(buffer, ctypes.POINTER(ctypes.c_char)),
                ),
                buffer,
            )

        crypt32 = ctypes.windll.crypt32
        kernel32 = ctypes.windll.kernel32
        crypt32.CryptUnprotectData.argtypes = [
            ctypes.POINTER(DataBlob),
            ctypes.POINTER(wintypes.LPWSTR),
            ctypes.c_void_p,
            ctypes.c_void_p,
            ctypes.c_void_p,
            wintypes.DWORD,
            ctypes.POINTER(DataBlob),
        ]
        crypt32.CryptUnprotectData.restype = wintypes.BOOL
        try:
            encrypted = base64.b64decode(value[len("dpapi:v1:") :])
        except Exception:
            return ""
        input_blob, keep_alive = make_blob(encrypted)
        output_blob = DataBlob()
        description = wintypes.LPWSTR()
        if not crypt32.CryptUnprotectData(
            ctypes.byref(input_blob),
            ctypes.byref(description),
            None,
            None,
            None,
            0x1,
            ctypes.byref(output_blob),
        ):
            return ""
        try:
            decrypted = ctypes.string_at(
                output_blob.pbData,
                output_blob.cbData,
            )
        finally:
            kernel32.LocalFree(output_blob.pbData)
            if description:
                kernel32.LocalFree(description)
        return decrypted.decode("utf-8")
    except Exception:
        return ""


def _initials(value: str) -> str:
    text = re.sub(r"\s+", "", value or "")
    if not text:
        return "我"
    if re.search(r"[\u4e00-\u9fff]", text):
        return text[:2]
    words = re.findall(r"[A-Za-z0-9]+", text)
    if len(words) >= 2:
        return (words[0][0] + words[1][0]).upper()
    return text[:2].upper()


def _mask_phone(value: str) -> str:
    """手机号只露头尾，中间打码。空值返回空串。"""
    text = re.sub(r"\s+", "", str(value or ""))
    if not text:
        return ""
    if len(text) < 5:
        return "*" * len(text)
    if len(text) >= 8:
        return text[:3] + "*" * (len(text) - 7) + text[-4:]
    return text[:1] + "*" * (len(text) - 2) + text[-1:]


def _phone_full(user: dict) -> str:
    """取回真实手机号；解不开密文时退回打码值。

    只有 Windows 上的 DPAPI 能加密手机号。换到别的系统（或换了 Windows
    账号）密文解不开，这时返回打码值而不是空串——至少让人看到「这里存过
    一个号码，只是本机读不出完整值」，比把输入框清空、让人以为没保存过要好。
    """
    sealed = str(user.get("phone_sealed") or "")
    if sealed:
        value = _dpapi_unprotect(sealed)
        if value:
            return value
    return str(user.get("phone") or "")


def _apply_phone(user: dict, value) -> None:
    """写入手机号：盘上只落「打码值 + DPAPI 密文」，明文不落盘。

    前端把打码后的号码原样传回来时直接忽略——那不是新号码。
    """
    phone = str(value or "").strip()[:40]
    if "*" in phone:
        return
    if not phone:
        user["phone"] = ""
        user.pop("phone_sealed", None)
        return
    user["phone"] = _mask_phone(phone)
    sealed = _dpapi_protect(phone)
    if sealed:
        user["phone_sealed"] = sealed
    else:
        user.pop("phone_sealed", None)


def _migrate_phones(store: dict) -> bool:
    """把历史遗留的明文手机号就地迁移成打码值 + 密文。

    老版本 accounts.json 里 phone 是明文，而且会被原样返回给每个登录用户。
    读取时顺手迁移一次：能加密就加密，加密不了（非 Windows）只保留打码值，
    绝不让明文继续留在盘上。
    """
    changed = False
    for user in store.get("users") or []:
        raw = str(user.get("phone") or "")
        if not raw or "*" in raw:
            continue
        user["phone"] = _mask_phone(raw)
        sealed = _dpapi_protect(raw)
        if sealed:
            user["phone_sealed"] = sealed
        else:
            user.pop("phone_sealed", None)
        changed = True
    return changed


def _public_user(user: dict, phone_full: bool = False) -> dict:
    display_name = str(user.get("display_name") or user.get("username") or "我")
    executor_name = str(user.get("executor_name") or display_name).strip() or display_name
    presence = _PRESENCE.get(str(user.get("id") or ""), {})
    online = _is_online(str(user.get("id") or ""))
    return {
        "id": user.get("id", ""),
        "username": user.get("username", ""),
        "display_name": display_name,
        "executor_name": executor_name,
        "initials": _initials(display_name),
        "role": user.get("role", "member"),
        "role_label": ROLE_LABELS.get(
            str(user.get("role") or ""),
            user.get("role_label", "成员"),
        ),
        "title": user.get("title", ""),
        "email": user.get("email", ""),
        # 手机号只有本人拿得到完整值；其他人（包括管理员）一律是打码值。
        "phone": (
            _phone_full(user) if phone_full else _mask_phone(user.get("phone") or "")
        ),
        "team_name": user.get("team_name", "我的工作台"),
        "avatar_color": user.get("avatar_color", "#72867a"),
        "online": online,
        "last_seen_at": presence.get("last_seen_at", ""),
        "activity": presence.get("activity", "") if online else "",
        "created_at": user.get("created_at", ""),
        "updated_at": user.get("updated_at", ""),
        "last_login_at": user.get("last_login_at", ""),
        "has_password": bool(user.get("password_hash")),
        "password_viewable": bool(user.get("password_sealed")),
    }


def _owner(store: dict) -> dict | None:
    owner_id = store.get("owner_id")
    for user in store.get("users") or []:
        if user.get("id") == owner_id:
            return user
    return next(
        (user for user in store.get("users") or [] if user.get("role") == "owner"),
        None,
    )


def _ensure_owner(store: dict) -> dict:
    owner = _owner(store)
    if owner:
        return owner
    owner = {
        "id": "usr_" + uuid.uuid4().hex[:12],
        "username": "owner",
        "display_name": "主理人",
        "executor_name": "主理人",
        "role": "owner",
        "role_label": "所有者",
        "title": "项目主理人",
        "email": "",
        "phone": "",
        "team_name": "独立工作台",
        "avatar_color": "#72867a",
        "password_hash": "",
        "password_salt": "",
        "password_iterations": PBKDF2_ITERATIONS,
        "created_at": _now(),
        "updated_at": _now(),
        "last_login_at": "",
    }
    store.setdefault("users", []).append(owner)
    store["owner_id"] = owner["id"]
    _save_store(store)
    return owner


def _find_user(store: dict, user_id: str) -> dict | None:
    return next(
        (user for user in store.get("users") or [] if user.get("id") == user_id),
        None,
    )


def _new_session(
    user: dict,
    store: dict,
    device: dict | None = None,
    update_login: bool = True,
) -> dict:
    token = secrets.token_urlsafe(32)
    device = device or {}
    session = {
        "id": "sess_" + uuid.uuid4().hex[:12],
        "token": token,
        "user_id": user["id"],
        "created_at": _now(),
        "expires_at": (
            datetime.now().astimezone() + timedelta(seconds=SESSION_TTL_SECONDS)
        ).isoformat(timespec="seconds"),
        "expires_ts": time.time() + SESSION_TTL_SECONDS,
        "last_seen_at": _now(),
        "last_seen_ts": time.time(),
        "device_name": str(device.get("device_name") or "网页端")[:80],
        "client_type": str(device.get("client_type") or "web")[:40],
        "user_agent": str(device.get("user_agent") or "")[:240],
        "ip": str(device.get("ip") or "")[:80],
    }
    _SESSIONS[token] = session
    _PRESENCE[str(user.get("id") or "")] = {
        "last_seen_ts": time.time(),
        "last_seen_at": _now(),
        "project_id": "",
        "activity": "已登录",
    }
    _prune_sessions()
    _save_sessions()
    if update_login:
        user["last_login_at"] = _now()
        user["updated_at"] = _now()
    _save_store(store)
    return session


def _session_user(token: str) -> tuple[dict | None, dict | None]:
    if not token:
        return None, None
    session = _SESSIONS.get(token)
    if not session:
        return None, None
    if float(session.get("expires_ts") or 0) < time.time():
        _SESSIONS.pop(token, None)
        _save_sessions()
        return None, None
    store = _load_store()
    user = _find_user(store, session.get("user_id", ""))
    if not user:
        return None, None
    session["last_seen_at"] = _now()
    session["last_seen_ts"] = time.time()
    return user, session


def bootstrap(
    token: str = "",
    allow_auto_login: bool = True,
    device: dict | None = None,
    trusted_user_id: str = "",
) -> dict:
    """解析登录态。

    `trusted_user_id` 只应由服务端在本机信任 cookie **验签通过且来源是纯回环**
    之后传入（见 `verify_local_trust_cookie` / `local_trust_allowed`）。
    已设密码的用户靠它免密建会话；不传时行为与原来完全一致。
    """
    with _LOCK:
        store = _load_store()
        _prune_sessions()
        owner = _ensure_owner(store)
        user, session = _session_user(token)
        if user and session:
            return {
                "ok": True,
                "user": _public_user(user, phone_full=True),
                "session": session,
                "requires_login": False,
            }
        if trusted_user_id:
            trusted_user = _find_user(store, trusted_user_id)
            if trusted_user:
                session = _new_session(trusted_user, store, device)
                return {
                    "ok": True,
                    "user": _public_user(trusted_user, phone_full=True),
                    "session": session,
                    "requires_login": False,
                    "auto_login": True,
                    "local_trust": True,
                }
        if not owner.get("password_hash"):
            if not allow_auto_login:
                return {
                    "ok": True,
                    "error": "所有者尚未设置登录密码，请先在本机打开工作台设置密码",
                    "requires_login": True,
                    "requires_setup": True,
                    "owner_hint": {
                        "username": owner.get("username", ""),
                        "display_name": owner.get("display_name", ""),
                    },
                }
            session = _new_session(owner, store, device)
            result = {
                "ok": True,
                "user": _public_user(owner, phone_full=True),
                "session": session,
                "requires_login": False,
                "auto_login": True,
            }
            if not BIND_IS_LOOPBACK:
                # 对外监听 + 未设密码：本机放行是必需的，但要明确告知风险。
                result["setup_warning"] = (
                    "所有者尚未设置登录密码，本机可免密进入。"
                    "请立刻在账号面板设置密码。"
                    "在这之前，如果这台机器前面挂了反向代理或内网穿透，"
                    "外部访客也能直接进入工作台。"
                )
            return result
        return {
            "ok": True,
            "requires_login": True,
            "owner_hint": {
                "username": owner.get("username", ""),
                "display_name": owner.get("display_name", ""),
            },
        }


def login_guard_exempt(source: str, owner_has_password: bool) -> bool:
    """这次登录失败要不要计入锁定、要不要按锁定拦截。

    和「自动登录」是两个不同的问题，故意分开判断：

    - 自动登录（bootstrap）问的是「这个人能不能直接进」
    - 锁定豁免（login）问的是「失败要不要计数」

    豁免条件收紧为「所有者尚未设密码」：
    此时系统还没建立任何凭据，谈不上「猜密码」，也根本没法登录，
    不豁免只会让初始化流程彻底卡住。

    一旦设了密码，回环也照常计数 —— 否则本机成了猜密码的免检通道。
    代价：绑回环 + 已设密码 + 连错 10 次，要等 5 分钟。
    这不是死锁：锁定是内存里的 5 分钟窗口，重启即清零。

    （注：`team_cli.py password` 并不能兜底，它第一行就是 login()，
      忘了密码同样跑不通，所以更要保证「不会永久锁死」而不是
      「锁了也有后门」。）
    """
    if not is_loopback_source(source):
        return False
    if not TRUST_LOOPBACK:
        return False
    return not owner_has_password


def setup_window_is_risky() -> bool:
    """是否处在「对外监听 + 尚未设密码」的初始化窗口。

    这个窗口必须放行本机自动登录（否则永远设不了密码），
    但也意味着若前面挂了反向代理，外部同样能进来。
    调用方应据此提示用户「尽快设置密码」。
    """
    return not BIND_IS_LOOPBACK and not owner_has_password()


def owner_has_password() -> bool:
    """所有者是否已经设置过登录密码。只读，不改任何状态。"""
    with _LOCK:
        store = _load_store()
        owner = _ensure_owner(store)
        return bool(owner.get("password_hash"))


def offline_reset_owner_password(new_password: str) -> dict:
    """离线重置所有者密码。**绕过所有鉴权**，只给命令行用。

    为什么需要它
    ------------
    login() 需要密码，change_password() 需要登录态，team_cli 的每个命令
    都先走 login()。所以密码一旦忘记，没有任何可操作的找回路径 ——
    对开源出去的产品来说这是不可接受的（用户永久锁死）。

    安全性
    ------
    能在这台机器上执行命令的人，本来就能直接编辑 accounts.json、
    改服务端源码、或把整个目录拷走。这个函数没有扩大攻击面，
    只是把「必须手写脚本算 PBKDF2」变成一条命令，让操作可追溯、可规范。

    副作用（有意为之）
    ------------------
    1. 该账号的所有会话从 sessions.json 中移除 —— 改密钥必须让旧会话失效
    2. 该账号的登录失败记录清空 —— 否则刚重置完还卡在锁定里
    3. 走 _save_store，自动留一份 .bak，坏了大不了回滚

    返回值里 `restart_required` 表示服务进程可能还在内存里持有旧会话，
    调用方应提示用户重启（或自行重启）。
    """
    new_password = str(new_password or "")
    if len(new_password) < 8:
        return {"ok": False, "error": "新密码至少 8 位"}

    with _LOCK:
        store = _load_store()
        owner = _ensure_owner(store)
        target = _find_user(store, str(owner.get("id") or ""))
        if not target:
            return {"ok": False, "error": "找不到所有者账号"}

        salt = secrets.token_hex(16)
        target["password_hash"] = _hash_password(
            new_password, salt, PBKDF2_ITERATIONS
        )
        target["password_salt"] = salt
        target["password_iterations"] = PBKDF2_ITERATIONS
        target["password_updated_at"] = _now()
        _save_store(store)

        # 让该账号的旧会话失效：既清内存，也清盘上
        removed = _drop_sessions_for(str(target.get("id") or ""))
        # 解除该账号的登录锁定，否则刚重置完还要等 5 分钟
        clear_login_failures_for(str(target.get("username") or ""))

        return {
            "ok": True,
            "username": target.get("username", ""),
            "removed_sessions": removed,
            "restart_required": True,
        }


def _drop_sessions_for(user_id: str) -> int:
    """删除某个账号的全部会话（内存 + 磁盘）。返回删除条数。"""
    if not user_id:
        return 0
    doomed = [
        token
        for token, session in list(_SESSIONS.items())
        if str(session.get("user_id") or "") == user_id
    ]
    for token in doomed:
        _SESSIONS.pop(token, None)
    if SESSIONS_FILE.is_file():
        try:
            payload = json.loads(SESSIONS_FILE.read_text(encoding="utf-8"))
        except Exception:
            payload = None
        if isinstance(payload, dict) and isinstance(payload.get("sessions"), dict):
            sessions = payload["sessions"]
            on_disk = [
                token
                for token, session in sessions.items()
                if isinstance(session, dict)
                and str(session.get("user_id") or "") == user_id
            ]
            for token in on_disk:
                sessions.pop(token, None)
            try:
                _save_sessions_payload(payload)
            except OSError:
                pass
            doomed = list(dict.fromkeys(doomed + on_disk))
    return len(doomed)


def _save_sessions_payload(payload: dict) -> None:
    """把给定的 sessions 负载原子写回磁盘（不读全局 _SESSIONS）。"""
    SESSIONS_FILE.parent.mkdir(parents=True, exist_ok=True)
    body = json.dumps(payload, ensure_ascii=False, indent=2)
    temp = SESSIONS_FILE.with_name(
        f".{SESSIONS_FILE.name}.{os.getpid()}.{threading.get_ident()}."
        f"{uuid.uuid4().hex[:8]}.tmp"
    )
    try:
        temp.write_text(body, encoding="utf-8")
        os.replace(temp, SESSIONS_FILE)
    finally:
        try:
            temp.unlink(missing_ok=True)
        except OSError:
            pass


def me(token: str) -> dict:
    with _LOCK:
        user, session = _session_user(token)
        if not user or not session:
            return {"ok": False, "error": "登录已失效", "requires_login": True}
        return {
            "ok": True,
            "user": _public_user(user, phone_full=True),
            "session": session,
        }


def _login_failure_key(normalized: str, source: str) -> str:
    return f"{normalized}|{str(source or '').strip().lower()}"


def _login_attempt_state(normalized: str, source: str) -> dict:
    """取（并在必要时清理）这条「账号 + 来源」的失败记录。"""
    key = _login_failure_key(normalized, source)
    now = time.time()
    item = _LOGIN_FAILURES.get(key)
    if not item:
        return {"count": 0, "locked_until": 0.0, "retry_after": 0}
    locked_until = float(item.get("locked_until") or 0.0)
    if locked_until > now:
        return {
            "count": int(item.get("count") or 0),
            "locked_until": locked_until,
            "retry_after": int(locked_until - now) + 1,
        }
    # 锁已过期，或窗口内的失败已过时，清掉重来。
    window_start = float(item.get("window_start") or 0.0)
    if locked_until or now - window_start > LOGIN_FAILURE_WINDOW_SECONDS:
        _LOGIN_FAILURES.pop(key, None)
        return {"count": 0, "locked_until": 0.0, "retry_after": 0}
    return {
        "count": int(item.get("count") or 0),
        "locked_until": 0.0,
        "retry_after": 0,
    }


def _login_record_failure(normalized: str, source: str) -> dict:
    """记一次失败，必要时开始锁定。返回记完之后的锁定信息。"""
    key = _login_failure_key(normalized, source)
    now = time.time()
    item = _LOGIN_FAILURES.get(key) or {"count": 0, "window_start": now}
    window_start = float(item.get("window_start") or now)
    if now - window_start > LOGIN_FAILURE_WINDOW_SECONDS:
        item = {"count": 0, "window_start": now}
    item["count"] = int(item.get("count") or 0) + 1
    retry_after = 0
    if item["count"] >= LOGIN_MAX_FAILURES:
        item["locked_until"] = now + LOGIN_LOCK_SECONDS
        retry_after = LOGIN_LOCK_SECONDS
        # 锁定期间从新窗口重新计数，解锁后还有完整额度。
        item["window_start"] = now
    if len(_LOGIN_FAILURES) >= LOGIN_FAILURE_KEYS_LIMIT and key not in _LOGIN_FAILURES:
        # 满了就丢掉最早的一条，宁可少记也别无限膨胀。
        oldest = min(
            _LOGIN_FAILURES.items(),
            key=lambda kv: float(kv[1].get("window_start") or 0.0),
            default=None,
        )
        if oldest:
            _LOGIN_FAILURES.pop(oldest[0], None)
    _LOGIN_FAILURES[key] = item
    return {
        "count": int(item["count"]),
        "locked_until": float(item.get("locked_until") or 0.0),
        "retry_after": retry_after,
    }


def _login_clear_failures(normalized: str, source: str) -> None:
    _LOGIN_FAILURES.pop(_login_failure_key(normalized, source), None)


def reset_login_failures() -> None:
    """清空全部失败记录（账号被安全重置、或本机手动解锁时用）。"""
    with _LOCK:
        _LOGIN_FAILURES.clear()


def clear_login_failures_for(username: str, source: str = "") -> None:
    """清掉某个账号的失败记录。

    `source` 为空时清掉这个账号在所有来源上的记录——改密、被管理员重置密码、
    被移除时都该这样，否则用户密码已经改对了，却还要把最后一轮锁等满。
    """
    normalized = str(username or "").strip().lower()
    if not normalized:
        return
    with _LOCK:
        if source:
            _LOGIN_FAILURES.pop(
                _login_failure_key(normalized, str(source).strip().lower()), None
            )
            return
        prefix = normalized + "|"
        for key in [k for k in _LOGIN_FAILURES if k.startswith(prefix)]:
            _LOGIN_FAILURES.pop(key, None)


def login(
    username: str,
    password: str,
    device: dict | None = None,
    source: str = "",
) -> dict:
    with _LOCK:
        normalized = str(username or "").strip().lower()
        source_key = str(source or "").strip().lower()
        store = _load_store()
        owner = _ensure_owner(store)
        # 锁定豁免只看「有没有设过密码」，与自动登录解耦：
        # 设了密码之后，回环也照常计数（否则本机成了猜密码免检通道）。
        guard = not login_guard_exempt(
            source_key, bool(owner.get("password_hash"))
        )
        if guard:
            state = _login_attempt_state(normalized, source_key)
            if state["retry_after"]:
                return {
                    "ok": False,
                    "error": (
                        f"登录失败次数过多，请在 {state['retry_after']} 秒后再试"
                    ),
                    "locked": True,
                    "retry_after": state["retry_after"],
                }
        user = next(
            (
                item
                for item in store.get("users") or []
                if str(item.get("username") or "").strip().lower() == normalized
            ),
            None,
        )
        if not user:
            # 用户名不存在时同样计数，否则攻击者可以拿这个分支随意试用户名。
            if guard:
                _login_record_failure(normalized, source_key)
            return {"ok": False, "error": "用户名或密码不正确"}
        if not user.get("password_hash"):
            if user.get("id") == owner.get("id"):
                return {
                    "ok": False,
                    "error": "所有者账号尚未设置密码；请先在本机自动登录后设置密码",
                }
            return {"ok": False, "error": "该账号尚未设置密码"}
        expected = _hash_password(
            password or "",
            str(user.get("password_salt") or ""),
            int(user.get("password_iterations") or PBKDF2_ITERATIONS),
        )
        if not hmac.compare_digest(expected, str(user.get("password_hash") or "")):
            if guard:
                state = _login_record_failure(normalized, source_key)
                if state["retry_after"]:
                    return {
                        "ok": False,
                        "error": (
                            "登录失败次数过多，请在 "
                            f"{state['retry_after']} 秒后再试"
                        ),
                        "locked": True,
                        "retry_after": state["retry_after"],
                    }
            return {"ok": False, "error": "用户名或密码不正确"}
        if guard:
            _login_clear_failures(normalized, source_key)
        session = _new_session(user, store, device)
        return {
            "ok": True,
            "user": _public_user(user, phone_full=True),
            "session": session,
            "requires_login": False,
        }


def logout(token: str) -> dict:
    with _LOCK:
        session = _SESSIONS.pop(token, None)
        if session:
            _PRESENCE.pop(str(session.get("user_id") or ""), None)
            _save_sessions()
            store = _load_store()
            actor = _find_user(store, str(session.get("user_id") or ""))
            if actor:
                _record_activity(actor, "logout", "退出了工作台")
            _publish("presence", _team_snapshot(store))
        return {"ok": True}


# ---------------------------------------------------------------------------
# 本机信任 cookie（免密登录）
# ---------------------------------------------------------------------------
# 为什么不是「按 IP 判断本机」：nginx 会把 Host 改写成 127.0.0.1，
# 外网请求从 client_address 上看就是回环，按 IP 判等于把外网当本机。
# 这里用「服务端签名的 cookie」：密钥只在本机 data/ 下，外网客户端没有、
# 也伪造不出签名。调用方还必须先确认来源是纯回环（local_trust_allowed）。


def _local_trust_key() -> bytes:
    """读取（必要时生成）签名密钥。文件损坏就重新生成，旧 cookie 全部失效。"""
    with _LOCK:
        try:
            raw = LOCAL_TRUST_KEY_FILE.read_text(encoding="utf-8").strip()
            key = bytes.fromhex(raw)
            if len(key) >= 32:
                return key
        except Exception:
            pass
        key = secrets.token_bytes(32)
        LOCAL_TRUST_KEY_FILE.parent.mkdir(parents=True, exist_ok=True)
        tmp = LOCAL_TRUST_KEY_FILE.with_name(LOCAL_TRUST_KEY_FILE.name + ".tmp")
        tmp.write_text(key.hex(), encoding="utf-8")
        tmp.replace(LOCAL_TRUST_KEY_FILE)
        return key


def _local_trust_signature(user_id: str, expires_ts: int, key: bytes) -> str:
    message = f"v1:{user_id}:{expires_ts}".encode("utf-8")
    return hmac.new(key, message, hashlib.sha256).hexdigest()


def local_trust_allowed(source: str) -> bool:
    """这条来源能不能使用本机信任 cookie。

    只认纯回环：`resolve_client_source()` 返回 `proxy:*`（带过转发头）
    或任何非回环地址，一律拒绝。调用方应当把它的结果直接传进来。
    """
    return is_loopback_source(source) and not str(source or "").startswith(
        _PROXY_SOURCE_PREFIX
    )


def issue_local_trust_cookie(user_id: str = "") -> str:
    """签发本机信任 cookie，返回可直接挂到响应头的完整 Set-Cookie 值。"""
    with _LOCK:
        store = _load_store()
        target = _find_user(store, user_id) if user_id else _ensure_owner(store)
        if not target:
            return ""
        target_id = str(target.get("id") or "")
        if not target_id:
            return ""
        expires_ts = int(time.time()) + LOCAL_TRUST_TTL_SECONDS
        signature = _local_trust_signature(
            target_id, expires_ts, _local_trust_key()
        )
    value = f"v1.{target_id}.{expires_ts}.{signature}"
    return (
        f"{LOCAL_TRUST_COOKIE}={value}; Path=/; "
        f"Max-Age={LOCAL_TRUST_TTL_SECONDS}; HttpOnly; SameSite=Strict"
    )


def verify_local_trust_cookie(value: str) -> dict:
    """校验本机信任 cookie。任何异常都收敛成 ok=False，绝不抛出。"""
    try:
        raw = str(value or "").strip()
        if not raw:
            return {"ok": False, "user_id": "", "error": "empty"}
        parts = raw.split(".", 3)
        if len(parts) != 4 or parts[0] != "v1":
            return {"ok": False, "user_id": "", "error": "malformed"}
        _, user_id, expires_raw, signature = parts
        if not user_id or "." in user_id:
            return {"ok": False, "user_id": "", "error": "malformed"}
        expires_ts = int(expires_raw)
        if expires_ts <= int(time.time()):
            return {"ok": False, "user_id": user_id, "error": "expired"}
        expected = _local_trust_signature(
            user_id, expires_ts, _local_trust_key()
        )
        if not hmac.compare_digest(signature, expected):
            return {"ok": False, "user_id": user_id, "error": "bad-signature"}
        with _LOCK:
            user = _find_user(_load_store(), user_id)
        if not user:
            return {"ok": False, "user_id": user_id, "error": "unknown-user"}
        return {"ok": True, "user_id": user_id, "error": ""}
    except Exception as exc:  # 格式错 / 数字解析失败 / 文件读不到
        return {"ok": False, "user_id": "", "error": f"invalid: {exc}"}


def clear_local_trust_cookie() -> str:
    """清除本机信任 cookie（退出登录时必须一并清掉）。"""
    return (
        f"{LOCAL_TRUST_COOKIE}=; Path=/; Max-Age=0; "
        "HttpOnly; SameSite=Strict"
    )


def _session_public(token: str, session: dict, current_token: str = "") -> dict:
    return {
        "id": str(
            session.get("id")
            or "sess_" + hashlib.sha256(token.encode("utf-8")).hexdigest()[:12]
        ),
        "created_at": session.get("created_at", ""),
        "expires_at": session.get("expires_at", ""),
        "last_seen_at": session.get("last_seen_at", ""),
        "device_name": session.get("device_name", "网页端"),
        "client_type": session.get("client_type", "web"),
        "ip": session.get("ip", ""),
        "current": token == current_token,
    }


def list_sessions(token: str) -> dict:
    with _LOCK:
        user, session = _session_user(token)
        if not user or not session:
            return {"ok": False, "error": "登录已失效", "requires_login": True}
        items = [
            _session_public(item_token, item, token)
            for item_token, item in _SESSIONS.items()
            if str(item.get("user_id")) == str(user.get("id"))
        ]
        items.sort(
            key=lambda item: item.get("last_seen_at", ""),
            reverse=True,
        )
        return {
            "ok": True,
            "items": items,
            "current_id": _session_public(token, session, token)["id"],
        }


def revoke_session(token: str, session_id: str) -> dict:
    with _LOCK:
        user, session = _session_user(token)
        if not user or not session:
            return {"ok": False, "error": "登录已失效", "requires_login": True}
        target_token = ""
        for item_token, item in _SESSIONS.items():
            if str(item.get("user_id")) != str(user.get("id")):
                continue
            if _session_public(item_token, item)["id"] == str(session_id):
                target_token = item_token
                break
        if not target_token:
            return {"ok": False, "error": "设备会话不存在"}
        removed = _SESSIONS.pop(target_token, None)
        _save_sessions()
        if removed and target_token == token:
            _PRESENCE.pop(str(user.get("id") or ""), None)
            _publish("presence", _team_snapshot(_load_store()))
        else:
            _record_activity(
                user,
                "session_revoked",
                f"撤销了设备 {(removed or {}).get('device_name', '未知设备')}",
            )
        return {"ok": True}


def refresh_session(token: str, device: dict | None = None) -> dict:
    with _LOCK:
        user, session = _session_user(token)
        if not user or not session:
            return {"ok": False, "error": "登录已失效", "requires_login": True}
        merged_device = {
            "device_name": session.get("device_name", "网页端"),
            "client_type": session.get("client_type", "web"),
            "user_agent": session.get("user_agent", ""),
            "ip": session.get("ip", ""),
        }
        merged_device.update(device or {})
        store = _load_store()
        _SESSIONS.pop(token, None)
        new_session = _new_session(
            user,
            store,
            merged_device,
            update_login=False,
        )
        _save_sessions()
        return {
            "ok": True,
            "user": _public_user(user, phone_full=True),
            "session": new_session,
        }


def update_profile(token: str, payload: dict) -> dict:
    with _LOCK:
        user, session = _session_user(token)
        if not user or not session:
            return {"ok": False, "error": "登录已失效", "requires_login": True}
        store = _load_store()
        target = _find_user(store, user.get("id", ""))
        if not target:
            return {"ok": False, "error": "账号不存在"}
        display_name = str(payload.get("display_name") or "").strip()
        executor_name = str(
            payload.get("executor_name") or display_name
        ).strip()
        username = str(payload.get("username") or "").strip()
        if not display_name:
            return {"ok": False, "error": "显示名称不能为空"}
        if not re.fullmatch(r"[A-Za-z0-9_.-]{3,32}", username):
            return {
                "ok": False,
                "error": "用户名需为 3-32 位字母、数字、点、下划线或短横线",
            }
        for other in store.get("users") or []:
            if (
                other.get("id") != target.get("id")
                and str(other.get("username") or "").strip().lower()
                == username.lower()
            ):
                return {"ok": False, "error": "用户名已被使用"}
        email = str(payload.get("email") or "").strip()
        if email and not re.fullmatch(r"[^@\s]+@[^@\s]+\.[^@\s]+", email):
            return {"ok": False, "error": "邮箱格式不正确"}
        avatar_color = str(payload.get("avatar_color") or "#72867a").strip()
        if not re.fullmatch(r"#[0-9a-fA-F]{6}", avatar_color):
            return {"ok": False, "error": "头像颜色格式不正确"}
        target.update(
            {
                "display_name": display_name[:32],
                "executor_name": executor_name[:32] or display_name[:32],
                "username": username,
                "title": str(payload.get("title") or "").strip()[:40],
                "email": email[:120],
                "team_name": str(
                    payload.get("team_name") or "我的工作台"
                ).strip()[:60]
                or "我的工作台",
                "avatar_color": avatar_color,
                "updated_at": _now(),
            }
        )
        _apply_phone(target, payload.get("phone"))
        _save_store(store)
        return {"ok": True, "user": _public_user(target, phone_full=True)}


def change_password(
    token: str,
    current_password: str,
    new_password: str,
) -> dict:
    with _LOCK:
        user, session = _session_user(token)
        if not user or not session:
            return {"ok": False, "error": "登录已失效", "requires_login": True}
        store = _load_store()
        target = _find_user(store, user.get("id", ""))
        if not target:
            return {"ok": False, "error": "账号不存在"}
        new_password = str(new_password or "")
        if len(new_password) < 8:
            return {"ok": False, "error": "新密码至少 8 位"}
        if target.get("password_hash"):
            expected = _hash_password(
                current_password or "",
                str(target.get("password_salt") or ""),
                int(target.get("password_iterations") or PBKDF2_ITERATIONS),
            )
            if not hmac.compare_digest(
                expected, str(target.get("password_hash") or "")
            ):
                return {"ok": False, "error": "当前密码不正确"}
        salt = secrets.token_bytes(16).hex()
        target["password_salt"] = salt
        target["password_iterations"] = PBKDF2_ITERATIONS
        target["password_hash"] = _hash_password(
            new_password, salt, PBKDF2_ITERATIONS
        )
        target["password_sealed"] = _dpapi_protect(new_password)
        target["updated_at"] = _now()
        _save_store(store)
        clear_login_failures_for(str(target.get("username") or ""))
        return {"ok": True, "user": _public_user(target, phone_full=True)}


def _normalize_role(role: str, default: str = "editor") -> str:
    value = str(role or default).strip().lower()
    return value if value in ROLE_LABELS and value != "owner" else default


def _wants_owner(role) -> bool:
    """调用方是不是在请求「所有者」这个角色。

    单独拎出来判断，是因为 `_normalize_role()` 会把 owner 改写成默认角色。
    那是有意的：所有者只能有一个，靠 store["owner_id"] 认人，谁也不能通过
    「改角色」接口给自己或别人套上 owner。但如果直接让 owner 落进默认分支，
    接口会返回成功、实际改成编辑，调用方以为生效了 —— 静默失败比报错难查得多。
    """
    return str(role or "").strip().lower() == "owner"


def _is_manager(user: dict) -> bool:
    return str(user.get("role") or "") in {"owner", "admin"}


def _require_manager(actor: dict | None) -> str:
    if not actor:
        return "登录已失效"
    if not _is_manager(actor):
        return "只有所有者或管理员可以管理成员"
    return ""


def _validate_member_identity(username: str, password: str) -> str:
    if not re.fullmatch(r"[A-Za-z0-9_.-]{3,32}", str(username or "")):
        return "用户名需为 3-32 位字母、数字、点、下划线或短横线"
    if len(str(password or "")) < 8:
        return "密码至少 8 位"
    return ""


def _new_user_record(
    username: str,
    display_name: str,
    password: str,
    role: str,
    team_name: str,
) -> dict:
    salt = secrets.token_bytes(16).hex()
    normalized_role = _normalize_role(role, "editor")
    return {
        "id": "usr_" + uuid.uuid4().hex[:12],
        "username": str(username or "").strip(),
        "display_name": str(display_name or username or "成员").strip()[:32],
        "executor_name": str(display_name or username or "成员").strip()[:32],
        "role": normalized_role,
        "role_label": ROLE_LABELS.get(normalized_role, "编辑"),
        "title": "",
        "email": "",
        "phone": "",
        "team_name": str(team_name or "我的工作台").strip()[:60] or "我的工作台",
        "avatar_color": secrets.choice(
            ["#72867a", "#5f7fa8", "#9a6d8f", "#a2784f", "#677f99", "#7b7d5c"]
        ),
        "password_hash": _hash_password(password, salt, PBKDF2_ITERATIONS),
        "password_sealed": _dpapi_protect(password),
        "password_salt": salt,
        "password_iterations": PBKDF2_ITERATIONS,
        "created_at": _now(),
        "updated_at": _now(),
        "last_login_at": "",
    }


def _prune_invites(store: dict) -> None:
    now = time.time()
    invites = []
    for invite in store.get("invites") or []:
        if float(invite.get("expires_ts") or 0) <= now:
            continue
        if int(invite.get("uses") or 0) >= int(invite.get("max_uses") or 1):
            continue
        invites.append(invite)
    store["invites"] = invites


def _public_invite(invite: dict) -> dict:
    max_uses = int(invite.get("max_uses") or 1)
    uses = int(invite.get("uses") or 0)
    return {
        "code": invite.get("code", ""),
        "role": invite.get("role", "editor"),
        "role_label": ROLE_LABELS.get(invite.get("role", "editor"), "编辑"),
        "max_uses": max_uses,
        "uses": uses,
        "remaining_uses": max(0, max_uses - uses),
        "created_at": invite.get("created_at", ""),
        "expires_at": invite.get("expires_at", ""),
        # 项目邀请码：这个码能把人拉进哪几部剧。空 = 全工作台邀请码（旧语义）
        "project_ids": list(invite.get("project_ids") or []),
        "project_invite": bool(invite.get("project_ids")),
    }


DIRECT_INVITE_TTL_HOURS = 168
DIRECT_INVITE_LIMIT = 200


def _prune_direct_invites(store: dict) -> None:
    """过期的待回复邀请标记成 expired；总量超限时先丢已回复的。"""
    now = time.time()
    items = list(store.get("direct_invites") or [])
    for item in items:
        if (
            str(item.get("status") or "pending") == "pending"
            and float(item.get("expires_ts") or 0) <= now
        ):
            item["status"] = "expired"
    if len(items) > DIRECT_INVITE_LIMIT:
        rest = [i for i in items if str(i.get("status") or "") != "pending"]
        pending = [i for i in items if str(i.get("status") or "") == "pending"]
        room = max(0, DIRECT_INVITE_LIMIT - len(pending))
        items = (rest[-room:] if room else []) + pending[-DIRECT_INVITE_LIMIT:]
    store["direct_invites"] = items


def _public_direct_invite(invite: dict, users_by_id: dict | None = None) -> dict:
    sender_id = str(invite.get("created_by") or "")
    sender = (users_by_id or {}).get(sender_id, {})
    from_name = (
        invite.get("created_by_name")
        or sender.get("display_name")
        or sender.get("username")
        or "成员"
    )
    return {
        "invite_id": invite.get("invite_id", ""),
        "type": "direct",
        "project_id": invite.get("project_id", ""),
        "project_title": invite.get("project_title", ""),
        "role": invite.get("role", "editor"),
        "role_label": ROLE_LABELS.get(str(invite.get("role") or "editor"), "成员"),
        "status": invite.get("status", "pending"),
        "created_at": invite.get("created_at", ""),
        "expires_at": invite.get("expires_at", ""),
        "expires_ts": invite.get("expires_ts", 0),
        "from_user_id": sender_id,
        "from_name": from_name,
        "from_avatar_color": sender.get("avatar_color", "#72867a"),
        "from_initials": _initials(from_name),
        "target_user_id": invite.get("target_user_id", ""),
        "target_name": invite.get("target_name", ""),
        "answered_at": invite.get("answered_at", ""),
    }


def _pending_from_store(store: dict, user_id: str) -> list[dict]:
    uid = str(user_id or "")
    if not uid:
        return []
    now = time.time()
    users_by_id = {str(u.get("id") or ""): u for u in store.get("users") or []}
    out = []
    for item in store.get("direct_invites") or []:
        if str(item.get("target_user_id") or "") != uid:
            continue
        if str(item.get("status") or "pending") != "pending":
            continue
        if float(item.get("expires_ts") or 0) <= now:
            continue
        out.append(_public_direct_invite(item, users_by_id))
    out.sort(key=lambda i: str(i.get("created_at") or ""), reverse=True)
    return out


def pending_direct_invites(user_id: str) -> list[dict]:
    """某人还没回复的定向邀请。离线时落的盘，登录后靠这条补弹。"""
    with _LOCK:
        store = _load_store()
        before = [
            (item.get("invite_id"), item.get("status"))
            for item in store.get("direct_invites") or []
        ]
        _prune_direct_invites(store)
        after = [
            (item.get("invite_id"), item.get("status"))
            for item in store.get("direct_invites") or []
        ]
        # 过期的顺手写回盘：不然「已过期」只活在内存里，下次读盘又是 pending
        if before != after:
            _save_store(store)
        return _pending_from_store(store, user_id)


def project_pending_invites(project_id: str) -> list[dict]:
    """按项目查待回复邀请（头像墙用）。

    实现在 direct_invites.py，这里只做转发：server.py 那边调的是 accounts 这个名字，
    两边各写一份必然跑偏，所以保留唯一实现 + 一个薄转发。
    延迟 import 是为了避开 accounts <-> direct_invites 的循环依赖。
    """
    import direct_invites

    return direct_invites.project_pending_invites(project_id)


def create_direct_invite(
    token: str,
    project_id: str,
    user_id: str,
    role: str = "editor",
) -> dict:
    """点名邀请：把某人拉进某一部剧，等他确认。

    和「发邀请码」的区别：码是谁拿到谁能用，这个是点名到人，且对方不在线也不丢。
    """
    with _LOCK:
        actor, session = _session_user(token)
        if not actor or not session:
            return {"ok": False, "error": "登录已失效", "requires_login": True, "status": 401}
        pid = str(project_id or "").strip()
        target_id = str(user_id or "").strip()
        if not pid or not target_id:
            return {"ok": False, "error": "缺少项目或被邀请人", "status": 400}
        if target_id == str(actor.get("id") or ""):
            return {"ok": False, "error": "不能邀请自己", "status": 400}
        if _wants_owner(role):
            return {"ok": False, "error": "不能邀请成所有者", "status": 400}
        normalized_role = _normalize_role(role, "editor")
        if normalized_role not in ("editor", "viewer"):
            return {"ok": False, "error": "项目内角色只能是 编辑 或 只读", "status": 400}
        try:
            projects = projects_module.load_projects()
        except Exception:
            projects = []
        project = next((p for p in projects if str(p.get("id") or "") == pid), None)
        if not project:
            return {"ok": False, "error": f"项目不存在: {pid}", "status": 404}
        store = _load_store()
        target = next(
            (u for u in store.get("users") or [] if str(u.get("id") or "") == target_id),
            None,
        )
        if not target:
            return {"ok": False, "error": "被邀请人不存在", "status": 404}
        # 权限口径与发码一致：全局 owner/admin 全权，项目创建者只管自己那部剧
        if not _is_manager(actor):
            owner_id = project_org.describe(pid).get("owner_id")
            if owner_id != str(actor.get("id") or ""):
                return {
                    "ok": False,
                    "error": "只有这部剧的创建者或全局 owner/admin 能邀请成员",
                    "status": 403,
                }
        # 注意不能拿 role_in_project 判「已是成员」：team 可见的剧对全局成员
        # 一律返回 editor（隐式可读写），那不是成员记录。只认显式成员 + owner。
        explicit_members = {
            str(m.get("user_id") or "") for m in project_org.project_members(pid)
        }
        if str(project_org.project_owner(pid) or "") == target_id or target_id in explicit_members:
            return {"ok": False, "error": "对方已经是这部剧的成员", "status": 409}
        _prune_direct_invites(store)
        for item in store.get("direct_invites") or []:
            if (
                str(item.get("project_id") or "") == pid
                and str(item.get("target_user_id") or "") == target_id
                and str(item.get("status") or "") == "pending"
            ):
                return {
                    "ok": True,
                    "invite": _public_direct_invite(item),
                    "duplicate": True,
                }
        expires_ts = time.time() + DIRECT_INVITE_TTL_HOURS * 3600
        invite = {
            "invite_id": "dinv_" + uuid.uuid4().hex[:12],
            "project_id": pid,
            "project_title": str(project.get("name") or ""),
            "target_user_id": target_id,
            "target_name": target.get("display_name") or target.get("username") or "成员",
            "role": normalized_role,
            "status": "pending",
            # 接受时要拿创建者当 actor 去写权限表（被邀请人自己没有管理权）
            "created_by": str(actor.get("id") or ""),
            "created_by_name": actor.get("display_name")
            or actor.get("username")
            or "成员",
            "created_by_role": str(actor.get("role") or ""),
            "created_at": _now(),
            "expires_at": datetime.fromtimestamp(expires_ts)
            .astimezone()
            .isoformat(timespec="seconds"),
            "expires_ts": expires_ts,
        }
        store.setdefault("direct_invites", []).append(invite)
        _save_store(store)
        public = _public_direct_invite(invite, {str(actor.get("id") or ""): actor})
        _record_activity(
            actor,
            "invite_sent",
            f"邀请了 {invite['target_name']} 加入《{invite['project_title']}》",
            pid,
        )
        # 对方在线就立刻弹；不在线也不丢——落盘了，登录时 pending 补弹
        _publish("invite", public, target=target_id)
        return {"ok": True, "invite": public}


def answer_direct_invite(token: str, invite_id: str, accept: bool) -> dict:
    with _LOCK:
        user, session = _session_user(token)
        if not user or not session:
            return {"ok": False, "error": "登录已失效", "requires_login": True, "status": 401}
        uid = str(user.get("id") or "")
        store = _load_store()
        _prune_direct_invites(store)
        invite = next(
            (
                item
                for item in store.get("direct_invites") or []
                if str(item.get("invite_id") or "") == str(invite_id or "")
            ),
            None,
        )
        if not invite:
            return {"ok": False, "error": "邀请不存在", "status": 404}
        if str(invite.get("target_user_id") or "") != uid:
            return {"ok": False, "error": "这条邀请不是发给你的", "status": 403}
        if str(invite.get("status") or "pending") != "pending":
            return {
                "ok": False,
                "error": f"邀请已处理（{invite.get('status')}）",
                "status": 409,
                "invite": _public_direct_invite(invite),
            }
        added: list[str] = []
        if accept:
            # 不能信创建时的角色快照：邀请发出后邀请人可能已被降权或删号
            creator = next(
                (
                    u
                    for u in store.get("users") or []
                    if str(u.get("id") or "") == str(invite.get("created_by") or "")
                ),
                None,
            )
            still_owner = (
                str(project_org.project_owner(str(invite.get("project_id") or "")) or "")
                == str(invite.get("created_by") or "")
            )
            if not creator or not (_is_manager(creator) or still_owner):
                invite["status"] = "cancelled"
                invite["answered_at"] = _now()
                _save_store(store)
                return {
                    "ok": False,
                    "error": "邀请人已没有这部剧的管理权限，邀请失效",
                    "status": 409,
                }
            result = project_org.add_member_to_projects(
                [invite.get("project_id")],
                uid,
                str(invite.get("role") or "editor"),
                actor_id=str(invite.get("created_by") or ""),
                actor_role=str(creator.get("role") or ""),
                added_by=str(invite.get("created_by") or ""),
            )
            added = list(result.get("added") or [])
            if not added:
                failed = (result.get("failed") or [{}])[0]
                return {
                    "ok": False,
                    "error": failed.get("message") or "加入项目失败",
                    "status": int(failed.get("status") or 400),
                    "invite": _public_direct_invite(invite),
                }
            invite["status"] = "accepted"
        else:
            invite["status"] = "declined"
        invite["answered_at"] = _now()
        _save_store(store)
        public = _public_direct_invite(invite)
        # 告诉邀请人结果（他可能在线等回执）
        _publish(
            "invite_answer",
            public,
            target=str(invite.get("created_by") or ""),
        )
        _record_activity(
            user,
            "invite_answered",
            (
                f"接受了加入《{invite.get('project_title') or '项目'}》的邀请"
                if accept
                else f"婉拒了加入《{invite.get('project_title') or '项目'}》的邀请"
            ),
            str(invite.get("project_id") or ""),
        )
        return {"ok": True, "invite": public, "added": added}


def cancel_direct_invite(token: str, invite_id: str) -> dict:
    with _LOCK:
        actor, session = _session_user(token)
        if not actor or not session:
            return {"ok": False, "error": "登录已失效", "requires_login": True, "status": 401}
        store = _load_store()
        invite = next(
            (
                item
                for item in store.get("direct_invites") or []
                if str(item.get("invite_id") or "") == str(invite_id or "")
            ),
            None,
        )
        if not invite:
            return {"ok": False, "error": "邀请不存在", "status": 404}
        mine = str(invite.get("created_by") or "") == str(actor.get("id") or "")
        if not mine and not _is_manager(actor):
            return {"ok": False, "error": "只有邀请人或管理员能撤回", "status": 403}
        if str(invite.get("status") or "pending") != "pending":
            return {
                "ok": False,
                "error": f"邀请已处理（{invite.get('status')}）",
                "status": 409,
            }
        invite["status"] = "cancelled"
        invite["answered_at"] = _now()
        _save_store(store)
        return {"ok": True, "invite": _public_direct_invite(invite)}


def create_member(
    token: str,
    username: str,
    display_name: str,
    password: str,
    role: str = "editor",
) -> dict:
    with _LOCK:
        actor, session = _session_user(token)
        if not actor or not session:
            return {"ok": False, "error": "登录已失效", "requires_login": True}
        manager_error = _require_manager(actor)
        if manager_error:
            return {"ok": False, "error": manager_error}
        if _wants_owner(role):
            return {"ok": False, "error": "不能通过添加成员创建所有者"}
        normalized_role = _normalize_role(role, "editor")
        if actor.get("role") == "admin" and normalized_role == "admin":
            return {"ok": False, "error": "只有所有者可以添加管理员"}
        identity_error = _validate_member_identity(username, password)
        if identity_error:
            return {"ok": False, "error": identity_error}
        store = _load_store()
        normalized = str(username or "").strip().lower()
        if any(
            str(item.get("username") or "").strip().lower() == normalized
            for item in store.get("users") or []
        ):
            return {"ok": False, "error": "用户名已被使用"}
        owner = _owner(store)
        team_name = (owner or actor).get("team_name") or "我的工作台"
        user = _new_user_record(
            str(username).strip(),
            display_name,
            password,
            normalized_role,
            team_name,
        )
        store.setdefault("users", []).append(user)
        _save_store(store)
        _record_activity(
            actor,
            "member_added",
            f"添加了成员 {user['display_name']}",
        )
        _publish("team", _team_snapshot(store))
        return {"ok": True, "user": _public_user(user)}


def _normalize_project_ids(project_ids: object) -> list[str]:
    """项目邀请码的项目列表：str 或 list，去重去空。

    返回空列表表示「全工作台邀请码」（原有语义，不进任何项目）。
    """
    if isinstance(project_ids, str):
        pids = [project_ids]
    else:
        pids = list(project_ids or [])
    seen: list[str] = []
    for pid in pids:
        pid = str(pid or "").strip()
        if pid and pid not in seen:
            seen.append(pid)
    return seen


def create_invite(
    token: str,
    role: str = "editor",
    expires_hours: int = 72,
    max_uses: int = 1,
    project_ids: object = None,
) -> dict:
    with _LOCK:
        actor, session = _session_user(token)
        if not actor or not session:
            return {"ok": False, "error": "登录已失效", "requires_login": True}
        # 发码权限不是一刀切的全局 manager：全局 owner/admin 照旧放行，
        # 项目 owner 也能给自己名下的剧发码（按剧授权的设计意图）。
        # 具体判定推迟到 project_ids 校验处——那里知道要给哪几部剧发。
        # 邀请码角色必须跟随创建时的选择。这里原来写死 "viewer"，
        # 导致选了「编辑」发出去的邀请函仍然是只读。
        if _wants_owner(role):
            return {"ok": False, "error": "不能发出所有者邀请码"}
        normalized_role = _normalize_role(role, "editor")
        # 和 create_member / update_member_role 保持一致：管理员不能造管理员。
        # 少了这一条，管理员只要发一个 role="admin" 的邀请码，
        # 让任何人加入就能拿到管理员权限，前面两处拦截形同虚设。
        if actor.get("role") == "admin" and normalized_role == "admin":
            return {"ok": False, "error": "只有所有者可以发出管理员邀请码"}
        # 项目邀请码：只允许把人拉进指定的剧。项目内角色沿用邀请码角色，
        # 但项目内没有 admin/owner（定稿 9.3），admin 全局码不能绑项目。
        pids = _normalize_project_ids(project_ids)
        if pids and normalized_role not in ("editor", "viewer"):
            return {"ok": False, "error": "项目邀请码的角色只能是 编辑 或 只读"}
        if pids:
            try:
                projects = projects_module.load_projects()
            except Exception:
                projects = []
            known = {str(p.get("id") or "") for p in projects}
            unknown = [pid for pid in pids if pid not in known]
            if unknown:
                return {"ok": False, "error": f"项目不存在: {', '.join(unknown)}"}
            # 全局 admin/owner 本来就全权，能发码；但「项目 owner」只对该剧
            # 有管理权——不能因为全局角色是 editor 就把他挡在外面，
            # 那会把「按剧授权」拉回「全局授权」（定稿 9.3 的设计意图）。
            # 项目 owner 发的码只覆盖自己名下的剧，别的项目仍然进不去。
            if not _is_manager(actor):
                actor_id = str(actor.get("id") or "")
                not_owned = [
                    pid
                    for pid in pids
                    if project_org.describe(pid).get("owner_id") != actor_id
                ]
                if not_owned:
                    return {
                        "ok": False,
                        "error": f"只有项目创建者可以发这些剧的邀请码: {', '.join(not_owned)}",
                    }
        hours = max(1, min(int(expires_hours or 72), 168))
        uses = max(1, min(int(max_uses or 1), 20))
        code = (
            "WB-"
            + secrets.token_hex(2).upper()
            + "-"
            + secrets.token_hex(2).upper()
        )
        expires_ts = time.time() + hours * 3600
        invite = {
            "code": code,
            "role": normalized_role,
            "project_ids": pids,
            "created_by": actor.get("id", ""),
            "created_at": _now(),
            "expires_at": datetime.fromtimestamp(expires_ts)
            .astimezone()
            .isoformat(timespec="seconds"),
            "expires_ts": expires_ts,
            "max_uses": uses,
            "uses": 0,
            "used_by": [],
        }
        store = _load_store()
        _prune_invites(store)
        store.setdefault("invites", []).append(invite)
        _save_store(store)
        _record_activity(
            actor,
            "invite_created",
            f"创建了 {ROLE_LABELS.get(normalized_role, '成员')} 邀请码",
        )
        return {"ok": True, "invite": _public_invite(invite)}


def join_with_invite(
    code: str,
    username: str,
    display_name: str,
    password: str,
    device: dict | None = None,
) -> dict:
    with _LOCK:
        normalized_code = str(code or "").strip().upper()
        if not normalized_code:
            return {"ok": False, "error": "请输入邀请码"}
        identity_error = _validate_member_identity(username, password)
        if identity_error:
            return {"ok": False, "error": identity_error}
        store = _load_store()
        _prune_invites(store)
        invite = next(
            (
                item
                for item in store.get("invites") or []
                if str(item.get("code") or "").upper() == normalized_code
            ),
            None,
        )
        if not invite:
            return {"ok": False, "error": "邀请码无效或已过期"}
        normalized = str(username or "").strip().lower()
        if any(
            str(item.get("username") or "").strip().lower() == normalized
            for item in store.get("users") or []
        ):
            return {"ok": False, "error": "用户名已被使用"}
        owner = _owner(store)
        team_name = (owner or {}).get("team_name") or "我的工作台"
        # 新人按邀请码上写明的角色入组。原来写死 "viewer"，
        # 编辑邀请码进来的人也只能读，和邀请函承诺的权限对不上。
        invited_role = _normalize_role(invite.get("role"), "viewer")
        user = _new_user_record(
            str(username).strip(),
            display_name,
            password,
            invited_role,
            team_name,
        )
        store.setdefault("users", []).append(user)
        invite["uses"] = int(invite.get("uses") or 0) + 1
        invite.setdefault("used_by", []).append(user["id"])
        _save_store(store)
        session = _new_session(user, store, device)
        _record_activity(
            user,
            "member_joined",
            f"以{ROLE_LABELS.get(invited_role, '成员')}身份加入了 {team_name}",
        )
        _publish("team", _team_snapshot(store))

        # 项目邀请码：把新成员加进码上指定的剧。项目邀请码的全局角色语义
        # 仍然生效（账号本身的全局权限），项目级角色是附加授权——
        # 一个人可以是全局 editor，但只在被拉进的那部剧里有 editor 权限。
        project_membership = {"added": [], "failed": []}
        invited_projects = [
            str(pid or "").strip()
            for pid in (invite.get("project_ids") or [])
            if str(pid or "").strip()
        ]
        if invited_projects:
            try:
                added = project_org.add_member_to_projects(
                    invited_projects,
                    user["id"],
                    role=invited_role if invited_role in ("editor", "viewer") else "viewer",
                    actor_id=str(invite.get("created_by") or ""),
                    actor_role="owner",
                    added_by=str(invite.get("created_by") or ""),
                )
                # add_member_to_projects 返回 {added: [...], failed: [...]} 结构
                if isinstance(added, dict):
                    project_membership["added"] = list(added.get("added") or [])
                    project_membership["failed"] = list(added.get("failed") or [])
            except Exception as exc:  # 全局身份已建成，项目成员失败不阻断登录
                project_membership["failed"].append({"error": str(exc)})
            _record_activity(
                user,
                "project_joined",
                "通过项目邀请码加入了 %d 部剧" % len(project_membership["added"]),
            )
        return {
            "ok": True,
            "user": _public_user(user, phone_full=True),
            "session": session,
            "requires_login": False,
            "project_membership": project_membership,
        }


def update_member_role(token: str, user_id: str, role: str) -> dict:
    with _LOCK:
        actor, session = _session_user(token)
        if not actor or not session:
            return {"ok": False, "error": "登录已失效", "requires_login": True}
        manager_error = _require_manager(actor)
        if manager_error:
            return {"ok": False, "error": manager_error}
        if _wants_owner(role):
            # 所有者只有一个，由 owner_id 认定。之前这里会静默降成编辑：
            # 管理员「把自己提成所有者」得到 {"ok": True}，实际是被降级。
            return {
                "ok": False,
                "error": "不能修改所有者身份，当前版本不支持转移所有者",
            }
        normalized_role = _normalize_role(role, "editor")
        if actor.get("role") == "admin" and normalized_role == "admin":
            return {"ok": False, "error": "只有所有者可以设置管理员"}
        store = _load_store()
        target = _find_user(store, user_id)
        if not target:
            return {"ok": False, "error": "成员不存在"}
        if target.get("role") == "owner":
            return {"ok": False, "error": "不能修改所有者角色"}
        # 管理员之间平级，互不可管。remove_member / reset_member_password /
        # reveal_member_password 都有这条限制，这里漏了会留一条清场路径：
        # 管理员先把同级管理员降成只读，再走 remove_member 踢掉——那时对方
        # 已经不是 admin，那道 admin-vs-admin 检查就拦不住了。
        # 自己改自己（自降）不算越权，不拦。
        if (
            actor.get("role") == "admin"
            and target.get("role") == "admin"
            and str(actor.get("id")) != str(target.get("id"))
        ):
            return {"ok": False, "error": "管理员不能修改其他管理员的角色"}
        target["role"] = normalized_role
        target["role_label"] = ROLE_LABELS.get(normalized_role, "编辑")
        target["updated_at"] = _now()
        _save_store(store)
        _record_activity(
            actor,
            "member_role",
            f"将 {target.get('display_name')} 设为 {target['role_label']}",
        )
        _publish("team", _team_snapshot(store))
        return {"ok": True, "user": _public_user(target)}


def remove_member(token: str, user_id: str) -> dict:
    with _LOCK:
        actor, session = _session_user(token)
        if not actor or not session:
            return {"ok": False, "error": "登录已失效", "requires_login": True}
        manager_error = _require_manager(actor)
        if manager_error:
            return {"ok": False, "error": manager_error}
        if str(actor.get("id")) == str(user_id):
            return {"ok": False, "error": "不能移除自己"}
        store = _load_store()
        target = _find_user(store, user_id)
        if not target:
            return {"ok": False, "error": "成员不存在"}
        if target.get("role") == "owner":
            return {"ok": False, "error": "不能移除所有者"}
        if (
            actor.get("role") == "admin"
            and target.get("role") == "admin"
        ):
            return {"ok": False, "error": "管理员不能移除其他管理员"}
        store["users"] = [
            item for item in store.get("users") or [] if item.get("id") != user_id
        ]
        tokens = [
            token_value
            for token_value, item in _SESSIONS.items()
            if str(item.get("user_id")) == str(user_id)
        ]
        for token_value in tokens:
            _SESSIONS.pop(token_value, None)
        _PRESENCE.pop(str(user_id), None)
        clear_login_failures_for(str(target.get("username") or ""))
        _save_store(store)
        _save_sessions()
        _record_activity(
            actor,
            "member_removed",
            f"移除了成员 {target.get('display_name')}",
        )
        _publish("team", _team_snapshot(store))
        return {"ok": True}


def reset_member_password(
    token: str,
    user_id: str,
    new_password: str,
) -> dict:
    with _LOCK:
        actor, session = _session_user(token)
        if not actor or not session:
            return {"ok": False, "error": "登录已失效", "requires_login": True}
        manager_error = _require_manager(actor)
        if manager_error:
            return {"ok": False, "error": manager_error}
        password = str(new_password or "")
        if len(password) < 8:
            return {"ok": False, "error": "新密码至少 8 位"}
        store = _load_store()
        target = _find_user(store, user_id)
        if not target:
            return {"ok": False, "error": "成员不存在"}
        if target.get("role") == "owner":
            return {"ok": False, "error": "不能在这里重置所有者密码"}
        if actor.get("role") == "admin" and target.get("role") == "admin":
            return {"ok": False, "error": "管理员不能重置其他管理员密码"}
        salt = secrets.token_bytes(16).hex()
        target["password_salt"] = salt
        target["password_iterations"] = PBKDF2_ITERATIONS
        target["password_hash"] = _hash_password(
            password,
            salt,
            PBKDF2_ITERATIONS,
        )
        target["password_sealed"] = _dpapi_protect(password)
        target["updated_at"] = _now()
        _save_store(store)
        clear_login_failures_for(str(target.get("username") or ""))
        _record_activity(
            actor,
            "member_password_reset",
            f"重置了 {target.get('display_name')} 的登录密码",
        )
        _publish("team", _team_snapshot(store))
        return {"ok": True, "user": _public_user(target)}


def reveal_member_password(token: str, user_id: str) -> dict:
    with _LOCK:
        actor, session = _session_user(token)
        if not actor or not session:
            return {"ok": False, "error": "登录已失效", "requires_login": True}
        manager_error = _require_manager(actor)
        if manager_error:
            return {"ok": False, "error": manager_error}
        store = _load_store()
        target = _find_user(store, user_id)
        if not target:
            return {"ok": False, "error": "成员不存在"}
        if target.get("role") == "owner":
            return {"ok": False, "error": "所有者密码不能在云端查看"}
        if actor.get("role") == "admin" and target.get("role") == "admin":
            return {"ok": False, "error": "管理员不能查看其他管理员密码"}
        sealed = str(target.get("password_sealed") or "")
        if not sealed:
            return {
                "ok": False,
                "error": "该成员密码是旧版本设置，需重置一次后才能查看",
            }
        password = _dpapi_unprotect(sealed)
        if not password:
            return {
                "ok": False,
                "error": "密码无法解密，可能已更换电脑或 Windows 账号；请重置密码",
            }
        _record_activity(
            actor,
            "member_password_viewed",
            f"查看了 {target.get('display_name')} 的登录密码",
        )
        return {
            "ok": True,
            "user": _public_user(target),
            "password": password,
        }


def touch_presence(
    token: str,
    project_id: str = "",
    activity: str = "",
) -> dict:
    with _LOCK:
        user, session = _session_user(token)
        if not user or not session:
            return {"ok": False, "error": "登录已失效", "requires_login": True}
        user_id = str(user.get("id") or "")
        previous = _PRESENCE.get(user_id, {})
        was_online = _is_online(user_id)
        project_value = str(project_id or "")[:160]
        activity_value = str(activity or "")[:80]
        _PRESENCE[user_id] = {
            "last_seen_ts": time.time(),
            "last_seen_at": _now(),
            "project_id": project_value,
            "activity": activity_value,
        }
        changed = (
            not was_online
            or previous.get("project_id") != project_value
            or previous.get("activity") != activity_value
        )
        store = _load_store()
        if changed:
            _publish("presence", _team_snapshot(store))
            if project_value and previous.get("project_id") != project_value:
                _record_activity(
                    user,
                    "open_project",
                    f"进入了项目 {project_value}",
                    project_value,
                )
        return {"ok": True, **_team_snapshot(store)}


def list_team(token: str) -> dict:
    with _LOCK:
        user, session = _session_user(token)
        if not user or not session:
            return {"ok": False, "error": "登录已失效", "requires_login": True}
        store = _load_store()
        _prune_invites(store)
        _prune_direct_invites(store)
        snapshot = _team_snapshot(store)
        can_manage = _is_manager(user)
        return {
            "ok": True,
            **snapshot,
            "me": _public_user(user, phone_full=True),
            "can_manage": can_manage,
            "invites": [
                _public_invite(item) for item in store.get("invites") or []
            ]
            if can_manage
            else [],
            # 点名邀请：刷新/重新登录时补弹，不依赖对方当时在线
            "pending_invites": _pending_from_store(store, str(user.get("id") or "")),
            "activity": list(reversed(_ACTIVITY[-40:])),
        }
