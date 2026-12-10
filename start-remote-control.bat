@echo off
chcp 65001 >nul
title 远程控制 Agent
cd /d "%~dp0"

if not exist "remote-control-agent.py" (
    echo 找不到 remote-control-agent.py
    echo 请把这个批处理和 remote-control-agent.py 放在同一个文件夹里。
    echo.
    echo 按任意键关闭。
    pause >nul
    exit /b 1
)

echo 正在启动远程控制 Agent ...
echo 启动后不要关这个窗口；想停掉按 Ctrl+C，或直接关掉窗口。
echo.
python remote-control-agent.py

echo.
echo Agent 已停止。按任意键关闭窗口。
pause >nul
