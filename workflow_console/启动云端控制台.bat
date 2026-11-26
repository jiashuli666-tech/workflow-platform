@echo off
chcp 65001 >nul
cd /d "%~dp0"
set "CLOUD_ADMIN_HOST=0.0.0.0"
set "CLOUD_ADMIN_PORT=8897"
python start_cloud_admin.py
if errorlevel 1 pause
