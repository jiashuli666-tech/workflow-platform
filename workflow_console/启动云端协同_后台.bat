@echo off
chcp 936 >nul
cd /d "%~dp0"

set "WORKFLOW_HOST=0.0.0.0"
set "WORKFLOW_PORT=8898"
set "WORKFLOW_REQUIRE_AUTH=1"
set "WORKFLOW_PUBLIC_URL="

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

rem 后台启动优先用 pythonw（不弹黑窗口）
set "PYW="
if exist "%LOCALAPPDATA%\Programs\Python\Python312\pythonw.exe" set "PYW=%LOCALAPPDATA%\Programs\Python\Python312\pythonw.exe"
if not defined PYW set "PYW=%PY%"

start "" /b "%PYW%" start_background.py
echo 云端协同后台已启动。
%SystemRoot%\System32\timeout.exe /t 2 >nul
