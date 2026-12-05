@echo off
cd /d "%~dp0"

set "PYW=pythonw"
if exist "venv\Scripts\pythonw.exe" set "PYW=venv\Scripts\pythonw.exe"
if exist ".venv\Scripts\pythonw.exe" set "PYW=.venv\Scripts\pythonw.exe"

start "" "%PYW%" "%~dp0main.py"
