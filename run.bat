@echo off
rem Always runs PAIMON with the project's own venv, whatever "python" means on this PC.
cd /d "%~dp0"
if not exist venv\Scripts\python.exe (
    echo venv not found. Run:  powershell -ExecutionPolicy Bypass -File .\setup.ps1
    exit /b 1
)
venv\Scripts\python.exe paimon.py %*
