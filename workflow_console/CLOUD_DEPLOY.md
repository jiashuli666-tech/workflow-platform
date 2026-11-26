# 云端协同后台结构

## 当前结构

```text
成员浏览器
   │  HTTPS / 局域网 HTTP
   ▼
反向代理或隧道（可选，公网建议必须）
   │
   ▼
本机 server.py --host 0.0.0.0 --port 8898
   ├── 账号 / 会话 / 邀请 / 在线状态
   ├── 项目与流水线状态
   ├── 对话与阶段产物
   └── 本机执行层（Python、字字动画、寒霜、模型网关）
```

执行层仍然在这台工作电脑上运行，云端负责统一登录、成员协作、在线状态和项目入口。这样不会把寒霜、字字动画的设备环境和激活状态搬到别的机器。

## 已具备的能力

- 多成员账号，角色分为所有者、管理员、编辑、只读。
- 邀请码加入，支持有效期和可使用次数；新注册成员统一为只读。
- 登录校验使用密码哈希；成员密码另存一份 Windows DPAPI 加密副本，仅所有者/管理员可解密查看，并记录查看行为。
- 成员可以在客户端自行修改密码；所有者/管理员可以在云端重置密码。
- 所有者密码不在云端展示；旧版本设置的密码需要重置一次后才会生成可查看副本。
- 密码查看只应在可信局域网使用；公网部署必须先启用 HTTPS，否则不要开放查看权限。
- 会话持久化到 `data/sessions.json`，服务重启后不会立即掉登录。
- 在线状态、当前项目、当前活动，通过 `/api/team/events` 实时推送。
- 只读成员不能执行跑批、确认、修改等写操作。
- 登录同时支持 `X-Session-Token` 请求头和 `wb_session` HttpOnly Cookie。
- 支持局域网监听和反向代理后的公开地址。

## 今天先跑局域网协同

1. 先给所有者账号设置登录密码。
2. 等当前分镜批次结束。
3. 运行 `停止后台服务.bat`。
4. 运行 `启动云端协同_局域网.bat`。
5. 脚本会显示局域网地址，例如 `http://192.168.11.19:8898`。
6. 同一局域网的成员打开该地址，使用账号密码登录。

邀请链接直接指向主工作台：

```text
http://192.168.11.19:8898/join?code=WB-XXXX-XXXX
```

成员打开后直接进入独立的邀请码注册页，注册成功后自动进入工作台。所有者也可以使用独立的云端控制台 `8897` 管理成员和邀请码。

如果不想保留控制台窗口，可以运行 `启动云端协同_后台.bat`。

如果 Windows 防火墙弹窗，请允许 Python 的专用网络访问。

## 公网协同

不要把 8898 端口直接暴露到公网。推荐以下两种方式：

### Cloudflare Tunnel

```text
成员 → https://work.example.com → Cloudflare → 本机 127.0.0.1:8898
```

启动服务时保持 `WORKFLOW_REQUIRE_AUTH=1`，设置：

```text
WORKFLOW_PUBLIC_URL=https://work.example.com
```

### VPS + Caddy / Nginx

本机通过 WireGuard、FRP 或 SSH 隧道连到 VPS，VPS 只负责 HTTPS 反向代理，不保存项目数据。

要求：

- 必须启用 HTTPS。
- 必须开启 `WORKFLOW_REQUIRE_AUTH=1`。
- 代理需要支持 SSE，关闭响应缓冲。
- Caddy 示例：

```caddyfile
work.example.com {
    reverse_proxy 127.0.0.1:8898 {
        flush_interval -1
    }
}
```

## 团队接口

| 方法 | 路径 | 说明 |
| --- | --- | --- |
| GET | `/api/cloud/status` | 当前运行模式、公开地址、是否强制登录 |
| GET | `/api/team/summary` | 团队、成员、在线状态、邀请、活动 |
| GET | `/api/team/events?token=...` | SSE 实时事件流 |
| POST | `/api/team/invite` | 创建邀请码 |
| POST | `/api/team/join` | 使用邀请码加入 |
| POST | `/api/team/members` | 直接创建成员 |
| POST | `/api/team/members/role` | 修改成员角色 |
| POST | `/api/team/members/remove` | 移除成员 |
| POST | `/api/team/presence` | 上报在线状态和当前项目 |

## 本地管理命令

```powershell
# 查看成员、在线状态和邀请码
python team_cli.py list

# 首次对外前设置所有者密码
python team_cli.py password

# 创建编辑成员
python team_cli.py member editor1 "剪辑师" --role editor

# 创建 3 次可用、72 小时有效的编辑邀请码
python team_cli.py invite --role editor --hours 72 --uses 3

# 修改角色
python team_cli.py role usr_xxxxxxxx editor

# 移除成员
python team_cli.py remove usr_xxxxxxxx
```

## 数据与备份

```text
data/accounts.json   账号、密码哈希、邀请码
data/sessions.json   持久化会话
data/threads/        项目对话
```

备份时至少复制：

```text
data/accounts.json
data/accounts.json.bak
data/sessions.json
data/threads/
```

## 下一阶段

- 团队协作面板：成员列表、邀请码、在线头像、活动流。
- 项目级权限：按项目分配编辑/只读成员。
- 操作审计：谁在什么时候执行了哪一步。
- 通知：成员加入、任务完成、待确认提醒。
