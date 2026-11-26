WorkFlow 设备客户端
==================

1. 需要 Windows 和 Python 3.10+，安装 Python 时勾选 Add Python to PATH。
2. 双击“启动设备代理.bat”。
3. 保持窗口开启；客户端默认每 120 秒上报一次，并自动检查更新。
4. 更新会下载到 versions 文件夹，自动切换到新版本，不需要手动覆盖。

配置文件是 client_config.json，服务器地址和设备令牌由工作台下载时自动写入。
