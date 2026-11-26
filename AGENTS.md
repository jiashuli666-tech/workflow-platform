# WorkFlow 工作台生态区 · Agent 约定

本文件作用于 `D:\我的文件\AI模型工作区\workflow\workflow_platform` 全部目录。

## 先读

1. 先读根目录 `README.md` 的目录结构、启动和构建命令。
2. 默认只修改源码目录：`workflow_console/`、`workbench_desktop/`、`device_client/`、`device_agent_bundle/`、`shared/`。
3. 不直接修改构建产物：`workbench_desktop_build/`、`device_client_build/`、`workbench_package/`、`workbench_package_clean/`、`archives/`。需要更新时从源码重新构建。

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

## 数据与安全

- 业务项目数据仍位于 `D:\我的文件\AI模型工作区\Codex工作区\工作区\manju_workspace`，不要随意迁移或覆盖。
- 生产写入优先走 `shared/safe_write.py`；涉及 staging、确认入库和备份的流程保持现有人工确认机制。
- 不读取或改写寒霜数据库、剪映草稿、WorkBuddy 凭据、激活文件、API Key、设备指纹。
- 不把真实密钥、激活码、密码写入源码、文档或日志。
- 不在产品代码中提供任意 shell/命令执行入口。

## 迁移后的旧路径

旧组件目录 `Codex工作区\工作区\40_工具与技能\workflow_console`、`workbench_desktop`、`device_client` 等已迁走。新代码和配置不要再引用旧组件路径；业务数据路径 `manju_workspace` 仍可保留为外部数据根。
