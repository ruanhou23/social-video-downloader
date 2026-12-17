#!/usr/bin/env bash
cd "$(dirname "$0")"
python3 -m pip install --user -U yt-dlp 2>/dev/null || pip3 install --user -U yt-dlp
python3 downloader.py --web
