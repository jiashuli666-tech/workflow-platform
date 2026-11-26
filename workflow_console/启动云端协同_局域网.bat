@echo off
chcp 65001 >nul
cd /d "%~dp0"

set "WORKFLOW_HOST=0.0.0.0"
set "WORKFLOW_PORT=8898"
set "WORKFLOW_REQUIRE_AUTH=1"
set "WORKFLOW_PUBLIC_URL="

echo ==========================================
echo   工作台 · 云端协同（局域网模式）
echo ==========================================
echo 登录保护：已开启
echo 端口：8898
echo.
echo 如果提示端口被占用，请先运行「停止后台服务.bat」，
echo 等当前任务结束后再启动本脚本。
echo.

python server.py --host 0.0.0.0 --port 8898 --no-browser
echo.
echo 服务已退出。
pause
