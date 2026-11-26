# 工作台 API v1

桌面客户端统一使用 `/api/v1`。旧的 `/api` 路径继续兼容网页端，但新客户端不要再依赖旧路径。

## 基础地址

```text
局域网：http://192.168.11.19:8898/api/v1
本机：http://127.0.0.1:8898/api/v1
公网：https://你的域名/api/v1
```

服务发现：

```http
GET /api/v1/meta
GET /api/v1/client/config
```

返回 API 版本、最低客户端版本、功能开关和推荐端点。

## 登录与会话

### 启动时恢复会话

```http
POST /api/v1/account/bootstrap
Content-Type: application/json
X-Device-Name: Windows-PC
X-Client-Type: desktop

{"token":"已有 Token 或空"}
```

### 账号密码登录

```http
POST /api/v1/account/login
Content-Type: application/json
X-Device-Name: Windows-PC
X-Client-Type: desktop

{"username":"owner","password":"******"}
```

成功后返回：

```json
{
  "ok": true,
  "user": {},
  "session": {
    "token": "**客户端保存**",
    "expires_at": "2026-12-24T10:00:00+08:00",
    "device_name": "Windows-PC",
    "client_type": "desktop"
  }
}
```

客户端应把 Token 保存到系统安全存储，不要写进普通日志。

### 刷新 Token

```http
POST /api/v1/account/refresh
X-Session-Token: 当前 Token
```

刷新后旧 Token 立即失效，客户端必须保存返回的新 Token。

### 设备列表

```http
GET /api/v1/account/sessions
X-Session-Token: 当前 Token
```

返回当前账号的所有设备会话，不包含完整 Token。

### 撤销设备

```http
POST /api/v1/account/sessions/revoke
X-Session-Token: 当前 Token
Content-Type: application/json

{"session_id":"sess_xxxxxxxx"}
```

### 退出当前设备

```http
POST /api/v1/account/logout
X-Session-Token: 当前 Token
```

## 团队

| 方法 | 路径 | 说明 |
| --- | --- | --- |
| GET | `/api/v1/team/summary` | 成员、在线状态、邀请、活动 |
| GET | `/api/v1/team/events?token=...` | SSE 实时事件 |
| POST | `/api/v1/team/presence` | 上报当前项目和活动 |
| POST | `/api/v1/team/invite` | 创建邀请码 |
| POST | `/api/v1/team/join` | 邀请码注册 |
| POST | `/api/v1/team/members` | 直接创建成员 |
| POST | `/api/v1/team/members/role` | 修改角色 |
| POST | `/api/v1/team/members/remove` | 移除成员 |
| POST | `/api/v1/team/members/password` | 重置成员密码 |
| POST | `/api/v1/team/members/reveal-password` | 查看成员密码 |

新注册成员默认只读，只有所有者或管理员可以在云端提升权限。

## 流水线

原有流水线接口全部可通过 `/api/v1/pipeline/...` 访问，例如：

```http
GET /api/v1/pipeline/runs
GET /api/v1/pipeline/state?id=项目ID
GET /api/v1/pipeline/progress?id=项目ID
GET /api/v1/pipeline/internal_flow?id=项目ID
GET /api/v1/pipeline/storyboard_batch?id=项目ID
```

常用写操作：

```http
POST /api/v1/pipeline/run
POST /api/v1/pipeline/confirm
POST /api/v1/pipeline/chat
POST /api/v1/pipeline/rollback
```

`internal_flow` 返回当前项目的后台运行单、心跳和最近任务记录，用于判断内部工序是否真的在跑、是否重复提交或是否在重启后中断。

## 请求头

| Header | 说明 |
| --- | --- |
| `X-Session-Token` | 登录 Token |
| `X-Device-Name` | 设备名称，需要 URL 编码 |
| `X-Client-Type` | `desktop` / `web` / `mobile` |
| `X-Filename` | 上传文件名，需要 URL 编码 |

中文设备名示例：

```text
X-Device-Name: %E5%89%AA%E8%BE%91%E7%94%B5%E8%84%91
```

## 错误格式

```json
{
  "ok": false,
  "error": "错误说明",
  "requires_login": false
}
```

客户端应按 `ok` 判断，不要只依赖 HTTP 状态码。

## 当前限制

- 执行节点注册和任务路由尚未开放。
- 项目级细粒度权限尚未开放，目前是工作台级角色权限。
- API v1 目前是兼容层，后续新增接口只加到 v1。
- 公网使用必须走 HTTPS；密码查看功能只能用于可信网络。
