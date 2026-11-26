@echo off
cd /d "%~dp0"
echo 调试模式：保留控制台窗口，Ctrl+C 退出
python server.py --port 8898
pause
