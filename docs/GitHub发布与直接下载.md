# GitHub 发布与「打开就能直接下载」

仓库：<https://github.com/jiashuli666-tech/workflow-platform>

## 现状（2026-11-27 核过）

- 仓库只有**源码**。`.gitignore` 里 `*.exe`、`*_build/`、`workbench_desktop/payload/` 全部排除，
  所以现在别人打开仓库**下载不到能安装的东西**，只能拿到源码自己构建。
- README 里没有「下载安装」一节，只有构建命令。
- 没有 `.github/workflows/`，也就是没有 CI 自动出包。
- 本机已有的安装包：
  `workbench_desktop_build\WorkFlowWorkbenchSetup.exe`
  （2026-11-27 17:57:44，100,462,450 字节，
  SHA256 `ca968acebc66e5f1119b60af94c47785c46abcb380140fdcc2ca5d08128bbd86`）

结论：**exe 不进 git 仓库，走 GitHub Releases 附件**。这是标准做法，仓库保持轻量，
下载页由 Release 提供，README 顶部放一个指向 Release 的链接。

## 已完成：Release v1.0.0（2026-11-27 20:31，OpenCode 做的）

- Release 页：<https://github.com/jiashuli666-tech/workflow-platform/releases/tag/v1.0.0>
- 附件 `WorkFlowWorkbenchSetup.exe`，100,462,450 字节，状态 uploaded
- SHA256 是 **GitHub 上传后自算的 digest**，与本机文件哈希逐位一致——能证明传上去的就是打好的那个包
- `README.md` 顶部已加「下载安装」段（链接、大小、SHA256、4 步安装、SmartScreen 提示、环境要求）

**还差最后一步：仓库仍是 private。**
Release 挂在私有仓库上，没读权限的人打开是 404。所以「任何人打开就能下载」目前
只对仓库协作者成立。要么转 public，要么把人加进仓库；只是给同事装，直接发 exe 反而快。

## 以后每发一版怎么更新下载页

exe 不进 git，所以新版本要手动补一次附件（不然下载页永远停在 v1.0.0）：

```powershell
gh release create v1.0.1 "workbench_desktop_build\WorkFlowWorkbenchSetup.exe" `
  --title "WorkFlow 工作台 v1.0.1" --notes "改了什么写这里"
```

同一个版本号重新出包时（比如重打了一次），用 `--clobber` 覆盖附件：

```powershell
gh release upload v1.0.1 "workbench_desktop_build\WorkFlowWorkbenchSetup.exe" --clobber
```

**附件换了就必须同步改 README 里的 SHA256**，否则别人校验会报不一致。

## 三步让「打开仓库就能下载」（原始流程，留作参考）

1. **仓库可见性**：要任何人可下载，仓库必须 public，或改成 public + Release。
   如果只想给同事用，保持 private，把他们加成 collaborator 即可（他们也能下 Release）。
   **可见性由点点拍板，AI 不要自己改。**
2. **建 Release 并上传安装包**（附件单文件上限 2GB，95MB 没问题）：

   ```powershell
   gh release create v1.0.0 `
     "workbench_desktop_build\WorkFlowWorkbenchSetup.exe" `
     --title "WorkFlow 工作台 v1.0.0" `
     --notes "首次发布：账号权限、按剧授权、项目私密与邀请。"
   ```

   没有 gh CLI 时用 REST API 建 release + 上传 asset（两步：`POST /repos/{o}/{r}/releases`，
   再 `POST upload_url`）。**网络直连 GitHub 会失败，走 `py -3.12 tools/github_tunnel.py serve`。**
3. **README 顶部加下载段**：Release 链接、安装包大小、SHA256、安装步骤、首次登录说明。

## 公开前的凭据核查结果（2026-11-27 已核）

体检 `[15]` 只查安装包 payload 里的凭据，**不查仓库本身的提交历史**，所以单独扫了一遍。

Claude 扫全历史（188 个提交、所有增删内容、8.4 MB、只有 main 一个分支）：

| 项 | 结果 |
| --- | --- |
| API Key（`sk-` / `ghp_` / `AKIA` / 私钥） | 0 条 |
| 登录令牌 / 会话令牌 / `Bearer` | 0 条 |
| `accounts.json` / `sessions.json` / `device_agent_token.txt` | 从未提交过 |
| `models.json` 的 `apiKey` | 只有一个长度 6 的占位值 `magpie` |
| 历史里的明文密码（2 个候选） | 用 PBKDF2 逐一比对现有 3 个账号，0 命中 |
| 机器指纹 `devices.json`（7797e36 提交，ce43583 删除） | 无 token / 密码字段 |

**唯一待处理：一处明文手机号 `13696661492`，在 `tests/test_phone_privacy.py:40` 的 `PHONE` 常量。**
它只是脱敏函数的测试样例，换成假号即可（同文件其他地方本来就用 `13800138000`）：

- `PHONE = "13800138000"`，配套断言 `138****8000`
- 注意：这个号在**历史提交里删不掉**（要清历史得改写 188 个 commit，所有人重新 clone，
  多人协作期间不做）。风险是点点本人的号码，可控。

> 更正一处：早前有人说 `docs/权限矩阵_20261127.md`、`docs/权限矩阵实测输出.md` 里有真实号码——
> 实测那两份里是**假号 `13800138000`**，真实号码只在上面的测试常量里。改 docs 会白改。

**两处知情项**（不是凭据，公开后会被看到）：

- `workflow_console/projects.json`：7 个真实剧名 + `D:/我的文件/...` 本地绝对路径
- `device_client/config.json`：同样是绝对路径

要不要清理由点点拍板；保留的好处是 clone 下来就能带着示例数据跑。

## 给任意 AI 的一段话（可直接复制）

> 这个项目在 GitHub：`https://github.com/jiashuli666-tech/workflow-platform`。
> 我要让别人打开仓库就能直接下载安装包，请你按下面做：
>
> 1. 先只读检查：仓库现在是 public 还是 private、有没有 Release、README 有没有下载段。
> 2. 扫一遍仓库里的明文凭据（config.json、models.json、历史提交里的 accounts/sessions/token/env），
>    有的话先列给我，**不要自己改可见性、不要自己清历史**。
> 3. 用 gh CLI（或 REST API）建 Release `v1.0.0`，把
>    `workbench_desktop_build\WorkFlowWorkbenchSetup.exe` 作为附件上传，
>    在说明里写清版本、日期、SHA256、安装步骤。
> 4. 在 `README.md` 最上面加「下载安装」一节：Release 链接、安装包大小、SHA256、首次登录说明。
>    **只动 README，不改任何代码。**
> 5. GitHub 直连不通就用 `py -3.12 tools/github_tunnel.py serve --port 18443`
>    再 `git -c http.proxy=http://127.0.0.1:18443 ...`，别去折腾凭据。
> 6. 做完把 Release 页面链接、附件大小、SHA256 发给我核对。
