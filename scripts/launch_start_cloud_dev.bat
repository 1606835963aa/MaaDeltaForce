@echo off
chcp 65001 >nul
cd /d "%~dp0.."
.\.venv\Scripts\python.exe launch_cloud_shell.py --env dev %*
if errorlevel 1 pause
