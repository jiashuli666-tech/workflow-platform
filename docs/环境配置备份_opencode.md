# OpenCode 配置备份与恢复（2026-12-01）

> 这份是**运维记录**，不是本项目代码，`docs/` 不会进安装包 payload。
> 用它的场景：ClawChat 里的 OpenCode 又报 `Model unavailable`。

## 文件位置

```
C:\Users\j\.config\opencode\opencode.jsonc
```

## 已知可用内容（2026-12-01 11:1x，CLI 实测通过）

```jsonc
{
  "providers": {
    "magpie": {
      "compatibility": { "supportsPromptCacheKey": true },
      "name": "magpie",
      "package": "aisdk:@ai-sdk/openai-compatible",
      "settings": {
        "apiKey": "magpie",
        "baseURL": "http://127.0.0.1:3425/v1"
      }
    }
  },
  "$schema": "https://opencode.ai/config.json",
  "model": "magpie/workbuddy/auto",
  "mcp": {
    "magpie-artifacts": {
      "type": "local",
      "command": ["D:\\我的文件\\AI模型工作区\\magpie工作区\\magpie-windows-amd64.exe", "mcp", "artifacts"],
      "enabled": true
    },
    "magpie-memory": {
      "type": "local",
      "command": ["D:\\我的文件\\AI模型工作区\\magpie工作区\\magpie-windows-amd64.exe", "mcp", "memory"],
      "enabled": true
    },
    "deepwiki": { "type": "remote", "url": "https://mcp.deepwiki.com/mcp", "enabled": true }
  }
}
```

**字段名要注意**：这台机器上的 opencode 认的是 **`providers`（复数）+ `package` + `settings`**。
网上很多文档写的是 `provider`（单数）+ `npm` + `options`——那是别的版本，照抄会不认。
以「`opencode-cli models` 能列出 magpie 下的模型」为准，不以文档为准。

## 故障现象与判据

| 现象 | 含义 |
| --- | --- |
| `Model unavailable: magpie/...` | 配置里没有 magpie 这个 provider（`providers` 被清空） |
| 群里填了模型名但没生效 | `lib/opencode.js` 的 `modelArg()` 只认白名单两个 id，不认识就**静默回退**默认值 |
| 网关 `/v1/models` 返回 200 | **不代表 opencode 能用**——网关通 ≠ CLI 有 provider 定义 |

## 恢复步骤

```powershell
$cfg = "$env:USERPROFILE\.config\opencode\opencode.jsonc"
Copy-Item $cfg "$cfg.bak_$(Get-Date -Format yyyyMMdd_HHmmss)"
# 写入上面那份 JSON（保留自己的 mcp 段）
& "$env:APPDATA\ai.opencode.desktop\cli\2.4.3-x64\opencode-cli.exe" models
# 必须看到 magpie/workbuddy/auto
```

## ClawChat 侧的一个坑

`~/.clawchat/rooms.json` 里各群的 `models.opencode` 会被**运行中的服务内存覆盖**：
直接改磁盘文件，服务下一次保存就把它写回空值。

正确顺序：**先停 ClawChat → 改 `rooms.json` → 再启动**，或者在设置面板里改（内存和磁盘一起变）。

空值时 `modelArg()` 走默认 `magpie/deepseek-v4-1-flash/deepseek-v4.1-flash`，那个通道今天已不可用，
所以空值本身就是故障。

## 为什么会反复丢

同一天出现过三次「配置被清空」：Gemini 的 `models.gemini`、OpenCode 的 `models.opencode`、
opencode 的 `providers`。共同点都是「文件里有一个空壳结构，值没了」。

排查方向：记录 `opencode.jsonc` 的 mtime，如果没人动它的时候 mtime 变了，就是某个程序
（大概率是 OpenCode 桌面版启动/退出时按界面状态整体落盘）在覆盖它。
