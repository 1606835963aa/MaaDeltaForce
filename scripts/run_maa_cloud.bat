@echo off
chcp 65001 >nul
cd /d "%~dp0.."
.\.venv\Scripts\python.exe maa_runner.py --env prod --controller cloud --task BlackSiteAutoCraftEntry %*
pause
