@echo off
chcp 65001 >nul
title Vacancy Radar Web
cd /d "%~dp0"

set "PY=python"
if exist "venv\Scripts\python.exe" set "PY=venv\Scripts\python.exe"
if exist ".venv\Scripts\python.exe" set "PY=.venv\Scripts\python.exe"

echo ============================================
echo   Vacancy Radar (Web Dashboard Only)
echo   Ctrl+C to stop
echo ============================================
"%PY%" web_server.py --open %*
if errorlevel 1 pause