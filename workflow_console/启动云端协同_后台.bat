@echo off
chcp 65001 >nul
cd /d "%~dp0"

set "WORKFLOW_HOST=0.0.0.0"
set "WORKFLOW_PORT=8898"
set "WORKFLOW_REQUIRE_AUTH=1"
set "WORKFLOW_PUBLIC_URL="

set "PYTHONW="
for /f "delims=" %%i in ('where pythonw 2^>nul') do (
  if not defined PYTHONW set "PYTHONW=%%i"
)
if not defined PYTHONW (
  echo 没有找到 pythonw，改用 python 前台启动。
  python start_background.py
  pause
  exit /b
)

start "" /b "%PYTHONW%" start_background.py
echo 云端协同后台已启动。
timeout /t 2 >nul
