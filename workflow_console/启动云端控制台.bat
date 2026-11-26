@echo off
chcp 936 >nul
setlocal
cd /d "%~dp0"

set "PORT=8897"
set "URL=http://127.0.0.1:8897/"

rem 云端协同控制台启动入口
rem 本机解释器固定用 Python 3.12。PATH 上的 python 可能是 WindowsApps 空壳，
rem 命中后不报错、静默失败，现象就是"双击了没反应"。

set "PYW="
if exist "%LOCALAPPDATA%\Programs\Python\Python312\pythonw.exe" set "PYW=%LOCALAPPDATA%\Programs\Python\Python312\pythonw.exe"
if not defined PYW if exist "%LOCALAPPDATA%\Programs\Python\Launcher\pyw.exe" set "PYW=%LOCALAPPDATA%\Programs\Python\Launcher\pyw.exe"
if not defined PYW for /f "delims=" %%i in ('where pythonw 2^>nul') do if not defined PYW set "PYW=%%i"
if not defined PYW (
    echo [错误] 没有找到 Python，请先安装 Python 3.12。
    pause
    exit /b 1
)

rem 已经在跑就不重复启动；没跑就先起，并等到端口真的能连上
powershell -NoProfile -Command "$ok=$false; try { Invoke-WebRequest -UseBasicParsing -Uri 'http://127.0.0.1:%PORT%/api/cloud/status' -TimeoutSec 1 -ErrorAction Stop | Out-Null; $ok=$true } catch {}; if ($ok) { exit 0 } else { exit 1 }" >nul 2>&1
if errorlevel 1 (
    start "" "%PYW%" "%~dp0start_cloud_admin.py"
    powershell -NoProfile -Command "for ($i=0; $i -lt 30; $i++) { try { Invoke-WebRequest -UseBasicParsing -Uri 'http://127.0.0.1:%PORT%/api/cloud/status' -TimeoutSec 1 -ErrorAction Stop | Out-Null; exit 0 } catch { Start-Sleep -Milliseconds 400 } }; exit 1" >nul 2>&1
)

set "EDGE=C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe"
if exist "%EDGE%" (
    start "" "%EDGE%" --app=%URL%
) else (
    start "" "%URL%"
)

endlocal
