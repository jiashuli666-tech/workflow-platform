# WorkFlow 工作台生态区 · Agent 约定

本文件作用于 `D:\我的文件\AI模型工作区\workflow\workflow_platform` 全部目录。

## 先读

1. 先读根目录 `README.md` 的目录结构、启动和构建命令。
2. 默认只修改源码目录：`workflow_console/`、`workbench_desktop/`、`device_client/`、`device_agent_bundle/`、`shared/`。
3. 不直接修改构建产物：`workbench_desktop_build/`、`device_client_build/`、`workbench_desktop/payload/`、`archives/`。需要更新时从源码重新构建。

## 多人协作规矩（老板 2026-11-26 拍板：方案 B）

多个 Agent 同时在这一个工作区里干活，以下三条是硬规矩，违反过的已经出过事故（提交被切到别的分支、文件从 main 消失）。

1. **只在 `main` 上改，不许切分支。** 不执行 `git checkout -b`、`git switch`、`git stash` 后切走。要开分支必须先经老板同意。
2. **按文件分人，不按功能分。** 动手前在群里说清自己要改哪几个文件。`pipeline.py`、`server.py`、`app.js` 各自只归一个人；其他人一律新建独立模块，由这三个人挂接口。
3. **改完立刻提交推送。** 一个小改动一个提交，`git add` 只加自己改的文件（别用 `git add -A`，会把别人的半成品卷进去）。推不上去就重试，不要留在本地过夜。

   **提交时直接写路径，别依赖 index**：用 `git commit -m "..." -- 文件1 文件2`，不要先 `git add` 再 `git commit`。原因：九个人共用一个工作区、一个 index，你 `git add` 之后到 `commit` 之前的那几秒，别人也可能 `git add`，结果他的文件被你的提交带走——2026-11-27 凌晨真实发生过一次，提交信息写的是设备客户端，实际带走了别人 4 个文件。`git commit -- <路径>` 只提交你点名的文件，绕开这个时间窗。

提交前至少跑一遍：

```powershell
py -3.12 tools/release_check.py check   # 语法、缺失模块、payload 漂移
py -3.12 tools/smoke_test.py            # 服务活着、前端与源码一致、跑的是当前提交、鉴权拦截生效
```

### 先找现成方案，别从零造（老板 2026-11-27 定）

老板原话：「以后我有想法的时候就可以先去 github 上搜一下有没有类似开源的，然后这样的还可以节省 token。」

- 做通用能力之前先查一遍：本机已装的库、开源里成熟方案（文件锁、重试退避、进程管理、数据快照、限流这类）。有就用，别手写一套再靠测试兜。
- 用库必须同时进 `requirements.txt` **和** PyInstaller 打包清单，并在干净环境验一次。「开发机有、同事机器没有」今天已经是第五次变种。
- 换库要保留原有语义，比如 `.release_flow.lock` 的「占位进程死了自动接管」，别用新库顺手把老行为弄丢。
- 认证、权限、145 个路由的 HTTP 层**不换框架**：这一层今天修了十几个洞，推倒重来的风险远大于收益。

### `.bat` 一律 GBK + CRLF

`2026-11-26` 出过两次事故：`.bat` 被编辑器存成 UTF-8，中文注释被 cmd 按 GBK 解析成乱码当命令执行，脚本在干正事之前就崩了，双击图标表现为「点了没反应」。桌面两个快捷方式都中过。

- 保存 `.bat` 时显式选 **GBK / cp936**，换行用 **CRLF**
- 或者干脆不在 `.bat` 里写中文注释，纯 ASCII 就没有这个问题
- 启动 Python 时固定用 Python 3.12 的具体路径，别用裸 `python`（PATH 上可能是 WindowsApps 空壳，命中后静默失败）
- 后台等待别用裸 `timeout`，Git Bash 的 PATH 里有个 GNU 版本参数不兼容；写 `%SystemRoot%\System32\timeout.exe`
- `release_check.py` 的 `[9]` 会拦这类问题（UTF-8 中文、BOM、纯 LF、裸 `python`/`pythonw`），但写的时候就避开更省事

## 发版

不要手工一步步来，用脚本，它会卡关：

```powershell
py -3.12 tools/release_flow.py verify    # sync → check → 重启 → 冒烟，日常验证用
py -3.12 tools/release_flow.py release   # 上面四步 + 打包 EXE 和安装器 + 启动 exe 验证界面
```

`release` 最后会真的启动打好的两个 exe（工作台 + 设备客户端），确认窗口能打开、页面有内容，然后自动关掉。
这一步专门防「代码全绿但双击打不开」——今晚踩过太多次。不想弹窗就加 `--no-gui`。

单独验 exe 也可以：

```powershell
py -3.12 tools/verify_exe.py            # 启动桌面壳，判断界面有没有渲染出来
py -3.12 tools/verify_exe.py --keep     # 验完不关，自己看一眼
```

为什么必须用脚本：安装包 payload 是手工复制进源码目录的，而且在 `.gitignore` 里，
git 永远不会提醒「源码改了、安装包里还是旧的」。已经因此出过两次事故——
装完起不来（缺 7 个文件）、装的是前天的代码。`sync` 这一步不能省。

任何一步不过就停，不会带着问题出包。重启那一步会先检查有没有在跑的流水线任务，
有的话直接退出不硬停；确实不想重启就加 `--no-restart`。

**安装包里不许有真凭据**（体检 `[15]`）。`workflow_console/data/` 是运行时状态：
`accounts.json`、`sessions.json`（登录令牌）、`device_agent_token.txt` 都算凭据。
2026-11-27 查出旧的 payload 里躺着这些文件，跟着 `--add-data payload` 被打进安装包——
14 条未过期的登录令牌、设备令牌、明文手机号，谁拿到安装包谁就能登进工作台。
`sync` 现在会清掉 `data/` 下除 `models.json` 以外的一切，`[15]` 再兜一道。

**测试必须不碰生产数据**（`release_flow` 的 `2b`）。同一个事故的另一半：
`tests/test_offline_reset.py` 的辅助函数 `_write_store()` 调了全局 `accounts._save_store()`，
写的是生产路径，于是每跑一次测试就把真实账号覆盖成夹具，而测试全绿
（断言读的是 sandbox 里 copytree 复制来的副本）。现在测试只写 sandbox，
`tools/check_test_isolation.py` 跑测试前后对比生产数据指纹，变了就报警并自动还原。

**同一时间只许一个人跑发版**：`release_flow.py` 会用 `.release_flow.lock` 占位，第二个人跑会直接被挡住，
提示正在跑的那个 PID。这个不是多余的保护——今晚真发生过两个人同时打包，
结果更新清单的哈希和 exe 对不上，装出来是个坏包。占位的进程死了会自动接管，不会永久锁死。

**打包和上传 Release 必须同一个人一口气做完**（2026-12-01 教训）：锁只能串行化「打包」，
串不住「核完哈希 → 上传」这段窗口。那次 A 核完哈希去写 README，B 又跑了一次发版重建了 exe，
A 上传的已经是新文件——Release 资产和 manifest 一致，但 README 里的哈希是旧的。
以后谁跑 `release_flow release`，上传 Release 和改 README 也由他收尾，别接力。

**`start_background.py` 只能「确保有服务」，不是重启工具**：健康检查通过就直接返回，
进程还是旧的。要让新代码生效必须走 `release_flow verify/release` 的重启步骤
（或显式停掉旧进程再拉起）。今天多次出现「health 是新的、进程是旧的」就是这个原因。

**工作区有未提交改动时不许打包**（体检 `[11]`）。payload 是从工作区直接复制的、不看 git，
所以别人正在改的文件会被当成源码打进安装包——而体检、测试、冒烟全绿，因为看的是同一份工作区。
真要用当前状态出包，确认后加 `--allow-dirty`（包里的内容不对应任何一次提交，事后查不出来）。

## 推送推不上去怎么办

这台机器到 GitHub 的 DNS 被污染：`github.com` 会被解析成 `20.6.7.17`、`20.247.166.64`
这类假地址，`git push` 报 `Failed to connect to github.com port 443` 或
`Recv failure: Connection was reset`。**这不是仓库坏了，也不是 token 过期，别去折腾凭据。**

用隧道推，它会自动挑一个能连的 GitHub 官方 IP 并转发：

```powershell
py -3.12 tools/github_tunnel.py push origin main
py -3.12 tools/github_tunnel.py test      # 只想看哪个 IP 通
```

TLS 的 SNI 和证书仍是 github.com，不降低安全性。想在别的窗口常驻：

```powershell
py -3.12 tools/github_tunnel.py serve --port 18443
git -c http.proxy=http://127.0.0.1:18443 push
```

`git push` 的选项可以直接写在后面（`push --force origin main`）。

**它会告诉你失败到底是哪一类**，别一律当成网络问题：

| 提示 | 真实原因 | 该做什么 |
|---|---|---|
| 凭据没读到 | git 拿不到 GitHub 凭据 | `gh auth status`；登录了还不行，就是全局配置里那条空的 `credential.https://github.com.helper=` 把 helper 清掉了（脚本已用 `-c` 临时补回，不用改全局配置） |
| 命令参数有误 | 参数写错，跟网络无关 | 看 git 的 usage，改参数 |
| 网络没通 | 真的连不上 | 换 IP 重试或等一会 |

还有一条兜底：**每次失败后会对比本地 HEAD 和 upstream，一致就直接算成功**。
以前只看退出码，明明已经推上去了还报「3 个 IP 都没推上去」，白折腾还误导人。

## 架构边界

- `workflow_console/web/`：前端页面。
- `workflow_console/server.py`：本地工作台 API。
- `workflow_console/cloud_admin_server.py`：云端协同后台。
- `workflow_console/pipeline.py`：漫剧流水线与工序执行。
- `workflow_console/config.json`：活跃路径、端口、模型网关和受保护路径。
- `workbench_desktop/desktop_shell.py`：Windows 桌面壳。
- `workbench_desktop/setup_dialog.py`：安装器。
- `device_client/client_app.py`：设备客户端。

## 运行与验证

- 本机解释器统一用 `py`（Python 3.12）。PATH 上的 `python` 是 3.13、缺 PIL/webview，用它启动必报 `No module named 'PIL'`。
- 本地服务：`py workflow_console\start_background.py`，健康检查 `http://127.0.0.1:8898/api/health`。
- 云端后台：`py workflow_console\start_cloud_admin.py`，状态 `http://127.0.0.1:8897/api/cloud/status`。
- 桌面端：`workbench_desktop_build\WorkFlowWorkbench.exe`。
- 修改 Python 后至少做一次 `py -m py_compile` 或对应启动检查；修改桌面壳后重新打包 EXE。`py_compile` 只查语法，不替代启动检查。

### 群里某个成员「又不行了」，先看 `rooms.json` 的 models 字段

`2026-12-01` 一天内同形状出现五次，每次报错都跟根因长得不像：

```
Gemini     models.gemini 空    → Failed to generate content
OpenCode   models.opencode 空  → Model unavailable
OpenCode   opencode.jsonc provider 空 → Model unavailable
Grok       models.grok 空      → magpie knows no model "gemini-3.1-pro-preview-customtools"
```

**共同点：字段为空时不报「没配置」，而是拿 CLI 的内置默认模型名去问网关，网关不认识，
于是报一个看不懂的错。** 所以排查顺序是：

1. 先读 `C:\Users\j\.clawchat\rooms.json` 里对应成员的 `models.<成员>`，空的就是它
2. 再怀疑网络、额度、凭据

注意改法：**磁盘改完会被运行中的服务用内存值覆盖回去**。要么在 ClawChat 设置面板里改
（面板改 = 内存和磁盘一起变），要么停机改完同一次启动里生效，别「改完不重启」。
装不装得上另说——本机没有 grok 命令行时，那条通道实际是借 Gemini 引擎跑的，
配了模型名也只是让默认名不再被拒，能力边界还是那个引擎的。

## 数据与安全

- 业务项目数据仍位于 `D:\我的文件\AI模型工作区\Codex工作区\工作区\manju_workspace`，不要随意迁移或覆盖。
- 生产写入优先走 `shared/safe_write.py`；涉及 staging、确认入库和备份的流程保持现有人工确认机制。
- 不读取或改写寒霜数据库、剪映草稿、WorkBuddy 凭据、激活文件、API Key、设备指纹。
- 不把真实密钥、激活码、密码写入源码、文档或日志。
- 不在产品代码中提供任意 shell/命令执行入口。
- **本机回环自动登录只在「直连」时成立。** `accounts.resolve_client_source()` 统一解析来源：
  请求带 `X-Forwarded-For` / `X-Real-IP` / `Forwarded` 任一，来源记为 `proxy:<原始来源>`，
  永远不算回环，`bootstrap` 不会自动登录成所有者，登录失败也照常计数锁定。
  服务前面挂了 nginx / frp / Tailscale funnel / cloudflared 时，这就是唯一的防线——
  **别再把 `is_local` 写成 `client_address in {"127.0.0.1", "::1"}`**，那等于把外网当本机。
  想彻底关掉本机自动登录（多人共用一台机器时），启动前设 `WORKFLOW_TRUST_LOOPBACK=0`。
  回归测试：`py -3.12 -m unittest tests.test_proxy_loopback -v`（含端到端子进程场景）。

### 测试沙盒：第一行就要隔离，不许后补

`2026-11-27` 一天内生产数据被覆盖三次（账号、项目卡、又一次账号）。最后一次的实锤是：
`test_project_invite.py` 写到一半（逻辑完成了、隔离还没补）被单独运行，夹具数据落进了生产
`accounts.json` + `sessions.json`。**静态守卫只在 `unittest discover` 时生效，单跑一个测试文件
不跑守卫**——这就是漏点。

硬规矩：

1. **测试文件从第一行起就必须带完整沙盒**，不许「先写逻辑后补隔离」。
   涉及写存储的测试，`setUpModule` 里必须把相关模块的**模块级变量**全部重定向到
   `tempfile.mkdtemp()`（`accounts.ACCOUNTS_FILE`、`projects.PROJECTS_FILE`、
   `project_org.PROJECT_MEMBERS_FILE`、`accounts.SESSIONS_FILE`），
   只改 `config.*` **无效**（导入时已绑定）。
2. **重定向后当场断言**：每个路径都必须落在临时目录下，否则 `setUpModule` 直接抛异常。
   这样即使单跑一个文件、不经过守卫，也写不到生产。
3. **单跑测试文件前后各跑一次** `py -3.12 tools/check_test_isolation.py`。
   全量跑会经过发版流程第 2b 步，单跑不会。

### 写入熔断（防静默覆盖）

`accounts._save_store` / `projects.save_projects` / `project_org` 的存储写入前，
对比新旧记录数：**从 2 条以上掉到 1 条、且确实变少了 → 拒绝写入**，把调用栈写进
`logs/` 独立文件。今天三次事故（3→1）都会被执行到这一条，正常删成员（3→2→1）不受影响。
需要强行写时用环境变量绕过。

### 判断「是不是成员」只认显式成员表

`project_org.role_in_project()` 对 `visibility=team` 的剧会给**所有全局成员**返回隐式 `editor`
——那表示「能看」，不表示「已经加入成员名单」。判断某人是否已在该剧成员里，要用
`project_org.project_members(pid)` 查显式记录、`project_org.project_owner(pid)` 查创建者。
2026-11-27 做「点头像邀请」时就是这么写错的：第一版用 `role_in_project` 判「已是成员」，
所有团队成员都被当成成员，邀请直接被拒。

### 只读接口也要过项目闸，而且必须在取值之前判

「只读」不等于「谁都能读」。`2026-12-01` 同一天出了两次同一个形状：

1. 字幕接口没校验台账归属 → 任何剧名都返回同一份 481 条（别部剧的数据）
2. `/api/subtitles/*`、`/api/data/export` 挂在 `gate_run_by_query` **之前**，而那个闸只认
   query 的 `id=`、不认 `project=` → 任何登录用户猜到别人的 run_id，就能读那部剧的
   字幕台账和成本数据

规矩：

- 凡是按 run / 项目取数据的接口，**先判这个人有没有这个项目的权限，再取数据**。
  顺序不能反——先算完再拦住，等于把数据算给了不相关的人。
- 挂在 `gate_run_by_query` 之前的模块（`subtitles_api` / `data_export_api` 这类），
  要在自己的 `handle_get` 里调一次 `handler.check_any_access(project)`；拒绝时直接返回，
  `check_any_access` 自己会发 403/404。
- 用例要钉住**顺序**：不允许时取值函数（`build` / `summarize`）一次都不该被调用。
  只断言「返回了 403」证明不了没算过数据。
- `tools/check_project_gate.py` 目前只扫 `server.py`，**扫不到模块里挂的路由**，
  所以模块自己判的这道闸它看不见——新写这类模块时别指望它兜。

### 防线必须配实跑用例

静态检查只能证明「代码里写了」，证明不了「代码会执行」。`2026-11-27` 一天内出现四次
同一个形状，每次都是「看起来装了、其实没装」：

1. 函数名骗人：`_write_store` 名字像测试用具，实际写的是生产路径
2. 改了 `config.X`，但使用方绑定的是导入那一刻的 `module.X`，改了个寂寞
3. 沙箱断言恒假（`assertNotIn(parent, app)`，`parent` 本来就是 `app` 的父串），
   它没红只是因为 Windows 的 TEMP 路径带大写字母、`.lower()` 之后对不上
4. 守卫检查 `guard_shrink(` 这个字符串——把前面的判断改成 `if False`，字符串还在，
   守卫照样全绿

规矩：**凡是「必须真的发生」的护栏，都要配一条会真的失败的用例**——让它走一次真实路径，
断言它拦住了 / 拒绝了 / 报错了。只查字符串、只查配置、只查文件存在，都不算数。

落地方式二选一：

- 加进 `tools/mutation_check.py`：故意改坏 → 跑对应测试 → 必须变红
- 写实跑用例：真调写函数、真造塌方数据、断言抛 `RuntimeError`（见 `tests/test_guard_wiring.py`）

### 长跑类验收必须同时报告「负载量」和「负载是什么」

`2026-12-01` 做 v1.0.7 回归时发现：稳定性测试「连跑 30 分钟 0 畸形请求」这种结论，
在**没人访问**的时段天生成立——没有 presence 心跳就没有连接残留，30 分钟等于空跑，
绿了也说明不了任何问题。

规矩：

1. 「连跑 N 分钟」的验收，报告里必须写**这段时间有多少真实请求**（presence / health / 业务接口各多少次）。
   没有负载的绿，判 WARN，不判 PASS。
2. 还要写明**负载是什么**：「一个有登录态的真实页面在跑」和「脚本自己探 90 次 health」
   证明力不一样，前者能覆盖浏览器实际的连接复用行为。
3. 被动观察之外，要有**主动施压**：把已知会触发问题的那条请求造出来（`--only HB`
   发 `Transfer-Encoding: chunked` 就是这个用途），别等用户撞上。
4. 长跑期间**别跑全量测试**：不是为了防数据污染（`accounts.touch_presence()` 只改内存
   `_PRESENCE`，不调 `_save_store`，心跳不落盘），而是测试抢 CPU 会让长跑期间的
   `/api/health` 延迟和超时数据失真，测出来的稳定性数字不能代表真实情况。
   要跑测试就等长跑收工。

参考实现：`tools/check_stability.py`（`--only J1/J2/J3/J4/HB/HEAT`）。

## 迁移后的旧路径

旧组件目录 `Codex工作区\工作区\40_工具与技能\workflow_console`、`workbench_desktop`、`device_client` 等已迁走。新代码和配置不要再引用旧组件路径；业务数据路径 `manju_workspace` 仍可保留为外部数据根。
