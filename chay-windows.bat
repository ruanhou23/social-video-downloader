@echo off
chcp 65001 >nul
cd /d %~dp0
python -m pip install --user -U yt-dlp
python downloader.py --web
pause
