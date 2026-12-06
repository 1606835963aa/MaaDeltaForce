@echo off
chcp 65001 >nul
cd /d "%~dp0.."
.\.venv\Scripts\python.exe maa_runner.py --env dev --controller cdp --task BlackSiteAutoCraftEntry %*
pause
