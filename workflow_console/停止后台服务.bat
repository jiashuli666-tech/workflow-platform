@echo off
powershell -NoProfile -Command "$p=(Get-NetTCPConnection -LocalPort 8898 -State Listen -ErrorAction SilentlyContinue).OwningProcess; if($p){ Stop-Process -Id $p -Force; Write-Output '已停止工作流总控台后台服务' } else { Write-Output '后台服务未运行' }"
pause
