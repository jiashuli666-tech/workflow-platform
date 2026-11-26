# WorkFlow 工作台生态区

这里是 WorkFlow 工作台的统一源码、运行端和发布物目录。前端、云端后台、桌面壳、设备客户端都在同一目录内，其他 Agent 可以直接以本目录作为项目根目录接入。

当前主目录：

`D:\我的文件\AI模型工作区\workflow\workflow_platform`

## 目录结构

| 路径 | 用途 | 是否直接修改 |
| --- | --- | --- |
| `workflow_console/` | 前端 `web/`、本地服务、云端后台、流水线、账号与设备接口 | 是，主源码 |
| `workbench_desktop/` | 桌面壳、安装器源码、图标、安装器 `payload` | 是，桌面端源码 |
| `device_client/` | Windows 设备客户端源码 | 是，客户端源码 |
| `workbench_desktop_build/` | 桌面端 EXE、安装器、自动更新清单和 PyInstaller 构建缓存 | 否，构建产物 |
| `device_client_build/` | 设备客户端 EXE 和构建缓存 | 否，构建产物 |
| `workbench_package/` | 完整绿色包/安装包源目录 | 否，发布物 |
| `workbench_package_clean/` | 精简发布包 | 否，发布物 |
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
