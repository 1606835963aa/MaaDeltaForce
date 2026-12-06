@echo off
chcp 65001 >nul
cd /d "%~dp0.."
if "%~1"=="" (
    .\.venv\Scripts\python.exe fetch_crafting_profits.py --recommend
    echo.
    pause
) else (
    .\.venv\Scripts\python.exe fetch_crafting_profits.py %*
)
