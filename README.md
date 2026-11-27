# WorkFlow 工作台生态区

这里是 WorkFlow 工作台的统一源码、运行端和发布物目录。前端、云端后台、桌面壳、设备客户端都在同一目录内，其他 Agent 可以直接以本目录作为项目根目录接入。

当前主目录：

`D:\我的文件\AI模型工作区\workflow\workflow_platform`

## 下载安装（只想用、不想构建的看这里）

最新安装包挂在 GitHub Release 上，**不需要 clone 源码，也不需要装 Python**：

**下载页**：<https://github.com/jiashuli666-tech/workflow-platform/releases/latest>

| 文件 | 大小 | SHA256 |
| --- | --- | --- |
| `WorkFlowWorkbenchSetup.exe` | 95.82 MB（100,476,700 字节） | `c2a42221d4140bb707a52c700dd8700c5253482e638304a257ae4934574d942a` |

**安装步骤**

1. 打开下载页，下载 `WorkFlowWorkbenchSetup.exe`
2. 双击运行，按提示完成安装
3. 从桌面快捷方式启动；**首次启动需要登录一次**
4. 打开后如果界面还是旧的，按 `Ctrl+Shift+R` 强刷

> Windows SmartScreen 可能提示「未知发布者」：点「更多信息」→「仍要运行」。安装包未做代码签名，属正常现象。
>
> 仓库当前为**私有**，下载 Release 需要具有该仓库的读权限。需要让仓库外的人直接下载，得先把仓库转为公开。

**环境要求**：Windows 10 / 11 x64。

下面的内容是给开发和构建的人看的。

## 目录结构

| 路径 | 用途 | 是否直接修改 |
| --- | --- | --- |
| `workflow_console/` | 前端 `web/`、本地服务、云端后台、流水线、账号与设备接口 | 是，主源码 |
| `workbench_desktop/` | 桌面壳、安装器源码、图标、安装器 `payload` | 是，桌面端源码 |
| `device_client/` | Windows 设备客户端源码 | 是，客户端源码 |
| `workbench_desktop_build/` | 桌面端 EXE、安装器、自动更新清单和 PyInstaller 构建缓存 | 否，构建产物 |
| `device_client_build/` | 设备客户端 EXE 和构建缓存 | 否，构建产物 |
| `workbench_desktop/payload/` | 安装器的安装源，由 `release_check.py sync` 生成 | 否，构建产物 |
| `archives/legacy_package_snapshots_20261127/` | 旧发布快照，**勿部署**（代码已过期） | 否，仅存档 |
| `device_agent_bundle/` | 独立设备代理小包源码 | 是，小型兼容包 |
| `shared/` | 生态内共用脚本，目前包含 `safe_write.py` | 是 |
| `logs/` | 工作台与 Agent 运行日志 | 运行数据 |
| `archives/` | 历史安装包、旧发布包和压缩包 | 否，归档 |

业务项目数据不在本目录内，仍位于：

`D:\我的文件\AI模型工作区\Codex工作区\工作区\manju_workspace`

本机已安装副本和电脑上原有的安装包目录不纳入生态区迁移：

- `D:\我的文件\AI模型工作区\workflow\workflow_platform`
- `D:\我的文件\AI模型工作区\WorkFlowWorkbench_Install_Clean`

## 启动

本地工作台服务：

```powershell
cd "D:\我的文件\AI模型工作区\workflow\workflow_platform\workflow_console"
python start_background.py
```

访问：`http://127.0.0.1:8898/`

### 在自己电脑上跑一份隔离实例

仓库里的源码、日志和运行数据默认跟着**仓库自己的位置**走（不再写死 `D:\...`），
所以把仓库 clone 到任意目录后，起的是那一份副本，读写的是它自己的文件，不会碰生产数据。
多人并行开发时请一律用这个方式验证，不要直接连 8898。

```powershell
cd <你的 clone 目录>\workflow_console
$env:WORKFLOW_PORT = "8999"
$env:WORKFLOW_HOST = "127.0.0.1"
$env:WORKFLOW_REQUIRE_AUTH = "0"   # 本机自测免登录；不设则按监听地址自动判断
python server.py --host 127.0.0.1 --port 8999
```

可覆盖的路径环境变量（不设就用仓库内默认位置）：

| 环境变量 | 默认值 |
| --- | --- |
| `WORKFLOW_LOG_FILE` | `logs/workflow_console.log` |
| `WORKFLOW_ACTION_LOG` | `logs/agent_actions.jsonl` |
| `WORKFLOW_THREADS_DIR` | `workflow_console/data/threads` |
| `WORKFLOW_PROJECTS_FILE` | `workflow_console/projects.json` |
| `WORKFLOW_WORKFLOWS_FILE` | `workflow_console/workflows.json` |
| `WORKFLOW_MODELS_FILE` | `workflow_console/data/models.json` |
| `WORKFLOW_SAFE_WRITE` | `shared/safe_write.py` |

业务数据路径（`manju`、剪映、寒霜等）仍在 `workflow_console/config.json` 的 `paths` 里，未做改动。

云端协同控制台：

```powershell
cd "D:\我的文件\AI模型工作区\workflow\workflow_platform\workflow_console"
python start_cloud_admin.py
```

访问：`http://127.0.0.1:8897/`

桌面端：

`D:\我的文件\AI模型工作区\workflow\workflow_platform\workbench_desktop_build\WorkFlowWorkbench.exe`

桌面的「WorkFlow 工作台」和「工作流总控台」快捷方式均已指向本目录。

## 构建桌面端

先修改 `workbench_desktop/desktop_shell.py` 与 `workflow_console/`，再执行：

```powershell
cd "D:\我的文件\AI模型工作区\workflow\workflow_platform\workbench_desktop"
python -m PyInstaller --noconfirm --clean --onefile --windowed `
  --name WorkFlowWorkbench `
  --icon "D:\我的文件\AI模型工作区\workflow\workflow_platform\workbench_desktop\icon.ico" `
  --distpath "..\workbench_desktop_build" `
  --workpath "..\workbench_desktop_build\build" `
  --specpath "..\workbench_desktop_build" `
  --collect-all webview --collect-all keyboard desktop_shell.py
```

将新 EXE 放入安装器 payload，再重打安装器：

```powershell
Copy-Item -LiteralPath "..\workbench_desktop_build\WorkFlowWorkbench.exe" `
  -Destination ".\payload\WorkFlowWorkbench.exe" -Force

python -m PyInstaller --noconfirm --clean --onefile --windowed `
  --name WorkFlowWorkbenchSetup `
  --icon "D:\我的文件\AI模型工作区\workflow\workflow_platform\workbench_desktop\icon.ico" `
  --distpath "..\workbench_desktop_build" `
  --workpath "..\workbench_desktop_build\build" `
  --specpath "..\workbench_desktop_build" `
  --add-data ".\payload;payload" `
  --add-data "..\workbench_desktop_build\WorkFlowWorkbench.exe;." setup_dialog.py
```

## 构建设备客户端

```powershell
cd "D:\我的文件\AI模型工作区\workflow\workflow_platform\device_client"
python -m PyInstaller --noconfirm --clean --onefile --windowed `
  --name WorkFlowDeviceClient `
  --icon "..\workbench_desktop\icon.ico" `
  --distpath "..\device_client_build" `
  --workpath "..\device_client_build\build" `
  --specpath "..\device_client_build" `
  --add-data ".\config.json;." `
  --add-data ".\version.json;." client_app.py
```

## 迁移约定

- 活跃源码以本目录根下的各组件名称为准。
- `workbench_desktop_build/`、`device_client_build/`、`archives/` 是产物或归档，不作为源码入口。
- 修改 `workflow_console/` 后需要重启 `8898` 服务；修改桌面壳后需要重新构建 EXE。
- 生产数据写入继续使用 `shared/safe_write.py` 或 `workflow_console/pipeline.py` 内部的受控写入流程。
