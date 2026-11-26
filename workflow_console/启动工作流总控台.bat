@echo off
setlocal
cd /d "%~dp0"

set "PORT=8898"
set "URL=http://127.0.0.1:%PORT%/"

rem 探测 pythonw.exe：环境变量 WORKFLOW_PYTHON → 同目录 → PATH → 本机 Python312 回退
set "PYW="
if defined WORKFLOW_PYTHON if exist "%WORKFLOW_PYTHON%" set "PYW=%WORKFLOW_PYTHON%"
if not defined PYW if exist "%~dp0pythonw.exe" set "PYW=%~dp0pythonw.exe"
if not defined PYW if exist "%~dp0python.exe" set "PYW=%~dp0python.exe"
rem 先认本机 Python312 的具体路径：PATH 上的 pythonw 常是 WindowsApps 空壳，
rem 命中它不会报错，只会静默启动失败，用户看到的就是"点了图标打不开"。
if not defined PYW if exist "%LOCALAPPDATA%\Programs\Python\Python312\pythonw.exe" set "PYW=%LOCALAPPDATA%\Programs\Python\Python312\pythonw.exe"
if not defined PYW for /f "delims=" %%i in ('where pythonw 2^>nul') do if not defined PYW set "PYW=%%i"
if not defined PYW for /f "delims=" %%i in ('where python 2^>nul') do if not defined PYW set "PYW=%%i"
if not defined PYW (
    echo [错误] 没有找到 Python。请安装 Python 3.10+ 并勾选 Add Python to PATH，
    echo        或设置环境变量 WORKFLOW_PYTHON 指向 pythonw.exe。
    pause
    exit /b 1
)

powershell -NoProfile -Command "try { Invoke-WebRequest -UseBasicParsing -Uri 'http://127.0.0.1:%PORT%/api/health' -TimeoutSec 1 | Out-Null; exit 0 } catch { exit 1 }"
if errorlevel 1 (
    "%PYW%" "%~dp0start_background.py"
    timeout /t 2 /nobreak >nul
)

set "EDGE=C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe"
if exist "%EDGE%" (
    start "" "%EDGE%" --app=%URL%
) else (
    start "" "%URL%"
)

endlocal
