@echo off
cd /d "%~dp0"
title CloudOps
if exist ".venv\Scripts\python.exe" (
    ".venv\Scripts\python.exe" -X utf8 launch.py
) else (
    python -X utf8 launch.py
)
if errorlevel 1 pause
