@echo off
chcp 65001 >nul
title 美股指数长线投资决策系统 - 本地启动器
echo ========================================================
echo   🎯 美股指数长线投资决策系统
echo   • 数据驱动 · 克服情绪 · 胜率量化 · 金字塔分批 · 危机复盘
echo ========================================================
echo 正在检查环境并启动本地决策看板服务...
echo.

cd /d "%~dp0"
python run_dashboard.py

if %ERRORLEVEL% NEQ 0 (
    echo.
    echo ⚠️ 启动遇到异常，请确认已安装 Python 3 环境。
    pause
)
