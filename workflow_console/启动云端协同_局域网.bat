@echo off
chcp 936 >nul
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

rem 固定用 Python 3.12 的具体路径。PATH 上的 python/pythonw 常是 WindowsApps 空壳，
rem 命中它不报错、只会静默失败，现象就是"双击了没反应"。
set "PY="
if exist "%LOCALAPPDATA%\Programs\Python\Python312\python.exe" set "PY=%LOCALAPPDATA%\Programs\Python\Python312\python.exe"
if not defined PY if exist "%LOCALAPPDATA%\Programs\Python\Launcher\py.exe" set "PY=%LOCALAPPDATA%\Programs\Python\Launcher\py.exe -3.12"
if not defined PY for /f "delims=" %%i in ('where python 2^>nul') do if not defined PY set "PY=%%i"
if not defined PY (
    echo [错误] 没有找到 Python，请先安装 Python 3.12。
    pause
    exit /b 1
)

"%PY%" server.py --host 0.0.0.0 --port 8898 --no-browser
echo.
echo 服务已退出。
pause
