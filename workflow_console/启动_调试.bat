@echo off
chcp 936 >nul
cd /d "%~dp0"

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

echo 调试模式：保留控制台窗口，Ctrl+C 退出
"%PY%" server.py --port 8898
pause
