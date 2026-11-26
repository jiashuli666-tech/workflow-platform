@echo off
chcp 65001 >nul
setlocal
cd /d "%~dp0"

set "CLOUD_ADMIN_HOST=0.0.0.0"
set "CLOUD_ADMIN_PORT=8897"
set "URL=http://127.0.0.1:8897/"

rem 优先本机 Python312 的具体路径：PATH 上的 python 常是 WindowsApps 空壳，
rem 命中它不会报错，只会静默启动失败，现象就是"双击了没反应"。
set "PYW="
if exist "%LOCALAPPDATA%\Programs\Python\Python312\pythonw.exe" set "PYW=%LOCALAPPDATA%\Programs\Python\Python312\pythonw.exe"
if not defined PYW if exist "%LOCALAPPDATA%\Programs\Python\Launcher\pyw.exe" set "PYW=%LOCALAPPDATA%\Programs\Python\Launcher\pyw.exe"
if not defined PYW for /f "delims=" %%i in ('where pythonw 2^>nul') do if not defined PYW set "PYW=%%i"
if not defined PYW (
    echo [错误] 没有找到 Python。请安装 Python 3.12，或设置 WORKFLOW_PYTHON。
    pause
    exit /b 1
)

rem 已经在跑就不重复启动
powershell -NoProfile -Command "try { Invoke-WebRequest -UseBasicParsing -Uri '%URL%api/cloud/status' -TimeoutSec 1 | Out-Null; exit 0 } catch { exit 1 }"
if errorlevel 1 (
    "%PYW%" "%~dp0start_cloud_admin.py"
    timeout /t 3 /nobreak >nul
)

set "EDGE=C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe"
if exist "%EDGE%" (
    start "" "%EDGE%" --app=%URL%
) else (
    start "" "%URL%"
)

endlocal
