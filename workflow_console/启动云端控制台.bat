@echo off
chcp 65001 >nul
setlocal
cd /d "%~dp0"

set "CLOUD_ADMIN_HOST=0.0.0.0"
set "CLOUD_ADMIN_PORT=8897"
set "URL=http://127.0.0.1:8897/"

rem 优先本机 Python312 的具体路径：PATH 上的 python 常是 WindowsApps 空壳，
rem 命中它不会报错，只会静默启动失败，现象就是"双击了没反应"。
set "PY="
if exist "%LOCALAPPDATA%\Programs\Python\Python312\python.exe" set "PY=%LOCALAPPDATA%\Programs\Python\Python312\python.exe"
if not defined PY for /f "delims=" %%i in ('where python 2^>nul') do if not defined PY set "PY=%%i"
if not defined PY (
    echo [错误] 没有找到 Python。请安装 Python 3.12，或设置 WORKFLOW_PYTHON。
    pause
    exit /b 1
)

rem start_cloud_admin.py 本身是幂等的后台启动器：已经在跑就直接返回
"%PY%" "%~dp0start_cloud_admin.py"
timeout /t 2 /nobreak >nul

set "EDGE=C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe"
if exist "%EDGE%" (
    start "" "%EDGE%" --app=%URL%
) else (
    start "" "%URL%"
)

endlocal
