@echo off
chcp 936 >nul
setlocal
cd /d "%~dp0"

rem 设备代理启动入口
rem 本机解释器固定用 Python 3.12。PATH 上的 python 可能是 WindowsApps 空壳，
rem 命中后不报错、静默失败，现象就是"双击了没反应"。

set "PY="
if exist "%LOCALAPPDATA%\Programs\Python\Python312\python.exe" set "PY=%LOCALAPPDATA%\Programs\Python\Python312\python.exe"
if not defined PY if exist "%LOCALAPPDATA%\Programs\Python\Launcher\py.exe" set "PY=%LOCALAPPDATA%\Programs\Python\Launcher\py.exe"
if not defined PY for /f "delims=" %%i in ('where python 2^>nul') do if not defined PY set "PY=%%i"
if not defined PY (
    echo [错误] 没有找到 Python，请先安装 Python 3.12。
    pause
    exit /b 1
)

"%PY%" launcher.py
pause
