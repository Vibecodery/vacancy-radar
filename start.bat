@echo off
chcp 65001 >nul
title Vacancy Radar
cd /d "%~dp0"

set "PY=python"
if exist "venv\Scripts\python.exe" set "PY=venv\Scripts\python.exe"
if exist ".venv\Scripts\python.exe" set "PY=.venv\Scripts\python.exe"

echo ============================================
echo   Vacancy Radar (Telegram Bot + Web UI)
echo   Web UI: http://127.0.0.1:8080
echo   Ctrl+C to stop
echo ============================================
"%PY%" main.py %*
if errorlevel 1 pause