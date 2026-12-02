@echo off
chcp 65001 >nul
cd /d "%~dp0"
title 班级叫号器 v3

set "PYEXE="
if exist "%~dp0.venv\Scripts\python.exe" set "PYEXE=%~dp0.venv\Scripts\python.exe"
if not defined PYEXE if exist "%~dp0..\..\.venv-p2p\Scripts\python.exe" set "PYEXE=%~dp0..\..\.venv-p2p\Scripts\python.exe"
if not defined PYEXE where py >nul 2>nul && set "PYEXE=py -3"
if not defined PYEXE set "PYEXE=python"

echo 正在启动班级叫号器（关闭本窗口即停止服务）
echo.
%PYEXE% run.py
if errorlevel 1 (
  echo.
  echo 启动失败。常见原因：
  echo   1) 没装依赖：先执行  %PYEXE% -m pip install -r requirements.txt
  echo   2) 端口被占用：改 data\config.json 里的 port
  echo.
  pause
)
